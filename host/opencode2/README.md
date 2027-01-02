# Host OpenCode V2 (APM-managed sync)

Ubuntu/Linux **Host** installation of OpenCode V2. In dotfiles-ai v3 this
is the canonical OpenCode deployment: `make sync` replays the frozen APM
lockfile into a staged snapshot and
`host/opencode2/sync_apm.py` — the single writer — deploys the APM-managed
config plus the skills/commands adapters into `~/.config/opencode-v2/opencode/`.
`make sync` does not install the OpenCode CLI. `make setup` installs the
pinned CLI before syncing; `make install-opencode` installs it separately.
The legacy V1 opencode execution path (generator, wrapper, env normalizer)
has been removed from this repository; real host-side V1 binaries, if any,
are not removed by this repository. The `sandbox/` OC2 runtime is unchanged.

## Layout contract

| Item | v3 Host V2 |
| --- | --- |
| CLI | `~/.local/bin/opencode` (standard), `opencode2` (compatibility), pinned `@opencode/cli@2.5.1` (`make install-opencode`) |
| Config | ~/.config/opencode-v2/opencode → current dotfiles-ai/opencode (one managed root link) |
| Data and auth DB | ~/.local/share/opencode-v2/opencode |
| Cache and state | ~/.cache/opencode-v2 and ~/.local/state/opencode-v2 |
| Service | Native shared local service by default (`opencode`); explicit `opencode --standalone` or compatibility `opencode2` for private server |

`apm.yml` is the SSOT for all OpenCode V2 flows (the `x-opencode` block
declares the V2 provider/model SSOT). The APM Host sync creates
a separate APM deployment snapshot, links selected asset directories into
Host V2, and deploys native APM MCP declarations. The
`opencode/opencode.jsonc` user asset and the `sandbox/` runtime are not
rewritten by the sync. No credentials are copied or moved.


## Config-root migration

The complete Host configuration directory is linked to the current checkout's
`opencode/` directory. Git tracks only portable source files (including
`tui.json` and `justice.source.jsonc`, without the old V1 plugin declarations); `opencode.json`,
`cli.json`, ownership receipts, snapshot adapters and other runtime files are
ignored by default. Native TUI plugins remain in the `apm.yml` SSOT.
The old file-level links are no longer created.

The tracked `opencode/justice.source.jsonc` is the owner-edited Justice source.
Canonical profile sync renders the ignored regular `opencode/justice.jsonc`
(mode 0600) from that source and the selected Host model catalog. The active
receipt binds its bytes; startup refuses stale or locally edited config.
Before pulling the rename, back up the previous tracked/local Justice file
outside the checkout, including local availability edits. Sync refuses
unrecognized existing content; it never overwrites a modified legacy file.
Edit the source and rerun explicit sync instead of editing the active file
in Model Manager. Availability remains UNKNOWN until owner verification.
The root-migration conflict check does not guard Git checkout/pull.

On an existing machine, stop the running Host TUI, update the standard
launcher/path helper, then migrate the root explicitly:

```sh
make install-opencode
make setup-opencode
make check-host-tui
make sync-host-tui
# Once the APM lockfile is current:
make sync
```

The migration verifies the exact checkout, rejects V1 overlap and foreign
links, and records the canonical target in a mode-0600 receipt outside the
linked directory. Old configuration and generated command aliases are
preserved in a private backup under `~/.config/opencode-v2/`. Managed JSON
and snapshot links are carried forward byte-for-byte; an existing regular
Justice file is carried forward without modification, and conflicting
runtime destinations stop migration without overwriting either file;
historical `apm-reconcile-backup-*` directories remain in the saved old
configuration, never copied into the active root. Old CLI install caches
are left in the backup for regeneration. Conflicting user configs, unknown entries or
pre-existing foreign runtime state stop before migration; reconcile them
rather than discarding user data. A source-tree writer refuses a link into
another checkout. An older preserved compatibility launcher may not support
the root link; use the updated standard `opencode` launcher.
Data, authentication DBs, caches, state and APM snapshots outside the config
root remain private and are not moved. Do not share the checkout with the
V1 config root. `.gitignore` is not a secret-storage security boundary.

Shared commands are copied from `agent-commands/` into the APM snapshot
after compile, with existing APM same-name outputs taking precedence. The
APM snapshot is the only owner of the live commands adapter; the legacy
Make command linker and cleaner no longer write/remove it.

## Microsoft APM (Host V2 only, opt-in)

Microsoft APM **v1.0.1 exactly** is required (pinned by `apm.yml`; any other
runtime version fails closed). Install or update it with `make install-apm`
or `make update-apm`, and verify `apm --version`. Before deploying a version
update, regenerate the lockfile with `make update-lock` from a clean checkout.
The command creates a temporary detached Git worktree, verifies frozen replay,
and imports only the generated lockfile; commit it before syncing. APM 0.39.2 and later write lockfiles that older
APM 0.37.0–0.39.1 cannot read; update all consumers together.
APM 0.39.4 changed sibling-skill links and Gemini/Codex MCP environment
references. APM 0.40.0 introduced Claude user-scope MCP references,
and non-interactive registry variable resolution; both behaviors remain in
the fixes-only APM 1.0.1 release. Antigravity project MCP eligibility does
not: APM 1.0.1 does not generate `.agents/mcp_config.json`. Antigravity is
therefore excluded from profile sync, which does not generate a candidate or
change its existing MCP configuration.
Verify the frozen replay and affected MCP declarations before deployment.

```bash
uv run --no-project --with PyYAML python -m unittest discover -s tests -p 'test_host_v2_apm.py' -v
uv run --no-project --with PyYAML python host/opencode2/sync_apm.py --check
uv run --no-project --with PyYAML python host/opencode2/sync_apm.py --apply
opencode2 mcp list
```

- `--apply` parses the existing `apm.yml` (including YAML
  anchors) but writes only `dependencies.apm`, `dependencies.mcp`,
  package identity, and the OpenCode target to a temporary **anchor-free**
  manifest. It also copies regular `.apm/instructions/*.instructions.md`
  sources without following symlinks. The original SSOT remains unchanged.
  The Host V2 projection corrects the two known Greptile skill paths
  (`greptileai/skills/skills/check-pr` and
  `greptileai/skills/skills/greploop`) and omits the non-existent
  Claude Code-only `anthropics/claude-code//plugins/code-review`
  dependency. All three explicit adaptations are logged on both
  `--check` and `--apply`. All other APM package and MCP entries remain
  unchanged. This does **not** fix the source manifest's legacy references.
- `apm install --frozen --root <private stage> --target opencode` and
  `apm compile --root <private stage> --target opencode` run **with cwd
  set to the private stage**, because `--root` redirects writes but does
  not change input manifest discovery. The frozen install reads the
  committed lock beside that cwd, so the stage holds a verbatim copy of
  `apm.lock.yaml` plus the repo `.gitignore` and a bare git worktree:
  APM verifies locked deployed files with `git check-ignore` against the
  stage root, and outside a git repository that check would report every
  gitignored-but-normal deploy artifact as missing. The worktree is
  removed before the stage is promoted to a snapshot. Outputs stay under
  `~/.local/share/opencode-v2/apm-host-snapshots/`.
  APM may use its normal shared cache/receipt infrastructure, but no
  V1 OpenCode files or source `apm.lock.yaml` are deliberately changed.
- The source snapshot's `.agents/skills`, `.opencode/commands`, and
  compiled `AGENTS.md`, where present, are symlinked **only** into
  `~/.config/opencode-v2/opencode/`. Existing unrelated files/links cause
  a stop rather than being overwritten.
- The APM-generated `opencode.json` must contain native V2
  `mcp.servers`. APM owns enablement (`enabled: false` becomes
  `disabled: true`; otherwise the native enabled default applies) and
  passthrough options such as `codemode`. A sync restores the manifest
  settings, including after a temporary live toggle. No MCP process is
  launched during the sync.
- Explicit `make sync` regenerates managed MCP definitions, plugins, models,
  providers and policies from SSOT, preserving unrelated configuration keys.
  Make persistent changes to these managed definitions in `apm.yml`.
  Live configuration hashes are no longer checked or recorded.
  Existing receipts with legacy hash fields are accepted and rewritten without
  those fields on successful sync. Snapshot provenance, adapter ownership,
  unmanaged initial configuration checks and path safety remain enforced.
- Failures in APM installation, compilation or validation stop before the
  V2 active settings are applied. The snapshot stage is discarded on failure;
  no rollback, cleanup or removal of prior snapshots is automatic.
- CodeGraph uses its official installed CLI entrypoint `codegraph serve --mcp`
  (not `_scripts/codegraph-bootstrap.sh`). The MCP process runs in the
  active project directory; it never performs an implicit `codegraph init`.
  The CLI must already be installed on the Host and any per-project index
  must be initialized explicitly with `codegraph init`.
  Existing snapshots migrate to the official command through ordinary APM sync.
- APM v1.0.1 real dependency-resolution and Host V2 live MCP/skill
  recognition have not been verified by the offline mock tests. Treat the
  first `--apply` as live acceptance. The actual APM manifest may require
  explicit trust/approval for some MCP and package dependencies.

APM release: https://github.com/microsoft/apm/releases/tag/v1.0.1

## Host V2 Quota plugin

The Host selection in `apm.yml` includes
`@slkiser/opencode-quota@6.7.1` (published on npm). Its package exports both
server and TUI entrypoints. Register it once in the managed `opencode.json`
plugin list; do not add a second entry to `cli.json` or use
`opencode plugin add` against the managed config. Sandbox selection is unchanged.

Run `make sync`, then restart the dedicated service when no work is active
and reopen the TUI. Use `/quota`, `/quota_status`, or `/quota_settings`.
Provider quota availability depends on the plugin's supported authentication
and provider APIs; custom gateway aliases may require custom-provider setup.
Plugin package resolution, shared-service/TUI compatibility and actual quota
responses must be verified on the host. The APM dependency lock is not a
lock for native npm plugin packages.

The tracked `opencode/opencode-quota/settings.jsonc` is the native Quota
configuration, loaded through the existing config-root link. It hides the
Quota sidebar and shows the Status Line below the composer, including on
Home, with automatic width/detail and 5-second scrolling. No new sync
writer is needed. The plugin's settings UI writes this same tracked file;
review local edits before committing them. Keep credentials out of it.
Other Quota runtime files remain ignored. Status Line is not the core TUI
footer; coexistence with Compact is subject to host acceptance.

Upstream: https://github.com/slkiser/opencode-quota/tree/v6.7.1

## Host V2 Justice Model Presets, Delegation Map, and Session State Context

The Host explicitly enables Justice's built-in model presets, Delegation
Map, and Session State Context through the `options` on the Justice entry in
`x-opencode.plugins`. Its version and options stay together; the Host
allowlist remains in `x-host-v2-plugins`.

```yaml
x-opencode:
  plugins:
    "@yohi/justice":
      version: "6.19.0"
      options:
        presets:
          enabled: true
          disabled: []
        delegation:
          enabled: true
          roles:
            implementer: [implementer, mechanical, complex-implementer]
            task-reviewer: reviewer
            final-reviewer: final-reviewer
        sessionState:
          enabled: true
```

Only the allowlisted Justice entry is rendered as a native
`{"package": "@yohi/justice@6.16.0", "options": {"presets": ...,
"delegation": ..., "sessionState": ...}}` object.
Other entries remain strings, and the APM dependency projection, Sandbox
and TUI plugin selection are unchanged. To opt out independently without
removing Justice, set `enabled: false` in the corresponding shared option:
`x-opencode.plugins["@yohi/justice"].options.presets`,
`x-opencode.plugins["@yohi/justice"].options.delegation`, or
`x-opencode.plugins["@yohi/justice"].options.sessionState`. Omitting one of
these options preserves that option's shared value; it does not remove the
shared options object. The entry returns to a legacy string only when no
shared options or old Justice settings remain.
`disabled` contains preset IDs, not model IDs (e.g. `gpt-6` or
`gpt-6.2-sol`). `sessionState` must be an object with a boolean `enabled`
(`{"enabled": true}`) as required by Justice 6.16.0; it is a read-only
context hook that reports the current Daily / S4 / Routing state and is
fail-open. No credentials belong in these options.
Run `make sync` and restart the shared service after active work ends.
Verify Model Manager's last observed preset decision during ordinary use.
Preset enablement does not enable S4 or Daily, change the Native model,
or establish quality/token savings.

Delegation Map is advisory only, independent of S4 and presets. Roles
reference existing Request IDs in the generated Justice profile; explorer
uses the same-name Request. No model or permission is set by the Map.
Registration and mode eligibility do not establish effective permission.
Use the bundled `justice-delegation-policy` skill and, when appropriate,
`実行方式: subagent-driven`, `実行方式: native` or `実行方式: auto`
in the task instruction. Respect owner approval and provider policy;
do not silently omit or override models. Freedom's effective permissions
in the integrated configuration remain unverified. G3 remains HOLD.
See [Justice v6.8.0](https://github.com/yohi/justice/releases/tag/v6.8.0).
The isolated upstream Mock Provider evidence is not a measurement of
real-LLM delegation effectiveness.

### Managed Justice runtime profiles and Freedom bindings

`DOTFILES_AI_PROFILE=personal|work make sync` selects the corresponding
Justice Global configuration within the same pending/active transaction.
The candidate is validated before publication and its digest is included in
the active receipt. No inactive profile definitions or cross-environment
model policy entries are emitted. Work uses Bedrock only, Personal excludes
Bedrock. The native provider policy remains the authorization boundary.
Project Justice files may override guidance inside the Global policy;
the upstream loader independently reads them, so verify the effective
configuration in the real host. Do not treat Justice as an OS sandbox.

The generated profile binds 16 Request IDs (the Justice 6.13.0 maximum) to
Native agents. Each Request has its own Category and candidate chain.

| Request ID | Native Agent | Candidate chain alias |
| --- | --- | --- |
| `controller` | `general` | `controller-model` |
| `architect` | `freedom/athrun` | `architecture` |
| `planner` | `freedom/lacus` | `planning` |
| `plan-reviewer` | `freedom/andrew` | `plan-review` |
| `implementer` | `freedom/kira` | `coding` |
| `complex-implementer` | `freedom/kira` | `complex-coding` |
| `debugger` | `freedom/mu` | `debugging` |
| `reviewer` | `freedom/andrew` | `review` |
| `spec-reviewer` | `freedom/andrew` | `spec-review` |
| `explorer` | `freedom/meyrin` | `exploration` |
| `librarian` | `explore` | `library-research` |
| `mechanical` | `freedom/kira` | `mechanical` |
| `writer` | `general` | `writing` |
| `requirements` | `freedom/cagalli` | `spec-review` |
| `final-reviewer` | `freedom/andrew` | `architecture` |
| `evidence-research` | `freedom/erica` | `library-research` |

Lacus proposes plans and Mu diagnoses failures; neither writes files or runs
commands, so the parent delegates actual changes to Kira. Erica evaluates
supplied sources only and has no web or MCP access; external research stays
on `librarian`. Not every agent is a mandatory step.

For Justice to pick a subagent model, enable both S4 Advisory and S4 Routing
for the session, omit an explicit model, and start the `subagent` description
with the marker, for example `[justice:architect] Evaluate the design`.
A model named by the owner always takes precedence.
Freedom agents are required for these bindings; missing agents or unresolved
candidates must not be reported as successful S4 guidance. Controller has no
fallback.
Actual native agent IDs, co-load/hook order, project override behavior,
S4 activation and model routes are not yet proven on OpenCode 2.5.1.
Do not enable Session Preparation or handoff (upstream G3 failed).
Personal Justice model priorities use ChatGPT Plus, Claude and Ollama Cloud.
OpenCode Go and Command Code GOAT role candidates, aliases and policy entries
are commented out in the source; existing APM provider definitions are unchanged.
All availability remains UNKNOWN.
Work uses the six curated Global Bedrock IDs; actual account/IAM/region
availability, cost and data residency remain owner checks.

### Recovering a pending client migration

An OpenCode CLI update can succeed while the subsequent profile sync stops
at a client candidate. Do not reinstall the CLI or regenerate the lock.
`DOTFILES_AI_PROFILE=personal make profile-client-stage` (or `work`)
tests isolated APM rendering without publishing live settings.

A `CODEX_MCP_OWNER_RECONCILIATION_REQUIRED` or
`CLAUDE_MCP_OWNER_RECONCILIATION_REQUIRED` result means an existing
nonempty MCP table cannot be adopted without proof of ownership.
`*_MCP_OWNERSHIP_DRIFT` means the current table differs from the receipt.
These are intentional refusals, not permission to overwrite user settings.
Back up the client config and its client-specific ownership receipt
(`~/.config/opencode-v2/.runtime-profile-<client>.json`) before any
owner-approved reconciliation. If the owner elects to discard the old
MCP table, preserve unrelated settings, clear only that table
(`mcp_servers` for Codex, `mcpServers` for Claude), and retire the
matching client receipt together. Never remove the main pending profile
receipt. Do not remove authentication or session directories. Resolve
noncanonical links separately; do not follow unknown symlinks.

A Claude native render, registry or inventory failure instead indicates a
candidate validation problem; resetting the existing client config is not
a remedy. Diagnose the isolated replay before changing live files.
After reconciliation and with clients quiescent, rerun
`DOTFILES_AI_PROFILE=personal make sync` (or `work`).
Check that the main receipt is active before starting OpenCode.
The reason codes intentionally exclude configuration values and credentials.

## Host V2 Freedom Agent Library

Freedom `@yohi/freedom@0.10.0` is selected only for Host V2, after the
existing server plugins, with OpenCode `2.5.1` (the upstream supported host).
Use the canonical managed plugin list, not `opencode plugin add`.
It registers eight agents (`freedom/kira`, `andrew`, `meyrin`, `lacus`,
`cagalli`, `athrun`, `mu`, `erica`) with `mode: all`: each is eligible for
direct Primary Agent selection and Native Subagent delegation, subject to the
host's permissions.
Only Kira may edit, and its shell commands still require approval; the other
seven are read-only. None may delegate further or fetch from the web.
Session Preparation and handoff are not enabled (upstream G3 failed).
No fixed model is configured; the active profile's provider policy remains
in force. Read-only roles are not an OS sandbox. Later hooks can override
the guard, so actual co-load and permission behavior must be tested.
The v0.10.0 GitHub Packages artifact is published. These configuration tests
do not prove artifact retrieval or actual Host V2 / TUI loading. Do not add
Freedom to the isolated OC2 Sandbox or relax plugin/permission gates to load it.

Permission Architecture v3 is configured through the Freedom-only
`x-freedom-permission-v3` block in `apm.yml`. The current SSOT explicitly
enables it for Personal. With it disabled, or for the Work runtime, the
projected Freedom entry remains the legacy package string and no
`options.policy` is added.

When enabled for Personal, the single Host V2 writer projects the strict v3
policy to Freedom. Kira retains the built-in implementer profile; the other
seven specialists retain their built-in read-only profiles. The policy also
registers `freedom/murrue` as a Native Primary using its built-in orchestrator
profile. Its empty override adds no MCP, Web, or Code Mode permission. It uses
Freedom's built-in orchestrator profile and does not inherit the Nexus grants
assigned to the five specialists.
Only `freedom/kira`, `freedom/andrew`, `freedom/meyrin`, `freedom/athrun`, and
`freedom/mu` receive exact Nexus 3.0.1 MCP rules for `semantic_search`,
`grep_search`, `hybrid_search`, `get_context`, `get_file_outline`,
`get_symbol_source`, `get_symbol_context`, and `index_status`. LSP navigation,
`reindex`, unknown tools, and other MCP namespaces are not allowlisted.
The policy does not add Native rules, Shell access, Code Mode, WebSearch,
WebFetch, Session Preparation, or handoff.
The tracked OpenCode V2 user config adds an agent-scoped `execute * deny` rule
for `freedom/murrue`. This is required for the three upstream worktree tools to
be exposed as direct tools rather than Code Mode; it grants no shell, edit,
remove, or execute access.
Murrue's upstream fixed ceiling denies direct edit and shell and restricts
delegation to the eight Freedom specialists; specialist permissions remain
separate. The default OpenCode agent is unchanged, and selecting Murrue in the
Native TUI remains an explicit user action.

The Nexus server in `apm.yml` sets `codemode: false`, and enabling the
policy requires it. The built-in Freedom profiles deny `execute`, so Code Mode
MCP tools would be unreachable despite the allow rules. This is a server-wide
setting: Nexus tools are direct tools for Personal and Work and for every
agent, whether or not the policy is enabled.

The Nexus 3.0.1 binding is checked only while the policy is enabled. Entries
already deployed by an earlier Freedom pin or tool list do not block the next
sync; the rendered entry replaces them.

This configuration projection does not itself prove effective runtime
permissions. Host/Plugin ordering and simultaneous Justice/Aegis loading
remain separate runtime checks. Do not enable the policy in the normal
runtime as part of an isolated test.

### Native Worktree opt-in and model limits

Freedom 0.9.0 introduced the `freedom/murrue.worktree` schema, which remains
accepted by the APM projection validator at the current 0.10.0 pin. The
checked-in policy intentionally leaves Murrue's
override empty. No Owner-approved canonical project list was supplied, and a
worktree opt-in with an empty project list is invalid upstream. Do not replace
this with a broad or guessed root. Once a project is approved, register only
its canonical checkout and `.native-worktrees` placement, verify that the
directory is ignored, and list every non-built-in plugin exactly as the Host
reports it. APM declarations are candidates, not proof of the plugins actually
loaded. A mismatch must leave the three tools unavailable.

For an approved checkout, the project entry candidate is:

```json
{
  "root": "<Owner-approved canonical checkout>",
  "directory": ".native-worktrees"
}
```

Confirm the exact non-built-in package identities and versions from the
running Host before adding `plugins`; do not copy the APM allowlist as if it
were runtime evidence. Keep the documented Git hook, LFS, `includeIf`,
partial-clone, PATH and single-Host-process restrictions. On
`CREATION_UNVERIFIED`, do not retry or remove anything automatically: compare
both Host and Git worktree lists, perform Owner-directed cleanup, then use the
documented `recovered` ID path. An unconfirmed move blocks further delegation
until the session and its children are confirmed at the target.

OpenCode 2.5.1 keeps the session model separate from the selected primary
agent. Freedom 0.10.0's Murrue definition integrity check permits only the
Native `permissions` override; adding a `model` or `variant` override changes
the definition and causes the worktree guard to fail closed. Therefore this
repository does not claim to pin Murrue to Sol High. The Personal standard
source declares `openai/gpt-6.2-sol` with `billingRef: chatgpt-pro` and
`availability: AVAILABLE`; the Work profile declares its Bedrock route with
`billingRef: work-bedrock` and `availability: UNKNOWN`. These are configuration
declarations, not checks of credentials, account entitlement, actual billing,
or the model that executes. ChatGPT Pro does not by itself establish API or
OCTG entitlement. Do not treat a Justice recommendation as the model actually
executed.

Personal Justice standard candidates live in `opencode/justice.source.jsonc`.
While the Owner-reported Claude usage boost remains active, architecture and
planning prefer Sol → Luna; spec-review and plan-review prefer Sonnet →
DeepSeek Flash; coding and complex-coding prefer Sonnet → Kimi Code; review
and final-review prefer Sol → Luna. Mechanical, controller, exploration, and
library-research remain unchanged. Requirements currently uses Sonnet →
DeepSeek Flash, following the spec-review chain; unlike the other listed
unchanged categories, this omits the Sol fallback present at the base revision.
Candidate ordering is not proof of the model actually executed. Do not switch
by date.

After the Owner confirms the boost has ended, update the candidates in that
same source to the post-boost chains: architecture and planning Sol → Luna;
spec-review and plan-review Sonnet → DeepSeek Flash; coding and complex-coding
Luna → Kimi Code; review and final-review Sonnet → DeepSeek Flash. Keep
requirements at Sonnet → DeepSeek Flash and mechanical unchanged. These chains
keep creation and review fallback families separate, but do not guarantee the
family actually executed.
When review is required, Murrue must use the actual implementation model
(including fallback) to select a review candidate from a different model
family. If implementation provenance is unknown or no approved different-family
candidate is available, report `UNKNOWN` or stop for Owner choice rather than
silently using the same family. No repository router enforces this rule.

Freedom 0.10.0 adds the opt-in `documents` permission for Athrun design
documents and Lacus plans. Each specialist's explicit Project list is
independent of Murrue's Native Worktree opt-in. The repository config keeps
documents disabled until an Owner approves a permanent Project and the complete
non-built-in Plugin identity list is verified from the running Host; temporary
integration-test Projects are not allowlisted. Existing-document changes still
require native approval on every call. This does not make the final write
atomic: later plugins, Host API callers, and time-of-check/time-of-use races
remain trust boundaries. Formatter settings must remain effectively disabled;
if they cannot be confirmed as disabled, Freedom refuses the document
operation. The actual Host Plugin inventory must be rechecked after any
Owner-approved sync and restart.

Keep the established role boundary: Murrue coordinates and delegates; Athrun
authors architecture and, when explicitly opted in, saves its design documents;
Lacus authors plans and, when explicitly opted in, saves them; Cagalli analyses
requirements; Kira implements/tests and remains available to save documents
when the specialist opt-in is absent; Andrew reviews independently; Mu
diagnoses; Meyrin explores; Erica evaluates evidence. Drafting a design or plan
is distinct from saving it. Follow any mandatory Superpowers approval or review
step; do not add extra review rounds or bypass required ones.

Upstream: https://github.com/yohi/freedom/releases/tag/v0.10.0

## Host V2 Akane and Sibyl

Akane is selected as a Host server plugin using the existing exact package
pin in `x-opencode.plugins`. Sibyl is selected independently as a native TUI
plugin using `x-host-v2-tui-plugins`; do not register it on the server or use
the removed Akane TUI entry. Package versions and options are co-located in
`x-opencode.plugins`; Phase 4 artifact integrity metadata remains in
`x-oc2-phase4`.
Akane uses its upstream defaults (including watchdog recovery Ping);
Sibyl enables the observer but hides model/provider and message/reasoning
text. Actual watchdog behavior, the shared state contract and combined
Host 2.5.1 compatibility remain unverified. Remove Akane from the Host
allowlist to opt out of its automatic intervention; removing Sibyl alone
does not stop the server watchdog. Check package access before syncing.

## Host V2 Native TUI plugins

`x-host-v2-tui-plugins` in `apm.yml` is the separate Host TUI enable/disable
selection. Package versions and options come from the shared
`x-opencode.plugins` definitions and do not enter the APM dependency
projection or Sandbox. Each TUI entry pins an exact published GitHub Packages version.
OpenCode resolves packages using its registry configuration on TUI startup.
No local checkout, independent installer or source build is required by sync.

Before applying the new pins, ensure the host can read the `@yohi` scope
from `https://npm.pkg.github.com`. Configure registry access and read-only
package authentication outside this repository; never put credentials in
`apm.yml` or `cli.json`. Check npm registry access without installing:

```bash
npm view @yohi/herdr-opencode-child-panes@2.4.1 version --registry=https://npm.pkg.github.com
npm view @yohi/opencode-tui-compact@0.2.0-alpha.1 version --registry=https://npm.pkg.github.com
npm view @yohi/sibyl@3.0.2 version --registry=https://npm.pkg.github.com
npm view @yohi/akane@3.0.1 version --registry=https://npm.pkg.github.com
make check-host-tui
make sync-host-tui
```

The npm checks prove registry access for npm, not OpenCode's resolver.
The targeted make commands only reconcile configuration offline; they do not
fetch packages, verify registry availability, run APM or update its lock.
Restart the TUI and verify package loading. This is not a frozen transitive
dependency or tarball integrity guarantee.

The writer preserves unrelated CLI keys, plugin entries and unspecified
options. Explicit SSOT options win. It migrates the exact two old checkout
paths and the old Herdr 2.1.0 installation path without deleting any local
files; exact versioned references to the three managed package identities
are updated to the current pins. Duplicates or unmanaged alternative
references, invalid JSON and symlinked config paths are refused.
`enabled: false` removes only these managed entries; absent selection is a
no-op. The canonical `make sync` / `make setup` Host APM step validates
before staging and reconciles after successful APM deployment, including
on fresh hosts. The old `make install-host-tui` target is retired.
Keep previous local packages and checkouts until registry loading is
verified. Back up cli.json before migration; if the native resolver fails,
stop the TUI and restore the saved cli.json (do not rerun sync until the
registry issue is resolved).

The default Compact options are comfortable, metrics, adaptive status,
adaptive Composer and semantic colors. Restart the affected TUI to load
changes. This configuration does not change authentication profiles,
Herdr ownership checks. The standard Host launcher uses native local shared
service discovery by default; standalone invocations remain outside the Herdr
management profile. Actual pane management still requires the separately
authorized registered local-service Root TUI environment and its existing authentication
opt-in. Compact 0.2.0-alpha.1 includes an OpenCode 2.5.1 compatibility
candidate, not a runtime certification. Sibyl and Akane were developed
against OpenCode 2.1.4. No combined 2.5.1 runtime acceptance is claimed
and this sync does not bypass upstream checks. The older V1/legacy
assets are not modified.

## Host V2 model settings (SSOT-driven)

Model configuration is an explicit, independent step from `sync_apm.py`.
Its source is the `apm.yml` `x-opencode.host` SSOT: the enabled provider
set, provider catalogs/whitelists for models, and
`x-opencode.host.default_model` for the default. The legacy
`opencode_v2.default_model` is only a transitional mirror. The Sandbox-only
`opencode_v2.providers` and `opencode_v2.allowed_models` remain unchanged
and continue to constrain the separate OC2 Sandbox runtime.

Run from the dotfiles-ai checkout, after the Host V2 binary is installed:

```bash
uv run --no-project --with PyYAML python \
  -m unittest discover -s tests -p 'test_host_v2_models.py' -v
uv run --no-project --with PyYAML python \
  host/opencode2/sync_models.py --check       # no writes
uv run --no-project --with PyYAML python \
  host/opencode2/sync_models.py --apply       # Host V2 only

~/.local/bin/opencode2 debug config | jq '{model, providers: (.providers | keys), policies}'
~/.local/bin/opencode2 models
```

The default remains `openai/gpt-6-luna`. The Host V2 projection admits the
following **nine** SSOT-enabled providers:

| Provider | Source and Host V2 treatment |
| --- | --- |
| openai | Native catalog; SSOT whitelist entries are included |
| opencode | Native Console catalog; SSOT curated Free entries |
| opencode-go | Native Go catalog; SSOT selected entries |
| ollama-cloud | Native provider catalog (no SSOT whitelist declared) |
| amazon-bedrock | Native provider catalog; SSOT whitelist entries |
| google | Native catalog; SSOT whitelist entries |
| cloudflare-ai-gateway | Legacy ai-gateway-provider, migrated to a V2 openai-compatible `/compat` endpoint |
| cloudflare-ai-gateway-custom | All SSOT custom-model entries, translated to V2 openai-compatible |
| cloudflare-ai-gateway-octg | All SSOT OCTG models; native OpenAI Responses provider |

`cloudflare-ai-gateway-dynamic` remains **disabled**. The existing
default model and Host V2's per-provider policies remain in place, but
the policies now allow the nine providers listed above and deny
others. A provider policy is **not** a per-model allowlist: OpenCode can
show additional built-in models and may fall back if a selected model is
unavailable. Do not treat the model list alone as proof of authorization,
billing restrictions, endpoint compatibility, or successful inference.

SSOT named reasoning variants are translated to V2 model `settings`,
`body`, and `variants` entries where the known SSOT shape is supported.
OpenCode V2's native catalog and different provider packages may interpret
those fields differently. The converter stops for unexpected SSOT
provider IDs, source endpoint changes, or unsupported variant structures.

Credentials must be provisioned **separately** for this Host V2 profile:
OpenAI ChatGPT sign-in, the OpenCode Go/Console accounts, Ollama Cloud,
Google and AWS Bedrock when used. The three Cloudflare provider routes use
`OC_CF_ACCOUNT_ID`, `OC_CF_GATEWAY_ID`, `OC_CF_API_TOKEN`, or the
corresponding `OCTG_CF_*` variables in the environment. No secret or
existing V1 login is copied; the output stores only `{env:...}` references
and non-secret placeholders. Provider availability depends on separate
authentication and entitlement.

**Live acceptance remains NOT_VERIFIED** for Cloudflare Unified's migration
from the V1-specific adapter to `/compat`, Cloudflare Custom/OCTG HTTP
headers, and model calls to any provider. Cross-provider subscription
pricing and quotas are not enforced by this sync; some catalog entries may
consume separate paid balances. Check credentials and billing policy before
selecting a paid model.

Existing `mcp.servers`, skills, commands and instructions are preserved.
`sync_models.py` manages only `model`, `providers`, and `policies` and records
a source marker in `model-host-sync-state.json`, without a content digest.
For an already managed configuration, explicit sync replaces those fields
with SSOT values, even after manual edits. Unrelated settings are retained.
`--check` performs no writes;
`--apply` does not make inference calls, authenticate, or modify V1, Sandbox,
or the source `apm.yml`.

Official docs:
- https://opencode.ai/docs/providers/
- https://opencode.ai/docs/models/
- https://opencode.ai/docs/policies/

## Claude Agent (Host V2 native integration)

OpenCode V2.2.3+ includes the built-in **Claude Agent** provider
(`claude-agent`). This is not an MCP server and does not require installing
a third-party OpenCode plugin. The Host model sync adds one
`provider.use` allow statement for `claude-agent`, after the existing
nine SSOT-enabled provider policies. The default remains
`openai/gpt-6-luna`; the `providers` catalog remains at nine entries.
Claude Agent models appear only after connecting a local Claude Code login.

```bash
# Update the Host V2 generated policies (not the V1/Sandbox settings).
uv run --no-project --with PyYAML python host/opencode2/sync_models.py --check
uv run --no-project --with PyYAML python host/opencode2/sync_models.py --apply

# Inspect whether the Claude Code CLI exists and is signed in on this host.
command -v claude
claude auth status

# If not signed in, run separately and complete the Claude login flow:
# claude auth login
# Launch Host V2 and select "Claude Agent" from /connect:
~/.local/bin/opencode2
```

The native provider launches the installed `claude` CLI from `PATH` or
`OPENCODE_CLAUDE_PATH`. OpenCode does not copy Claude Code login tokens.
Authentication and availability are not proven by configuration alone; the
Owner must select **Claude Agent** in `/connect` and confirm that its
models appear and work. CLI accounts backed by API keys or AWS/Vertex
may incur usage charges independent of a Claude subscription.

The launcher intentionally keeps `OPENCODE_DISABLE_CLAUDE_CODE=1`.
This flag disables automatic loading of `CLAUDE.md` and `.claude`
skills; it does **not** disable the native `claude-agent` provider.
Keeping it set prevents the Host V2 launcher from implicitly importing
V1's project-specific Claude instructions and skills.

The model sync preserves existing MCP enablement and the separately
managed APM state. No Claude executable is installed automatically and
no login, model inference, PR, or other external action is performed by
the sync script.

Official reference: https://opencode.ai/changelog/v2.2.3

## Local setup (manual opt-in)

Run from the dotfiles-ai checkout on the target Ubuntu host:

    bash host/opencode2/install.sh --check       # read-only preview
    bash host/opencode2/install.sh --install     # explicit installation
    export PATH="$HOME/.local/bin:$PATH"         # if absent from PATH
    opencode --version                          # pinned V2
    opencode debug paths                        # verify private XDG paths
    opencode auth login                         # separately authorize V2
    opencode                                    # native shared local service
    opencode --standalone                       # private server
    opencode2                                   # compatibility private server

Requires npm and network access during explicit installation only. The
installer uses npm's local --prefix, never -g, never invokes make, and never
writes ~/.config/opencode. It checks the installed version before exposing
the managed standard/compatibility commands. Foreign files are refused;
byte-exact prior managed generations can migrate. Reinstall is idempotent.

### Updating an older Host V2 launcher

An older installed `opencode2` launcher or
`opencode2-path-safety.py` helper may differ from the current files. The
installer intentionally refuses to overwrite either file. Before upgrading,
stop using `opencode2`, inspect both installed files and compare them with this
checkout. Keep backups of the old files, then move the differing files aside
from `~/.local/bin` (do not delete them) and run the explicit
`install.sh --check` followed by `install.sh --install`. The new launcher and
path-safety helper must be installed together; do not install only one of
them. Exact known 2.4.2 standalone launcher/helper files migrate through the
installer; arbitrary modified files are still refused. The legacy 2.3.2
compatibility pair remains preserved.

## Safety and boundaries

- The launcher sets separate XDG_CONFIG_HOME, XDG_DATA_HOME, XDG_CACHE_HOME
  and XDG_STATE_HOME and clears inherited OpenCode DB/config overrides
  (OPENCODE_DB, OPENCODE_CONFIG, OPENCODE_CONFIG_DIR and others).
- `opencode` uses upstream local service discovery in the private V2 XDG
  state/config roots. `opencode --standalone` and `opencode2` use the
  private-server path. The native `service set disabled true` setting can
  still opt out of shared service discovery.
- Local service lifecycle: `opencode service status|start|stop|restart`.
  The dedicated port is declared in `apm.yml` as `x-host-v2-service-port`
  (49376 initially). `make install-opencode` reconciles only the port of the
  stable native `service.json`, preserving other settings and credentials.
  It refuses a changed port while a dedicated registration exists; stop the
  dedicated service explicitly before reinstalling. Do not launch it concurrently
  with installation. No global service is stopped or port reserved. If another
  process occupies the chosen port, update the SSOT and reinstall; upstream
  rejects the conflict instead of attaching. Configuration/registration files must be owned,
  private, regular files; non-loopback addresses, remote exposure and saved
  environment overrides of launcher isolation are refused. Explicit
  `--server`, remote flags, upgrade and uninstall remain blocked.
- Shared service inherits the first launch environment; later shells do not
  replace it. Restart only after active work is finished to pick up new
  credentials or settings. `make sync` never starts/stops the service.
  Standalone and shared mode still share the V2 database and are not
  independent data sandboxes. Do not resume the same active session in both.
- By default OPENCODE_DISABLE_PROJECT_CONFIG=1 prevents automatic import
  of V1 project opencode.json(c), .opencode/ plugins and project AGENTS.md.
  After inspecting project configuration, opt in for a standalone invocation
  only (a shared server would keep the first launch environment):

    OPENCODE2_ALLOW_PROJECT_CONFIG=1 opencode --standalone

  Claude Code instructions remain disabled by default.
- Host system config such as /etc/opencode and shell-inherited provider API
  keys may still influence the V2 process. This is **version coexistence**,
  not a security sandbox or strong secrets isolation. V2 can modify project
  files if an agent is permitted to do so.
- Never use the standard V2 curl installer, global npm install or the
  existing V1 opencode upgrade/uninstall commands for this setup.

## Validation and rollback

Run offline mock tests without modifying host state:

    python3 -m unittest discover -s tests -p 'test_host_opencode2.py' -v

The mock checks do not establish real Host execution, inference or OAuth
acceptance. Rollback is manual: inspect and then remove only the new V2
launcher, prefix and private XDG trees, preserving any user data first.
Do not remove ~/.config/opencode or V1 data. No automatic deletion command
is supplied.

Official docs:
- https://opencode.ai/docs/
- https://opencode.ai/docs/config
- https://opencode.ai/docs/cli
- https://opencode.ai/docs/cli/providers
- https://github.com/anomalyco/opencode/releases/tag/v2.4.2

## Explicit all-environment SSOT sync

Use one command from the repository root after editing `apm.yml`.
Nothing runs on a timer or at OpenCode startup:

```bash
make check-apm-all  # read-only plan, manifest validation and Host V2 checks
make sync-apm-all   # explicit apply to enabled/existing environments
```

The runner reuses existing Make/APM generators instead of introducing
independent platform configs. Its current routing:

- Root APM `targets` (`opencode`, `codex`): install/compile, skill adapters,
  generated instructions and commands, then the OpenCode V2 and Codex host
  bindings (`setup-opencode` config-root link, Codex config link)
- Existing Claude Code profile: Claude user-scope APM MCP/settings sync
- Existing Antigravity profile: explicit Antigravity APM target sync
- Gemini CLI: only if explicitly included in root `targets` and already
  configured; the current disabled Gemini integration stays off
- Existing Host OpenCode V2: model/provider sync and APM MCP/skill/command
  snapshot sync, with MCP fields supplied by APM
- OC2 Sandboxes: live runtime explicitly excluded; require separate Owner
  approval and runtime-specific acceptance for any changed Sandbox

MCP enablement is declared in `dependencies.mcp` in `apm.yml`. The sync
restores those declarations, does not copy credentials, install binaries,
pull Git, or modify running Sandboxes.
If a generated tracked file has local edits, the preflight stops before any
apply steps. Existing user changes in unrelated working-tree paths are
not reset or stashed.

This is **per-step safe stopping**, not a transaction across all agents.
On a failure, it prints the failed step and how many subsequent steps were
not run; previously completed steps remain applied. A `CHECK_PASS` does
not prove remote APM resolution, authentication, MCP connection, model
inference, or real Sandbox acceptance. Review any `SKIPPED` entries:
a command cannot silently claim that an unavailable or disabled
environment was synchronized. If required tools or dependencies are
missing, the command stops instead of installing them implicitly.
