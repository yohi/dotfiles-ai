# APM Lock Update Concurrency Design

## Intent

Allow `make update-lock` to regenerate `apm.lock.yaml` while a managed OpenCode
session is running, without stopping OpenCode or weakening synchronization
safety.

## Goals and non-goals

- Let lockfile regeneration proceed while OpenCode holds the shared runtime
  apply lock.
- Serialize lockfile regeneration against operations that read or deploy the
  APM lock, including frozen APM replay and canonical sync.
- Keep existing apply-lock behavior for setup, sync, and live configuration
  writers; those operations remain blocked while a managed OpenCode session is
  active.
- Do not force-unlock or remove a lock held by an active process.
- Do not permit unrelated manifest edits, change dependency versions, or deploy
  configuration as a side effect of `make update-lock`.

## Approaches

- **Separate APM lockfile mutex (selected).** Add a dedicated lock domain for
  lockfile regeneration and APM lock consumers. `update-lock` takes it
  exclusively; operations that consume or deploy the lock take it shared.
  OpenCode sessions continue using only the existing runtime apply lock. This
  allows the requested update while preserving exclusion with sync/replay.
- **Bypass the existing lock for `update-lock` only.** Smaller, but it leaves
  lockfile regeneration unordered with a concurrent APM replay or sync. Not
  selected because it can produce inconsistent deployment behavior.

## Design

- Keep the existing per-user `apply.<uid>.lock` and managed-session shared
  locking unchanged.
- Add a separate per-user APM lockfile mutex. `make update-lock` holds its
  exclusive side for the complete lock regeneration and import operation.
- Every Make operation that reads, replays, or deploys `apm.lock.yaml` holds
  the shared side for that work. This includes the canonical frozen APM sync
  path; implementation must audit public and internal Make entry points so
  none bypass the mutex.
- Preserve existing clean-checkout, pinned-APM-version, detached-worktree, and
  frozen-replay checks in the lock regeneration path.
- Lock acquisition remains non-blocking and fails closed with a clear
  diagnostic when another lockfile update or APM consumer is active.

## Verification

Use isolated fixture HOME directories and real subprocess locking to verify:

- `make update-lock` can acquire its mutex while a managed-session shared apply
  lock is held.
- A frozen APM replay or canonical sync is rejected or waits according to the
  existing non-blocking convention while `update-lock` holds the exclusive
  mutex.
- An update-lock attempt is rejected while an APM consumer holds the shared
  mutex.
- Existing apply-lock contention, nested writer, and invalid-descriptor
  contracts remain unchanged.

Run focused lock/Make tests, the relevant repository test suite, and
`git diff --check`.
