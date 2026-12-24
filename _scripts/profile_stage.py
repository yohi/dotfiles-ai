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
import shutil
import stat
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Any

import yaml

from profile_resolver import (
    PROFILE_ENV, ProfileError, native_mcp_identity, project_mcp, resolve_profile, select_profile,
)

from justice_profile import MAX_JUSTICE, SOURCE as JUSTICE_SOURCE, render_justice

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


def _validate_candidate_paths(root: Path, relative: Path) -> None:
    if (root.anchor != "/" or ".." in root.parts or relative.is_absolute()
            or not relative.parts or ".." in relative.parts):
        raise ProfileError("unsafe candidate root or path")


def _open_candidate_parent(root: Path, relative: Path) -> int:
    """Validate at the descriptor boundary and open only single directory names."""
    # The explicit candidate root is caller-selected, but no input may escape
    # it through a relative path, or redirect the walk through a symlink.
    _validate_candidate_paths(root, relative)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for component in (*root.parts[1:], *relative.parts[:-1]):
            name = os.path.basename(component)
            if (name != component or name in {"", ".", ".."} or "\x00" in name):
                raise ProfileError("unsafe candidate directory component")
            child = os.open(name, flags, dir_fd=fd)
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    return fd


def read_regular(root: Path, relative: Path, limit: int) -> bytes:
    """Descriptor-relative, bounded regular-file read without symlink races."""
    _validate_candidate_paths(root, relative)
    if limit < 0:
        raise ProfileError("unsafe candidate size limit")
    name = os.path.basename(relative.name)
    if name != relative.name or name in {"", ".", ".."} or "\x00" in name:
        raise ProfileError("unsafe candidate file name")
    try:
        parent = _open_candidate_parent(root, relative)
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                         dir_fd=parent)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                    raise ProfileError("candidate file absent or exceeds size limit")
                data = stream.read(limit + 1)
        finally:
            os.close(parent)
    except OSError as exc:
        raise ProfileError("candidate path is missing, unreadable or unsafe") from exc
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
        if rows is None and target == "antigravity":
            rows = sorted(catalog - ANTIGRAVITY_EXCLUSIONS)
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
    projected: dict[str, dict[str, Any]] = project_mcp(
        rows, profile, inventory, native_disabled=target == "opencode", target=target,
    )
    return projected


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
    justice = render_justice(read_regular(root, Path(JUSTICE_SOURCE), MAX_JUSTICE), profile, host)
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
        "justice_sha256": hashlib.sha256(justice).hexdigest(),
        "deployed": False,
    }
    if stage is not None and target is not None:
        if read_regular(stage, Path("apm.lock.yaml"), MAX_LOCK) != lock_bytes:
            raise ProfileError("candidate lock differs from the shared lock")
        rows = candidate_servers(stage, target, profile, inventories[target])
        # Every target must contain exactly the admitted rows, not merely
        # the expected active subset. Compare logical IDs, not registry basenames.
        expected_active = inventories[target] & profile.mcp
        active = set(native_mcp_identity(set(rows), expected_active, target=target).values())
        if active != expected_active or any(row.get("disabled", False) for row in rows.values()):
            raise ProfileError("projected active MCP inventory differs from plan")
        if target == "opencode":
            candidate = {**host, "mcp": {"servers": rows}}
            contract["validate_config"](candidate)
        report["status"] = "CANDIDATE_CHECKED"
        report["candidate_target"] = target
        # Report only IDs and counts, never connection definitions or secrets.
        report["candidate_active_count"] = len(active)
    return report


def replay_host(*, all_clients: bool = False) -> dict[str, Any]:
    """Run the existing Host stage builder in a disposable directory only."""
    planned = run(ROOT, None, None)
    contract = runpy.run_path(str(ROOT / "_scripts/generate-config.py"))
    apm = contract["_load_sync_apm"]()
    command = shutil.which(os.environ.get("HOST_V2_APM_BIN", "apm"))
    expected_version = apm.expected_apm_version()
    if command is None:
        raise ProfileError(f"APM {expected_version} executable not found; run make install-apm")
    if apm.apm_version(command) != expected_version:
        raise ProfileError(f"APM version differs from pin {expected_version}; run make update-apm")
    _, manifest_text, _ = apm.prepare_apm_manifest(complete_locked_sources=True)
    with tempfile.TemporaryDirectory(prefix="dotfiles-ai-profile-stage-") as directory:
        stage = Path(directory)
        apm.stage_apm_source(stage, manifest_text)
        (stage / ".opencode").mkdir()
        (stage / apm.OPENCODE_JSON_FILE).write_text(
            '{"mcp":{"servers":{}}}\n', encoding="utf-8",
        )
        from profile_clients import replay_project_stage

        # All-client MCP candidate smoke needs no separate compile; actual
        # deployment and the explicit Host-only smoke still compile.
        replay_project_stage(stage, command, with_codex=all_clients, compile_host=not all_clients)
        apm.normalize_host_v2_stage(stage)
        checked = run(ROOT, stage, "opencode")
        if any(checked[key] != planned[key] for key in planned
               if key != "status"):
            raise ProfileError("profile or locked inventory changed during replay")
        checked["status"] = "FROZEN_HOST_CANDIDATE_CHECKED"
        checked["apm_replay"] = True
        if all_clients:
            from profile_clients import replay_client_candidates

            checked["client_mcp_counts"] = replay_client_candidates(stage, planned["profile"], command)
            checked["status"] = "FROZEN_ALL_CLIENT_CANDIDATES_CHECKED"
        return checked


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    replay = parser.add_mutually_exclusive_group()
    replay.add_argument("--replay-host", action="store_true", help="run an isolated frozen Host stage")
    replay.add_argument("--replay-clients", action="store_true", help="run all isolated native MCP stages")
    parser.add_argument("--stage", type=Path, help="existing isolated APM candidate root")
    parser.add_argument("--target", choices=tuple(TARGETS))
    args = parser.parse_args()
    if (args.stage is None) != (args.target is None):
        parser.error("--stage and --target must be used together")
    if (args.replay_host or args.replay_clients) and args.stage is not None:
        parser.error("replay cannot be combined with --stage")
    try:
        report = (replay_host(all_clients=args.replay_clients)
                  if args.replay_host or args.replay_clients else run(ROOT, args.stage, args.target))
    except ProfileError as exc:
        print(f"PROFILE_STOP: {exc}", file=sys.stderr)
        return 1
    except Exception:  # CLI boundary: never emit raw parser/credential-bearing errors.
        # A parser or renderer error may include configuration values.
        print("PROFILE_STOP: invalid profile, inventory or candidate; no files changed", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
