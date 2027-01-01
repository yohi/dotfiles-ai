# APM Lock Update Concurrency Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Allow `make update-lock` while a managed OpenCode session is running, while preventing lock regeneration from overlapping an APM replay or sync.

**Architecture:** Keep the current apply lock for runtime writers and managed OpenCode sessions. Add a separate per-user APM lockfile mutex: lock regeneration takes it exclusively, and Make entry points that consume or deploy `apm.lock.yaml` take it shared.

**Tech Stack:** GNU Make, Bash `flock`, Python, pytest.

**Spec:** `docs/superpowers/specs/2027-01-01-apm-lock-update-concurrency-design.md`

## Global Constraints

- Keep the existing per-user `apply.<uid>.lock` and managed-session shared locking unchanged.
- `make update-lock` holds the APM mutex exclusively for the complete lock regeneration and import operation.
- Every Make operation that reads, replays, or deploys `apm.lock.yaml` holds the APM mutex shared for that work.
- Lock acquisition remains non-blocking and fails closed with a clear diagnostic when another lockfile update or APM consumer is active.
- Preserve existing clean-checkout, pinned-APM-version, detached-worktree, and frozen-replay checks.
- Do not commit or push as part of implementation.

## Review Focus

- **OpenCode session active during lock regeneration:** `update-lock` must succeed without disturbing the session; test with a held shared apply lock.
- **APM consumer active during lock regeneration:** the exclusive updater must fail without changing the lock; test with a held shared APM mutex.
- **Lock regeneration active during APM replay/sync:** the consumer must fail before replay/deployment; test with a held exclusive APM mutex.
- **Existing apply lock contention:** setup/sync writers remain excluded by a managed-session shared apply lock; retain existing contention tests.
- **Internal target invocation bypass:** an APM-consuming internal target must not silently run without the APM mutex; cover public and supported internal entry points in the Make contract tests.

---

### Task 1: Add the APM lockfile mutex and wire all consumers

**Files:**
- Modify: `_mk/variables.mk`
- Modify: `_mk/main.mk`
- Modify: `_mk/apm.mk`
- Modify: `_mk/codex.mk`
- Modify: `_mk/antigravity.mk`
- Modify: `_mk/sync-agents.mk`
- Modify: `_mk/skills-adapters.mk`
- Modify: `_mk/main.mk`
- Modify: `_scripts/update_apm_lock.py`
- Modify: `host/opencode2/README.md`
- Test: `tests/test_v3_make_contract.py`

**Interfaces:**
- Keep `v3_locked` and its `DOTFILES_V3_LOCK_FD` apply-lock contract unchanged.
- Add Make helpers `v3_apm_shared` and `v3_apm_exclusive`, each taking one internal Make target and running it under the corresponding non-blocking side of `$(V3_LOCK_DIR)/apm-lock.$(shell id -u).lock`.
- Public `update-lock` uses `v3_apm_exclusive` without acquiring the managed-session-blocked apply lock.
- Public apply/sync paths and directly supported APM replay/seed targets use `v3_apm_shared` while consuming the lock.

- [ ] **Step 1: Add tests for the three lock-ordering behaviors**

In `tests/test_v3_make_contract.py`, add isolated-fixture tests that:

1. Hold `apply.<uid>.lock` shared in the fixture HOME and assert `fixture.make("update-lock")` succeeds and runs both non-frozen generation and frozen validation.
2. Hold the APM mutex shared and assert both `update-lock` and direct `update-lock-impl` fail before any `apm install --no-frozen` call, leaving lock bytes unchanged.
3. Hold the APM mutex exclusive and assert public sync, direct `sync-impl`, and all supported APM replay/profile-stage Make entry points fail before replay or live deployment.
4. Hold the APM mutex exclusive and assert `sync-antigravity-mcp` fails before its Codex seed prerequisite changes project state.

Use real `fcntl.flock` descriptors and release them in `finally`; do not mock lock acquisition.

- [ ] **Step 2: Run the focused tests and verify they fail**

Run: `uv run pytest tests/test_v3_make_contract.py -k 'update_lock_runs_while or update_lock_refuses_apm or sync_refuses_apm or sync_apm_stage_refuses_apm' -x`

Expected: the active apply-lock case is rejected by the current `v3_locked` wrapper, and the APM-mutex contention cases demonstrate that no APM mutex currently exists.

- [ ] **Step 3: Add the APM mutex helpers**

In `_mk/variables.mk`, define a per-user APM mutex path beneath `$(V3_LOCK_DIR)` and the two helpers from the Interfaces section. Each helper must acquire the requested `flock` mode non-blockingly, preserve the status of its internal Make target, and print a clear contention diagnostic.

- [ ] **Step 4: Route lock regeneration through the exclusive helper**

In `_mk/main.mk`, change the public `update-lock` entry to use `v3_apm_exclusive` for `update-lock-impl`, not `v3_locked`. Keep all existing update-lock validation and isolated-worktree behavior unchanged.

- [ ] **Step 5: Route lock consumers through the shared helper**

In `_mk/main.mk`, `_mk/apm.mk`, `_mk/codex.mk`, `_mk/antigravity.mk`, `_mk/sync-agents.mk`, and `_mk/skills-adapters.mk`, ensure setup/update/sync and supported direct APM frozen replay/runtime-skill seed/profile-stage paths hold the mutex before their first read or write. Public mutating standalone entries use the existing apply-then-APM order; internal calls made under an already locked outer target must call their protected implementation body without reacquiring the apply lock.

- [ ] **Step 5a: Update lock lifecycle documentation**

In `_scripts/update_apm_lock.py`, describe the APM lockfile mutex rather than the apply lock. In `host/opencode2/README.md`, document that `make update-lock` can run while a managed OpenCode session is active, but remains serialized against APM replay/sync.

- [ ] **Step 6: Run the focused tests and verify they pass**

Run: `uv run pytest tests/test_v3_make_contract.py -k 'update_lock_runs_while or update_lock_refuses_apm or sync_refuses_apm or sync_apm_stage_refuses_apm' -x`

Expected: update-lock succeeds while only the managed-session apply lock is shared; update-lock is rejected by a shared APM consumer; sync is rejected by an exclusive APM lock holder.

- [ ] **Step 7: Verify existing lock and APM contracts**

Run: `uv run pytest tests/test_profile_legacy_guard.py tests/test_v3_make_contract.py -k 'lock or update_lock or frozen' -x`

Expected: existing apply-lock contention, nested writer, version-pin, clean-checkout, and frozen-replay contracts pass.

- [ ] **Step 8: Run the relevant suite and whitespace validation**

Run: `uv run pytest tests/test_profile_legacy_guard.py tests/test_v3_make_contract.py -x`

Expected: all tests pass.

Run: `git diff --check`

Expected: no whitespace errors.
