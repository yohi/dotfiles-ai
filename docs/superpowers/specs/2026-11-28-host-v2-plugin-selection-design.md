# Host V2 Plugin Selection Design

## Status

Specification reviewed and approved for implementation planning. It does not
authorize applying changes to the live Host V2 profile.

## Purpose

Expose the explicitly selected Superpowers and Justice plugins in Host OpenCode
V2 while keeping the OC2 Sandbox plugin selection unchanged.

## Constraints

- `apm.yml` remains the source of plugin declarations and pins.
- Preserve `x-oc2-plugins: {enabled: true, allowlist: [superpowers]}` for the
  Sandbox native configuration contract.
- Add a distinct `x-host-v2-plugins` extension for Host V2 selection, initially
  enabled with `allowlist: [superpowers, justice]`.
- Preserve the existing `plugin:` declarations and pins, including
  `superpowers@git+https://github.com/obra/superpowers.git#v7.0.2` and
  `@yohi/justice@6.0.0-rc.1`.
- Do not copy unrelated entries from the complete APM `plugin:` list.
- Do not apply the result to the live Host V2 profile during implementation.

## Selection and Projection

`host/opencode2/sync_apm.py` will read only `x-host-v2-plugins`. Its `enabled`
field must be boolean and its `allowlist` must be a unique list of supported
plugin IDs. The explicit package mapping is:

| ID | APM package name |
| --- | --- |
| `superpowers` | `superpowers` |
| `justice` | `@yohi/justice` |

For an enabled selection, resolve exactly one matching `plugin:` declaration per
ID and emit the declarations in allowlist order. Unknown IDs, malformed
selections, or absent/duplicate package declarations fail closed. A missing or
disabled Host V2 selection projects no plugins. An enabled selection with an
empty allowlist is invalid.

The resulting list is written to Host V2's native `plugins` configuration.
Existing receipt ownership hashes continue to detect unmanaged or manually
changed plugin settings. The Sandbox parser and runtime continue to consume
`x-oc2-plugins` only.

## Verification

- Add tests for the exact selected pins and allowlist order.
- Prove unrelated APM plugin declarations are excluded.
- Reject unknown IDs, malformed selections, and missing or duplicate
  declarations.
- Preserve receipt ownership and legacy-empty-receipt behavior.
- Verify the OC2 Sandbox selection remains Superpowers-only.
- Run the Host V2 APM tests, focused Sandbox selection tests, Ruff, and the
  read-only Host V2 `--check`; report full-suite failures separately.

No live profile sync, dependency installation, or network access is part of
verification.
