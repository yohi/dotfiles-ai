# Git Standards

## Commit Messages

- Use [Conventional Commits](https://www.conventionalcommits.org/ja/v1.0.0/).
- Write the commit subject and body in Japanese; keep the Conventional Commit
  type in English.
- Use the format `type(scope): subject` when a scope improves clarity.
- Keep each commit atomic and limited to its intended files.

## Before Committing

- Inspect `git status`, the complete diff, and recent history before staging.
- Stage files by explicit path. Never use broad staging such as `git add .`.
- Run the relevant deterministic verification commands and report their
  results.
- Never commit secrets, credentials, `.env` files, or machine-specific paths.

## Pull Requests

This file does not authorize pull request merges. The explicit authorization,
scope, and confirmation requirements in `AGENTS.global.md` are authoritative.

## Worktree Lifecycle

- Before creating a Worktree, inspect `git worktree list --porcelain` and
  identify the authoritative repository root. A linked Worktree is already an
  isolated workspace; do not create another by default.
- Before creating a Worktree, verify that its intended parent path is ignored
  with `git check-ignore`. If it is not ignored, do not create or commit the
  Worktree there; report the ignore gap and use only an already-approved safe
  location.
- Place branch-based Worktrees (including Git fallback and manual Git use) at
  `.worktrees/<branch-name>/` relative to the canonical repository root.
  Preserve `/` in branch names; do not flatten or otherwise transform names.
- Place OpenCode Native Worktrees at
  `.native-worktrees/<task-name>/` relative to the canonical repository root.
  OpenCode owns Native Worktree state and cleanup; do not infer ownership from
  the path alone.
- Git Worktree metadata is authoritative for Git Worktrees. OpenCode Session
  and Native Worktree state are authoritative for OpenCode Native Worktrees.
  Prefer native Worktree support; use Git fallback relative to the canonical
  repository root.
- If a Worktree for the task or branch already exists, inspect its purpose,
  uncommitted and untracked changes, ignored files, and active Agent/Session
  use before reuse. Reuse only when it does not conflict. Do not force a second
  checkout of the same branch.
- Preserve Worktrees after PR creation. A merge makes a Worktree a deletion
  candidate, not permission for automatic deletion. Protect uncommitted,
  untracked, ignored, or unmerged work and active Sessions; if safety is
  unclear, keep it.
- Do not create a nested Worktree directory relative to an existing Worktree.
  Do not move or force-delete existing Worktrees or run bulk prune without
  explicit approval. Delegate Native Worktree cleanup to its owner.
- Moving an OpenCode Session does not change a shell's current directory.
  Never use either operation to bypass location-dependent authorization or
  permission controls.
