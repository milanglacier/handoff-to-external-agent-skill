## Findings

### [P2] Bound output draining after the stop deadline

**Location:** `/home/milanglacier/Desktop/personal-projects/handoff-to-claude-code-skill/skills/handoff-to-claude-code/scripts/handoff.py:307-317`

When a Claude descendant inherits stdout/stderr and survives the stop, killing Claude does not produce pipe EOF, so this loop never finishes and subsequent stop signals are ignored. This introduces a SIGINT regression: with a stand-in that ignores SIGINT and spawns a sleeping pipe-holding child, the merge-base wrapper exits 130 after 0.26s, whereas this branch remains running beyond 5s despite killing Claude. Bound output draining after the stop deadline, close the read pipes if necessary, and reap Claude without waiting for its descendants; add a regression test for this case.

## Overall assessment

**Verdict:** Patch is incorrect.

**Explanation:** The plan, implementation, and tests otherwise align, but the new signal-handling path does not guarantee a bounded wrapper exit. The offline suite passes all 14 tests, with the live test skipped, but does not cover descendants retaining the output pipes.

## Decision

**Deferred; will not fix for now.** The hang was reproduced with a synthetic stand-in, not with real Claude Code. Ordinary tool calls generally capture their own output, so a surviving descendant holding Claude's stdout/stderr pipes is considered an uncommon edge case. Revisit this finding if a real-Claude trigger is demonstrated.
