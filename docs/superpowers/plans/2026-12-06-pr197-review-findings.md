# PR #197 Review Findings Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix the three verified CodeRabbit findings on PR #197 and push isolated commits.

**Architecture:** Implement each finding sequentially with its own regression test, minimal code change, verification, and commit. Preserve unrelated shared skills and protect all non-V1 paths from the legacy uninstall target.

**Tech Stack:** Python 3, pytest, Make, GitHub Actions YAML, Git.

**Spec:** `docs/superpowers/specs/2026-12-06-pr197-review-findings-design.md`

## Global Constraints

- Base changes on PR HEAD `281b0759022f36e836cd8fd9aea5ec9c9dfbadfd`.
- Do not touch unrelated worktree changes.
- Do not resolve or reply to GitHub review threads.
- Do not delete shared skill directories unless recorded as APM-managed.

## Review Focus

- Arbitrary `OPENCODE_HOME` values must be rejected before `rm -rf`; pin default V1 and current/legacy V2 cases in the uninstall contract test.
- Stage validation failure must not mutate `.agents/skills`; stale cleanup must preserve unrelated runtime entries and rollback on failure.
- Redirection destinations must not count as CLI flags; test `apm install > --frozen` and `uv sync > --locked` as rejected CI commands.
- Existing valid V1 uninstall, emitted skill refresh, comments, continuations, and adjacent shell commands must remain supported.
- Each finding must be committed separately after its focused test passes.

---

### Task 1: Constrain the V1 OpenCode Uninstall Target

**Files:**
- Modify: `_mk/opencode.mk` (`uninstall-opencode`)
- Test: `tests/test_v3_make_contract.py`

**Interfaces:**
- Preserve the public `uninstall-opencode` Make target and its default `~/.opencode` behavior.
- Reject any resolved target not explicitly recognized as V1-owned, as well as any overlap with current or legacy V2 private roots.

- [ ] **Step 1: Add regression tests** for the default V1 path being accepted, arbitrary paths being rejected, and current/legacy V2 prefixes being rejected.
- [ ] **Step 2: Run the focused test** and confirm the arbitrary-path case fails against the current implementation.
- [ ] **Step 3: Implement the V1 allowlist** before the recursive deletion.
- [ ] **Step 4: Run focused uninstall tests** and verify all cases pass.
- [ ] **Step 5: Commit Task 1** as an isolated finding fix.

### Task 2: Make Shared Skill Refresh Safe and Complete

**Files:**
- Modify: `host/opencode2/sync_apm.py`
- Modify: `_scripts/generate-config.py` if a read-only stage-validation entry point is required
- Test: `tests/test_host_v2_apm.py` or the existing focused APM contract test module

**Interfaces:**
- Keep `refresh_runtime_skills(stage)` as the runtime promotion boundary.
- Track ownership of runtime skills so stale APM-managed entries can be removed without deleting unrelated entries.
- Validate the staged Host config before mutating the shared runtime.

- [ ] **Step 1: Add regression tests** for stale APM-managed skill removal, unrelated skill preservation, and no runtime mutation when Host-stage validation fails.
- [ ] **Step 2: Run the focused tests** and confirm each new failure is reproduced.
- [ ] **Step 3: Implement ownership-aware refresh and pre-refresh validation** with existing lock/rollback conventions.
- [ ] **Step 4: Run the focused APM/sync tests** and verify they pass.
- [ ] **Step 5: Commit Task 2** as an isolated finding fix.

### Task 3: Exclude Shell Redirections from CI Flag Validation

**Files:**
- Modify: `tests/test_v3_config_contract.py`

**Interfaces:**
- Preserve `_shell_invocations(command) -> list[list[str]]` and existing comment, continuation, and command-separator behavior.
- Ensure redirect operators and their target operands are not treated as command arguments.

- [ ] **Step 1: Add regression tests** showing `apm install > --frozen` and `uv sync > --locked` do not satisfy the frozen/locked checks.
- [ ] **Step 2: Run the focused parser tests** and confirm they fail on the redirect examples.
- [ ] **Step 3: Update shell token parsing** to separate redirection syntax from command arguments.
- [ ] **Step 4: Run the focused parser and CI contract tests** and verify they pass.
- [ ] **Step 5: Commit Task 3** as an isolated finding fix.

### Final Verification and Push

- [ ] Run relevant tests, `make test-integrity`, and `git diff --check`.
- [ ] Confirm exactly the intended commits are on the PR branch and no unrelated changes are included.
- [ ] Push the PR branch and report commit hashes and verification results.
