#!/usr/bin/env python3
"""Reconcile the two explicitly selected Host V2 TUI plugins in cli.json."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
from urllib.request import urlopen

from path_safety import check_chain, config_directory, validate_host_paths

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "_scripts"))
from v3_apply_lock import apply_lock

SECTION = "x-host-v2-tui-plugins"
CONFIG = ".config/opencode-v2/opencode/cli.json"
# Herdr uses the published release; Compact is private and source-only.
HERDR = "herdr-opencode-child-panes"
LEGACY_HERDR = "program/private/herdr-opencode-child-panes"
RELEASE_ROOT = ".local/share/opencode-v2/tui-plugins"
MAX_RELEASE_BYTES = 4 * 1024 * 1024
ENTRIES = {
    "herdr-opencode-child-panes": "./dist/tui.js",
    "opencode-tui-compact": "./tui.tsx",
}


def unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise RuntimeError("duplicate JSON key in Host TUI input")
        result[key] = value
    return result


def read_object(path: Path) -> dict:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
        raise RuntimeError(f"missing or unsafe regular JSON file: {path.name}")
    value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
    if not isinstance(value, dict):
        raise RuntimeError("Host TUI JSON root must be an object")
    return value


def release_pin(manifest: dict) -> dict:
    spec = manifest[SECTION]["plugins"][HERDR].get("release")
    if (not isinstance(spec, dict) or set(spec) != {"version", "sha256"}
            or not isinstance(spec["version"], str)
            or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", spec["version"])
            or not isinstance(spec["sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", spec["sha256"])):
        raise RuntimeError("invalid Herdr release pin")
    return spec


def release_prefix(home: Path, pin: dict) -> Path:
    return check_chain(home, f"{RELEASE_ROOT}/{HERDR}-{pin['version']}")


def release_package(prefix: Path) -> Path:
    return prefix / "node_modules" / "@yohi" / HERDR


def selection(manifest: dict, home: Path) -> tuple[bool, dict] | None:
    if SECTION not in manifest:
        return None
    config = manifest[SECTION]
    if (not isinstance(config, dict) or set(config) != {"enabled", "plugins"}
            or type(config["enabled"]) is not bool
            or not isinstance(config["plugins"], dict)
            or set(config["plugins"]) != set(ENTRIES)):
        raise RuntimeError(f"invalid {SECTION} selection")
    desired = {}
    for name in ENTRIES:
        spec = config["plugins"][name]
        source_key = "release" if name == HERDR else "checkout"
        if (not isinstance(spec, dict) or set(spec) != {source_key, "options"}
                or not isinstance(spec["options"], dict)
                or any(not isinstance(key, str) for key in spec["options"])):
            raise RuntimeError(f"invalid Host TUI declaration: {name}")
        json.dumps(spec["options"], allow_nan=False)
        if name == HERDR:
            root = release_package(release_prefix(home, release_pin(manifest)))
            check_chain(home, str(root.relative_to(home)))
        else:
            relative = spec["checkout"]
            if (not isinstance(relative, str) or not relative
                    or any(part in ("", ".", "..") for part in relative.split("/"))
                    or Path(relative).is_absolute() or "\\" in relative
                    or any(ord(ch) < 32 for ch in relative)):
                raise RuntimeError(f"invalid Host TUI checkout: {name}")
            root = check_chain(home, relative)
            if root.name != name:
                raise RuntimeError(f"checkout directory must be named {name}")
        desired[name] = {"package": str(root), "options": spec["options"]}
    return config["enabled"], desired


def check_source(home: Path, name: str, root: Path, version: str | None = None) -> None:
    relative = root.relative_to(home)
    if not root.is_dir():
        raise RuntimeError(f"local Host TUI package or checkout missing: {name}")
    package = read_object(check_chain(home, str(relative / "package.json")))
    exports = package.get("exports")
    entry = exports.get("./tui") if isinstance(exports, dict) else None
    if isinstance(entry, dict):
        entry = entry.get("default")
    if (package.get("name") != f"@yohi/{name}" or entry != ENTRIES[name]
            or (version is not None and package.get("version") != version)):
        raise RuntimeError(f"unexpected local package, version or native TUI export: {name}")
    required = [ENTRIES[name]]
    if name == HERDR:
        required.append("./dist/passive-launcher.js")
    for item in required:
        target = check_chain(home, str(relative / item))
        if not target.is_file():
            raise RuntimeError(f"local Host TUI artifact missing: {name}/{item}")


def check_release(home: Path, prefix: Path, pin: dict) -> None:
    archive = check_chain(home, str((prefix / "release.tgz").relative_to(home)))
    if (not archive.is_file() or archive.stat().st_size > MAX_RELEASE_BYTES
            or hashlib.sha256(archive.read_bytes()).hexdigest() != pin["sha256"]):
        raise RuntimeError("Herdr release archive missing or SHA-256 mismatch")
    check_source(home, HERDR, release_package(prefix), pin["version"])


def load_manifest() -> dict:
    contract = runpy.run_path(str(REPO / "_scripts/generate-config.py"))
    return contract["load_manifest"](REPO / "apm.yml")


def install_release(home: Path, manifest: dict | None = None) -> str:
    """Explicit acquisition only; never run npm from check/sync."""
    validate_host_paths(home)
    if manifest is None:
        manifest = load_manifest()
    selected = selection(manifest, home)
    if selected is None or not selected[0]:
        return "SKIPPED: Host TUI selection absent or disabled"
    pin = release_pin(manifest)
    prefix = release_prefix(home, pin)
    if prefix.exists():
        check_release(home, prefix, pin)
        return "UNCHANGED: Herdr release already provisioned"
    prefix.parent.mkdir(parents=True, exist_ok=True)
    version = pin["version"]
    url = (f"https://github.com/yohi/{HERDR}/releases/download/v{version}/"
           f"yohi-{HERDR}-{version}.tgz")
    with tempfile.TemporaryDirectory(prefix=".herdr-stage-", dir=prefix.parent) as tmp:
        stage = Path(tmp)
        archive = stage / "release.tgz"
        with urlopen(url, timeout=60) as response:
            data = response.read(MAX_RELEASE_BYTES + 1)
        if len(data) > MAX_RELEASE_BYTES or hashlib.sha256(data).hexdigest() != pin["sha256"]:
            raise RuntimeError("downloaded Herdr release SHA-256 mismatch")
        archive.write_bytes(data)
        (stage / "package.json").write_text('{"private":true}\n', encoding="utf-8")
        try:
            subprocess.run(
                ["npm", "install", "--ignore-scripts", "--no-audit", "--no-fund",
                 "--save-exact", "--", "./release.tgz"],
                cwd=stage, check=True,
            )
        except subprocess.CalledProcessError as exc:
            raise RuntimeError("Herdr release npm install failed") from exc
        check_release(home, stage, pin)
        if release_prefix(home, pin).exists():
            raise RuntimeError("Herdr release prefix appeared during install")
        stage.rename(prefix)
    return f"INSTALLED: Herdr release {version}"


def merge_plugins(current: dict, enabled: bool, desired: dict, home: Path) -> dict:
    """Manage exact selected paths and the prior SSOT Herdr checkout only."""
    plugins = current.get("plugins", [])
    if not isinstance(plugins, list):
        raise RuntimeError("Host TUI plugins must be an array")
    by_path = {item["package"]: item for item in desired.values()}
    legacy = str(home / LEGACY_HERDR)
    seen = set()
    result = []
    for item in plugins:
        package = item if isinstance(item, str) else item.get("package") if isinstance(item, dict) else None
        if not isinstance(package, str) or not package:
            raise RuntimeError("invalid Host TUI plugin declaration")
        if package == legacy:
            package = desired[HERDR]["package"]
        if package not in by_path:
            # Refuse obvious alternative registrations of these packages, rather
            # than silently loading them twice or replacing an unmanaged entry.
            segments = package.rstrip("/").split("/")
            if any(segment == name or segment.startswith(name + "@")
                   for segment in segments for name in ENTRIES):
                raise RuntimeError("conflicting Host TUI plugin reference; reconcile it explicitly")
            result.append(item)
            continue
        if package in seen:
            raise RuntimeError("duplicate managed Host TUI plugin reference")
        seen.add(package)
        if not enabled:
            continue
        previous = item if isinstance(item, dict) else {}
        options = previous.get("options", {})
        if not isinstance(options, dict):
            raise RuntimeError("managed Host TUI options must be an object")
        result.append({**previous, "package": package,
                       "options": {**options, **by_path[package]["options"]}})
    if enabled:
        result.extend(item for package, item in by_path.items() if package not in seen)
    if result == plugins:
        return current
    return {**current, "plugins": result}


def sync(home: Path, *, write: bool = False, optional: bool = False,
         manifest: dict | None = None) -> str:
    validate_host_paths(home)
    if manifest is None:
        manifest = load_manifest()
    selected = selection(manifest, home)
    if selected is None:
        return "SKIPPED: Host TUI selection absent"
    enabled, desired = selected
    directory = config_directory(home)
    path = check_chain(directory, "cli.json") if directory.exists() else directory / "cli.json"
    current = read_object(path) if path.exists() else {}
    merged = merge_plugins(current, enabled, desired, home)
    if enabled:
        pin = release_pin(manifest)
        prefix = release_prefix(home, pin)
        compact = Path(desired["opencode-tui-compact"]["package"])
        if optional and not prefix.exists() and not compact.exists():
            existing = current.get("plugins", [])
            managed = {item["package"] for item in desired.values()} | {str(home / LEGACY_HERDR)}
            if not any((item if isinstance(item, str) else item.get("package"))
                       in managed for item in existing):
                return "SKIPPED: Host TUI packages not provisioned"
        if not prefix.exists():
            raise RuntimeError("Herdr release missing; run make install-host-tui")
        check_release(home, prefix, pin)
        check_source(home, "opencode-tui-compact", compact)
    if merged == current:
        return "UNCHANGED: Host TUI cli.json"
    if not write:
        return "CHECK_PASS: Host TUI cli.json can be reconciled"
    if not path.parent.is_dir():
        raise RuntimeError("Host V2 config directory missing; install Host V2 first")
    payload = json.dumps(merged, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    fd, temporary = tempfile.mkstemp(prefix=".host-tui-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        # Recheck destination and source state before atomic replacement.
        if config_directory(home) != directory:
            raise RuntimeError("Host TUI config root changed during sync")
        checked = check_chain(directory, "cli.json")
        latest = read_object(checked) if checked.exists() else {}
        if latest != current:
            raise RuntimeError("Host TUI cli.json changed during sync")
        os.replace(temporary, checked)
    finally:
        if os.path.lexists(temporary):
            os.unlink(temporary)
    return "APPLIED: Host TUI cli.json (restart TUI to load)"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--check", action="store_true")
    actions.add_argument("--apply", action="store_true")
    actions.add_argument("--install", action="store_true")
    args = parser.parse_args()
    home = Path(os.environ.get("HOME", ""))
    validate_host_paths(home)
    if args.check:
        print(sync(home))
    else:
        with apply_lock(home):
            print(install_release(home) if args.install else sync(home, write=True))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, ValueError, OSError, TypeError) as exc:
        print(f"HOST_TUI_STOP: {exc}", file=sys.stderr)
        sys.exit(1)
