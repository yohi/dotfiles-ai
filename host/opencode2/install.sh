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

# Validate all existing targets BEFORE any installation writes. Never replace a
# different executable, unexpected prefix, a symlinked config file, a foreign
# standard-name command (V1), or a partially written launcher from an
# interrupted migration.
check_destination() {
  local dest="$1" source="$2" label="$3"
  if [[ -e "$dest" || -L "$dest" ]]; then
    if [[ -L "$dest" || ! -f "$dest" ]] || ! cmp -s "$source" "$dest"; then
      printf 'install: %s already exists and differs; refusing to overwrite\n' "$label" >&2
      exit 73
    fi
  fi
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
check_destination "$launcher_target" "$launcher_source" "opencode launcher"
check_destination "$launcher_compat_target" "$launcher_source" "opencode2 launcher"
check_destination "$helper_target" "$helper_source" "opencode2 path helper"
check_destination "$helper_compat_target" "$helper_source" "path helper"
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
printf 'Host V2 ready: %s (compat: %s)\nRun: %s --version\n' \
  "$launcher_target" "$launcher_compat_target" "$launcher_target"
