#!/usr/bin/env python3
"""Reconcile the two explicitly selected Host V2 TUI plugins in cli.json."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile

from path_safety import check_chain, validate_host_paths

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "_scripts"))
from v3_apply_lock import apply_lock

SECTION = "x-host-v2-tui-plugins"
CONFIG = ".config/opencode-v2/opencode/cli.json"
# The published Herdr 2.0.0 lacks this entry; use the built local checkout.
# Compact is private and its TUI export is source-only.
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
        if not isinstance(spec, dict) or set(spec) != {"checkout", "options"}:
            raise RuntimeError(f"invalid Host TUI declaration: {name}")
        relative = spec["checkout"]
        if (not isinstance(relative, str) or not relative
                or any(part in ("", ".", "..") for part in relative.split("/"))
                or Path(relative).is_absolute() or "\\" in relative
                or any(ord(ch) < 32 for ch in relative)
                or not isinstance(spec["options"], dict)
                or any(not isinstance(key, str) for key in spec["options"])):
            raise RuntimeError(f"invalid Host TUI checkout/options: {name}")
        # JSON serialization is checked before touching the destination.
        json.dumps(spec["options"], allow_nan=False)
        root = check_chain(home, relative)
        if root.name != name:
            raise RuntimeError(f"checkout directory must be named {name}")
        desired[name] = {"package": str(root), "options": spec["options"]}
    return config["enabled"], desired


def check_source(home: Path, name: str, root: Path) -> None:
    relative = root.relative_to(home)
    if not root.is_dir():
        raise RuntimeError(f"local Host TUI checkout missing: {name}")
    package = read_object(check_chain(home, str(relative / "package.json")))
    exports = package.get("exports")
    entry = exports.get("./tui") if isinstance(exports, dict) else None
    if isinstance(entry, dict):
        entry = entry.get("default")
    if package.get("name") != f"@yohi/{name}" or entry != ENTRIES[name]:
        raise RuntimeError(f"unexpected local package or missing native TUI export: {name}")
    required = [ENTRIES[name]]
    if name == "herdr-opencode-child-panes":
        required.append("./dist/passive-launcher.js")
    for item in required:
        target = check_chain(home, str(relative / item))
        if not target.is_file():
            raise RuntimeError(f"local Host TUI artifact missing: {name}/{item}")


def merge_plugins(current: dict, enabled: bool, desired: dict) -> dict:
    """Manage only the exact declared checkout paths, preserving other entries."""
    plugins = current.get("plugins", [])
    if not isinstance(plugins, list):
        raise RuntimeError("Host TUI plugins must be an array")
    by_path = {item["package"]: item for item in desired.values()}
    seen = set()
    result = []
    for item in plugins:
        package = item if isinstance(item, str) else item.get("package") if isinstance(item, dict) else None
        if not isinstance(package, str) or not package:
            raise RuntimeError("invalid Host TUI plugin declaration")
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
        contract = runpy.run_path(str(REPO / "_scripts/generate-config.py"))
        manifest = contract["load_manifest"](REPO / "apm.yml")
    selected = selection(manifest, home)
    if selected is None:
        return "SKIPPED: Host TUI selection absent"
    enabled, desired = selected
    path = check_chain(home, CONFIG)
    current = read_object(path) if path.exists() else {}
    merged = merge_plugins(current, enabled, desired)
    if enabled:
        roots = {name: Path(item["package"]) for name, item in desired.items()}
        if optional and all(not root.exists() for root in roots.values()):
            existing = current.get("plugins", [])
            if not any((item if isinstance(item, str) else item.get("package"))
                       in {str(root) for root in roots.values()} for item in existing):
                return "SKIPPED: local Host TUI checkouts not provisioned"
        for name, root in roots.items():
            check_source(home, name, root)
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
        checked = check_chain(home, CONFIG)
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
    args = parser.parse_args()
    home = Path(os.environ.get("HOME", ""))
    validate_host_paths(home)
    if args.check:
        print(sync(home))
    else:
        with apply_lock(home):
            print(sync(home, write=True))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, ValueError, OSError, TypeError) as exc:
        print(f"HOST_TUI_STOP: {exc}", file=sys.stderr)
        sys.exit(1)
