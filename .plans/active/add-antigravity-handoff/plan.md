# Add standalone `handoff-to-antigravity` skill (`agy`)

## Context

The repository currently ships one skill, `skills/handoff-to-claude-code/`, allowing any orchestrator agent to delegate work to `claude -p`. We want to generalize the repository (moving conceptually to `handoff-to-external-agent-skill`) and add a standalone sibling skill, `skills/handoff-to-antigravity/`, that delegates questions and tasks to the Google Antigravity CLI (`agy -p`).

Both skills must remain completely standalone inside their own `skills/<name>/` directories so installers (`npx skills add`, `download-agent-skills`, or plain directory copies) can install or share either skill independently without carrying the other CLI's flags, auth rules, or code.

### Verified `agy` CLI facts (`agy 1.5.25` & live probe)

1. **`-p` / `--print` takes a string value.** Passing `agy -p --output-format json -- "..."` fails (`rc=2`) because `-p` consumes `--output-format` as its prompt. Passing `-p=<prompt>` avoids flag collision and handles prompts that begin with `-` (e.g., markdown bullet lists).
2. **No `--tools` flag exists in `agy`.** For `chat` mode (read-only Q&A without modifying files), `--mode plan` prepends `/plan` and shapes output toward plans rather than direct answers. Instead, `--mode auto --settings '{"permissions":{"deny":["write_file(*)"]}}'` blocks `write_file` while keeping `read_file` and sandboxed `command` available without altering prompt semantics. (Verified live: `write_file` returns `Permission denied ... Matches user-configured deny rule.` and creates no file.)
3. **Slash commands pass through as-is.** No `--disable-slash-commands` flag is added automatically.
4. **Permissions, `--yolo`, and soft-denials.**
   - Target modern `agy` (`v1.5.14+`), where `read_file` already permits outside-workspace reads under `auto` mode.
   - `agent` mode uses `--mode auto` by default (on accounts where `auto` is unavailable, `agy` prints a warning to `stderr` and continues in `default` mode, where workspace writes and sandboxed commands still work).
   - `--yolo` passes `--dangerously-skip-permissions` alone (without `--mode auto`) for `agent`, and `--dangerously-skip-permissions` alongside `--settings` (`deny: ["write_file(*)"]`) for `chat`.
   - `stderr` on exit 0 is not forwarded: when `agy` soft-denies a tool call, the agent sees the refusal directly in its turn and reports it in `response`.
5. **Authentication.** Unlike `claude`, `GEMINI_API_KEY` alone has no effect unless the user sets `"modelProvider": "gemini"` in `settings.json`. Per user preference, the wrapper does not strip env keys or override `modelProvider`.
6. **JSON output & metadata.** `agy --output-format json` emits `conversation_id`, `status` (`"SUCCESS"`, `"ERROR"`, etc.), `response`, `error`, `duration_seconds`, `num_turns`, and `usage` (`input_tokens`, `output_tokens`, `thinking_tokens`, `cache_read_tokens`, `total_tokens`). It has no `cost_usd` and does not report the resolved default model name unless `--model` was passed.
7. **Sessions & directory scoping.** `agy` scopes conversations by working directory. `--session <id>` maps to `--conversation <id>`; `--continue` maps to `--continue`.
8. **Sandboxed callers.** When an orchestrator itself executes shell commands inside a sandbox (such as `agy`'s Linux namespace / `sandbox-exec` terminal sandbox or Codex's sandbox), the sandbox blocks outbound network access and user config/state directories (`~/.claude`, `~/.gemini`, `~/.local/state`). Both skills should note that sandboxed orchestrators must execute `handoff.py` outside the sandbox.

---

## Decisions (aligned with the user)

| Topic | Decision |
| --- | --- |
| Skill layout | Standalone sibling skill `skills/handoff-to-antigravity/` (Choice A2: pure `agy` `handoff.py`, no `claude` code) |
| Repo identity | Docs updated for `handoff-to-external-agent-skill` (user handles GitHub/local dir rename) |
| `chat` mode | `--mode auto` + `--settings '{"permissions":{"deny":["write_file(*)"]}}'`; never `--mode plan`; do not pass `--disable-slash-commands` |
| `agent` mode | `--mode auto`; `--yolo` switches to `--dangerously-skip-permissions` |
| Extra `agy` flags | `--effort`, `--agent`, `--add-dir`, `--sandbox`, etc. stay `--` passthrough args |
| `stderr` on success | Keep existing contract: do not forward `stderr` when exit code is 0 |
| Auth / API keys | Leave `agy` auth and `modelProvider` config untouched; no `--no-auth-check` flag |
| Metadata footer | Report what `agy` returns: `session`, `model`, `turns`, `tokens`, `duration_s`, `dir` |
| Orchestrator sandbox | Add concise guidance in both skills to run `handoff.py` unsandboxed when called from a sandboxed harness |
| `SKILL.md` style | Straightforward and concise; secondary details live in `reference.md` |

---

## Files

| File | Change |
| --- | --- |
| `.plans/active/add-antigravity-handoff/plan.md` | **new** — this plan |
| `README.md` | **update** — generalize to `handoff-to-external-agent-skill`, cover both skills, install, test runner |
| `skills/handoff-to-claude-code/SKILL.md` | **update** — add short sandbox note in `Long runs` / options |
| `skills/handoff-to-claude-code/reference.md` | **update** — document why sandboxed callers (e.g., `agy`) must run `handoff.py` outside the sandbox |
| `skills/handoff-to-antigravity/SKILL.md` | **new** — concise operator manual for delegating to `agy` |
| `skills/handoff-to-antigravity/reference.md` | **new** — full flag table, `chat`/`agent` permissions, metadata footer, state, signals, troubleshooting |
| `skills/handoff-to-antigravity/scripts/handoff.py` | **new** — standalone stdlib-only Python 3.9+ wrapper for `agy` |
| `tests/fake-agy` | **new** — offline Python stub mimicking `agy` CLI (`--version`, `usage --json`, `-p=...`, `--output-format json`, signals) |
| `tests/test_antigravity.py` | **new** — offline behavioral test suite + opt-in `HANDOFF_LIVE=1` live smoke test for `agy` |

`skills/handoff-to-claude-code/scripts/handoff.py`, `tests/fake-claude`, and `tests/test_handoff.py` remain untouched.

---

## Design of `skills/handoff-to-antigravity/scripts/handoff.py`

### Interface

```text
handoff.py chat   [options] <prompt|->
handoff.py agent  [options] <task|->
handoff.py status <job-id> [--dir <path>]
handoff.py tail   <job-id> [-n N] [--dir <path>]
handoff.py wait   <job-id> [--timeout S] [--dir <path>]
handoff.py kill   <job-id> [--dir <path>]
handoff.py sessions [--dir <path>]
handoff.py doctor [--dir <path>]
```

Options for `chat`/`agent`: `--session <id>`, `--continue`, `--model <name>`, `--dir <path>`, `--background`, `--yolo`, `-- <args...>`.

### `agy` invocation shape

```text
agy [--model M] [--dangerously-skip-permissions | --mode auto]
    [--settings '{"permissions":{"deny":["write_file(*)"]}}']   # chat only
    [--conversation S | --continue]
    --output-format json
    [PASSTHRU...] -p=<PROMPT>
```

### Metadata footer

```text
--- handoff metadata ---
session: <conversation_id or unknown>
model: <--model or (user default)>
turns: <num_turns or n/a>
tokens: in=<input> out=<output> think=<thinking> cache_read=<cache_read> total=<total>
duration_s: <elapsed>
dir: <workdir>
```

### Error handling & `doctor`

- `classify_failure(text)` matches non-retryable `agy` failures: unauthenticated (`authentication required` / `not authenticated`), locked keyring (`secret keyring is locked` / `failed to retrieve token`), missing Gemini API key (`GEMINI_API_KEY is not set`), invalid model (`invalid model selection`), quota/rate limits (`usage limit`, `quota`, `rate limit`, `429`), and account/billing rejections (`terms-of-service`, `account suspension`).
- `doctor` checks `HANDOFF_AGY_BIN` (default `agy`) and `--version`, probes `agy usage --json` for authentication/quota status (handling Gemini API key mode cleanly without erroring), prints informational notes if `AGY_ADC_AUTH` or `GEMINI_API_KEY` is set, and outputs Python version and `state_dir` (`${XDG_STATE_HOME:-~/.local/state}/handoff-to-antigravity/<slug>/`).

### Background jobs & signal forwarding

Identical to `handoff-to-claude-code/scripts/handoff.py`: `start_new_session=True`, `__job <job_dir>` reading `job.json`, `pgid` tracking, `SIGTERM`/`SIGHUP`/`SIGINT` forwarding with 3-second grace before `SIGKILL`, `killed` marker and signal exit code (`128 + N`) normalization, and `died` detection when a process group vanishes without an `exit_code` file.

---

## Verification

1. `ruff check` on all Python files (`skills/*/scripts/handoff.py`, `tests/*.py`, `tests/fake-*`).
2. `python3 -m unittest discover -s tests` — both `test_handoff.py` (14 offline tests) and `test_antigravity.py` pass.
3. `python3 skills/handoff-to-antigravity/scripts/handoff.py doctor` — verifies `agy` binary and live `agy usage --json` output.
4. `HANDOFF_LIVE=1 python3 tests/test_antigravity.py` — single opt-in real `agy` round-trip (`chat` read-only check + `--session` follow-up + `agent` workspace edit check in a temp directory) using `gemini-4-hydrogen-low`.
5. Clean up any temporary test conversations created during live verification if needed.
