# Runtime profiles — Issue #204

**Status: candidate rendering implemented; not activated. Do not merge until
live deployment and service transition paths are complete.**

The common manifest declares two endpoint/provider allowlists. The existing
lock remains common. The resolver and projection helpers do not write files,
read credentials, start services, or change the existing sync behavior.

## Remaining integration

1. Resolve the explicit `DOTFILES_AI_PROFILE` from the process and the local
   profile declaration without evaluating untrusted shell text. Detect conflicting
   or missing values before mutation. Carry one immutable effective profile
   through the existing locked sync chain.
2. OpenCode: use the strict manifest reader and canonical Host renderer, then
   project the validated catalog and verified APM MCP stage. Keep the APM stage
   and lock untouched. Bind receipts and active config to the profile.
3. Codex, Claude and Antigravity: generate in isolation and project only APM-owned
   rows before atomic publication. Preserve unmanaged settings; reconcile stale
   rows and ownership across switches. Do not reuse direct live APM writes for
   an active profile. Respect target exclusions; the shared registry identity is
   `com.atlassian/atlassian-mcp-server`.
4. Reject profile changes while the shared service is active; require explicit
   stop/drain. Prevent startup on incomplete transitions and mismatched receipts.
   Check alternate entry points, project config opt-in, native model routing,
   Justice aliases and fallback. Do not weaken existing Sandbox restrictions;
   prevent a Work invocation from bypassing them.
5. Run full offline regression, frozen replay for both profiles, and simulated
   transition failure/ownership tests. Only then enable the profile in the
   normal sync entry point and document migration. Live authentication and
   inference remain outside this task.

The Work default is a proposed static catalog entry, not a verified AWS
entitlement. Personal per-model exclusions are initially empty; dynamic
catalog exclusions are not supported by the foundation. Provider rules are
OpenCode-specific; other clients' model backends and remote portal ACLs are
not controlled here.

## Read-only candidate verification

After the usual Python environment bootstrap, run:

```sh
DOTFILES_AI_PROFILE=personal make profile-plan
DOTFILES_AI_PROFILE=work make profile-plan
```

The process value must agree with a literal local `.env` declaration if present.
No command sources `.env` or starts a service. The command reports the actual
canonical Host model/provider candidate, the locked per-target MCP inventory,
and target exclusions, without printing connection or credential values.

To check an already-generated isolated APM candidate against the same lock:

```sh
DOTFILES_AI_PROFILE=work .venv/bin/python -B _scripts/profile_stage.py \
  --target opencode --stage /path/to/isolated/stage
```

For a fresh isolated Host replay using the existing stage builder and pinned APM,
run `DOTFILES_AI_PROFILE=work make profile-stage`. This runs APM install/compile
in a disposable directory, checks the lock and candidate, and never calls the
live writer. APM may download dependencies or update its own caches; no credential
values are printed and no provider inference is invoked. Export any required
registry environment variables before running; the script does not source `.env`.

The equivalent target choices for staged native artifacts are `codex` and
`antigravity`. The command requires an exact lock match and expected MCP
inventory. It does not itself run APM or prove replay provenance. Claude
user-scope output has not yet been integrated or verified. Individual model
filtering currently affects only static rendered catalogs, not a proven
runtime model-denial policy.

**Do not use the existing make sync to activate these profiles yet.** The
live writer, client ownership, service transition and startup guards remain
unintegrated; a normal sync would still apply the legacy selection.
