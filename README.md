# handoff-to-external-agent-skill

Standalone skills that let any coding agent delegate work to an external agent CLI (`claude` or `agy`).

Third-party agents cannot spend a user's Claude or Antigravity subscription directly, while the `claude` and `agy` CLIs can. Run a cheap model as the orchestrator and hand expensive tasks or second opinions to an external CLI: the orchestrator plans and talks to the user, `claude -p` or `agy -p` does the work, and the subscription pays for it.

Available skills:

- **`skills/handoff-to-claude-code`** — delegates to Claude Code (`claude -p`).
- **`skills/handoff-to-antigravity`** — delegates to Google Antigravity CLI (`agy -p`).

Both skills share the same two modes because the deliverable differs:

- **agent** - The delegated agent edits files and runs commands. The work on disk is the deliverable, so the orchestrator summarizes what happened.
- **chat** - The delegated agent's text is the deliverable, so the orchestrator relays it to the user verbatim.

Each directory under `skills/` is standalone and dependency-free (`SKILL.md`, `reference.md`, and a stdlib-only Python script), so either skill can be installed or shared on its own.

## Install

```bash
npx skills add milanglacier/handoff-to-external-agent-skill
```

Or copy either `skills/handoff-to-claude-code/` or `skills/handoff-to-antigravity/` into your agent's skills directory (`~/.claude/skills/`, `~/.pi/agent/skills/`, `~/.agents/skills/`, ...).

Then check the setup:

```bash
python3 ~/.agents/skills/handoff-to-claude-code/scripts/handoff.py doctor
python3 ~/.agents/skills/handoff-to-antigravity/scripts/handoff.py doctor
```

Requirements: the target CLI (`claude`, `agy`, or both), logged in, and Python 3.9+. The wrappers are stdlib-only — no `pip install`, no `jq`.

## Usage

The orchestrator agent drives the wrapper; you should not need to run it directly. Both wrappers share the same command interface:

```bash
handoff.py chat  "Why does this crash on startup?"
handoff.py agent "Port the auth module to the new API and run the tests"
handoff.py chat --session <id> "And what about the timeout path?"
handoff.py agent --background "Migrate all call sites"
handoff.py status <job-id>
```

See each skill's `reference.md` for every flag, the permission model, and troubleshooting:

- [`skills/handoff-to-claude-code/reference.md`](skills/handoff-to-claude-code/reference.md)
- [`skills/handoff-to-antigravity/reference.md`](skills/handoff-to-antigravity/reference.md)

## Why it is built this way

- **Headless CLI print mode (`-p`), not SDKs.** The wrappers drive `claude -p` and `agy -p` directly with `--output-format json`, keeping both skills zero-dependency and matching each CLI's native authentication and policy setup.
- **Claude API keys are stripped by default.** Claude Code prefers `ANTHROPIC_API_KEY` over subscription credentials in `-p` mode, so `handoff-to-claude-code` strips `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` when subscription credentials exist (`--no-auth-check` opts out). By contrast, `agy` ignores `GEMINI_API_KEY` unless `"modelProvider": "gemini"` is set in its own config, so `handoff-to-antigravity` leaves `agy` auth settings untouched.
- **Non-interactive permissions.** `claude` runs with `--permission-mode auto` (`acceptEdits` aborts when an unapproved shell command runs); `agy` runs with `--mode auto`, and its `chat` mode denies `write_file(*)` via `--settings` instead of `--mode plan` so question responses are not shaped into implementation plans.
- **Sessions are native.** `claude --resume <id>` and `agy --conversation <id>` continue threads natively without replaying transcripts. Both scope sessions by working directory.
- **No `--bare` for Claude Code.** Passing `--bare` skips OAuth and keychain reads, which breaks subscription auth.

## Caveats

- Chat mode costs tokens twice: the delegated CLI writes the answer, and the orchestrator reads and rewrites it. Relaying verbatim through the orchestrator's main output stream renders markdown cleanly, while raw tool output usually does not.
- Both skills trigger only when the user explicitly asks for them, so the orchestrator never spends external quota unasked.
- `handoff-to-claude-code` relies on Anthropic allowing `claude -p` under subscription plans (Anthropic paused its planned cutoff on 2026-06-15).

## Tests

```bash
python3 -m unittest discover -s tests              # offline, uses fake stubs, spends nothing
HANDOFF_LIVE=1 python3 tests/test_handoff.py      # real Claude Code round-trip
HANDOFF_LIVE=1 python3 tests/test_antigravity.py  # real Antigravity CLI round-trip
```

## License

MIT
