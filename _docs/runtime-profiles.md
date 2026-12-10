# Runtime profiles — Issue #204

**Status: foundation only; not activated. Do not merge until the deployment and
service transition paths are complete.**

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
