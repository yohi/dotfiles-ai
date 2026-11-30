#!/usr/bin/env bash
# Explicit opt-in Host V2 installation; never installs/updates global OpenCode.
set -euo pipefail

usage() {
  cat <<'USAGE'
Usage: bash host/opencode2/install.sh --check|--install
  --check    Print target paths, with no writes or npm execution.
  --install  Install pinned OpenCode V2 into a private prefix and deploy the
             managed launcher under the standard name (opencode) plus the
             compatibility name (opencode2) used during migration.
USAGE
}

if [[ $# -ne 1 ]]; then usage >&2; exit 64; fi
case "$1" in
  --check|--install) action="$1" ;;
  *) usage >&2; exit 64 ;;
esac
if [[ -z "${HOME:-}" || "$HOME" != /* ]]; then
  printf 'install: HOME must be an absolute path\n' >&2
  exit 64
fi

version='2.4.2'
package="@opencode/cli@$version"
prefix="$HOME/.local/opt/opencode-v2-$version"
cli="$prefix/node_modules/.bin/opencode"
launcher_target="$HOME/.local/bin/opencode"
launcher_compat_target="$HOME/.local/bin/opencode2"
helper_target="$HOME/.local/bin/opencode2-path-safety.py"
helper_compat_target="$HOME/.local/bin/path_safety.py"
config="$HOME/.config/opencode-v2/opencode/opencode.json"
source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
launcher_source="$source_dir/opencode2"
helper_source="$source_dir/path_safety.py"

# Managed identity of the previous generation (2.3.2): the byte-exact sha256
# of the blobs installed by bfd3d74 (host/opencode2/opencode2 and
# host/opencode2/path_safety.py). These fingerprints migrate a machine still
# carrying that generation: its compatibility-name commands stay preserved
# until their retirement is approved separately, while the pinned generation
# deploys beside them under the standard names.
legacy_launcher_digest='b2237c699d39dc55b126c29112d3809061062e652903a487ea69cca9945316ef'
legacy_helper_digest='4d0f07a5f88b596ff574627828e1ca50e6505347927d62793eabf437e3493701'

python3 "$source_dir/path_safety.py" --home "$HOME" || exit 73
printf 'OpenCode V2 package: %s\nV2 prefix: %s\nV2 launchers: %s, %s\nV2 config: %s\n' \
  "$package" "$prefix" "$launcher_target" "$launcher_compat_target" "$config"
if [[ "$action" == '--check' ]]; then exit 0; fi

if ! command -v npm >/dev/null 2>&1; then
  printf 'install: npm is required (nothing installed)\n' >&2
  exit 69
fi
if [[ ! -f "$launcher_source" || -L "$launcher_source" ]]; then
  printf 'install: launcher source is missing or symlinked\n' >&2
  exit 69
fi

# The v2 native CLI prints "opencode v2.4.2", while some wrappers/mocks
# print only "2.4.2". Accept only these exact version strings.
matches_pinned_version() {
  case "$1" in
    "$version"|"opencode v$version") return 0 ;;
    *) return 1 ;;
  esac
}

# Classify every existing destination BEFORE any installation writes. Never
# replace a different executable, unexpected prefix, a symlinked config file,
# a foreign standard-name command (V1), or a partially written launcher from
# an interrupted migration. The previous managed generation (2.3.2) migrates
# instead: its compatibility-name files are preserved, while previous-
# generation content at the standard names never came from a managed install
# and is refused like any other foreign content.
file_digest() {
  python3 - "$1" <<'PY'
import hashlib, sys
with open(sys.argv[1], "rb") as handle:
    print(hashlib.sha256(handle.read()).hexdigest())
PY
}

classify_destination() {
  local dest="$1" source="$2" digest="$3" label="$4" mode="$5"
  if [[ ! -e "$dest" && ! -L "$dest" ]]; then
    printf 'absent\n'
    return
  fi
  if [[ -L "$dest" || ! -f "$dest" ]]; then
    printf 'install: %s already exists and is not a regular file; refusing to overwrite\n' "$label" >&2
    exit 73
  fi
  if cmp -s "$source" "$dest"; then
    printf 'current\n'
    return
  fi
  if [[ "$(file_digest "$dest")" == "$digest" ]]; then
    if [[ "$mode" == preserve ]]; then
      printf 'legacy\n'
      return
    fi
    printf 'install: %s holds previous-generation content; refusing to overwrite\n' "$label" >&2
    exit 73
  fi
  printf 'install: %s already exists with unrecognized content; refusing to overwrite\n' "$label" >&2
  exit 73
}
if [[ -e "$prefix" || -L "$prefix" ]]; then
  python3 "$source_dir/path_safety.py" --home "$HOME" --check-cli || exit 73
  if [[ -L "$prefix" || ! -d "$prefix" || ! -x "$cli" ]]; then
    printf 'install: unexpected V2 prefix; refusing to overwrite\n' >&2
    exit 73
  fi
  if ! actual="$("$cli" --version 2>&1)"; then
    printf 'install: existing V2 --version failed; refusing to overwrite\n' >&2
    exit 73
  fi
  if ! matches_pinned_version "$actual"; then
    printf 'install: installed V2 version mismatch (observed: %q); refusing to overwrite\n' "${actual:0:120}" >&2
    exit 73
  fi
fi
launcher_state="$(classify_destination "$launcher_target" "$launcher_source" "$legacy_launcher_digest" "opencode launcher" refuse)"
launcher_compat_state="$(classify_destination "$launcher_compat_target" "$launcher_source" "$legacy_launcher_digest" "opencode2 launcher" preserve)"
helper_state="$(classify_destination "$helper_target" "$helper_source" "$legacy_helper_digest" "opencode2 path helper" preserve)"
helper_compat_state="$(classify_destination "$helper_compat_target" "$helper_source" "$legacy_helper_digest" "path helper" refuse)"
if [[ -L "$config" ]]; then
  printf 'install: V2 config must not be a symlink\n' >&2
  exit 73
fi
if [[ -e "$config" && ! -f "$config" ]]; then
  printf 'install: V2 config is not a regular file\n' >&2
  exit 73
fi

if [[ ! -e "$prefix" ]]; then
  parent="$(dirname -- "$prefix")"
  mkdir -p -- "$parent"
  stage="$(mktemp -d "$parent/.opencode-v2-$version.XXXXXXXX")"
  trap 'rm -rf -- "$stage"' EXIT
  # npm >=11 requires project-local approval for dependency install scripts.
  # OpenCode needs its postinstall to select the platform binary. Approve only
  # the pinned CLI version; never enable all dependency lifecycle scripts.
  cat > "$stage/package.json" <<PACKAGE
{
  "name": "opencode-v2-host-private-install",
  "private": true,
  "allowScripts": {
    "@opencode/cli@$version": true
  }
}
PACKAGE
  npm_config_cache="$HOME/.cache/opencode-v2/npm" \
    npm --prefix "$stage" install --no-save --no-package-lock --no-audit --no-fund \
      --strict-allow-scripts -- "$package"
  if [[ ! -x "$stage/node_modules/.bin/opencode" ]]; then
    printf 'install: npm did not provide an executable; refusing deployment\n' >&2
    exit 69
  fi
  if ! actual="$("$stage/node_modules/.bin/opencode" --version 2>&1)"; then
    printf 'install: staged V2 --version failed; refusing deployment\n' >&2
    exit 69
  fi
  if ! matches_pinned_version "$actual"; then
    printf 'install: unexpected npm CLI version (observed: %q); refusing deployment\n' "${actual:0:120}" >&2
    exit 69
  fi
  if [[ -e "$prefix" || -L "$prefix" ]]; then
    printf 'install: prefix appeared during installation; refusing deployment\n' >&2
    exit 73
  fi
  mv -T -- "$stage" "$prefix"
  trap - EXIT
fi

python3 "$source_dir/path_safety.py" --home "$HOME" --check-cli || exit 73
mkdir -p -- "$(dirname "$config")" "$(dirname "$launcher_target")"
# Fresh machines get the same private roots an existing V2 machine already has;
# on existing machines mkdir -p keeps the identity of the populated roots.
mkdir -p -- "$HOME/.config/opencode-v2/opencode" \
            "$HOME/.local/share/opencode-v2/opencode" \
            "$HOME/.cache/opencode-v2/opencode" \
            "$HOME/.local/state/opencode-v2/opencode"
if [[ ! -e "$config" ]]; then
  # Bash noclobber avoids truncating a concurrently created config.
  ( set -C; cat > "$config" <<'CONFIG'
{
  "$schema": "https://opencode.ai/config.json",
  "update": "disable",
  "plugins": [],
  "mcp": { "servers": {} }
}
CONFIG
  )
  chmod 600 -- "$config"
fi
# deploy_file writes absent destinations only: current ones are already
# byte-identical, and legacy compatibility names intentionally keep the
# preserved previous-generation content (see classify_destination).
deploy_file() {
  local source="$1" target="$2" mode="$3"
  if [[ ! -e "$target" ]]; then
    # Bash noclobber avoids truncating a concurrently created file.
    ( set -C; cat -- "$source" > "$target" )
    chmod "$mode" -- "$target"
  fi
}
deploy_file "$launcher_source" "$launcher_target" 0755
deploy_file "$launcher_source" "$launcher_compat_target" 0755
deploy_file "$helper_source" "$helper_target" 0644
deploy_file "$helper_source" "$helper_compat_target" 0644
if [[ "$launcher_compat_state" == legacy ]]; then
  printf 'install: preserved previous-generation launcher: %s (2.3.2)\n' "$launcher_compat_target"
fi
if [[ "$helper_state" == legacy ]]; then
  printf 'install: preserved previous-generation helper: %s (2.3.2)\n' "$helper_target"
fi
printf 'Host V2 ready: %s (compat: %s)\nRun: %s --version\n' \
  "$launcher_target" "$launcher_compat_target" "$launcher_target"
