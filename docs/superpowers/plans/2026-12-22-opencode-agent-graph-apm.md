# OpenCode Agent Graph APM Integration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Add OpenCode Agent Graph `0.2.0` to APM's OpenCode plugin list.

**Architecture:** Declare the package in the existing top-level `plugin:` list in `apm.yml`. Do not add it as an APM skill dependency.

**Tech Stack:** YAML, repository APM validation target.

**Spec:** `docs/superpowers/specs/2026-12-22-opencode-agent-graph-apm-design.md`

## Global Constraints

- Pin the package to `@yohi/opencode-agent-graph@0.2.0`.
- Preserve unrelated existing worktree changes.
- Do not regenerate the lockfile or deploy the plugin.

## Review Focus

- Wrong package version or declaration section: verify the exact pinned plugin entry.
- Invalid APM configuration: run the repository's read-only validation target.
- Unrelated edits lost: inspect the final diff and confirm existing `apm.yml` edits remain.

---

### Task 1: Add the APM plugin pin

**Files:**
- Modify: `apm.yml` (`plugin:` list)

- [ ] **Step 1: Add the plugin entry**

Add `"@yohi/opencode-agent-graph@0.2.0"` to the existing `plugin:` list without changing unrelated entries.

- [ ] **Step 2: Verify APM configuration**

Run: `make check-apm-all`

Expected: the read-only APM configuration check succeeds.

- [ ] **Step 3: Review the resulting diff**

Confirm the exact package/version is present and prior worktree changes remain intact.
