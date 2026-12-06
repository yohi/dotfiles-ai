# PR #197 CodeRabbit Remediation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix the six validated unresolved CodeRabbit findings on PR #197 without resolving the review threads.

**Architecture:** Make each fix independently testable and commit it separately. Reuse the existing frozen Host APM stage to refresh the shared skills runtime, promoting only staged skill directories while preserving unrelated entries and refusing symlinks. Keep all other changes narrowly scoped to their reported behavior.

**Tech Stack:** GNU Make, Bash, Python 3, pytest, existing APM frozen-stage workflow.

**Spec:** CodeRabbit review threads on https://github.com/yohi/dotfiles-ai/pull/197 at HEAD `6c38f6515a6223656ddbb683211e0f07d8170d56`, including their latest replies.

## Global Constraints

- Do not resolve or reply to CodeRabbit review threads.
- Preserve unrelated or user-managed files; fail closed on ambiguous or symlinked skill destinations.
- Use `apm install --frozen`; do not write or re-resolve the lockfile during sync.
- Keep tests offline and exercise real Make/script behavior through existing isolated fixtures.
- Make one commit per finding and push the completed branch.

## Review Focus

- Empty or overridden APM pin/version must stop before lock writes — Task 1.
- Every historical/current V2 CLI prefix must be protected from V1 uninstall — Task 2.
- Runtime refresh must preserve custom skills and reject redirected/ambiguous paths — Task 3.
- A legacy launcher must never pair with a helper from a different generation — Task 4.
- Comments or neighboring commands must not satisfy frozen/locked assertions — Task 5.
- Antigravity tests must not inherit either repository-root override — Task 6.

---

### Task 1: Validate APM pin before lock updates

**Files:**
- Modify: `_mk/apm.mk`
- Test: `tests/test_v3_make_contract.py`

- [x] Add tests for an `APM_VERSION` override and an empty/unparseable pin; assert `update-lock` fails before `apm install --no-frozen`.
- [x] Run the new tests and confirm they fail against the current implementation.
- [x] Require a non-empty `APM_PINNED_VERSION`, `APM_VERSION == APM_PINNED_VERSION`, and detected executable version equality before lock writes.
- [x] Run the targeted tests and confirm they pass.
- [x] Commit this finding.

### Task 2: Protect historical V2 prefixes during V1 uninstall

**Files:**
- Modify: `_mk/opencode.mk`
- Test: `tests/test_v3_make_contract.py`

- [x] Add behavioral tests that refuse deletion of both current and historical V2 CLI prefixes while still allowing the default V1 `~/.opencode`.
- [x] Run the new tests and confirm the historical-prefix case fails.
- [x] Extend the pre-delete guard to reject any V2 CLI prefix, independent of the current pin.
- [x] Run targeted tests and confirm they pass.
- [x] Commit this finding.

### Task 3: Refresh shared skills from the validated frozen stage

**Files:**
- Modify: `host/opencode2/sync_apm.py`, `_mk/skills-adapters.mk`, and `tests/test_v3_make_contract.py`

- [x] Add canonical-sync tests proving a stale APM skill is refreshed from stage output, non-stage/custom skills survive, and unsafe symlink destinations fail closed.
- [x] Run the new tests and confirm the stale-skill case fails.
- [x] Promote only validated skill directories from the existing frozen stage into `.agents/skills`; preserve unrelated entries and use atomic per-directory replacement.
- [x] Update the one-time seed documentation to distinguish initialization from canonical refresh.
- [x] Run targeted tests and confirm they pass.
- [x] Commit this finding.

### Task 4: Keep compatibility launcher/helper generations paired

**Files:**
- Modify: `host/opencode2/install.sh`
- Test: `tests/test_host_opencode2.py`

- [x] Add a regression test with only a previous-generation helper present; assert installation refuses before deploying a new compatibility launcher.
- [x] Run the new test and confirm it fails.
- [x] Validate compatibility launcher/helper generation states together before any installation write.
- [x] Run the installer tests and confirm they pass.
- [x] Commit this finding.

### Task 5: Parse frozen and locked flags per command

**Files:**
- Modify: `tests/test_v3_config_contract.py`

- [x] Add tests showing a comment or adjacent command cannot satisfy `apm install --frozen` / `uv sync --locked`, while flags on the actual command pass.
- [x] Run the new tests and confirm the false-positive cases fail.
- [x] Tokenize CI shell commands with comments ignored and validate flags on each matching command invocation.
- [x] Run the config-contract tests and confirm they pass.
- [x] Commit this finding.

### Task 6: Isolate Antigravity fixture root overrides

**Files:**
- Modify: `tests/test_v3_make_contract.py`

- [x] Add a regression case with `ANTIGRAVITY_APM_ROOT` pointing to an external sentinel checkout; assert fixture sync cannot modify it.
- [x] Run the new test and confirm it exposes the inherited override.
- [x] Remove or fixture-pin both `ANTIGRAVITY_MCP_REPO` and `ANTIGRAVITY_APM_ROOT`.
- [x] Run the targeted test and confirm it passes.
- [x] Commit this finding.

### Final verification

- [x] Run targeted tests for all six findings.
- [x] Run `GIT_MASTER=1 CI=1 make test` and `GIT_MASTER=1 git diff --check`.
- [x] Confirm the worktree is clean, then push `feature/v3-native-simplification`.
