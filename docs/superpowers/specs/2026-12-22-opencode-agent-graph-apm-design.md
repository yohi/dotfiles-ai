# OpenCode Agent Graph APM Integration Design

## Intent

Add the latest OpenCode Agent Graph release to this repository's APM-managed OpenCode plugin list.

## Goals and Non-goals

- Goal: pin `@yohi/opencode-agent-graph` to release `0.2.0` in `apm.yml`.
- Non-goals: regenerate the APM lockfile, deploy the plugin, or claim live-host acceptance.

## Approaches

- Add the package to the top-level `plugin:` list (chosen): this is an OpenCode TUI plugin and matches existing package entries.
- Add it to `dependencies.apm` (rejected): that section declares APM-managed agent skills, not this plugin package.

## Constraints

- The package is distributed privately through GitHub Packages.
- Upstream documents OpenCode 2.5.1 as the supported host and live runtime behavior as unverified.
- Preserve unrelated existing worktree changes.

## Implementation

Add `"@yohi/opencode-agent-graph@0.2.0"` to the `plugin:` list in `apm.yml`. Verify the APM configuration with the repository's read-only `make check-apm-all` check.
