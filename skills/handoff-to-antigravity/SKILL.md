---
name: handoff-to-antigravity
description: Hand a task or a question to Google Antigravity CLI (the `agy` CLI) and relay what it produces. Use ONLY when the user explicitly asks for it. Do not use it on your own judgment that a task looks hard, and do not use it if you are Antigravity (`agy`) yourself.
---

# Handoff to Antigravity

This skill sends work to a local Antigravity CLI (`agy`) session and returns its output.

`SKILL_DIR` below is the directory that contains this SKILL.md. If your harness runs shell commands inside a network or filesystem sandbox, run `handoff.py` outside the sandbox so `agy` can reach the backend, read credentials, and write state.

On a new machine, run this once to confirm that `agy` is installed and authenticated:

```bash
python3 "$SKILL_DIR/scripts/handoff.py" doctor
```

## Choose a mode

| | `chat` | `agent` |
| --- | --- | --- |
| Use it when the user wants | an answer | work done on disk |
| Antigravity can | read, search, and run commands (no file-write tools) | edit files and run commands |
| You then | relay the answer **verbatim** | summarize what happened |

```bash
python3 "$SKILL_DIR/scripts/handoff.py" chat  "Why does this crash on startup?"
python3 "$SKILL_DIR/scripts/handoff.py" agent "Port the auth module to the new API and run the tests"
```

For a long or multi-line prompt, pass `-` and send the prompt on stdin:

```bash
python3 "$SKILL_DIR/scripts/handoff.py" agent - <<'EOF'
Refactor the parser so that ...
EOF
```

## Read the output

Each run prints Antigravity's output, followed by a metadata footer:

```
--- handoff metadata ---
session: 055a…
model: (user default)
turns: 1
tokens: in=10415 out=657 think=616 cache_read=8113 total=11072
duration_s: 7
dir: /path
```

The footer is for you. Do not show it to the user. Use `session:` for follow-up turns and `model:` for the attribution line (omit the parenthetical when `model:` is `(user default)`).

### Relay `chat` output verbatim

Everything above `--- handoff metadata ---` is Antigravity's answer. Put it in your final message exactly as printed, with the same words, markdown, and order. Precede it with one attribution line:

```
— via Antigravity (gemini-4-hydrogen-xhigh) —
```

Do not summarize, reformat, or comment on the answer, and do not mix it into your own text.

### Summarize `agent` output

The result of an `agent` run is the work on disk. Read the output and tell the user, in your own words, what changed, what was verified, and what is still open.

## Continue a thread

To ask a follow-up question in the same thread, pass the session id from the footer:

```bash
python3 "$SKILL_DIR/scripts/handoff.py" chat --session 055a… "And what about the timeout path?"
```

Run every turn of a thread from the same directory, or with the same `--dir`.

## Long runs

An `agent` run can take many minutes, which may exceed your shell tool's timeout.

- If your harness can run shell commands in the background, use that. Make the handoff command the entire command line, and use `--dir <path>` instead of `cd <path> &&`.
- Otherwise, add `--background`. The command prints a job id and returns immediately:

```bash
python3 "$SKILL_DIR/scripts/handoff.py" agent --background "Migrate all call sites"
python3 "$SKILL_DIR/scripts/handoff.py" status <job-id>
python3 "$SKILL_DIR/scripts/handoff.py" tail   <job-id> -n 40
python3 "$SKILL_DIR/scripts/handoff.py" wait   <job-id> --timeout 600
python3 "$SKILL_DIR/scripts/handoff.py" kill   <job-id>
```

A running job keeps using the user's quota. Run `kill` when the user changes their mind or a job is stuck.

## Common options

- `--model <slug>`: use a specific model (from `agy models`). Without it, `agy` uses the user's configured default.
- `--yolo`: skip all permission checks. Use it only when the user asks for it, or when a normal run was blocked by permissions and the user agrees.
- `--dir <path>`: run in a directory other than the current one.

## When a run fails

If the output contains `[handoff] ERROR: …`, the failure needs a person to fix it, such as missing login, a locked keyring, an invalid model, or an exhausted quota. Report the error to the user and do not retry.

For other commands, passthrough flags (`--effort`, `--agent`, `--add-dir`), and troubleshooting, see `reference.md` in this directory.
