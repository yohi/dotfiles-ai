#!/usr/bin/env bash
# Explicit opt-in Host V2 installation; never installs/updates global OpenCode.
set -euo pipefail

usage() {
  cat <<'USAGE'
Usage: bash host/opencode2/install.sh --check|--install
  --check    Print target paths and verify the pinned generation, with no
             writes or npm execution.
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

source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
repo_root="$(cd -- "$source_dir/../.." && pwd -P)"

# --- Pinned version: apm.yml x-versions is the only permanent SSOT ---------
# Every consumer (npm package, private prefix, launcher, path helper, staged
# preflight, check) resolves this one value; nothing else in this directory
# or in the Make chain is an authority. The PyYAML-free reader keeps the
# resolution offline and independent of the project venv. OPENCODE_V2_VERSION
# (exported by the Make entry) is only a consistency witness: a value that
# disagrees with the SSOT fails closed instead of overriding it.
if ! version="$(python3 "$repo_root/_scripts/generate-config.py" \
    --bootstrap-version opencode --manifest "$repo_root/apm.yml")"; then
  printf 'install: cannot resolve the OpenCode V2 pin from the apm.yml SSOT\n' >&2
  exit 73
fi
if ! service_port="$(python3 "$repo_root/_scripts/generate-config.py" \
    --bootstrap-service-port --manifest "$repo_root/apm.yml")"; then
  printf 'install: cannot resolve Host V2 service port from apm.yml\n' >&2
  exit 73
fi
version_witness="${OPENCODE_V2_VERSION:-}"
if [[ -n "$version_witness" && "$version_witness" != "$version" ]]; then
  printf 'install: OPENCODE_V2_VERSION (%s) disagrees with the apm.yml SSOT pin (%s); refusing to operate\n' \
    "$version_witness" "$version" >&2
  exit 73
fi

package="@opencode/cli@$version"
prefix="$HOME/.local/opt/opencode-v2-$version"
cli="$prefix/node_modules/.bin/opencode"
launcher_target="$HOME/.local/bin/opencode"
launcher_compat_target="$HOME/.local/bin/opencode2"
helper_target="$HOME/.local/bin/opencode2-path-safety.py"
helper_compat_target="$HOME/.local/bin/path_safety.py"
config="$HOME/.config/opencode-v2/opencode/opencode.json"
launcher_template="$source_dir/opencode2"
helper_template="$source_dir/path_safety.py"

# Managed identity of the previous generation (2.3.2): the byte-exact sha256
# of the blobs installed by bfd3d74 (host/opencode2/opencode2 and
# host/opencode2/path_safety.py). These fingerprints migrate a machine still
# carrying that generation: its compatibility-name commands stay preserved
# until their retirement is approved separately, while the pinned generation
# deploys beside them under the standard names.
legacy_launcher_digest='b2237c699d39dc55b126c29112d3809061062e652903a487ea69cca9945316ef'
legacy_helper_digest='4d0f07a5f88b596ff574627828e1ca50e6505347927d62793eabf437e3493701'

# --- Managed artifacts are rendered at the SSOT pin -------------------------
# The tracked launcher/path-helper keep one pin line only as a render seed and
# direct-run fallback for the currently pinned generation; it is never an
# authority. install.sh rewrites exactly that line and deploys the rendered
# copy, so a deployed launcher pins its prefix without reading this repo, its
# venv, or the network at startup. A deployed file is recognized as our own
# generation by rendering the template at the pin line found in the deployed
# file itself: only a byte-exact render match counts as managed, everything
# else (including 2.3.2 content, matched by digest first) is handled by the
# migration/refusal rules below.
render_dir="$(mktemp -d "${TMPDIR:-/tmp}/opencode-v2-render.XXXXXXXX")"
trap 'rm -rf -- "$render_dir"' EXIT
render_artifact() {
  local template="$1" destination="$2" kind="$3"
  python3 - "$template" "$destination" "$kind" "$version" <<'PY'
import re, sys
template, destination, kind, version = sys.argv[1:5]
data = open(template, "rb").read()
if kind == "launcher":
    pattern = re.compile(rb"(?m)^version='[^']*'$")
else:
    pattern = re.compile(rb'(?m)^VERSION = "[^"]*"')
if len(pattern.findall(data)) != 1:
    sys.exit(f"{template}: expected exactly one pinned version line")
replacement = (b"version='" + version.encode() + b"'"
               if kind == "launcher"
               else b'VERSION = "' + version.encode() + b'"')
open(destination, "wb").write(
    pattern.sub(lambda _m: replacement, data, count=1))
PY
}
if [[ ! -f "$launcher_template" || -L "$launcher_template" ]]; then
  printf 'install: launcher source is missing or symlinked\n' >&2
  exit 69
fi
if [[ ! -f "$helper_template" || -L "$helper_template" ]]; then
  printf 'install: path helper source is missing or symlinked\n' >&2
  exit 69
fi
launcher_source="$render_dir/opencode2"
helper_source="$render_dir/path_safety.py"
if ! render_artifact "$launcher_template" "$launcher_source" launcher; then
  printf 'install: the pinned launcher cannot be rendered at version %s\n' "$version" >&2
  exit 69
fi
if ! render_artifact "$helper_template" "$helper_source" helper; then
  printf 'install: the pinned path helper cannot be rendered at version %s\n' "$version" >&2
  exit 69
fi

python3 "$helper_source" --home "$HOME" || exit 73
# Preflight before deployment; never stop a running service implicitly.
python3 "$source_dir/sync_service_port.py" --home "$HOME" --port "$service_port" --check || exit 73
printf 'OpenCode V2 package: %s\nV2 prefix: %s\nV2 launchers: %s, %s\nV2 config: %s\n' \
  "$package" "$prefix" "$launcher_target" "$launcher_compat_target" "$config"

# The v2 native CLI prints "opencode v<version>", while some wrappers/mocks
# print only "<version>". Accept only these exact version strings.
matches_pinned_version() {
  case "$1" in
    "$version"|"opencode v$version") return 0 ;;
    *) return 1 ;;
  esac
}

file_digest() {
  python3 - "$1" <<'PY'
import hashlib, sys
with open(sys.argv[1], "rb") as handle:
    print(hashlib.sha256(handle.read()).hexdigest())
PY
}

# The deployed copy's own pin, read from its single pinned version line.
dest_pin() {
  python3 - "$1" "$2" <<'PY'
import re, sys
data = open(sys.argv[1], "rb").read()
pattern = (re.compile(rb"(?m)^version='([^']*)'$") if sys.argv[2] == "launcher"
           else re.compile(rb'(?m)^VERSION = "([^"]*)"'))
matches = pattern.findall(data)
if len(matches) != 1:
    sys.exit(1)
sys.stdout.write(matches[0].decode() + "\n")
PY
}

if [[ "$action" == '--check' ]]; then
  check_failures=0
  pinned_deployed=0
  check_one() {
    local dest="$1" source="$2" kind="$3" digest="$4" label="$5" mode="$6" expected_mode="$7"
    if [[ ! -e "$dest" && ! -L "$dest" ]]; then
      return 0
    fi
    if [[ -L "$dest" || ! -f "$dest" ]]; then
      printf 'check: %s must be a regular file: %s\n' "$label" "$dest" >&2
      check_failures=1
      return 0
    fi
    if [[ "$(file_digest "$dest")" == "$digest" ]]; then
      if [[ "$mode" == preserve ]]; then
        printf 'check: %s holds the preserved previous generation (2.3.2); the pinned generation is not deployed: %s\n' \
          "$label" "$dest"
        return 0
      fi
      printf 'check: %s holds previous-generation content; the pinned install refuses to overwrite it: %s\n' \
        "$label" "$dest" >&2
      check_failures=1
      return 0
    fi
    local pin
    if ! pin="$(dest_pin "$dest" "$kind")"; then
      printf 'check: %s does not carry a recognizable pinned version line; refusing to classify it as managed content: %s\n' \
        "$label" "$dest" >&2
      check_failures=1
      return 0
    fi
    if [[ "$pin" != "$version" ]]; then
      printf 'check: %s pins %s but the SSOT pins %s; run host/opencode2/install.sh --install to update: %s\n' \
          "$label" "$pin" "$version" "$dest" >&2
      check_failures=1
      return 0
    fi
    if ! cmp -s "$source" "$dest"; then
      printf 'check: %s has body drift despite the correct pinned version; run host/opencode2/install.sh --install to repair: %s\n' \
        "$label" "$dest" >&2
      check_failures=1
      return 0
    fi
    if [[ "$expected_mode" == 0755 && ! -x "$dest" ]]; then
      printf 'check: %s is missing its executable mode; run host/opencode2/install.sh --install to repair: %s\n' \
        "$label" "$dest" >&2
      check_failures=1
      return 0
    fi
    pinned_deployed=1
  }
  check_one "$launcher_target" "$launcher_source" launcher "$legacy_launcher_digest" \
    "opencode (standard name)" refuse 0755 || check_failures=1
  check_one "$launcher_compat_target" "$launcher_source" launcher "$legacy_launcher_digest" \
    "opencode2 launcher (compatibility name)" preserve 0755 || check_failures=1
  check_one "$helper_target" "$helper_source" helper "$legacy_helper_digest" \
    "opencode2 path helper (compatibility name)" preserve 0644 || check_failures=1
  check_one "$helper_compat_target" "$helper_source" helper "$legacy_helper_digest" \
    "path helper (standard name)" refuse 0644 || check_failures=1
  if [[ -L "$prefix" || (-e "$prefix" && ! -d "$prefix") ]]; then
    printf 'check: V2 prefix is not a directory: %s\n' "$prefix" >&2
    check_failures=1
  elif [[ -d "$prefix" ]]; then
    if ! python3 "$helper_source" --home "$HOME" --check-cli; then
      printf 'check: V2 executable resolves outside its private prefix: %s\n' \
        "$cli" >&2
      check_failures=1
    elif [[ ! -x "$cli" ]] || ! actual="$( "$cli" --version 2>&1 )"; then
      printf 'check: V2 prefix --version failed: %s\n' "$prefix" >&2
      check_failures=1
    elif ! matches_pinned_version "$actual"; then
      printf 'check: installed V2 version mismatch (observed: %q; SSOT pin: %s)\n' \
        "${actual:0:120}" "$version" >&2
      check_failures=1
    fi
  fi
  if (( pinned_deployed )) && [[ ! -d "$prefix" ]]; then
    printf 'check: the deployed launcher pins %s but its private prefix is missing; run host/opencode2/install.sh --install\n' \
      "$version" >&2
    check_failures=1
  fi
  if (( check_failures )); then exit 1; fi
  printf 'check: the pinned generation (%s) is consistent\n' "$version"
  exit 0
fi

if ! command -v npm >/dev/null 2>&1; then
  printf 'install: npm is required (nothing installed)\n' >&2
  exit 69
fi

# Classify every existing destination BEFORE any installation writes. Never
# replace a different executable, unexpected prefix, a symlinked config file,
# a foreign standard-name command (V1), or a partially written launcher from
# an interrupted migration. The previous managed generation (2.3.2) migrates
# instead: its compatibility-name files are preserved, while previous-
# generation content at the standard names never came from a managed install
# and is refused like any other foreign content. Content deployed by this
# installer at a DIFFERENT pin (a previous managed generation) migrates to
# the SSOT pin; it is recognized by the byte-exact template render above.
managed_pin() {
  python3 - "$1" "$2" "$3" <<'PY'
import re, sys
dest, template, kind = sys.argv[1:4]
if kind == "launcher":
    pattern = re.compile(rb"(?m)^version='([^']*)'$")
else:
    pattern = re.compile(rb'(?m)^VERSION = "([^"]*)"')
dest_data = open(dest, "rb").read()
matches = pattern.findall(dest_data)
if len(matches) != 1:
    sys.exit(1)
pin = matches[0]
data = open(template, "rb").read()
if len(pattern.findall(data)) != 1:
    sys.exit(1)
rendered = pattern.sub(
    (lambda m: b"version='" + pin + b"'") if kind == "launcher"
    else (lambda m: b'VERSION = "' + pin + b'"'),
    data, count=1)
if rendered != dest_data:
    sys.exit(1)
sys.stdout.write(pin.decode() + "\n")
PY
}

classify_destination() {
  local dest="$1" source="$2" digest="$3" label="$4" mode="$5" kind="$6" template="$7"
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
  # Exact previously deployed 2.4.2 launcher/helper generations only.
  local previous_blob
  previous_blob="$(git hash-object --no-filters "$dest")"
  # Include the exact config-root migration helper (a1ac5741) and the
  # intermediate Sonar annotation revision (f9fbe4eb), not just the final
  # PR #199 helper. All three have the same runtime implementation.
  if [[ "$kind" == helper && (
      "$previous_blob" == 90c0f1bad7969a963f97dfaa3666c7e6287296a8 ||
      "$previous_blob" == f2e5d06e38ae863070d0ae044740f799f477aad7 ||
      "$previous_blob" == e16f6b6c268a95003338ffd42171599b911bd351 ||
      "$previous_blob" == 9e1caa9483b0de4fab026f7d62d2286a9ab376ef ||
      "$previous_blob" == 536e26f8fac180304109303fc34c743c072ce888 ||
      "$previous_blob" == fe0af1f67971fa997ff400648b9174e3ee168f7f ||
      "$previous_blob" == 73a18712ca6c424035b50b1b5a906411e33fa860 ||
      "$previous_blob" == cc0419f0e6e1ea6b53dfe0d8579907c2235f20c8 ||
      "$previous_blob" == f8118de438a5a936cc6969e0bf8582854b095cd6 ||
      "$previous_blob" == ca16280ccd8fe2a2105bd5bd2a0f9e6038afba2e ||
      "$previous_blob" == 68f709a415b406c5a1bbb88de058d4eed7aa5e74 ) ]] ||
     [[ "$kind" == launcher && (
      "$previous_blob" == 8382c2967b0be1821b7d7e64999267fbb73bc98f ||
      "$previous_blob" == d2358dacd2a602182bd35fb7975c10cf6388b55f ) ]]; then
    printf 'managed:2.4.2\n'
    return
  fi
  if [[ "$kind" == helper && "$previous_blob" == e23fdaf0f1649e029cac694063ec1ef42dac0cc2 ]]; then
    printf 'managed:2.5.1\n'
    return
  fi
  local managed
  if managed="$(managed_pin "$dest" "$template" "$kind")"; then
    printf 'managed:%s\n' "$managed"
    return
  fi
  printf 'install: %s already exists with unrecognized content; refusing to overwrite\n' "$label" >&2
  exit 73
}
if [[ -e "$prefix" || -L "$prefix" ]]; then
  python3 "$helper_source" --home "$HOME" --check-cli || exit 73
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
launcher_state="$(classify_destination "$launcher_target" "$launcher_source" "$legacy_launcher_digest" "opencode launcher" refuse launcher "$launcher_template")"
launcher_compat_state="$(classify_destination "$launcher_compat_target" "$launcher_source" "$legacy_launcher_digest" "opencode2 launcher" preserve launcher "$launcher_template")"
helper_state="$(classify_destination "$helper_target" "$helper_source" "$legacy_helper_digest" "opencode2 path helper" preserve helper "$helper_template")"
helper_compat_state="$(classify_destination "$helper_compat_target" "$helper_source" "$legacy_helper_digest" "path helper" refuse helper "$helper_template")"
if [[ "$launcher_compat_state" == legacy || "$helper_state" == legacy ]]; then
  if [[ "$launcher_compat_state" != legacy || "$helper_state" != legacy ]]; then
    printf 'install: previous-generation compatibility launcher/helper generation mismatch; refusing to deploy\n' >&2
    exit 73
  fi
fi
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
  trap 'rm -rf -- "$stage" "$render_dir"' EXIT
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
fi

python3 "$helper_source" --home "$HOME" --check-cli || exit 73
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
# deploy_file writes absent destinations, skips byte-identical ("current")
# and preserved-legacy ones, and replaces a previous managed pin in place.
deploy_file() {
  local source="$1" target="$2" state="$3" mode="$4" label="$5"
  case "$state" in
    absent)
      # Bash noclobber avoids truncating a concurrently created file.
      ( set -C; cat -- "$source" > "$target" )
      chmod "$mode" -- "$target"
      ;;
    current) chmod "$mode" -- "$target" ;;
    legacy) : ;;
    managed:*)
      local old="${state#managed:}"
      local staged="$target.opencode-v2-tmp.$$"
      cat -- "$source" > "$staged"
      chmod "$mode" -- "$staged"
      mv -f -- "$staged" "$target"
      printf 'install: updated the pinned %s (%s -> %s)\n' "$label" "$old" "$version"
      ;;
    *)
      printf 'install: unrecognized deployment state; refusing to write\n' >&2
      exit 73
      ;;
  esac
}
deploy_file "$launcher_source" "$launcher_target" "$launcher_state" 0755 "launcher"
deploy_file "$launcher_source" "$launcher_compat_target" "$launcher_compat_state" 0755 "opencode2 launcher"
deploy_file "$helper_source" "$helper_target" "$helper_state" 0644 "path helper"
deploy_file "$helper_source" "$helper_compat_target" "$helper_compat_state" 0644 "standard-name path helper"
if [[ "$launcher_compat_state" == legacy ]]; then
  printf 'install: preserved previous-generation launcher: %s (2.3.2)\n' "$launcher_compat_target"
fi
if [[ "$helper_state" == legacy ]]; then
  printf 'install: preserved previous-generation helper: %s (2.3.2)\n' "$helper_target"
fi
python3 "$source_dir/sync_service_port.py" --home "$HOME" --port "$service_port" --apply || exit 73
printf 'Host V2 ready: %s (compat: %s)\nRun: %s --version\n' \
  "$launcher_target" "$launcher_compat_target" "$launcher_target"
