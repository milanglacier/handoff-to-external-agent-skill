## Findings

### [P2] Prevent passthrough from overriding wrapper-owned options

**Location:** `/home/milanglacier/Desktop/personal-projects/handoff-to-external-agent-skill/skills/handoff-to-antigravity/scripts/handoff.py:189-194`

`agy` 1.5.25 and 1.5.27 use the last value for repeated `--settings` and `--output-format` flags. Because passthrough comes last, a caller supplying `--settings` to customize an unrelated option in `chat` loses the `write_file(*)` denial, and a caller selecting `stream-json` gets output the wrapper cannot decode as a single result. Reject conflicting passthrough flags or merge settings while preserving the denial and JSON format required by `.plans/active/add-antigravity-handoff/plan.md:78-85`.

### [P2] Fail preflight when the Gemini API key is missing

**Location:** `/home/milanglacier/Desktop/personal-projects/handoff-to-external-agent-skill/skills/handoff-to-antigravity/scripts/handoff.py:667-674`

With `modelProvider` set to `gemini` and no key exported, `agy usage --json` fails with “the GEMINI_API_KEY environment variable is not set.” `doctor` matches the variable name, reports that API-key mode is active, and exits 0 even though delegation cannot run. Match the missing-key diagnostic separately and reserve success for the specific message that quota reporting is unavailable with an API key, as required by `.plans/active/add-antigravity-handoff/plan.md:100-103`.

### [P2] Resolve the same executable for preflight and delegation

**Location:** `/home/milanglacier/Desktop/personal-projects/handoff-to-external-agent-skill/skills/handoff-to-antigravity/scripts/handoff.py:298-301`

With `HANDOFF_AGY_BIN=./tools/agy`, `doctor --dir target` can verify the executable in the caller’s directory, but `chat --dir target` and `agent --dir target` look for it inside `target`. They can fail to launch or run a different binary after a successful preflight. Resolve the executable consistently before changing directories, including for background jobs; `skills/handoff-to-antigravity/reference.md:156-160` documents the override as a path without requiring it to be absolute.

### [P2] Preserve structured errors when stderr contains a warning

**Location:** `/home/milanglacier/Desktop/personal-projects/handoff-to-external-agent-skill/skills/handoff-to-antigravity/scripts/handoff.py:325-332`

On a nonzero exit, any stderr output suppresses the JSON `error` field. When stderr contains only an unrelated warning, such as the auto-mode fallback described in `.plans/active/add-antigravity-handoff/plan.md:14-20`, the caller sees the warning and exit code but not why the run failed. Print the JSON error unless stderr already contains it.

### [P3] Match HTTP 429 only in a rate-limit diagnostic

**Location:** `/home/milanglacier/Desktop/personal-projects/handoff-to-external-agent-skill/skills/handoff-to-antigravity/scripts/handoff.py:153-156`

Resuming a missing conversation whose ID contains `429` produces a real “conversation not found” error, but the wrapper also tells the caller to wait for a quota reset. Match `429` in an HTTP or API status context rather than as a substring of the error text, so the hint identifies the non-retryable failure intended by `.plans/active/add-antigravity-handoff/plan.md:100-102`.

### [P3] Quote paths in the generated status command

**Location:** `/home/milanglacier/Desktop/personal-projects/handoff-to-external-agent-skill/skills/handoff-to-antigravity/scripts/handoff.py:409-414`

A background job can start successfully in a directory such as `~/work/My Project`, but copying its printed `status_cmd` splits the `--dir` value and fails before looking up the job. A space in the installed script path breaks the command too. Build the hint from individual arguments and shell-quote them so it is copy-pasteable as intended.

### [P3] Show how to pass a prompt that starts with a dash

**Location:** `/home/milanglacier/Desktop/personal-projects/handoff-to-external-agent-skill/skills/handoff-to-antigravity/reference.md:39-43`

The reference says a dash-leading prompt can be passed directly, but `handoff.py chat "- bullet"` fails with “unknown option” before `agy` receives it. Show the required `--` before a quoted dash-leading prompt, or use stdin, so callers can use the `-p=<prompt>` behavior described in `.plans/active/add-antigravity-handoff/plan.md:10-11`.

## Overall assessment

**Verdict:** Patch is incorrect.

**Explanation:** Reviewed against merge base `c3a009a` with `master`, the repository’s default branch, because no `main` ref exists. All 29 offline tests passed and the two authenticated live tests were skipped, but local CLI probes confirmed that passthrough can override the chat write denial and that preflight can report success with missing credentials.

## Decisions

All seven findings were confirmed against the code and documentation:

- **Real daily-use / core-contract fixes (fix):**
  - **Preserve structured errors when stderr contains a warning (`P2`):** Confirmed as the highest-impact daily-use issue; `handoff.py` passes `--mode auto` by default, so warning output on stderr suppressed the JSON `error` field on non-zero exits.
  - **Fail preflight when `GEMINI_API_KEY` is missing (`P2`):** Confirmed; `check_agy_auth()` matched `GEMINI_API_KEY` and exited `0` before `classify_failure()`, masking the missing-key check in `FAILURE_HINTS` (which also lacked the `"GEMINI_API_KEY environment variable is not set"` wording).
  - **Prevent passthrough from overriding wrapper-owned options (`P2`):** Confirmed; `--settings` in `chat` mode could silently override the `write_file(*)` denial, and `--output-format` could break JSON parsing. Decided to reject conflicting passthrough flags upfront in `validate_passthru()`.
- **Low-cost practical polish (fix):**
  - **Show how to pass a dash-leading prompt (`P3`):** Confirmed doc-vs-parser mismatch in `reference.md`.
  - **Quote paths in `status_cmd` (`P3`):** Confirmed unquoted `SCRIPT_PATH` and `--dir` paths break when containing spaces.
- **Niche / low-probability edge cases (also fixed due to trivial, zero-risk patch size):**
  - **Resolve relative `HANDOFF_AGY_BIN` consistently (`P2`, assessed as niche):** Relative executable paths are rare outside test setups, but anchoring paths containing `os.path.sep` to `logical_cwd()` and passing the resolved path to background job workers is two lines and removes the inconsistency.
  - **Tighten `429` rate-limit matching (`P3`, assessed as niche):** Matching bare `"429"` across raw text can false-positive on UUIDs or unrelated numbers; scoped to HTTP/status/error/rate-limit contexts via `RATE_LIMIT_429_RE`.

## Fixes applied

- `skills/handoff-to-antigravity/scripts/handoff.py`:
  - Added `validate_passthru(mode, passthru)` and called it in `cmd_run()` to reject `--output-format` (and `--output-format=...`) in all modes and `--settings` (and `--settings=...`) in `chat` mode.
  - Added `"GEMINI_API_KEY environment variable is not set"` to `FAILURE_HINTS`, moved `classify_failure(combined)` before the API-key-mode check in `check_agy_auth()`, and restricted the `0` return to messages indicating `agy usage` is unavailable under API key mode.
  - Added `resolve_executable()` using `resolve_dir()` so relative `HANDOFF_AGY_BIN` paths are anchored to `logical_cwd()`, and passed the resolved `HANDOFF_AGY_BIN` into `run_background()`'s child environment.
  - Updated `run_foreground()`'s non-zero exit handling to emit both `stderr` and the JSON `error` field (unless `stderr` already contains it).
  - Replaced bare `"429"` in `FAILURE_HINTS` with `RATE_LIMIT_429_RE` and updated `classify_failure()` to evaluate `re.Pattern` entries.
  - Built `status_cmd` in `run_background()` with `shlex.join()`.
- `skills/handoff-to-antigravity/reference.md`:
  - Clarified that a direct prompt starting with `-` must follow `--` (for example `handoff.py chat -- "- bullet"`), or be passed on stdin via `-`.
- `tests/test_antigravity.py`:
  - Added offline regression coverage for passthrough validation (`--settings` in `chat` vs `agent`, `--output-format`), `-- "- bullet"`, missing `GEMINI_API_KEY` in `doctor`, relative `HANDOFF_AGY_BIN` across `doctor`/`chat`/`agent --background` with spaces in `--dir`, `shlex`-quoted `status_cmd`, combined stderr warning + JSON error output, and context-scoped `429` matching.

## Verification

- `ruff check --select F,E4,E7,E9 skills/*/scripts/handoff.py tests/*.py tests/fake-*` → `All checks passed!`
- `python3 -m unittest discover -s tests -v` → ran 32 tests: 30 offline tests passed, 2 opt-in live tests skipped (`HANDOFF_LIVE=1`).
