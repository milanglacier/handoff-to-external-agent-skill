# Forward stop signals from the foreground wrapper to `claude`

## Context

`run_foreground` runs `claude` with `subprocess.run(...)` (`handoff.py:268`) and
installs no signal handlers. When the wrapper gets SIGTERM or SIGHUP, Python's
default disposition kills it at once. `subprocess.run`'s cleanup never runs, and
`claude` gets no signal. Because `claude` is started with `--output-format json`,
it writes nothing until it finishes. It never hits a broken pipe, so it runs the
whole task and keeps spending the user's subscription.

This is the path SKILL.md recommends for long runs: "If your harness has its own
background-shell facility, use that ... run the foreground command inside it."
Such tools stop a task by signalling the pid they spawned. The pi
`pi-background-tasks` extension sends SIGTERM to the `bash -c` pid. For a single
command, bash `exec`s into `python3`, so the signal lands on the wrapper.

Reproduced with `tests/fake-claude` (`FAKE_CLAUDE_SLEEP=20`). Spawning
`{sh,bash} -c "python3 handoff.py chat ... hi"`, with and without a leading
`cd X &&`, and sending SIGTERM to that pid left the wrapper dead and fake-claude
running in all four cases.

Closing the terminal or tmux window that hosts the harness sends **SIGHUP**,
not SIGKILL. Checked with tmux 3.7c `kill-window`: a SIGHUP handler that slept
3s finished, and no SIGKILL followed. Python's default for SIGHUP also exits at
once.

`--background` is not affected for the parent: `kill` signals the job's whole
process group (`start_new_session=True`, `os.killpg`). Inside the job, though,
the `__job` wrapper is the same `run_foreground` code and dies the same way.
`claude` is in the group, so it is still signalled.

**Intended outcome:** when the wrapper is asked to stop, `claude` is asked to
stop too. If `claude` does not exit within a grace period, it is killed. Either
way the wrapper exits with the conventional `128 + signal` status.

### Relation to the `pi-background-tasks` fix (do that one first)

The extension's plan (`.plans/active/kill-task-process-tree/plan.md`) signals
each task's whole process group. `claude` is in that group, so under pi it is
signalled directly, and this change is no longer what prevents the leak. Its
value is elsewhere:

- **Other harnesses** that signal only the pid they spawned.
- **A graceful stop** when the harness gives a grace period. The extension
  gives one on `/bg stop` and expiry: SIGTERM, then SIGKILL after 5s.
- **No grace at pi exit.** The extension does not wait at shutdown: it sends
  SIGTERM, and its `exit` listener sends SIGKILL to the group almost at once.
  This change's grace period does not apply there, and `claude` is simply
  killed along with the wrapper. That is acceptable: nothing is left running.

### Decisions

- **Do not `exec` `claude`.** The wrapper must parse the JSON result, record the
  session and print the metadata footer.
- **Keep `claude` in the wrapper's process group; do not give it a new session.**
  Terminal Ctrl-C and hangups then still reach `claude` directly. A harness that
  kills the task's whole group still reaches it as well. That is the planned fix
  in `pi-background-tasks`, see its
  `.plans/active/kill-task-process-tree/plan.md`. In a new session, `claude`
  would escape both.
- **Signal `claude`'s pid, not the group.** In the foreground the group belongs
  to the caller. Under today's `pi-background-tasks` that is pi's own group, so
  `killpg` would kill the harness. `claude` is responsible for its own
  children.
- **Forward the same signal that was received**, for SIGTERM, SIGHUP and
  SIGINT.
  - When the terminal sends Ctrl-C or a hangup, `claude` gets the signal twice:
    once from the kernel and once forwarded. Both mean "stop", so that is
    harmless.
  - Handling SIGINT ourselves also replaces today's `KeyboardInterrupt` path.
    In that path, `subprocess.run` waits 0.25s and then SIGKILLs `claude`, which
    gives it no real chance to shut down.
- **Grace period: 3s, a module constant, no environment variable.** It must
  end before anything outside escalates, so the wrapper always gets to print
  its note and exit with `128 + N`. There are two such deadlines:
  - `cmd_kill` waits 10s before SIGKILLing the group, so the `__job` wrapper
    records its exit code first.
  - `pi-background-tasks` SIGKILLs the task's group 5s after SIGTERM.

- **A repeated signal does not escalate.** Signals after the first are
  ignored, since the deadline is already running. Duplicates are normal, not a
  request to force-quit:
  - a closed tmux window delivered SIGHUP twice in testing, once from the
    kernel and once forwarded by the shell;
  - an unfixed pi sends SIGTERM from `session_shutdown` right after the
    hangup.

  Escalating on the second signal would throw away the grace period in
  exactly those cases. The 3s timer is short enough on its own.
- **Interrupted runs do not parse output.** `claude` may have printed nothing.
  Relay whatever stderr was captured, print one note naming the signal, record
  no session, and return `128 + signum`.
- **POSIX only.** On Windows the wrapper refuses to run (change 6); real support is a TODO at the end.

---

## Files

| File | Change |
|---|---|
| `skills/handoff-to-claude-code/scripts/handoff.py` | new `run_claude()` helper; `run_foreground` uses it; refuse on Windows |
| `tests/fake-claude` | pid-file and signal-log knobs; option to ignore SIGTERM/SIGHUP |
| `tests/test_handoff.py` | new signal-forwarding tests; register the new `FAKE_*` vars; `test_signal_exit_codes_are_normalized` background status `failed` → `killed` |
| `skills/handoff-to-claude-code/SKILL.md` | "Long runs": run it as one plain command |
| `skills/handoff-to-claude-code/reference.md` | exit codes; `killed`/`failed`/`died` meaning; stale stdin line |

## Changes

### 1. `run_claude(argv, cwd, env)` in `handoff.py`

It replaces the `subprocess.run` call in `run_foreground` and returns
`(returncode, stdout_bytes, stderr_bytes, caught_signal_or_None)`.

```python
FORWARDED_SIGNALS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
STOP_GRACE_SECONDS = 3
```

1. Install a handler for each forwarded signal **before** `Popen`, and keep the
   previous handlers.
   - First signal: record it. If `proc` exists, `proc.send_signal(signum)`.
   - Any later signal: ignore it.
   - The handler never raises, so `communicate()` is never left half done.
   - Exec resets caught handlers to default, so `claude` does not inherit them.
     Do not block signals around `Popen` instead: a blocked mask *is* inherited
     across exec, and `claude` would ignore SIGTERM.
2. `Popen(argv, cwd=..., env=..., stdout=PIPE, stderr=PIPE)`. If a signal was
   recorded before `proc` existed, forward it now.
3. Loop on `proc.communicate(timeout=0.5)`, catching `TimeoutExpired`. Python
   documents that retrying after `TimeoutExpired` loses no output. Once a
   signal has been recorded, start a deadline of `STOP_GRACE_SECONDS`. Past
   it, `proc.kill()` and keep looping until `communicate` returns.

   Polling is needed because a blocking `communicate()` would resume after the
   handler and never see the deadline.
4. In a `finally`, restore the previous handlers. That matters for `__job`,
   which calls `run_foreground` and then writes its status files.

`OSError` from `Popen` is still turned into `die("could not run ...")`.

### 2. `run_foreground` on interruption

If `caught_signal` is set, skip everything after the run:

- Write `claude`'s captured stderr to stderr.
- Note `interrupted by SIG<NAME>; stopped claude (exit status N)`.
- Return `128 + caught_signal`.

Otherwise behavior is unchanged: `normalize_returncode`, `classify_failure`,
JSON parsing, `record_session`, footer.

### 3. Effect on `--background`

`cmd_kill` writes the `killed` marker and then signals the group. The `__job`
wrapper now survives that SIGTERM: it forwards it, waits for `claude`, and
returns `143`. `cmd_job` then writes `exit_code` `143` and status `killed`,
because the marker exists. Before, it wrote neither. `cmd_kill` still writes
`killed` itself afterwards, so the two agree.

**A stop signal from outside also counts as `killed`.** Today a job that
receives SIGTERM or SIGHUP without the marker ends as `died`: the wrapper
vanishes before it can record anything. Now the wrapper survives and records
the result, and the status is `killed` with `exit_code: 143`/`129`.

Where such a signal comes from: the job runs in its own session, so terminal
and tmux hangups never reach it. An outside SIGTERM comes from:
- system shutdown or reboot;
- logout with systemd `KillUserProcesses=yes`, which signals the session's
  cgroup, and `setsid` does not leave it;
- a manual `kill`/`pkill`;
- a container or CI teardown.

Why `killed` and not `failed`: the status should tell the orchestrator what to
do next.
- `killed` means someone or something decided to stop the job. The work did
  not go wrong, so the orchestrator should not debug it or retry it blindly.
  That is true for `handoff.py kill` and for an outside stop alike.
- `failed` means the run went wrong on its own (auth, `is_error`, a crash) and
  is worth investigating.

**`claude` stopped by a stop signal also counts as `killed`.** Sometimes the
wrapper receives nothing but `claude` ends on a signal. The wrapper cannot
tell who sent it, but the kind of signal says enough:

| `claude`'s status | Typical source | Status |
|---|---|---|
| SIGTERM, SIGHUP, SIGINT (143/129/130) | someone targeted `claude` alone (`pkill claude`, `kill <pid>`), or a harness that kills children before parents. These ask a program to stop and are almost always sent on purpose | `killed` |
| SIGKILL (137) | `kill -9` or the OOM killer; the two cannot be told apart | `failed` |
| SIGSEGV, SIGABRT, SIGBUS, ... | `claude` crashed | `failed` |

**Rule in `cmd_job`:** the status is `killed` if the marker exists **or**
`rc` is in `{128 + SIGHUP, 128 + SIGINT, 128 + SIGTERM}`. One rule covers
three cases with no extra state:
- the wrapper caught a forwarded signal, because `run_foreground` returns
  `128 + N`;
- `claude` died on a stop signal, which `normalize_returncode` maps into the
  set;
- `claude` handled the signal and exited with that status itself.

**Unchanged:** SIGKILL or OOM of the wrapper itself still produces `died`.

The status set itself does not change: `running`, `done`, `failed`, `killed`,
`died`. Update reference.md accordingly.

### 4. `tests/fake-claude`

- `FAKE_CLAUDE_PID_FILE`: write `os.getpid()` there at start.
- `FAKE_CLAUDE_SIGNAL_LOG`: install handlers for TERM, HUP and INT that append
  the signal name to the file and exit with `128 + signum`. The existing
  `FAKE_CLAUDE_SLEEP` `time.sleep` is interrupted by them.
- `FAKE_CLAUDE_IGNORE_STOP=1`: set SIGTERM and SIGHUP to `SIG_IGN`, to prove
  the SIGKILL escalation.

Add all three to `FAKE_VARS` in `test_handoff.py` so `setUp` clears them.

### 5. Docs

- **SKILL.md, "Long runs"**: when running the foreground command in the
  harness's background tool, make it the whole command line:
  `python3 ".../handoff.py" agent --dir <path> "..."`.
  - Use `--dir` rather than `cd <path> &&`.
  - Do not add pipes, `;`, `&`, or a trailing command. A shell only replaces
    itself with the last simple command; otherwise the harness's stop signal
    hits the shell, and the shell exits without telling the wrapper.
  - Keep it to two or three lines; the why belongs in reference.md.
- **reference.md, exit codes**: add a row: `128 + N` means the wrapper was
  interrupted by signal N and stopped `claude` (143 SIGTERM, 129 SIGHUP, 130
  SIGINT).
- **reference.md, job status table**:
  - `killed`: stopped by `handoff.py kill`, **or** a SIGTERM, SIGHUP or
    SIGINT from outside reached the wrapper or `claude` (shutdown, logout, a
    manual `kill`). The exit code is now recorded as `128 + N`.
  - `failed`: also covers `claude` ending on SIGKILL (exit code 137) or on a
    crash signal. A stop signal to `claude` now gives `killed`.
  - `died`: now means SIGKILL or OOM only.
- **reference.md, stale line 151**: it says the prompt is fed to the
  background run on stdin. Since the Python port it travels in `job.json`.
  Fix it in the same commit.

### 6. Refuse to run on Windows

At the top of `main()`, if `sys.platform == "win32"`, `die()` with a message
that Windows is not supported and WSL works. Today, `status`, `wait` and
`kill` would fail with `AttributeError` on `os.killpg`, and the new signal
code relies on POSIX too. The rest of Windows support stays in the TODO.

Test: run the script through `runpy` with `sys.platform` patched to `"win32"`
and check the exit status and message.

## Tests (`tests/test_handoff.py`)

Mirror how a harness runs the wrapper: `subprocess.Popen(["bash", "-c",
"python3 <HANDOFF> chat ... "])`, not detached. Read fake-claude's pid from the
pid file. Never use `pgrep` patterns: they matched the test's own shell twice
while investigating this.

1. **SIGTERM is forwarded.** Use `FAKE_CLAUDE_SLEEP=300` and a signal log, wait
   for the pid file, then SIGTERM the bash pid (which is now `python3`).
   - Expect wrapper exit `143`.
   - Expect the log to contain `SIGTERM`.
   - Expect the fake-claude pid to be gone.
   - Expect stderr to contain `interrupted by SIGTERM`.
2. **SIGHUP is forwarded.** Same as test 1, expecting `129` and `SIGHUP`.
3. **SIGKILL after the grace period, and no early escalation.** Use
   `FAKE_CLAUDE_IGNORE_STOP=1` and send SIGTERM, then SIGHUP 0.5s later to
   imitate a duplicate. Expect:
   - fake-claude still alive just before 3s and gone soon after;
   - wrapper exit `143`, from the first signal.
4. **Background kill records the exit code.** Extend
   `test_kill_stops_the_entire_process_group`. After `kill`, `status` shows
   `status: killed` and `exit_code: 143`.
5. **Outside SIGTERM on a background job.** Start a background job with
   `FAKE_CLAUDE_SLEEP=300`, then `os.killpg(pgid, SIGTERM)` directly,
   without `handoff.py kill`, so there is no marker.
   - `wait` returns `143`.
   - `status` shows `status: killed` and `exit_code: 143`, not `died`.
   - `stderr.txt` contains `interrupted by SIGTERM`.
6. **`claude` ends on a signal while the wrapper gets none.** Update the
   existing `test_signal_exit_codes_are_normalized`, where fake-claude signals
   itself via `FAKE_CLAUDE_SIGNAL`.
   - SIGTERM, foreground: still exit `143` with
     `claude exited with status 143`, and **not** `interrupted by`.
   - SIGTERM, background: the assertion changes from `status: failed` to
     `status: killed`, still with `exit_code: 143`.
   - New case, SIGKILL in the background: `status: failed`,
     `exit_code: 137`.
7. **Windows refusal**, as described in change 6.

Use `addCleanup` to SIGKILL any fake-claude pid read from a pid file, so a
failing test cannot leak a 300-second sleeper.

## Verification

- `python3 tests/test_handoff.py` passes, and ruff is clean.
- Manual check in pi **without** the `pi-background-tasks` fix, so only this
  change is under test: run a foreground `handoff.py agent` through `bg_task`,
  then `/bg stop`. No `claude` process is left
  (`ps -o pid,pgid,args -C claude`).
- With the extension fix as well: `/bg stop` leaves no `claude`, and the
  wrapper's stderr shows `interrupted by SIGTERM`, which proves the graceful
  path ran within the extension's 5s grace, and the wrapper's own 3s limit
  fits inside it. Closing the tmux window also
  leaves no `claude`; no interruption note is expected there, because of the
  immediate SIGKILL.
- `HANDOFF_LIVE=1` round trip still passes. A real `claude -p` should exit
  promptly on a forwarded SIGTERM; check that once by hand and note how long
  it took.

## Out of scope

- The `pi-background-tasks` side: group kill, expiry that actually kills, and
  SIGKILL on pi exit. Planned in that repo.
- A command line where the shell does not `exec` the wrapper. Only the harness
  can fix that by signalling the group; the SKILL.md note above reduces how
  often it happens.
- Surviving SIGKILL of the wrapper. Nothing in-process can.

## TODO (only if Windows support is wanted; do not implement now)

Today, on Windows, `--background` and `status`/`wait`/`kill` crash:
`os.killpg` and `signal.SIGKILL` do not exist there, and Windows ignores
`start_new_session`. The foreground path only works with a native `claude.exe`.

- [ ] Define `FORWARDED_SIGNALS` from what exists (`getattr(signal, "SIGHUP",
      None)`). On Windows only SIGINT and SIGBREAK can be caught, and an
      external `TerminateProcess` cannot be caught at all. Accept that a forced
      stop from a harness cannot be forwarded. The harness has to kill the tree
      (`taskkill /T`).
- [ ] Background jobs: start with `CREATE_NEW_PROCESS_GROUP`. Implement
      `job_alive` and `cmd_kill` with `taskkill /T /PID` (and `/F` after the
      grace period), or with `psutil` if a dependency is acceptable.
- [ ] Find `claude` with `shutil.which`, which honors `PATHEXT`, in both
      `run_claude` and `doctor`. Refuse or warn about a `.cmd` shim: arguments
      to a batch file are re-parsed by `cmd.exe`, so `"`, `%` and `^` in a
      prompt can be mangled.
- [ ] State directory: consider `%LOCALAPPDATA%` instead of `~/.local/state`.
- [ ] README and SKILL.md: state the supported platforms. The early refusal
      is done in this change (change 6); everything else here is not.
