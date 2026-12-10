#!/usr/bin/env python3
# handoff.py - delegate a task or a question to Google Antigravity CLI (`agy`) from another agent.
#
# See ../reference.md for the full flag table and troubleshooting notes.
#
# Stdlib only, Python 3.9+. Invoke as `python3 handoff.py ...` rather than
# relying on the exec bit, which does not reliably survive `npx skills add`.

import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
import traceback

# The suite exercises a CJK prompt under LC_ALL=C, and a job's output file
# outlives whatever locale wrote it. Pin UTF-8 rather than inherit the locale's
# codec, which would raise on the first non-ASCII byte.
for _stream in (sys.stdin, sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError, OSError):
        pass

SCRIPT_PATH = os.path.abspath(__file__)
STATE_ROOT = os.path.join(
    os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state"),
    "handoff-to-antigravity",
)
METADATA_DELIMITER = "--- handoff metadata ---"
CHAT_SETTINGS = json.dumps({"permissions": {"deny": ["write_file(*)"]}}, separators=(",", ":"))
# Stop requests passed on to agy. Without a handler, SIGTERM and SIGHUP kill
# the wrapper outright and leave agy running unseen. getattr because Windows
# has no SIGHUP, and the module must still import there for main() to refuse.
FORWARDED_SIGNALS = tuple(
    getattr(signal, name) for name in ("SIGTERM", "SIGHUP", "SIGINT") if hasattr(signal, name)
)
# Must end before anything outside escalates to SIGKILL, so the wrapper can still
# report: `kill` waits 10s, pi-background-tasks 5s.
STOP_GRACE_SECONDS = 3

USAGE = """\
Usage:
  handoff.py chat  [options] <prompt|->   Ask Antigravity a question (write_file denied)
  handoff.py agent [options] <task|->     Have Antigravity do the work
  handoff.py status <job-id>              Report a background job
  handoff.py tail   <job-id> [-n N]       Show the tail of a background job's output
  handoff.py wait   <job-id> [--timeout S] Block until a background job finishes
  handoff.py kill   <job-id>              Stop a background job and all it spawned
  handoff.py sessions                     List recent threads for this directory
  handoff.py doctor                       Preflight self-check

status, tail, wait, kill, sessions and doctor all take --dir <path> to look at a
directory other than the cwd. Pass the same --dir you ran the job with.

Options for chat/agent:
  --session <id>     Continue a specific thread (id comes from a previous run)
  --continue         Continue the most recent thread in this directory
  --model <slug>     Override the model (default: whatever the user configured)
  --dir <path>       Run in this directory (default: cwd). Threads are scoped to it.
  --background       Return a job id immediately instead of blocking
  --yolo             Pass --dangerously-skip-permissions instead of --mode auto
  -- <args...>       Everything after -- is passed straight to `agy`

A prompt of `-` is read from stdin."""


def note(msg):
    sys.stderr.write("[handoff] %s\n" % msg)


def die(msg, code=1):
    sys.stderr.write("[handoff] ERROR: %s\n" % msg)
    sys.exit(code)


def usage():
    sys.stdout.write(USAGE + "\n")


# --- small file helpers ----------------------------------------------------


def write_file(job_dir, name, text):
    with open(os.path.join(job_dir, name), "w", encoding="utf-8") as fh:
        fh.write(text)


def read_file(job_dir, name, default=None):
    try:
        with open(os.path.join(job_dir, name), encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return default


def utcnow():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# --- state -----------------------------------------------------------------


def logical_cwd():
    # Mirror bash's $PWD, which keeps the symlinked path the caller used. The
    # project slug is derived from this, so switching to the resolved path would
    # silently relocate the state directory on hosts where /tmp is a symlink.
    pwd = os.environ.get("PWD")
    if pwd and os.path.isabs(pwd):
        try:
            if os.path.samefile(pwd, "."):
                return pwd
        except OSError:
            pass
    return os.getcwd()


def resolve_dir(path):
    """Make a path absolute without discarding logical symlinks from $PWD."""
    return os.path.normpath(os.path.join(logical_cwd(), path))


def resolve_executable(binary):
    """Resolve relative executable paths against the caller's cwd before running in workdir."""
    if os.path.sep in binary:
        return resolve_dir(binary)
    return binary


def project_slug(path):
    return re.sub(r"[^A-Za-z0-9]", "-", path).lstrip("-")


def state_dir(path):
    return os.path.join(STATE_ROOT, project_slug(path))


# --- error classification --------------------------------------------------

RATE_LIMIT_429_RE = re.compile(
    r"(?:http(?:/\d(?:\.\d)?)?|status(?:_?code)?|error|api)[^\n]{0,20}\b429\b"
    r"|\b429\b[^\n]{0,20}(?:too\s+many\s+requests|rate[\s_-]*limit|quota|resource[\s_-]*exhausted)",
    re.IGNORECASE,
)

FAILURE_HINTS = (
    (
        ("authentication required", "not authenticated", "login required"),
        "Antigravity CLI is not authenticated. A human must run `agy` to sign in. Do not retry.",
    ),
    (
        ("secret keyring is locked", "failed to retrieve token"),
        "the OS keyring is locked and `agy` cannot read credentials. Unlock the keyring and try again.",
    ),
    (
        (
            "GEMINI_API_KEY is not set",
            "GEMINI_API_KEY not set",
            "GEMINI_API_KEY environment variable is not set",
        ),
        "`modelProvider` is set to `gemini` but GEMINI_API_KEY is missing. Fix the environment or settings. Do not retry.",
    ),
    (
        ("invalid model selection",),
        "the requested model or effort is not recognized. Run `agy models` to list valid slugs. Do not retry.",
    ),
    (
        ("usage limit", "Usage limit", "quota", "rate limit", "Rate limit", "rate_limit", RATE_LIMIT_429_RE),
        "the Antigravity usage limit or rate limit was hit. Retrying now will not help; wait for the reset.",
    ),
    (
        ("terms-of-service", "account suspension", "billing"),
        "account or billing access was rejected. Do not retry.",
    ),
)


def classify_failure(text):
    """Return a hint for a recognised failure, or '' when unrecognised."""
    for needles, hint in FAILURE_HINTS:
        if any(
            needle.search(text) if isinstance(needle, re.Pattern) else needle in text
            for needle in needles
        ):
            return hint
    return ""


# --- agy invocation --------------------------------------------------------

# Resolved after resolve_dir so relative overrides stay anchored to caller's cwd.
AGY_BIN = resolve_executable(os.environ.get("HANDOFF_AGY_BIN") or "agy")


def build_agy_args(o):
    args = []
    if o["model"]:
        args += ["--model", o["model"]]
    if o["yolo"]:
        args.append("--dangerously-skip-permissions")
    else:
        args += ["--mode", "auto"]
    # chat blocks file-write tools without adding prompt-shaping instructions.
    if o["mode"] == "chat":
        args += ["--settings", CHAT_SETTINGS]
    if o["session"]:
        args += ["--conversation", o["session"]]
    elif o["continue"]:
        args.append("--continue")
    args += ["--output-format", "json"]
    args += o["passthru"]
    # Attach the prompt with `=` so `-p` never swallows a following flag and a
    # prompt starting with `-` is never parsed as an option.
    args.append("-p=" + o["prompt"])
    return args


def prompt_excerpt(prompt, limit):
    # Slicing a str counts characters, so this cannot split a multibyte
    # character the way `cut -c` on bytes could.
    return prompt.replace("\n", " ").replace("\t", " ")[:limit]


def record_session(sdir, sid, mode, prompt):
    if not sid:
        return
    os.makedirs(sdir, exist_ok=True)
    line = "%s\t%s\t%s\t%s\n" % (utcnow(), sid, mode, prompt_excerpt(prompt, 80))
    with open(os.path.join(sdir, "sessions.tsv"), "a", encoding="utf-8") as fh:
        fh.write(line)


def format_tokens(usage):
    if not isinstance(usage, dict) or not usage:
        return "n/a"
    fields = (
        ("in", "input_tokens"),
        ("out", "output_tokens"),
        ("think", "thinking_tokens"),
        ("cache_read", "cache_read_tokens"),
        ("total", "total_tokens"),
    )
    parts = []
    for label, key in fields:
        val = usage.get(key)
        if val is not None:
            parts.append("%s=%s" % (label, val))
    return " ".join(parts) if parts else "n/a"


def normalize_returncode(returncode):
    """Translate Python's negative signal codes to conventional shell statuses."""
    return 128 - returncode if returncode < 0 else returncode


def run_agy(argv, cwd, env):
    """Run agy, passing on any stop signal the wrapper receives.

    Returns (returncode, stdout, stderr, signum), where signum is the first stop
    signal received, or None. agy gets STOP_GRACE_SECONDS to exit after it,
    then SIGKILL. Only agy's pid is signalled, never the group: in the
    foreground the group belongs to the caller.
    """
    proc = None
    stop = {}

    def forward(signum, _frame):
        # Later signals are duplicates (the kernel and a shell both deliver a
        # hangup, for instance), not a request to skip the grace period.
        if stop:
            return
        stop["signum"] = signum
        stop["deadline"] = time.monotonic() + STOP_GRACE_SECONDS
        if proc is not None:
            proc.send_signal(signum)

    previous = {}
    try:
        for signum in FORWARDED_SIGNALS:
            # An ignored signal stays ignored, so `nohup` keeps covering agy.
            # Caught handlers, unlike ignored ones, revert to default on exec.
            if signal.getsignal(signum) is not signal.SIG_IGN:
                previous[signum] = signal.signal(signum, forward)
        try:
            proc = subprocess.Popen(
                argv, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )
        except OSError as exc:
            die("could not run %s: %s" % (AGY_BIN, exc))
        if stop:
            proc.send_signal(stop["signum"])

        # A blocking communicate() would resume after the handler and never
        # notice the deadline. Retrying after TimeoutExpired loses no output.
        killed = False
        while True:
            try:
                out, err = proc.communicate(timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                pass
            if stop and not killed and time.monotonic() >= stop["deadline"]:
                proc.kill()
                killed = True
    finally:
        for signum, handler in previous.items():
            if handler is not None:
                signal.signal(signum, handler)
    return proc.returncode, out, err, stop.get("signum")


def run_foreground(o):
    sdir = state_dir(o["workdir"])
    os.makedirs(sdir, exist_ok=True)
    env = dict(os.environ)
    env["PWD"] = o["workdir"]

    argv = [AGY_BIN] + build_agy_args(o)

    start = time.time()
    returncode, raw, err, caught = run_agy(argv, o["workdir"], env)
    raw = raw.decode("utf-8", "replace")
    err = err.decode("utf-8", "replace")
    elapsed = int(time.time() - start)
    returncode = normalize_returncode(returncode)

    if caught is not None:
        # agy prints its JSON only at the end, so there is usually nothing
        # to parse and no session id to record. Report the stop instead.
        sys.stderr.write(err)
        note(
            "interrupted by %s; stopped agy (exit status %d)"
            % (signal.Signals(caught).name, returncode)
        )
        return 128 + caught

    if returncode != 0:
        err_detail = ""
        try:
            err_data = json.loads(raw)
            if isinstance(err_data, dict):
                err_detail = err_data.get("error") or ""
        except ValueError:
            err_detail = ""
        hint = classify_failure(raw + "\n" + err)
        if hint:
            note("ERROR: " + hint)
        if err:
            sys.stderr.write(err if err.endswith("\n") else err + "\n")
        if err_detail and err_detail.strip() not in err:
            sys.stderr.write(err_detail.rstrip("\n") + "\n")
        note("agy exited with status %d" % returncode)
        return returncode

    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("not an object")
    except ValueError:
        # --output-format json is always requested, so this means agy printed
        # something unexpected. Relay it rather than swallow it.
        data = {}
        note("could not parse agy's JSON output; relaying it verbatim")

    text = data.get("response") if data else raw
    text = text if text is not None else ""
    sid = data.get("conversation_id") or ""
    status = data.get("status")
    num_turns = data.get("num_turns")
    tokens = format_tokens(data.get("usage"))

    if data and status and status != "SUCCESS":
        err_detail = data.get("error") or ""
        hint = classify_failure(raw + "\n" + err_detail)
        if hint:
            note("ERROR: " + hint)
        note("agy reported status=%s" % status)
        if err_detail:
            sys.stderr.write(err_detail.rstrip("\n") + "\n")
        if text:
            sys.stdout.write(text.rstrip("\n") + "\n")
        return 1

    model_used = o["model"] or "(user default)"
    record_session(sdir, sid, o["mode"], o["prompt"])

    sys.stdout.write(text + "\n")
    sys.stdout.write("\n" + METADATA_DELIMITER + "\n")
    sys.stdout.write(
        "session: %s\nmodel: %s\nturns: %s\ntokens: %s\nduration_s: %s\ndir: %s\n"
        % (
            sid or "unknown",
            model_used,
            "n/a" if num_turns is None else num_turns,
            tokens,
            elapsed,
            o["workdir"],
        )
    )
    return 0


def run_background(o):
    sdir = state_dir(o["workdir"])
    job_id = "job-%s-%d" % (time.strftime("%Y%m%d-%H%M%S"), os.getpid())
    job_dir = os.path.join(sdir, "jobs", job_id)
    os.makedirs(job_dir, exist_ok=True)

    write_file(job_dir, "status", "running\n")
    write_file(job_dir, "started_at", utcnow() + "\n")
    write_file(job_dir, "cmd", "%s %s %s\n" % (o["mode"], o["workdir"], prompt_excerpt(o["prompt"], 200)))
    # Kept as plain-text provenance next to the machine-readable job.json.
    write_file(job_dir, "prompt.txt", o["prompt"])
    write_file(job_dir, "job.json", json.dumps(o))

    # The whole job description travels in job.json, so nothing has to survive a
    # trip back through argv. start_new_session makes the child a session leader,
    # so its pid is its process group id and `kill` can reap agy and its children.
    # Pass the already-resolved binary path so __job does not re-resolve a
    # relative HANDOFF_AGY_BIN after cwd changes to o["workdir"].
    job_env = dict(os.environ)
    if os.path.sep in AGY_BIN:
        job_env["HANDOFF_AGY_BIN"] = AGY_BIN
    proc = subprocess.Popen(
        [sys.executable, SCRIPT_PATH, "__job", job_dir],
        cwd=o["workdir"],
        env=job_env,
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    write_file(job_dir, "pgid", "%d\n" % proc.pid)

    # Carry --dir into the hint, or it will not find the job it just started.
    status_args = ["python3", SCRIPT_PATH, "status"]
    if o["workdir"] != logical_cwd():
        status_args += ["--dir", o["workdir"]]
    status_args.append(job_id)
    sys.stdout.write("job: %s\n" % job_id)
    # Spelled the way the docs say to invoke it, so the hint is copy-pasteable
    # even where the exec bit did not survive installation.
    sys.stdout.write("status_cmd: %s\n" % shlex.join(status_args))
    sys.stdout.write("output_file: %s\n" % os.path.join(job_dir, "output.txt"))
    return 0


def cmd_job(job_dir):
    """Internal: run a background job described by job.json. Not in usage()."""
    with open(os.path.join(job_dir, "job.json"), encoding="utf-8") as fh:
        o = json.load(fh)

    out_fh = open(os.path.join(job_dir, "output.txt"), "wb")
    err_fh = open(os.path.join(job_dir, "stderr.txt"), "wb")
    os.dup2(out_fh.fileno(), 1)
    os.dup2(err_fh.fileno(), 2)

    try:
        rc = run_foreground(o)
    except SystemExit as exc:
        rc = exc.code if isinstance(exc.code, int) else 1
    except Exception:
        traceback.print_exc()
        rc = 1

    sys.stdout.flush()
    sys.stderr.flush()
    write_file(job_dir, "exit_code", "%d\n" % rc)
    # A stop signal means someone chose to end the job, whether it reached the
    # wrapper (which then returns 128 + N) or agy alone. SIGKILL is left out:
    # it may be the OOM killer, so it stays a failure worth looking into.
    stopped = rc in {128 + signum for signum in FORWARDED_SIGNALS}
    if stopped or os.path.exists(os.path.join(job_dir, "killed")):
        status = "killed"
    elif rc == 0:
        status = "done"
    else:
        status = "failed"
    write_file(job_dir, "status", status + "\n")
    return 0


# --- job commands ----------------------------------------------------------


def parse_query_opts(args):
    """Pull `--dir <path>` out of the arguments; everything else lands in rest.

    Threads and jobs are scoped to the directory they ran in, so a caller that
    used --dir has to be able to say so when querying them too.
    """
    query_dir = logical_cwd()
    rest = []
    i = 0
    while i < len(args):
        if args[i] == "--dir":
            value = args[i + 1] if i + 1 < len(args) else ""
            if not value:
                die("--dir needs a value")
            target = resolve_dir(value)
            if not os.path.isdir(target):
                die("--dir is not a directory: %s" % value)
            query_dir = target
            i += 2
        else:
            rest.append(args[i])
            i += 1
    return query_dir, rest


def find_job_dir(job_id, query_dir):
    direct = os.path.join(state_dir(query_dir), "jobs", job_id)
    if os.path.isdir(direct):
        return direct
    # The caller may have moved; fall back to a search across projects.
    for root, dirs, _files in os.walk(STATE_ROOT):
        if job_id in dirs:
            return os.path.join(root, job_id)
        if root[len(STATE_ROOT):].count(os.sep) >= 2:
            dirs[:] = []
    die("unknown job id: %s" % job_id)


def read_pgid(job_dir):
    raw = read_file(job_dir, "pgid", "")
    try:
        return int((raw or "").strip())
    except ValueError:
        return None


def job_alive(job_dir):
    """True while any process in the job's group is still around."""
    pgid = read_pgid(job_dir)
    if not pgid:
        return False
    try:
        os.killpg(pgid, 0)
        return True
    except OSError:
        return False


def cmd_kill(job_dir):
    name = os.path.basename(job_dir)
    pgid = read_pgid(job_dir)
    if not pgid:
        die("no process group recorded for %s" % name)
    if not job_alive(job_dir):
        note("job %s is not running" % name)
        return cmd_status(job_dir)

    # Marker first, so the child can tell a kill apart from an ordinary failure.
    write_file(job_dir, "killed", "")
    try:
        os.killpg(pgid, signal.SIGTERM)
    except OSError:
        pass
    waited = 0
    while job_alive(job_dir) and waited < 10:
        time.sleep(1)
        waited += 1
    if job_alive(job_dir):
        try:
            os.killpg(pgid, signal.SIGKILL)
        except OSError:
            pass
    write_file(job_dir, "status", "killed\n")
    sys.stdout.write("job: %s\nstatus: killed\n" % name)
    return 0


def cmd_status(job_dir):
    status = (read_file(job_dir, "status", "") or "").strip() or "unknown"
    # A job whose group is gone but which never recorded an exit code was killed
    # from outside; without this it reads as `running` forever.
    if (
        status == "running"
        and not job_alive(job_dir)
        and not os.path.exists(os.path.join(job_dir, "exit_code"))
    ):
        status = "died"
        write_file(job_dir, "status", "died\n")

    started = (read_file(job_dir, "started_at", "") or "").strip() or "unknown"
    sys.stdout.write("job: %s\n" % os.path.basename(job_dir))
    sys.stdout.write("status: %s\n" % status)
    sys.stdout.write("started_at: %s\n" % started)
    exit_code = read_file(job_dir, "exit_code")
    if exit_code is not None:
        sys.stdout.write("exit_code: %s\n" % exit_code.strip())
    sys.stdout.write("output_file: %s\n" % os.path.join(job_dir, "output.txt"))
    stderr_path = os.path.join(job_dir, "stderr.txt")
    if os.path.exists(stderr_path) and os.path.getsize(stderr_path) > 0:
        sys.stdout.write("stderr_file: %s\n" % stderr_path)
    return 0


def cmd_tail(job_dir, lines):
    body = read_file(job_dir, "output.txt")
    if body is None:
        die("no output yet for %s" % os.path.basename(job_dir))
    tail = body.splitlines()[-lines:] if lines else []
    for line in tail:
        sys.stdout.write(line + "\n")
    return 0


def cmd_wait(job_dir, timeout):
    waited = 0
    while True:
        status = (read_file(job_dir, "status", "") or "").strip() or "unknown"
        if status != "running":
            break
        # Don't spin forever on a job that was killed before it could report.
        if not job_alive(job_dir) and not os.path.exists(os.path.join(job_dir, "exit_code")):
            write_file(job_dir, "status", "died\n")
            note("job died without reporting an exit code")
            return 1
        if timeout > 0 and waited >= timeout:
            note("still running after %ds" % timeout)
            return 2
        time.sleep(2)
        waited += 2

    sys.stdout.write(read_file(job_dir, "output.txt", "") or "")
    err = read_file(job_dir, "stderr.txt", "") or ""
    if err:
        sys.stderr.write(err)
    raw = read_file(job_dir, "exit_code", "")
    try:
        return int((raw or "").strip())
    except ValueError:
        return 1


def cmd_sessions(query_dir):
    path = os.path.join(state_dir(query_dir), "sessions.tsv")
    if not os.path.isfile(path):
        sys.stdout.write("no recorded threads for %s\n" % query_dir)
        return 0
    with open(path, encoding="utf-8", errors="replace") as fh:
        rows = fh.read().splitlines()
    sys.stdout.write("started_at\tsession_id\tmode\tprompt\n")
    for row in rows[-20:]:
        sys.stdout.write(row + "\n")
    return 0


def which(binary):
    if os.path.sep in binary:
        return binary if os.path.isfile(binary) and os.access(binary, os.X_OK) else None
    for entry in (os.environ.get("PATH") or "").split(os.pathsep):
        candidate = os.path.join(entry, binary)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def check_agy_auth(binary):
    """Probe `agy usage --json` and report authentication/quota status."""
    try:
        proc = subprocess.run(
            [binary, "usage", "--json"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except OSError as exc:
        sys.stdout.write("auth: could not run usage check (%s)\n" % exc)
        return 1

    out = proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    combined = out + "\n" + err

    if proc.returncode == 0:
        try:
            payload = json.loads(out)
        except ValueError:
            payload = {}
        if isinstance(payload, dict) and payload.get("status") == "ERROR":
            err_msg = payload.get("error") or out.strip()
            sys.stdout.write("auth: %s\n" % (err_msg or "usage check returned ERROR"))
            return 1
        sys.stdout.write("auth: authenticated\n")
        groups = (((payload.get("command") or {}).get("data") or {}).get("groups") or []) if isinstance(payload, dict) else []
        for group in groups:
            gname = group.get("name") or "Models"
            for bucket in group.get("buckets") or []:
                bname = bucket.get("name") or "Quota"
                frac = bucket.get("remaining_fraction")
                if isinstance(frac, (int, float)):
                    sys.stdout.write("quota: %s - %s: %d%% remaining\n" % (gname, bname, round(frac * 100)))
        return 0

    hint = classify_failure(combined)
    if hint:
        sys.stdout.write("auth: %s\n" % hint)
        return 1

    lowered = combined.lower()
    if ("gemini api key" in lowered or "gemini_api_key" in lowered) and (
        "not available" in lowered or "unavailable" in lowered
    ):
        sys.stdout.write("auth: Gemini API key mode active (quota check unavailable via agy usage)\n")
        return 0

    first_line = next((line.strip() for line in combined.splitlines() if line.strip()), "")
    sys.stdout.write("auth: usage check failed (exit %d)%s\n" % (proc.returncode, ": " + first_line if first_line else ""))
    return 1


def cmd_doctor(query_dir):
    rc = 0
    found = which(AGY_BIN)
    if found:
        version = ""
        try:
            out = subprocess.run(
                [found, "--version"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
            ).stdout.decode("utf-8", "replace")
            version = out.splitlines()[0] if out.splitlines() else ""
        except OSError:
            pass
        sys.stdout.write("agy: %s (%s)\n" % (found, version or "unknown version"))
        if check_agy_auth(found) != 0:
            rc = 1
    else:
        sys.stdout.write("agy: NOT FOUND on PATH\n")
        rc = 1

    if os.environ.get("AGY_ADC_AUTH"):
        sys.stdout.write("env: AGY_ADC_AUTH is set\n")
    if os.environ.get("GEMINI_API_KEY"):
        sys.stdout.write("env: GEMINI_API_KEY is set (used only when modelProvider is \"gemini\")\n")

    sys.stdout.write(
        "python: %s (%d.%d.%d)\n"
        % (sys.executable, sys.version_info[0], sys.version_info[1], sys.version_info[2])
    )
    sys.stdout.write("state_dir: %s\n" % state_dir(query_dir))
    return rc


# --- argument parsing ------------------------------------------------------


def positive_int(value, what):
    if not value or not value.isdigit():
        die("%s, got: %s" % (what, value if value else "<empty>"))
    return int(value)


def validate_passthru(mode, passthru):
    """Reject passthrough flags that would override wrapper-owned options."""
    blocked = [
        (
            "--output-format",
            "--output-format is managed by handoff.py; do not pass it after --",
        ),
    ]
    if mode == "chat":
        blocked.append(
            (
                "--settings",
                "--settings cannot be passed after -- in chat mode "
                "(chat uses --settings to deny write_file)",
            )
        )
    for arg in passthru:
        for flag, msg in blocked:
            if arg == flag or arg.startswith(flag + "="):
                die(msg)


def cmd_run(mode, args):
    o = {
        "mode": mode,
        "model": "",
        "session": "",
        "continue": False,
        "yolo": False,
        "workdir": logical_cwd(),
        "passthru": [],
        "prompt": "",
    }
    background = False

    def value_at(i, flag):
        if i + 1 >= len(args) or not args[i + 1]:
            die("%s needs a value" % flag)
        return args[i + 1]

    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--session":
            o["session"] = value_at(i, "--session")
            i += 2
        elif arg == "--continue":
            o["continue"] = True
            i += 1
        elif arg == "--model":
            o["model"] = value_at(i, "--model")
            i += 2
        elif arg == "--dir":
            value = value_at(i, "--dir")
            target = resolve_dir(value)
            if not os.path.isdir(target):
                die("--dir is not a directory: %s" % value)
            o["workdir"] = target
            i += 2
        elif arg == "--background":
            background = True
            i += 1
        elif arg == "--yolo":
            o["yolo"] = True
            i += 1
        elif arg == "--":
            # Everything up to the last argument is for agy; the last one is
            # the prompt.
            i += 1
            while i < len(args) - 1:
                o["passthru"].append(args[i])
                i += 1
            break
        elif arg in ("-h", "--help"):
            usage()
            return 0
        elif arg == "-":
            break  # the prompt, read from stdin
        elif arg.startswith("-"):
            die("unknown option: %s (use -- to pass options through to agy)" % arg)
        else:
            break

    remaining = args[i:]
    if not remaining:
        die("missing prompt (pass a string, or - to read stdin)")
    prompt = remaining[0]
    if prompt == "-":
        # rstrip mirrors bash's $(cat), which drops trailing newlines.
        prompt = sys.stdin.read().rstrip("\n")
        if not prompt:
            die("empty prompt on stdin")
    o["prompt"] = prompt

    if o["session"] and o["continue"]:
        die("--session and --continue are mutually exclusive")
    validate_passthru(mode, o["passthru"])

    if background:
        return run_background(o)
    return run_foreground(o)


def main(argv):
    # Job control and signal forwarding rely on POSIX process groups and signals.
    if sys.platform == "win32":
        die("Windows is not supported; run handoff.py under WSL instead")

    if not argv:
        usage()
        return 1

    command, args = argv[0], argv[1:]

    if command in ("chat", "agent"):
        return cmd_run(command, args)

    if command == "__job":
        if not args:
            die("__job needs a job directory")
        return cmd_job(args[0])

    if command in ("status", "tail", "wait", "kill", "sessions", "doctor"):
        query_dir, rest = parse_query_opts(args)

        if command == "sessions":
            return cmd_sessions(query_dir)
        if command == "doctor":
            return cmd_doctor(query_dir)

        if not rest:
            die("%s needs a job id" % command)
        job_dir = find_job_dir(rest[0], query_dir)

        if command == "status":
            return cmd_status(job_dir)
        if command == "kill":
            return cmd_kill(job_dir)
        if command == "tail":
            lines = "50"
            if len(rest) > 1 and rest[1] == "-n":
                lines = rest[2] if len(rest) > 2 else "50"
            return cmd_tail(job_dir, positive_int(lines, "-n needs a whole number of lines"))
        if command == "wait":
            timeout = "0"
            if len(rest) > 1 and rest[1] == "--timeout":
                timeout = rest[2] if len(rest) > 2 else ""
                positive_int(timeout, "--timeout needs a whole number of seconds")
            return cmd_wait(job_dir, int(timeout))

    if command in ("-h", "--help", "help"):
        usage()
        return 0

    die("unknown command: %s (try --help)" % command)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except BrokenPipeError:
        sys.exit(0)
    except KeyboardInterrupt:
        sys.exit(130)
