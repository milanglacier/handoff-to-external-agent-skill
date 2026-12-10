# handoff.py reference

## Commands

| Command | Purpose |
| --- | --- |
| `chat [options] <prompt\|->` | Ask a question. Claude Code gets no Edit or Write tools. The output is meant to be relayed verbatim. |
| `agent [options] <task\|->` | Have Claude Code do the work, with all tools available. |
| `status <job-id>` | Report a background job's status, exit code, and output path. |
| `tail <job-id> [-n N]` | Print the last N lines of a background job's output. N defaults to 50. |
| `wait <job-id> [--timeout S]` | Wait until the job ends, print its output, and exit with its exit code. `S` is a whole number of seconds. On timeout, exit with 2. |
| `kill <job-id>` | Stop a background job. Sends `SIGTERM` to its process group, then `SIGKILL` after 10 seconds. This stops `claude` and every process it started. |
| `sessions` | List the last 20 threads recorded for the current directory. |
| `doctor` | Check the `claude` CLI, authentication, the Python interpreter, and the state directory. |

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
| `--session <id>` | Resume a specific thread, using `claude --resume`. |
| `--continue` | Resume the most recent thread in this directory, using `claude --continue`. Cannot be combined with `--session`. |
| `--model <name>` | Pass `--model` to `claude`. Without it, the user's configured model is used. |
| `--dir <path>` | Run in this directory. Defaults to the current directory. Threads are stored per directory. |
| `--background` | Start the run in the background, print a job id, and return immediately. |
| `--yolo` | Use `--permission-mode bypassPermissions` instead of `auto`. |
| `--no-auth-check` | Keep `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` in the environment. |
| `-- <args...>` | Pass the arguments directly to `claude`. They must come before the prompt: `agent -- --add-dir ../lib "task"`. |

A prompt of `-` is read from stdin. A prompt that begins with `-` must be sent on stdin, because
the argument parser would otherwise treat it as an option.

## Arguments passed to `claude`

Both modes pass:

- `-p`, for a non-interactive run.
- `--permission-mode auto`, or `bypassPermissions` with `--yolo`. In `auto` mode, tool calls are
  approved automatically after a background safety check. A non-interactive run cannot answer a
  permission prompt, so any prompt counts as a denial. With `acceptEdits`, a shell command that
  matches no allow rule aborts the run, which is why `auto` is used instead.
- `--output-format json`, so the wrapper can read the session id, model, and cost.

`chat` also passes `--tools "Read,Grep,Glob,Bash,WebSearch,WebFetch"`. Bash lets Claude Code
investigate before it answers. Edit and Write are left out so that a question does not lead to
casual file edits.

`chat` is not a sandbox. Claude Code can change files through Bash, for example with
`printf 'x' > file`, and `auto` mode approves the command. `--tools` also limits only the built-in
tools, so MCP tools stay available. Treat `chat` as a run that should not need to change
anything. If a prompt must not touch the files, use `--dir` to run it in a copy of the tree.

The wrapper never passes `--bare`. That flag skips OAuth and keychain reads, which breaks
subscription authentication.

## The metadata footer

Every `chat` and `agent` run ends with a footer for the calling agent:

```
--- handoff metadata ---
session: 6b1c…
model: claude-opus-5[1m]
cost_usd: 0.12
duration_s: 41
dir: /path
```

### How `model` is chosen

`claude`'s JSON result has no top-level model field. It lists each model it used in
`modelUsage`, and the wrapper reports the one with the highest cost.

The model with the most tokens is often not the one that did the work. In `auto` mode, the safety
check runs on a small Haiku model, so a second model appears in `modelUsage` on every run. The
working model's context is mostly cache reads, which are counted separately from `inputTokens`,
so the safety model often has more tokens. For example, on a one-line run:

| Model | inputTokens + outputTokens | costUSD |
| --- | --- | --- |
| `claude-haiku-4-5-20251001` (safety check) | 534 | 0.00059 |
| `claude-opus-5[1m]` (did the work) | 6 | 0.03811 |

Cost also picks the right model when Haiku is the working model.

On a subscription, `costUSD` is a list price, and nothing is charged. The wrapper uses it only to
find the model that did the work. `cost_usd` in the footer is also an estimate, not a bill.

If `modelUsage` is empty or missing, `model:` shows the value of `--model`, or `(user default)`
when no model was given.

## Authentication

Claude Code prefers `ANTHROPIC_API_KEY` over subscription OAuth, and a non-interactive run uses
the key whenever it is set. In a shell that exports an API key, a run would bill the API instead
of the subscription.

Unless `--no-auth-check` is passed, the wrapper therefore:

1. Looks for subscription credentials: `CLAUDE_CODE_OAUTH_TOKEN`,
   `${CLAUDE_CONFIG_DIR:-~/.claude}/.credentials.json`, or the macOS keychain item
   `Claude Code-credentials`.
2. If it finds them, removes `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` from the environment
   of `claude` and notes this on stderr.
3. If it does not find them, leaves the environment as is. When an API key is set, it warns on
   stderr that the run will use that key.

`CLAUDE_CODE_USE_BEDROCK`, `CLAUDE_CODE_USE_VERTEX`, and `CLAUDE_CODE_USE_FOUNDRY` take precedence
over all other credentials. The wrapper reports them on stderr and never removes them.

## Sessions

`claude` looks up sessions by the directory it runs in and that directory's git worktrees. Every
turn of a thread must therefore run from the same directory. The wrapper reads the session id
from `claude`'s JSON result.

## State

The wrapper stores its state under
`${XDG_STATE_HOME:-~/.local/state}/handoff-to-claude-code/<slug>/`. `<slug>` is the working
directory with each non-alphanumeric character replaced by `-`. Nothing is written to the user's
project.

```
sessions.tsv          started_at, session_id, mode, first 80 characters of the prompt
jobs/<job-id>/        cmd, job.json, pgid, prompt.txt, started_at, status,
                      exit_code, output.txt, stderr.txt
```

A background job runs in its own process group, so the wrapper, `claude`, and every process
`claude` starts can be signaled together. `pgid` stores that process group id. The job reads its
options and prompt from `job.json`. `prompt.txt` holds a plain-text copy of the prompt.

A job's status is one of:

| Status | Meaning |
| --- | --- |
| `running` | The job is still running. |
| `done` | The job finished with exit code 0. |
| `failed` | The job finished with a non-zero exit code. Causes include an error, `is_error` in the result, a crash signal, and `SIGKILL` sent to `claude` (exit code 137, possibly from the OOM killer). |
| `killed` | The job was stopped on purpose, by `handoff.py kill` or by a `SIGTERM`, `SIGHUP`, or `SIGINT` sent to the wrapper or `claude` from outside, such as at shutdown or logout. The exit code is recorded as `128 + N`. |
| `died` | The process group disappeared without recording an exit code, because the wrapper received `SIGKILL` or was killed for running out of memory. |

A `killed` job did not go wrong, so there is nothing to debug and no reason to retry it without
a new request. A `failed` job is worth investigating.

### Stop signals

When the wrapper receives `SIGTERM`, `SIGHUP`, or `SIGINT`, it:

1. Sends the same signal to `claude`.
2. Waits up to 3 seconds for `claude` to exit, then sends `SIGKILL`.
3. Prints what `claude` wrote to stderr, followed by
   `interrupted by SIG…; stopped claude (exit status N)`.
4. Exits with `128 + N`, where N is the signal it received. It records no session.

Repeated signals during the 3 seconds are ignored, because a closing terminal often sends the
same hangup twice. A signal that was already ignored when the wrapper started, as under `nohup`,
stays ignored.

The wrapper signals only `claude`'s process id, not its process group. In the foreground, that
group belongs to whatever started the wrapper.

For this reason, a harness's background-shell command must contain only the wrapper command. A
shell that runs a single command replaces itself with that command, so the harness's stop signal
reaches the wrapper. With `cd dir && ...`, a pipe, or a second command, the shell stays in
between. When the shell is signaled, it exits without signaling the wrapper, and `claude` keeps
running unless the harness signals the whole process group.

## Environment variables

| Variable | Purpose |
| --- | --- |
| `HANDOFF_CLAUDE_BIN` | Path to the `claude` binary. Defaults to `claude` on `PATH`. |
| `XDG_STATE_HOME` | Base directory for the wrapper's state. |
| `CLAUDE_CONFIG_DIR` | Directory searched for subscription credentials. |

## Sandboxed callers

Harnesses that isolate shell commands inside a network or filesystem sandbox (such as Antigravity CLI's terminal sandbox or Codex's sandbox) block `claude` from reaching Anthropic's API, reading subscription credentials, and writing to `~/.local/state`. Run `handoff.py` outside the sandbox when invoking it from such a harness.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Success. |
| 1 | A wrapper error, such as bad arguments or an unusable prompt, or `claude` reported `is_error`. `wait` also exits with 1 for a job that died without recording an exit code. |
| 2 | `wait` timed out while the job was still running. |
| `128 + N` | The wrapper received signal N and stopped `claude`: 143 for `SIGTERM`, 129 for `SIGHUP`, 130 for `SIGINT`. `claude` ending on signal N gives the same code; the stderr note tells the two cases apart. |
| other | The exit code of `claude`. |

## Troubleshooting

**`ERROR: the Claude Code login has expired`**: a person must run `claude` interactively and
then `/login`. The agent cannot fix this.

**`ERROR: the subscription usage limit was hit`**: wait for the limit to reset. Retrying
immediately does not help.

**`ERROR: billing is blocked on the account`**: the user must resolve the billing problem. Do not
retry.

**`ERROR: authentication was rejected`**: run `doctor` and report the result to the user. Do not
retry.

**`no subscription credentials found`**: the user is not logged in, or `CLAUDE_CONFIG_DIR` points
to an unexpected directory. Run `doctor`.

**The run stopped partway with a permission error**: ask the user, then retry with `--yolo`.

**A background job stays `running` indefinitely**: `claude` may be waiting for something. Read
`stderr.txt` in the job directory, whose path `status` prints. Then run
`handoff.py kill <job-id>`, which signals the job's whole process group. Do not kill the
recorded process by hand. A plain `kill` reaches only the wrapper, which passes the signal to
`claude` but leaves the processes `claude` started to `claude` itself. A `kill -9` stops only the
wrapper and leaves `claude` running and using the subscription.

**A job reports `died`**: its process group disappeared without recording an exit code, because
the wrapper received `SIGKILL` or was killed for running out of memory. A normal stop signal
gives `killed` instead. `output.txt` holds whatever the job produced before it stopped.
