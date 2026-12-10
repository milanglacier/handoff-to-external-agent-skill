# handoff-to-external-agent-skill

Standalone skills (`skills/handoff-to-claude-code`, `skills/handoff-to-antigravity`) wrapping `claude -p` and `agy -p`. Each directory under `skills/` is symlinked from `~/.agents/skills/`.

## Writing

Use plain, simple language everywhere. Files must read as the final version: describe current behavior only, with historical contrasts kept to commit messages and `.plans/`.

- **Commit messages:** Conventional Commits (`feat:`, `fix:`, `docs:`, `style:`, `chore:`, ...); explain why in the body.
- **`SKILL.md` vs `reference.md`:** Keep `SKILL.md` minimal (only what an agent needs to invoke the skill); put flags, schemas, and troubleshooting in `reference.md`.
- **README:** For users installing and running the skills. Keep internals out, and update it only when user-facing behavior changes.

## Design

- **Keep skills standalone.** Never share code or imports across `skills/` directories; single-skill installs (`npx skills add`) must work on their own.
- **Stdlib-only Python 3.9+.** Invoke scripts via `python3 .../handoff.py` instead of relying on executable bits.
- **Reuse native CLI features.** Rely on the target CLI's own session, model, and permission flags.

## Tests & Checks

```bash
python3 -m unittest discover -s tests
ruff check --select F,E4,E7,E9 skills/*/scripts/handoff.py tests/*.py tests/fake-*
```

Live tests are opt-in via `HANDOFF_LIVE=1` (`tests/test_handoff.py`, `tests/test_antigravity.py`).

Add tests only for user-relied behavior or code contracts. Write regression tests only for shipped bugs, and do not test test harnesses or lock incidental details.

## Code Review

Run style review in its own subagent (`review-style`, `[S1]`–`[S3]`) separate from logic reviews (`[P0]`–`[P3]`), then merge without duplicates. If subagents are unavailable, do style as a separate pass after logic.

## Notes & Rabbit Holes

- **Do not put agent-identity assignments in anything loaded into the system prompt.** Antigravity injects `AGENTS.md`, rules, and global `SKILL.md` `description` fields into its system prompt, and its servers reject prompts that appear to assign the model another agent's identity with HTTP 429 `RESOURCE_EXHAUSTED` (`"Model unavailable"`). Never include example phrasing of such assignments either; describe self-skip conditions in third person (`"skip it when the current agent is already ..."`).
- **The plans are history.** `.plans/completed/` explains past decisions and may be stale; scripts and references are current.
- **Never pass `--bare` to `claude`.** It skips OAuth and keychain reads and breaks subscription auth.
- **Never use `--mode plan` for `agy` `chat`.** It prepends `/plan` and shapes replies into plans; `chat` denies `write_file(*)` via `--settings` instead.
