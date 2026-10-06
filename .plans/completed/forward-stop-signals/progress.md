# Progress: forward stop signals from the foreground wrapper to `claude`

Status: completed. The automated tests, the live checks and the manual checks in
pi (with the pi-background-tasks fix) pass. The review finding about descendants
retaining output pipes is deferred; see [review.md](review.md) for the decision
and [Verification](#verification) for the checks.

## Implementation

### `handoff.py`

- **Constants** (`handoff.py:40`). `FORWARDED_SIGNALS` holds SIGTERM, SIGHUP and
  SIGINT. `STOP_GRACE_SECONDS = 3`. A comment names the two outside deadlines it has
  to fit inside: `kill` waits 10s and pi-background-tasks waits 5s.
- **`run_claude(argv, cwd, env)`** (`handoff.py:265`) returns
  `(returncode, stdout, stderr, signum_or_None)`, as planned.
  - It installs one handler for each forwarded signal before `Popen` and keeps the
    previous handlers. The `finally` block puts them back, which matters for
    `__job`, since it writes status files after the run.
  - The handler stores the first signal and its deadline in a `stop` dict. If
    `proc` exists, it calls `proc.send_signal(signum)`. Any later signal returns
    at once.
  - After `Popen`, a signal that arrived before `proc` existed is forwarded. If a
    signal lands between the assignment and that check, `claude` gets it twice,
    which is harmless.
  - It loops on `communicate(timeout=0.5)`. Once the deadline has passed, it calls
    `proc.kill()` once and keeps looping until `communicate` returns.
  - An `OSError` from `Popen` still ends in `die("could not run ...")`.
- **`run_foreground`** (`handoff.py:321`). When a signal was caught, it writes
  `claude`'s stderr, prints
  `interrupted by SIG<NAME>; stopped claude (exit status N)`, and returns
  `128 + signum`. It parses no JSON, records no session and prints no footer.
  Everything else is unchanged.
- **`cmd_job`** (`handoff.py:455`). The status is `killed` if the marker exists
  **or** `rc` is in `{128 + s for s in FORWARDED_SIGNALS}`. Otherwise it is
  `done` or `failed`, as before.
- **`main`** (`handoff.py:781`). On `sys.platform == "win32"` it calls
  `die("Windows is not supported; run handoff.py under WSL instead")` before it
  parses anything.

### `tests/fake-claude`

- `FAKE_CLAUDE_SIGNAL_LOG`: handlers for TERM, HUP and INT append the signal name
  and call `os._exit(128 + signum)`.
- `FAKE_CLAUDE_IGNORE_STOP=1`: sets SIGTERM and SIGHUP to `SIG_IGN`.
- `FAKE_CLAUDE_PID_FILE`: writes the pid **after** the handlers above are
  installed, so a test can signal as soon as it reads the pid. It writes to
  `<path>.tmp` and then calls `os.replace`, so a reader never sees a half-written
  file.

### `tests/test_handoff.py`

The three new variables are in `FAKE_VARS`. New helpers:

- `start_like_a_harness(*args)` runs `bash -c "<python3 handoff.py ...>"` without
  detaching it, using `shlex.join`. bash replaces itself with the single command,
  so the returned `Popen` is the wrapper.
- `fake_claude_pid(pid_file)` polls the pid file and registers an `addCleanup`
  SIGKILL for that pid.
- `stoppable_fake_claude()` sets `FAKE_CLAUDE_SLEEP=300` plus the pid file and
  signal log.
- `pid_alive(pid)` and `kill_quietly(pid)`. Nothing uses `pgrep`.

How the tests map to the plan:

| Plan | Test |
|---|---|
| 1, 2 | `test_foreground_forwards_stop_signals_to_claude` covers SIGTERM and SIGHUP as two `subTest`s |
| 3 | `test_claude_is_killed_after_the_grace_period` |
| 4 | `test_kill_stops_the_entire_process_group` also asserts `exit_code: 143` after `kill` |
| 5 | `test_outside_stop_signal_marks_background_job_killed` |
| 6 | `test_signal_exit_codes_are_normalized`: foreground asserts there is no `interrupted by`; background now expects `killed`; new background SIGKILL case expects `failed` / `137` |
| 7 | `test_refuses_to_run_on_windows` |

Test 3 checks timing this way: fake-claude must still be alive and the wrapper
still running 2.5s after SIGTERM. The wrapper must exit less than 5s after
SIGTERM, with status 143.

### Docs

- **SKILL.md, "Long runs"**: one sentence. Run the foreground command as the whole
  command line, with `--dir <path>` rather than `cd <path> &&`. The user wanted
  SKILL.md kept short, so the list of shapes to avoid (pipes, `;`, `&`, trailing
  commands) and the reasons are only in reference.md's "Stop signals" section.
  With the fixed pi-background-tasks, command shape does not matter, since it
  signals the whole group. It matters for harnesses that signal only the pid they
  spawned. Tested with bash 5.3: the shell replaces itself with the wrapper for a
  lone command and for `a; wrapper`, but stays in front for `cd X && wrapper`,
  `wrapper | cat` and `wrapper; b`.
- **reference.md**:
  - a `128 + N` row in the exit-code table;
  - new meanings for `failed`, `killed` and `died` in the job status table, with
    one sentence on why `killed` differs from `failed`;
  - a new "Stop signals" subsection that explains why the command must be the
    wrapper alone;
  - the stale stdin sentence now says the job reads `job.json`;
  - `job.json` added to the state directory listing.

## Divergences from the plan

1. **`FORWARDED_SIGNALS` is built with `getattr`/`hasattr`.** The plan has a
   literal tuple and leaves the `getattr` form to the Windows TODO. On real Windows
   `signal.SIGHUP` does not exist, so the literal tuple raises `AttributeError` at
   import, before `main()` can refuse. The `runpy` test cannot catch this, because
   it only patches `sys.platform` on Linux. With the `getattr` form, change 6
   actually works on Windows. The TODO item remains for the rest of Windows
   support.

2. **A signal that is already ignored is left alone.** `run_claude` skips any
   forwarded signal whose handler is `SIG_IGN` when it starts. The plan did not
   mention this. The case is real, because callers can start the wrapper with
   such signals ignored:
   - `nohup` ignores SIGHUP;
   - a non-interactive shell's `cmd &` ignores SIGINT.

   An ignored signal is inherited across exec, but a caught one resets to default.
   If the wrapper replaced `SIG_IGN` with its handler, a hangup under `nohup`
   would be forwarded, and `claude` would start with SIGHUP at its default and
   exit. That defeats what the caller asked for. Checked on this machine:
   `nohup` gives `HUP: SIG_IGN`, and `bash -c '... &'` gives `INT: SIG_IGN`.
   Kept after discussion with the user. No test covers this branch yet.

3. **The deadline starts when the signal arrives.** The plan says to start it
   "once a signal has been recorded" inside the poll loop. That point can be up to
   0.5s after the signal, which would put SIGKILL up to 4s after the stop. The
   handler records `time.monotonic() + STOP_GRACE_SECONDS`, so SIGKILL comes 3.0s
   to 3.5s after the first signal. That leaves more room inside pi's 5s.

4. **More reference.md edits than the plan listed.** Two lines were stale because
   of this change:
   - The `died` troubleshooting entry said "killed from outside the wrapper". It
     now says SIGKILL or OOM, and that an ordinary stop signal gives `killed`.
   - The "A background job stays `running` forever" entry said that killing the
     recorded pid by hand leaves `claude` running. That is now true only for
     `kill -9`. A plain `kill` reaches the wrapper, which forwards it, but
     whatever `claude` started is left to `claude`. The entry still recommends
     `handoff.py kill`.

## Verification

Done:

- `python3 tests/test_handoff.py`: 15 tests, OK (1 skipped: live).
- Every new or changed assertion fails against `HEAD`'s `handoff.py`: 7 failures
  with the new tests and the old wrapper.
- No `fake-claude` process remains after the suite.
- Ruff:
  - `tests/test_handoff.py` is format-clean.
  - The only new `ruff check` findings come from rules the existing code already
    breaks throughout: UP031 `%`-formatting, UP032 `.format`, UP022 explicit
    `PIPE`, PLW1510 `subprocess.run` without `check`. I kept the surrounding style.
  - `handoff.py` was not ruff-formatted before this change, and still is not.
- A real `claude -p`, started through `bash -c` like a harness, exited **0.32s**
  after the wrapper got SIGTERM. The wrapper exited 143 with
  `interrupted by SIGTERM; stopped claude (exit status 143)`, and the `claude`
  pid was gone.
- `HANDOFF_LIVE=1 python3 tests/test_handoff.py LiveHandoffTest`: OK.

Manual checks in pi, run by the user, with the pi-background-tasks fix
(`f761860`, released in 0.9.0). The foreground wrapper ran through `bg_task`, in two
forms: `cd <dir> && python3 handoff.py ...` and `python3 handoff.py --dir <dir> ...`.

- **Explicit `bg_task` stop:** the task log shows
  `[handoff] interrupted by SIGTERM; stopped claude (exit status 143)`. The
  graceful path ran inside pi's 5s grace period, as intended.
- **Closing pi, then resuming it**, with both command forms: no `handoff.py`, no
  `claude -p`, and no orphaned descendant was left. Unrelated `claude` processes
  were untouched. The `claude` session file had been written when the run started,
  so `claude` was running and was killed mid-run. The task logs have **no**
  interruption note. This is the expected "no grace at pi exit" case from the plan:
  `session_shutdown` sends SIGTERM, and pi's `exit` listener sends SIGKILL to every
  task group a moment later (`index.ts`, `getPgidRegistry` and the
  `session_shutdown` handler). The wrapper is killed before it can print anything.
  Nothing keeps running, so no subscription use leaks.
- The `cd <dir> &&` form behaves the same as `--dir` under pi, because pi signals
  the whole process group. The form matters only for harnesses that signal just
  the pid they spawned.

Not run: the plan's check in pi **without** the pi-background-tasks fix. The fix
is installed, so that setup is gone. That case is a harness that signals only
the pid it spawned, and `test_foreground_forwards_stop_signals_to_claude` covers
it: the test starts the wrapper through `bash -c` and signals only that pid.

## Known limitations

- If `claude` is SIGKILLed while a process it started still holds its stdout or
  stderr pipe, `communicate` keeps waiting until that process exits. Before this
  change, `subprocess.run` behaved the same way. A harness that kills the whole
  process group, as pi-background-tasks now does, removes the holder.
- A signal that arrives after `run_foreground` returns inside `__job`, while it
  writes `exit_code` and `status`, gets the default handler again. The job then
  ends as `died`. The window is a few file writes long.

## Follow-ups

- Add a test for divergence 2: start the wrapper under `nohup`, send SIGHUP, and
  check that fake-claude keeps running and is not signalled.
