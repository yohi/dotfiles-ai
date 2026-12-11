"""Read-only runtime profile plan and staged candidate validation (Issue #204).

No APM commands, credential resolution, live config writes, or service changes.
A candidate is not a deployment receipt or proof of a successful APM replay.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import runpy
import shlex
import sys
import tomllib
from pathlib import Path
from typing import Any

import yaml

from profile_resolver import PROFILE_ENV, ProfileError, project_mcp, resolve_profile, select_profile

ROOT = Path(__file__).resolve().parents[1]
TARGETS = {
    "opencode": Path("opencode.json"),
    "codex": Path(".codex/config.toml"),
    "antigravity": Path(".agents/mcp_config.json"),
}
# The pinned Antigravity replay omits these environment-dependent MCPs.
ANTIGRAVITY_EXCLUSIONS = frozenset({"nexus", "chronos-graph"})
MAX_LOCK = 16 * 1024 * 1024
MAX_CONFIG = 2 * 1024 * 1024


def read_regular(root: Path, relative: Path, limit: int) -> bytes:
    """Refuse symlink components and bound the file read."""
    if not root.is_dir() or root.is_symlink() or relative.is_absolute() or ".." in relative.parts:
        raise ProfileError("unsafe candidate root or path")
    path = root
    for part in relative.parts:
        path = path / part
        if path.is_symlink():
            raise ProfileError("candidate path contains a symlink")
    if not path.is_file() or path.stat().st_size > limit:
        raise ProfileError("candidate file absent or exceeds size limit")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ProfileError("candidate file exceeds size limit")
    return data


def read_profile_value(root: Path) -> str | None:
    """Read only the literal profile assignment; never evaluate .env as shell.

    Supported forms: NAME=personal, NAME="work", export NAME=work, with
    optional whitespace and inline comments. Other lines are not interpreted.
    """
    path = root / ".env"
    if not path.exists() and not path.is_symlink():
        return None
    text = read_regular(root, Path(".env"), MAX_CONFIG).decode("utf-8")
    value = None
    prefix = re.compile(r"^\s*(?:export\s+)?" + PROFILE_ENV + r"(?=\s|=|$)")
    assignment = re.compile(r"^\s*(?:export\s+)?" + PROFILE_ENV + r"\s*=\s*(.*)$")
    for line in text.splitlines():
        if not prefix.match(line):
            continue
        match = assignment.fullmatch(line)
        if match is None or value is not None:
            raise ProfileError("invalid or duplicate runtime profile declaration")
        try:
            tokens = shlex.split(match.group(1), comments=True, posix=True)
        except ValueError as exc:
            raise ProfileError("invalid runtime profile declaration") from exc
        if len(tokens) != 1 or tokens[0] not in {"personal", "work"}:
            raise ProfileError("runtime profile must be a literal personal or work")
        value = tokens[0]
    return value


def lock_inventory(lock: dict[str, Any], manifest: dict[str, Any]) -> dict[str, frozenset[str]]:
    """Require the pinned target inventory; never derive it from candidate rows."""
    try:
        raw = manifest["dependencies"]["mcp"]
        catalog = frozenset(x if isinstance(x, str) else x["name"] for x in raw)
        targets = lock["mcp_target_servers"]
        locked = lock["mcp_servers"]
    except (KeyError, TypeError) as exc:
        raise ProfileError("missing locked MCP inventory") from exc
    if (
        not isinstance(locked, list)
        or any(not isinstance(x, str) for x in locked)
        or len(locked) != len(catalog)
        or set(locked) != catalog
        or not isinstance(targets, dict)
    ):
        raise ProfileError("manifest and lock MCP inventories differ")
    result = {}
    for target in TARGETS:
        rows = targets.get(target)
        if not isinstance(rows, list) or any(not isinstance(x, str) for x in rows):
            raise ProfileError("invalid locked target inventory")
        ids = frozenset(rows)
        expected = catalog - ANTIGRAVITY_EXCLUSIONS if target == "antigravity" else catalog
        if len(ids) != len(rows) or ids != expected:
            raise ProfileError("unexpected locked target inventory; explicit contract change required")
        result[target] = ids
    return result


def candidate_servers(
    root: Path, target: str, profile: Any, inventory: frozenset[str],
) -> dict[str, dict[str, Any]]:
    """Parse only a target-native candidate; reject unmanaged or missing rows."""
    data = read_regular(root, TARGETS[target], MAX_CONFIG)
    try:
        if target == "codex":
            config = tomllib.loads(data.decode("utf-8"))
            rows = config.get("mcp_servers")
        else:
            config = json.loads(data)
            rows = config["mcp"]["servers"] if target == "opencode" else config["mcpServers"]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ProfileError("invalid target candidate format") from exc
    if not isinstance(rows, dict):
        raise ProfileError("target candidate has no MCP mapping")
    for row in rows.values():
        if not isinstance(row, dict):
            raise ProfileError("invalid target MCP row")
        if target == "opencode" and row.get("type") not in {"local", "remote"}:
            raise ProfileError("invalid OpenCode MCP transport")
        if target != "opencode" and "enabled" in row and row["enabled"] is not True:
            raise ProfileError("target candidate has an inactive or invalid enabled flag")
    return project_mcp(rows, profile, inventory, native_disabled=target == "opencode")


def run(root: Path, stage: Path | None, target: str | None) -> dict[str, Any]:
    contract = runpy.run_path(str(ROOT / "_scripts/generate-config.py"))
    manifest = contract["load_manifest"](root / "apm.yml")
    name = select_profile(os.environ, read_profile_value(root))
    profile = resolve_profile(manifest, name)
    lock_bytes = read_regular(root, Path("apm.lock.yaml"), MAX_LOCK)
    lock = yaml.safe_load(lock_bytes)
    if not isinstance(lock, dict):
        raise ProfileError("invalid APM lock")
    inventories = lock_inventory(lock, manifest)
    host = contract["render_profile_host_config"](manifest, name)
    report: dict[str, Any] = {
        "status": "PLAN_ONLY",
        "profile": name,
        "default_model": host["model"],
        "providers": sorted(profile.providers),
        "model_individual_control": profile.individual_control,
        "disabled_models": sorted(profile.disabled_models),
        "targets": {
            key: {
                "enabled": sorted(ids & profile.mcp),
                "disabled": sorted(ids - profile.mcp),
                "excluded_by_target": sorted(profile.mcp - ids),
            }
            for key, ids in inventories.items()
        },
        "claude_user_scope": "NOT_VALIDATED",
        "lock_sha256": hashlib.sha256(lock_bytes).hexdigest(),
        "deployed": False,
    }
    if stage is not None and target is not None:
        if read_regular(stage, Path("apm.lock.yaml"), MAX_LOCK) != lock_bytes:
            raise ProfileError("candidate lock differs from the shared lock")
        rows = candidate_servers(stage, target, profile, inventories[target])
        active = {key for key, row in rows.items() if not row.get("disabled", False)}
        if active != inventories[target] & profile.mcp:
            raise ProfileError("projected active MCP inventory differs from plan")
        if target == "opencode":
            candidate = {**host, "mcp": {"servers": rows}}
            contract["validate_config"](candidate)
        report["status"] = "CANDIDATE_CHECKED"
        report["candidate_target"] = target
        # Report only IDs and counts, never connection definitions or secrets.
        report["candidate_active_count"] = len(active)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", type=Path, help="existing isolated APM candidate root")
    parser.add_argument("--target", choices=tuple(TARGETS))
    args = parser.parse_args()
    if (args.stage is None) != (args.target is None):
        parser.error("--stage and --target must be used together")
    try:
        report = run(ROOT, args.stage, args.target)
    except (RuntimeError, ValueError, OSError, yaml.YAMLError, KeyError, TypeError):
        # A parser or renderer error may include configuration values.
        print("PROFILE_STOP: invalid profile, inventory or candidate; no files changed", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
