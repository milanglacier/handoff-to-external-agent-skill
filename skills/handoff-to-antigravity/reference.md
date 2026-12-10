# handoff.py reference

## Commands

| Command | Purpose |
| --- | --- |
| `chat [options] <prompt\|->` | Ask a question. `agy` runs with `write_file(*)` denied so it can read and run investigation commands without calling file-write tools. The output is meant to be relayed verbatim. |
| `agent [options] <task\|->` | Have `agy` do the work on disk. |
| `status <job-id>` | Report a background job's status, exit code, and output path. |
| `tail <job-id> [-n N]` | Print the last N lines of a background job's output. N defaults to 50. |
| `wait <job-id> [--timeout S]` | Wait until the job ends, print its output, and exit with its exit code. `S` is a whole number of seconds. On timeout, exit with 2. |
| `kill <job-id>` | Stop a background job. Sends `SIGTERM` to its process group, then `SIGKILL` after 10 seconds. This stops `agy` and every process it started. |
| `sessions` | List the last 20 threads recorded for the current directory. |
| `doctor` | Check the `agy` CLI, login and quota status, the Python interpreter, and the state directory. |

`status`, `tail`, `wait`, `kill`, `sessions`, and `doctor` also accept `--dir <path>`. Jobs and
threads are stored per directory, so query a run started with `--dir` using the same `--dir`:

```bash
handoff.py agent --dir ../service --background "Migrate the call sites"
handoff.py status   --dir ../service <job-id>
handoff.py sessions --dir ../service
```

If the job id is not found under the given directory, `status`, `tail`, `wait`, and `kill` search
every directory's jobs, so they usually work without `--dir`. `sessions` and `doctor` do not
search; without `--dir` they report on the current directory only.

## Options for `chat` and `agent`

| Option | Effect |
| --- | --- |
| `--session <id>` | Resume a specific thread, using `agy --conversation`. |
| `--continue` | Resume the most recent thread in this directory, using `agy --continue`. Cannot be combined with `--session`. |
| `--model <slug>` | Pass `--model` to `agy` (run `agy models` to list valid slugs). Without it, the user's configured model is used. |
| `--dir <path>` | Run in this directory. Defaults to the current directory. Threads are scoped to it. |
| `--background` | Start the run in the background, print a job id, and return immediately. |
| `--yolo` | Pass `--dangerously-skip-permissions` instead of `--mode auto`. |
| `-- <args...>` | Pass the arguments directly to `agy`. They must come before the prompt: `agent -- --effort high --add-dir ../lib "task"`. |

A prompt of `-` is read from stdin. A prompt that begins with `-` can be passed on stdin, or
directly after `--` (for example, `handoff.py chat -- "- bullet"`), because `handoff.py` rejects
leading-dash arguments before `--` as unknown options. Internally, the wrapper passes the prompt
to `agy` using `-p=<prompt>` so `agy` never parses a leading dash as a CLI flag.

## Arguments passed to `agy`

Both modes pass:

- `--output-format json`, so the wrapper can read the conversation id, status, turn count, and token usage.
- `-p=<prompt>`, for a non-interactive run. Passing the prompt with `=` prevents `agy` from treating a following flag as the `-p` value or parsing a prompt starting with `-` as a flag.

Unless `--yolo` is passed, both modes pass `--mode auto`. On accounts where `auto` mode is
unavailable, `agy` warns on stderr and continues in `default` mode, where workspace file edits and
sandboxed commands still run without prompting. With `--yolo`, the wrapper passes
`--dangerously-skip-permissions` instead of `--mode auto`.

`chat` also passes `--settings '{"permissions":{"deny":["write_file(*)"]}}'`. This blocks `agy`'s
file-write tools (`write_file`) without adding any prompt shaping (unlike `--mode plan`, which
prepends `/plan`). Explicit `deny` rules take precedence even when `--yolo` is set.

`chat` is not a sandbox. `agy` can still modify files inside the workspace through a shell command
such as `printf 'x' > file`. Treat `chat` as a run that should not need to change anything. If a
prompt must not touch files on disk, use `--dir` to run it in a copy of the tree.

Slash commands and skills in the prompt pass through to `agy` as typed.

## The metadata footer

Every `chat` and `agent` run ends with a footer for the calling agent:

```
--- handoff metadata ---
session: 055a…
model: (user default)
turns: 1
tokens: in=10415 out=657 think=616 cache_read=8113 total=11072
duration_s: 7
dir: /path
```

`agy`'s JSON output reports `conversation_id`, `num_turns`, and `usage` (`input_tokens`,
`output_tokens`, `thinking_tokens`, `cache_read_tokens`, `total_tokens`), and does not include a
resolved model name or dollar cost. When `--model` is omitted, `model:` shows `(user default)`.
`tokens:` formats whichever usage counters `agy` reports, or `n/a` when `usage` is absent.

## Authentication

The wrapper leaves `agy`'s environment and configuration untouched. `agy` uses its cached OAuth
keyring session by default, or follows whatever `modelProvider` / `GEMINI_API_KEY` /
`AGY_ADC_AUTH` configuration the user set up.

`doctor` runs `agy usage --json` to verify authentication and report quota availability. When
`agy` is configured to use a `GEMINI_API_KEY`, `agy usage` is unavailable and `doctor` reports
that state without failing.

## Sessions

`agy` scopes conversation histories to the directory it runs in. Every turn of a thread must
therefore run from the same directory. The wrapper reads `conversation_id` from `agy`'s JSON
result and records it under `sessions.tsv`.

## State

The wrapper stores its state under
`${XDG_STATE_HOME:-~/.local/state}/handoff-to-antigravity/<slug>/`. `<slug>` is the working
directory with each non-alphanumeric character replaced by `-`. Nothing is written to the user's
project.

```
sessions.tsv          started_at, session_id, mode, first 80 characters of the prompt
jobs/<job-id>/        cmd, job.json, pgid, prompt.txt, started_at, status,
                      exit_code, output.txt, stderr.txt
```

A background job runs in its own process group, so the wrapper, `agy`, and every process `agy`
starts can be signaled together. `pgid` stores that process group id. The job reads its options
and prompt from `job.json`. `prompt.txt` holds a plain-text copy of the prompt.

A job's status is one of:

| Status | Meaning |
| --- | --- |
| `running` | The job is still running. |
| `done` | The job finished with exit code 0. |
| `failed` | The job finished with a non-zero exit code. Causes include an error, a non-`SUCCESS` status in the result, a crash signal, and `SIGKILL` sent to `agy` (exit code 137, possibly from the OOM killer). |
| `killed` | The job was stopped on purpose, by `handoff.py kill` or by a `SIGTERM`, `SIGHUP`, or `SIGINT` sent to the wrapper or `agy` from outside, such as at shutdown or logout. The exit code is recorded as `128 + N`. |
| `died` | The process group disappeared without recording an exit code, because the wrapper received `SIGKILL` or was killed for running out of memory. |

A `killed` job did not go wrong, so there is nothing to debug and no reason to retry it without
a new request. A `failed` job is worth investigating.

### Stop signals

When the wrapper receives `SIGTERM`, `SIGHUP`, or `SIGINT`, it:

1. Sends the same signal to `agy`.
2. Waits up to 3 seconds for `agy` to exit, then sends `SIGKILL`.
3. Prints what `agy` wrote to stderr, followed by
   `interrupted by SIG…; stopped agy (exit status N)`.
4. Exits with `128 + N`, where N is the signal it received. It records no session.

Repeated signals during the 3 seconds are ignored, because a closing terminal often sends the
same hangup twice. A signal that was already ignored when the wrapper started, as under `nohup`,
stays ignored.

The wrapper signals only `agy`'s process id, not its process group. In the foreground, that group
belongs to whatever started the wrapper.

For this reason, a harness's background-shell command must contain only the wrapper command. A
shell that runs a single command replaces itself with that command, so the harness's stop signal
reaches the wrapper. With `cd dir && ...`, a pipe, or a second command, the shell stays in
between. When the shell is signaled, it exits without signaling the wrapper, and `agy` keeps
running unless the harness signals the whole process group.

## Environment variables

| Variable | Purpose |
| --- | --- |
| `HANDOFF_AGY_BIN` | Path to the `agy` binary. Defaults to `agy` on `PATH`. |
| `XDG_STATE_HOME` | Base directory for the wrapper's state. |

## Sandboxed callers

Harnesses that isolate shell commands inside a network or filesystem sandbox (such as Antigravity's
own terminal sandbox or Codex's sandbox) block `agy` from reaching the backend, unlocking or reading
credentials, and writing to `~/.local/state`. Run `handoff.py` outside the sandbox when invoking
it from such a harness.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Success. |
| 1 | A wrapper error, such as bad arguments or an unusable prompt, or `agy` reported a non-`SUCCESS` status. `wait` also exits with 1 for a job that died without recording an exit code. |
| 2 | `wait` timed out while the job was still running. |
| `128 + N` | The wrapper received signal N and stopped `agy`: 143 for `SIGTERM`, 129 for `SIGHUP`, 130 for `SIGINT`. `agy` ending on signal N gives the same code; the stderr note tells the two cases apart. |
| other | The exit code of `agy`. |

## Troubleshooting

**`ERROR: Antigravity CLI is not authenticated`**: a person must run `agy` interactively to sign
in. The agent cannot fix this.

**`ERROR: the OS keyring is locked`**: unlock the system keyring (or ensure D-Bus / Keychain access
is available in the session) and run `doctor`.

**`ERROR: modelProvider is set to gemini but GEMINI_API_KEY is missing`**: export `GEMINI_API_KEY`
in the environment or remove `modelProvider` from `~/.gemini/antigravity-cli/settings.json`.

**`ERROR: the requested model or effort is not recognized`**: run `agy models` to inspect valid
model slugs and retry with a supported `--model` (or omit `--model` to use the default).

**`ERROR: the Antigravity usage limit or rate limit was hit`**: wait for the quota window to reset
(check `agy usage`). Retrying immediately does not help.

**`ERROR: account or billing access was rejected`**: the user must resolve the account or billing
issue. Do not retry.

**The run skipped an action due to permissions**: `agy` reports denied actions directly in its
response. If the user agrees, retry with `--yolo` or configure a `permissions.allow` rule in
`~/.gemini/antigravity-cli/settings.json`.

**A background job stays `running` indefinitely**: `agy` may be waiting or stuck. Read
`stderr.txt` in the job directory, whose path `status` prints. Then run
`handoff.py kill <job-id>`, which signals the job's whole process group.

**A job reports `died`**: its process group disappeared without recording an exit code, because
the wrapper received `SIGKILL` or was killed for running out of memory. A normal stop signal
gives `killed` instead. `output.txt` holds whatever the job produced before it stopped.
