# Runtime profiles — Issue #204

**Status: implementation on Draft PR; CI and real client deployment are not
yet verified. Do not merge solely on candidate-rendering evidence.**

Choose exactly one local declaration in .env, or export
`DOTFILES_AI_PROFILE=personal` / `DOTFILES_AI_PROFILE=work`.
Conflicting, missing or invalid values stop the profile sync. The common
manifest and lock remain the only persistent dependency catalog. No profile
rewrites the common lock. Claude alone uses a disposable, APM-generated
user-scope MCP lock (Owner-approved); it is never committed or published.

## Selection

- Personal: 6 declared MCPs, 9 OpenCode providers; GPT-6 Luna default.
- Work: 8 declared MCPs, Amazon Bedrock only; Sonnet 5.5 default, existing
  Bedrock whitelist. AWS entitlement is not verified here.
- Antigravity is excluded from profile sync under APM 1.0.1: no MCP candidate
  is generated or synchronized, and its existing MCP configuration and
  ownership receipt are left unchanged.
- Personal individual model exclusions start empty and only filter static
  catalog entries. Runtime model-level denial for dynamic catalogs is not
  established by this implementation.

## Commands

```sh
DOTFILES_AI_PROFILE=personal make profile-plan
DOTFILES_AI_PROFILE=work make profile-stage
```

Use `DOTFILES_AI_PROFILE=work make profile-client-stage` to exercise all native
MCP candidate targets in isolation. The CI includes this real APM replay.
These are read-only candidate commands (the latter runs isolated APM replay,
which may download dependencies and update APM caches). No credentials or
connection definitions are printed. Existing staged artifacts can be checked
with `_scripts/profile_stage.py --target TARGET --stage PATH`.

For actual deployment, install the updated guarded launchers using
`make update-opencode` (or `make setup` for a fresh installation), explicitly
stop the native shared service and close all clients/standalone sessions.
Select the profile and run `make sync`. Use the same command to switch
profiles. No service is stopped automatically. Retained native service registration
files are not deleted: when present, sync requires the managed native
`opencode service status` to report `stopped` successfully, all registered
loopback endpoints to refuse connections, and no running private CLI
processes. Unknown status or a listening endpoint stops sync with a
specific diagnostic. The supplemental pre-guard process scan checks argv
and executable paths independently. Inaccessible unrelated processes do
not block sync; positive private-prefix evidence and unresolved OpenCode
candidates still do. The scan is not a proof that arbitrary unguarded
processes are absent; the managed launch lock is the primary exclusion.
Process-related refusals include the PID, not command-line content.
Export required registry/MCP
environment variables beforehand; the new profile path does not source shell
text from .env.

## Deployment

The existing Host stage builder runs one complete frozen project replay
with `--target opencode,codex` for profile sync. Antigravity is not a profile
sync target under APM 1.0.1: no candidate is generated or synchronized, and
its existing MCP configuration and ownership receipt are left unchanged.
Profile staging retains all SSOT dependency declarations, including the
locked code-review plugin (the normal CI frozen install restored its fixed
commit at 506ce03). The legacy Host-only exclusion is not applied to the
profile stage because subsequent strict MCP-only preflight inspects every
locked package source. This does not change the committed lock or permit
floating-ref resolution. The profile stage may now include the already
locked code-review command; the legacy path is unchanged.
Codex reads the validated native TOML from that shared stage; there is no
second Codex install or dependency-tree copy. The all-client MCP smoke omits
the separate Host compile; actual deployment still compiles and checks the
Host assets. It does not generate an Antigravity profile candidate.
Claude uses a separate temporary HOME and APM_HOME. After the complete
project frozen stage passes, it derives a root-only MCP manifest from
the exact locked declarations; transitive MCP provenance or omissions
are rejected. APM itself generates a new user-scope lock using an explicit
non-frozen MCP-only install, with no APM package dependencies. The new
lock must record the same MCP configs, exact Claude user ownership and
native fingerprints; all other dependency/ownership state is rejected.
A second, frozen install recreates the disposable native file with that
lock unchanged and an identical native MCP table. The registry endpoint
must agree with the same run's validated Codex native render; additional
registry authentication shapes are refused. The temporary lock and HOME
are discarded. No project target ownership is copied or fabricated, and
the common lock and existing dependency pins remain unchanged.
Fixed progress messages identify stage start/end and elapsed seconds without
exposing raw APM logs. The supported-client smoke runs independent
candidates and reports passed counts and safe failure categories (never
raw APM logs); any failure or inventory mismatch stops publication. APM 1.0.1
uses the short native key `atlassian-mcp-server` for the locked registry
declaration `com.atlassian/atlassian-mcp-server` (introduced in 0.40.0).
Profile validation uses this explicit identity mapping, retaining the native
key and raw snapshot; missing IDs, duplicate aliases and unknown keys are
rejected. Diagnostics include the target, missing/duplicate locked IDs and
unknown-key count, not connection definitions. The existing Host Single Writer consumes the projected
native Host configuration while retaining the original APM stage snapshot.
Profile-managed clients, including OpenCode, omit non-profile MCP rows from
the effective configuration rather than retaining toggleable disabled entries.
Antigravity is excluded, so its existing MCP configuration is not rewritten.
The Host APM
ownership receipt records the exact published native keys (`projected_mcp`),
which must match the live table and be a subset of the full raw snapshot.
Old receipts still require full snapshot inventory equality and migrate on
canonical sync. Profile switching regenerates the selected rows from the
complete frozen catalog. This does not restrict project-local MCP additions.

For Codex, the canonical repository file is linked to its usual global path;
Claude retains its native user config. Antigravity MCP is outside profile
publication, and its existing config and ownership receipt are untouched. The publisher
preserves unrelated top-level settings and refuses a foreign global link,
regular global file in a linked-client path, or unproven MCP table. Initial
adoption requires an empty table or exact equality with the full native
APM render; existing user-added MCP/OAuth fields are not erased.
Reconcile those conflicts explicitly before retrying. TOML is reserialized
with a semantic round-trip check (comments/formatting may change).

Per-client journals bind before/after MCP table hashes and destination
identity. A pending journal permits retry only from those known states.
A private Host pending receipt blocks managed OpenCode startup until
all configured client files, common setup links and the Host config have
been published and verified. Normal launch uses the deployed profile;
an explicit conflicting process profile or modified Host config is rejected.
The existing apply lock serializes managed launches with sync. Stop/status
and version/help remain available for recovery. Legacy direct managed writers
refuse an active/pending profile.

## Boundaries and outstanding validation

- Other clients' own LLM backends, project-local MCP entries, remote Portal
  ACLs and arbitrary user shell/native executable invocations are outside
  this configuration boundary. Close other clients before switching;
  they have no managed launcher startup guard here.
- Work keeps the existing Justice plugin. Its Personal model aliases may
  not resolve in Work; the provider deny policy is required and S4 routing
  remains unverified. Existing Sandbox provider selection is unchanged;
  the managed oc2 entry refuses Work and incomplete receipts except cleanup.
- No credentials, sessions or service processes are deleted. Unknown
  configuration ownership stops rather than overwrites.
- Real APM Claude user-scope bootstrap and frozen replay of its disposable
  scoped lock, complete native runtime behavior, and the transition under
  real service conditions require evidence before merge.
