"""Profile-native MCP publication for Codex and configured Claude/Antigravity.

The full APM output remains in an isolated stage. Only the selected managed
table is published; unrelated top-level settings stay intact. Unknown or
changed MCP rows are refused, not deleted. A private journal makes an
interrupted per-client write retryable without adopting foreign rows.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import toml
import yaml

from apm_runtime import isolated_apm_env
from profile_process import ProcessResult, run_bounded
from profile_resolver import ProfileError, RuntimeProfile, native_mcp_identity, project_mcp, resolve_profile
from profile_stage import MAX_LOCK, lock_inventory, read_regular

ROOT = Path(__file__).resolve().parents[1]
APM_PROCESS_TIMEOUT = 20 * 60
MAX_CLIENT = 16 * 1024 * 1024
APM_MANIFEST = "apm.yml"
APM_LOCK = "apm.lock.yaml"
CONFIG_GENERATOR = "_scripts/generate-config.py"
CODEX_CONFIG = ".codex/config.toml"
CLAUDE_CONFIG = ".claude.json"
CLAUDE_TARGET = "claude"
REGISTRY_DECLARATION = "com.atlassian/atlassian-mcp-server"
CLIENT_KEYS = {"codex": "mcp_servers", "claude": "mcpServers", "antigravity": "mcpServers"}


@dataclass(frozen=True)
class ClientPlan:
    target: str
    path: Path
    link: Path | None
    receipt: Path
    before: bytes | None
    after: bytes
    before_hash: str
    after_hash: str
    count: int


def _hash(rows: dict) -> str:
    return hashlib.sha256(json.dumps(rows, sort_keys=True, ensure_ascii=False,
                                     allow_nan=False).encode()).hexdigest()


def _safe_path(root: Path, relative: str, *, leaf_link: bool = False) -> Path:
    path = root
    if not root.is_absolute() or root.is_symlink() or not root.is_dir():
        raise ProfileError("invalid client root")
    parts = Path(relative).parts
    if Path(relative).is_absolute() or ".." in parts:
        raise ProfileError("invalid client path")
    for i, part in enumerate(parts):
        path = path / part
        leaf = i == len(parts) - 1
        if path.is_symlink() and not (leaf and leaf_link):
            raise ProfileError("unsafe client path")
        if not leaf and path.exists() and not path.is_dir():
            raise ProfileError("unsafe client parent")
    return path


def _read(path: Path) -> bytes | None:
    if path.is_symlink():
        raise ProfileError("refusing symlinked client file")
    if not path.exists():
        return None
    info = path.stat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_nlink != 1 or info.st_size > MAX_CLIENT):
        raise ProfileError("unsafe client file")
    return path.read_bytes()


def _unique_pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in items:
        if key in result:
            raise ProfileError("duplicate client JSON key")
        result[key] = value
    return result


def _parse(target: str, data: bytes | None) -> dict:
    if data is None:
        return {}
    value = (tomllib.loads(data.decode("utf-8")) if target == "codex"
             else json.loads(data, object_pairs_hook=_unique_pairs))
    if not isinstance(value, dict):
        raise ProfileError("client config must be an object")
    return dict(value)


def _rows(target: str, config: dict) -> dict[str, dict[str, Any]]:
    value = config.get(CLIENT_KEYS[target], {})
    if not isinstance(value, dict) or any(
        not isinstance(key, str) or not isinstance(row, dict)
        for key, row in value.items()
    ):
        raise ProfileError("invalid native MCP table")
    return dict(value)


def _serialize(target: str, config: dict) -> bytes:
    if target == "codex":
        data = toml.dumps(config).encode("utf-8")
    else:
        data = (json.dumps(config, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if _parse(target, data) != config:
        raise ProfileError("native serialization failed semantic round trip")
    return data


def _atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".profile-native-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)


def _receipt_data(path: Path, target: str, destination: Path) -> dict | None:
    raw = _read(path)
    if raw is None:
        return None
    if stat.S_IMODE(path.stat().st_mode) != 0o600:
        raise ProfileError("unsafe client ownership receipt mode")
    value = _parse("claude", raw)
    if (set(value) != {"target", "path", "status", "before", "after"}
            or value["target"] != target or value["path"] != str(destination)
            or value["status"] not in {"pending", "active"}
            or any(not isinstance(value[key], str) or len(value[key]) != 64
                   for key in ("before", "after"))):
        raise ProfileError("invalid client ownership receipt")
    return value


def plan_client(
    target: str, path: Path, link: Path | None, receipt: Path,
    full_rows: dict[str, dict[str, Any]], selected: dict[str, dict[str, Any]],
) -> ClientPlan:
    if link is not None and (link.exists() or link.is_symlink()):
        if not link.is_symlink() or os.readlink(link) != str(path):
            raise ProfileError(f"{target}: existing global config must use the canonical link")
    before = _read(path)
    current = _parse(target, before)
    rows = _rows(target, current)
    old_hash = _hash(rows)
    prior = _receipt_data(receipt, target, path)
    if prior is None:
        # Adopt only an empty table or the exact current APM-native table.
        # A name alone is not proof of ownership (including registry MCPs).
        if rows and rows != full_rows:
            raise ProfileError(f"{target}: existing MCP table needs owner reconciliation")
    else:
        accepted = {prior["after"]}
        if prior["status"] == "pending":
            accepted.add(prior["before"])
        if old_hash not in accepted:
            raise ProfileError(f"{target}: existing MCP table changed outside profile writer")
    merged = {**current, CLIENT_KEYS[target]: selected}
    after = _serialize(target, merged)
    return ClientPlan(target, path, link, receipt, before, after, old_hash,
                      _hash(selected), len(selected))


def publish_client(plan: ClientPlan) -> None:
    """Compare-before-write, durable pending journal, and atomic replacement."""
    progress(f"{plan.target}: publish", "START")
    try:
        _publish_verified(plan)
    except ProfileError:
        progress(f"{plan.target}: publish", "FAIL")
        raise
    progress(f"{plan.target}: publish", "PASS")


def _publish_verified(plan: ClientPlan) -> None:
    if _read(plan.path) != plan.before:
        raise ProfileError(f"{plan.target}: configuration changed after preparation")
    if plan.link is not None and (plan.link.exists() or plan.link.is_symlink()):
        if not plan.link.is_symlink() or os.readlink(plan.link) != str(plan.path):
            raise ProfileError(f"{plan.target}: global config link changed")
    journal = {
        "target": plan.target, "path": str(plan.path), "status": "pending",
        "before": plan.before_hash, "after": plan.after_hash,
    }
    _atomic(plan.receipt, _serialize("claude", journal))
    if plan.before != plan.after:
        _atomic(plan.path, plan.after)
    if plan.link is not None and not plan.link.is_symlink():
        plan.link.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(plan.path, plan.link)
    if _read(plan.path) != plan.after:
        raise ProfileError(f"{plan.target}: native publication verification failed")
    _atomic(plan.receipt, _serialize("claude", {**journal, "status": "active"}))


def _copy_instructions(source: Path, destination: Path) -> None:
    instructions = source / ".apm/instructions"
    if not instructions.exists() and not instructions.is_symlink():
        return
    if instructions.is_symlink() or not instructions.is_dir():
        raise ProfileError("unsafe staged instruction directory")
    target = destination / ".apm/instructions"
    target.mkdir(parents=True, exist_ok=True)
    entries = list(instructions.iterdir())
    if len(entries) > 64:
        raise ProfileError("too many staged instruction files")
    for item in entries:
        if (item.is_symlink() or not item.is_file()
                or not item.name.endswith(".instructions.md")
                or item.stat().st_size > 256 * 1024):
            raise ProfileError("unsafe staged instruction file")
        shutil.copyfile(item, target / item.name)


def _copy_stage(source: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    for filename in (APM_MANIFEST, APM_LOCK, ".gitignore"):
        shutil.copyfile(source / filename, destination / filename)
    _copy_instructions(source, destination)
    modules = source / "apm_modules"
    if modules.is_symlink() or not modules.is_dir():
        raise ProfileError("isolated client replay lacks Host APM modules")
    # Do not dereference links that escape the already-created Host stage.
    for item in modules.rglob("*"):
        if item.is_symlink() and not item.resolve().is_relative_to(modules.resolve()):
            raise ProfileError("APM package link escapes the staged modules")
    shutil.copytree(modules, destination / "apm_modules", symlinks=False)


# Classify only known upstream error phrases. Never forward captured APM
# output: registry diagnostics can contain environment values or credentials.
_REPLAY_FAILURE_REASONS = (
    ("ownership is not recorded in apm.lock.yaml", "UNRECORDED_TARGET_OWNERSHIP"),
    ("local dependency content does not match", "LOCAL_CONTENT_MISMATCH"),
    ("dependency selections differ", "DEPENDENCY_SELECTION_MISMATCH"),
    ("package manifest not found", "LOCKED_PACKAGE_MANIFEST_MISSING"),
    ("cannot locate package manifest", "LOCKED_PACKAGE_MANIFEST_MISSING"),
    ("cannot parse package manifest", "LOCKED_PACKAGE_MANIFEST_INVALID"),
    ("cannot resolve local package", "LOCKED_LOCAL_PACKAGE_UNRESOLVED"),
    ("cannot reproduce its locked config", "LOCKED_MCP_SOURCE_MISSING"),
    ("config differs from apm.lock.yaml", "LOCKED_MCP_CONFIG_MISMATCH"),
    ("no longer declared in apm.yml", "LOCKED_MCP_DECLARATION_MISSING"),
    ("out of sync with apm.yml", "MANIFEST_LOCK_MISMATCH"),
    ("no longer declares target", "TARGET_DECLARATION_MISMATCH"),
    ("requires apm.lock.yaml", "LOCKFILE_MISSING"),
    ("does not record", "UNRECORDED_DEPLOYMENT"),
    ("policy refuses", "POLICY_REFUSAL"),
    ("authentication failed", "AUTHENTICATION_FAILED"),
    ("could not resolve host", "NETWORK_RESOLUTION_FAILED"),
)


def replay_failure_reason(result: ProcessResult | subprocess.CompletedProcess) -> str:
    """Return a stable category, never a raw subprocess message."""
    output = (result.stdout + b"\n" + result.stderr).decode("utf-8", errors="replace").lower()
    return next((reason for phrase, reason in _REPLAY_FAILURE_REASONS if phrase in output),
                "UNCLASSIFIED_APM_FAILURE")


def progress(label: str, status: str, elapsed: float | None = None) -> None:
    """Only fixed stage names, statuses and durations; no raw APM output."""
    suffix = "" if elapsed is None else f" ({elapsed:.1f}s)"
    print(f"PROFILE_PROGRESS: {label} {status}{suffix}", file=sys.stderr, flush=True)


def run_replay_step(
    command: str, args: list[str], cwd: Path, label: str,
    *, env: dict[str, str] | None = None,
) -> None:
    started = time.monotonic()
    progress(label, "START")
    try:
        result = run_bounded([command, *args], cwd=cwd, env=env,
                             stdin=subprocess.DEVNULL, timeout=APM_PROCESS_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as exc:
        progress(label, "FAIL", time.monotonic() - started)
        raise ProfileError(f"{label}: APM execution failed") from exc
    progress(label, "PASS" if result.returncode == 0 else "FAIL", time.monotonic() - started)
    if result.returncode != 0:
        reason = "APM_TIMEOUT" if result.timed_out else replay_failure_reason(result)
        raise ProfileError(
            f"{label}: isolated frozen MCP replay failed "
            f"(exit={result.returncode}; reason={reason})"
        )


def replay_project_stage(stage: Path, command: str, *, with_codex: bool, compile_host: bool) -> None:
    """One complete project replay for the two locked primitive targets."""
    lock_bytes = read_regular(stage, Path(APM_LOCK), MAX_LOCK)
    targets = "opencode,codex" if with_codex else "opencode"
    if with_codex:
        native = stage / CODEX_CONFIG
        native.parent.mkdir(parents=True, exist_ok=True)
        native.write_text("[mcp_servers]\n", encoding="utf-8")
    with isolated_apm_env() as environment:
        run_replay_step(
            command, ["install", "--frozen", "--root", str(stage), "--target", targets],
            stage, f"{targets}: install", env=environment,
        )
        if compile_host:
            run_replay_step(
                command, ["compile", "--root", str(stage), "--target", "opencode"],
                stage, "opencode: compile", env=environment,
            )
    if read_regular(stage, Path(APM_LOCK), MAX_LOCK) != lock_bytes:
        raise ProfileError("shared project replay modified the common lock")


def _read_native_candidate(
    root: Path, native: Path, target: str, expected: frozenset[str],
) -> dict[str, dict[str, Any]]:
    # Read through the bounded, no-symlink stage reader as well as the
    # existing native file ownership check.
    raw = read_regular(root, native.relative_to(root), MAX_CLIENT)
    if _read(native) != raw:
        raise ProfileError(f"{target}: native candidate changed during validation")
    rows = _rows(target, _parse(target, raw))
    native_mcp_identity(set(rows), expected, target=target)
    if str(root) in json.dumps(rows, ensure_ascii=False):
        raise ProfileError(f"{target}: native MCP refers to a disposable stage")
    return rows


def _shared_codex_candidate(source: Path, expected: frozenset[str]) -> dict[str, dict[str, Any]]:
    return _read_native_candidate(source, source / CODEX_CONFIG, "codex", expected)


def _root_mcp_rows(declarations: list) -> dict:
    """Normalize declaration identities without changing their authored values."""
    rows = {}
    for item in declarations:
        row = {"name": item} if isinstance(item, str) else item
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            raise ProfileError("invalid root MCP declaration")
        if row["name"] in rows:
            raise ProfileError("duplicate root MCP declaration")
        rows[row["name"]] = row
    return rows


def _claude_scope_manifest(
    source: Path, lock_bytes: bytes, expected: frozenset[str],
) -> tuple[dict, dict]:
    """Derive a root-only MCP manifest from the already frozen project catalog."""
    if read_regular(source, Path(APM_LOCK), MAX_LOCK) != lock_bytes:
        raise ProfileError("Claude source lock changed")
    common = yaml.safe_load(lock_bytes)
    manifest = yaml.safe_load(read_regular(source, Path(APM_MANIFEST), MAX_CLIENT))
    if not isinstance(common, dict) or not isinstance(manifest, dict):
        raise ProfileError("invalid Claude source catalog")
    if common.get("mcp_config_provenance") or common.get("mcp_omissions"):
        raise ProfileError("Claude scope requires root-only admitted MCP declarations")
    declarations = manifest["dependencies"]["mcp"]
    configs = common.get("mcp_configs")
    if not isinstance(declarations, list) or not isinstance(configs, dict):
        raise ProfileError("invalid Claude MCP declaration catalog")
    rows = _root_mcp_rows(declarations)
    if set(rows) != expected or _hash(rows) != _hash(configs):
        raise ProfileError("Claude MCP declarations differ from verified project lock")
    scoped = {
        "name": "dotfiles-ai-claude-profile",
        "version": "1.0.0",
        "targets": [CLAUDE_TARGET],
        "dependencies": {"mcp": declarations},
    }
    if "executables" in manifest:
        scoped["executables"] = manifest["executables"]
    return scoped, common


def _check_claude_claims(scoped: dict, expected: frozenset[str]) -> None:
    """Require APM-generated ownership evidence for exactly the new user target."""
    if scoped.get("mcp_target_servers") != {CLAUDE_TARGET: sorted(expected)}:
        raise ProfileError("Claude scoped lock ownership differs from expected inventory")
    rows = scoped.get("deployments")
    if not isinstance(rows, list) or len(rows) != len(expected):
        raise ProfileError("Claude scoped lock lacks complete deployment evidence")
    claims = set()
    for row in rows:
        if (not isinstance(row, dict) or row.get("kind") != "uri"
                or row.get("target") != "mcp" or row.get("runtime") != CLAUDE_TARGET
                or row.get("scope") != "user" or row.get("owners") != ["."]
                or row.get("active_owner") != "."
                or not isinstance(row.get("value"), str)
                or not isinstance(row.get("content_hash"), str)
                or not re.fullmatch(r"sha256:[0-9a-f]{64}", row["content_hash"])):
            raise ProfileError("invalid Claude scoped MCP ownership evidence")
        claims.add(row["value"])
    if claims != expected:
        raise ProfileError("Claude scoped ownership claims differ from project inventory")


def _validate_claude_scope_lock(data: bytes, common: dict, expected: frozenset[str]) -> None:
    scoped = yaml.safe_load(data)
    if not isinstance(scoped, dict):
        raise ProfileError("invalid Claude scoped lock")
    if (scoped.get("apm_version") != common.get("apm_version")
            or scoped.get("dependencies") != []
            or scoped.get("mcp_servers") != sorted(expected)
            or scoped.get("mcp_config_provenance")
            or scoped.get("mcp_omissions")
            or scoped.get("manifest_targets") not in (None, [CLAUDE_TARGET])):
        raise ProfileError("Claude scoped lock changed the approved dependency contract")
    permitted = {
        "lockfile_version", "apm_version", "generated_at", "manifest_targets",
        "dependencies", "deployments", "mcp_servers", "mcp_configs",
        "mcp_target_servers", "mcp_config_provenance", "mcp_omissions",
    }
    if set(scoped) - permitted:
        raise ProfileError("Claude scoped lock contains unexpected state")
    if not isinstance(scoped.get("mcp_configs"), dict):
        raise ProfileError("Claude scoped lock lacks MCP declarations")
    if _hash(scoped["mcp_configs"]) != _hash(common["mcp_configs"]):
        raise ProfileError("Claude scoped lock changed the locked MCP declarations")
    _check_claude_claims(scoped, expected)


def _validate_claude_registry(
    source: Path, rows: dict[str, dict[str, Any]], expected: frozenset[str], common: dict,
) -> None:
    """Registry payloads are not pinned by the declarative lock: bind the URL
    to the same run's proven Codex native candidate, fail closed on new shapes.
    """
    registry = {
        name for name, config in common["mcp_configs"].items()
        if config.get("registry") is not False
    }
    if not registry:
        return
    if registry != {REGISTRY_DECLARATION}:
        raise ProfileError("unsupported Claude registry declaration inventory")
    codex = _shared_codex_candidate(source, expected)
    claude_keys = native_mcp_identity(set(rows), expected, target=CLAUDE_TARGET)
    codex_keys = native_mcp_identity(set(codex), expected, target="codex")
    left = next(rows[key] for key, name in claude_keys.items() if name in registry)
    right = next(codex[key] for key, name in codex_keys.items() if name in registry)
    if (left.get("type") != "http" or not isinstance(left.get("url"), str)
            or left["url"] != right.get("url")
            or left.get("headers") or right.get("http_headers")
            or right.get("env_http_headers") or right.get("bearer_token_env_var")
            or left.get("command") or right.get("command")):
        raise ProfileError("Claude registry render differs from verified project endpoint")


def _replay_claude_scope(
    source: Path, command: str, expected: frozenset[str], lock_bytes: bytes,
) -> dict[str, dict[str, Any]]:
    """Establish native user ownership through APM, then replay it frozen."""
    scoped, common = _claude_scope_manifest(source, lock_bytes, expected)
    with tempfile.TemporaryDirectory(prefix="profile-claude-") as directory:
        root = Path(directory)
        user = root / "home"
        metadata = user / ".apm"
        native = user / CLAUDE_CONFIG
        env = {**os.environ,
            "HOME": str(user), "APM_HOME": str(metadata), "CLAUDE_CONFIG_DIR": str(user),
            "XDG_CONFIG_HOME": str(user / ".config"),
            "XDG_DATA_HOME": str(user / ".local/share"),
            "XDG_STATE_HOME": str(user / ".local/state"),
            "XDG_CACHE_HOME": str(user / ".cache"),
            "CODEX_HOME": str(user / ".codex"), "COPILOT_HOME": str(user / ".copilot"),
        }
        _atomic(metadata / APM_MANIFEST, yaml.safe_dump(scoped, sort_keys=False).encode())
        args = ["--global", "--only", "mcp", "--target", CLAUDE_TARGET]
        # No APM package dependencies or existing user ownership are copied.
        # Only the verified root MCP declarations can generate a fresh lock.
        run_replay_step(command, ["install", "--no-frozen", *args], user,
                        "claude: scoped ownership", env=env)
        derived = read_regular(metadata, Path(APM_LOCK), MAX_LOCK)
        _validate_claude_scope_lock(derived, common, expected)
        first = _read_native_candidate(root, native, CLAUDE_TARGET, expected)
        _validate_claude_registry(source, first, expected, common)
        # Replay from a clean native file with the APM-generated user lock.
        # The discarded file is inside the disposable HOME, never the real HOME.
        native.unlink()
        run_replay_step(command, ["install", "--frozen", *args], user,
                        "claude: frozen replay", env=env)
        if read_regular(metadata, Path(APM_LOCK), MAX_LOCK) != derived:
            raise ProfileError("Claude frozen replay modified its scoped lock")
        result = _read_native_candidate(root, native, CLAUDE_TARGET, expected)
        if _hash(result) != _hash(first):
            raise ProfileError("Claude frozen replay changed the native MCP render")
        _validate_claude_registry(source, result, expected, common)
        if read_regular(source, Path(APM_LOCK), MAX_LOCK) != lock_bytes:
            raise ProfileError("Claude replay modified the common project lock")
        return result


def _replay_target(
    source: Path, target: str, command: str, expected: frozenset[str],
    lock_bytes: bytes,
) -> dict[str, dict[str, Any]]:
    if target == CLAUDE_TARGET:
        return _replay_claude_scope(source, command, expected, lock_bytes)
    if target not in {"codex", "antigravity"}:
        raise ProfileError("unsupported project replay target")
    with tempfile.TemporaryDirectory(prefix=f"profile-{target}-") as directory:
        root = Path(directory)
        started = time.monotonic()
        progress(f"{target}: stage", "START")
        metadata = root / "project"
        _copy_stage(source, metadata)
        subprocess.run(["git", "init", "-q"], cwd=metadata, check=True)
        # Antigravity has recorded MCP ownership but no primitive deployment.
        args = ["install", "--frozen"]
        if target == "antigravity":
            args.extend(["--only", "mcp"])
        args.extend(["--target", target, "--root", str(metadata)])
        relative = CODEX_CONFIG if target == "codex" else ".agents/mcp_config.json"
        native = metadata / relative
        native.parent.mkdir(parents=True, exist_ok=True)
        if target == "codex":
            native.write_text("[mcp_servers]\n", encoding="utf-8")
        progress(f"{target}: stage", "PASS", time.monotonic() - started)
        with isolated_apm_env() as environment:
            run_replay_step(
                command, args, metadata, f"{target}: install", env=environment,
            )
        if read_regular(metadata, Path(APM_LOCK), MAX_LOCK) != lock_bytes:
            raise ProfileError(f"{target}: isolated replay modified the common lock")
        return _read_native_candidate(root, native, target, expected)


# APM 1.0.1 writes no .agents/mcp_config.json for antigravity (neither install
# nor compile), so the Antigravity client is excluded from profile sync until an
# APM version or generator that produces it is adopted. Its existing global
# config and ownership receipt are left untouched.
UNSUPPORTED_CLIENT_TARGETS = frozenset({"antigravity"})


def configured_targets(home: Path) -> list[str]:
    result = ["codex"]
    if (home / ".claude").exists() or (home / CLAUDE_CONFIG).exists() or os.environ.get("CLAUDE_CONFIG_DIR"):
        result.append("claude")
    if "antigravity" not in UNSUPPORTED_CLIENT_TARGETS and (home / ".gemini/antigravity-cli").exists():
        result.append("antigravity")
    return result


def _destinations(home: Path, target: str) -> tuple[Path, Path | None]:
    if target == "codex":
        configured = os.environ.get("CODEX_HOME")
        if configured and Path(configured) != home / ".codex":
            raise ProfileError("noncanonical CODEX_HOME is not supported by managed profile sync")
        return (_safe_path(ROOT, CODEX_CONFIG),
                _safe_path(home, CODEX_CONFIG, leaf_link=True))
    if target == "antigravity":
        return (_safe_path(ROOT, ".agents/mcp_config.json"),
                _safe_path(home, ".gemini/antigravity-cli/mcp_config.json", leaf_link=True))
    directory = Path(os.environ.get("CLAUDE_CONFIG_DIR") or home)
    if not directory.is_absolute() or not directory.is_relative_to(home):
        raise ProfileError("Claude user config must be under the managed HOME")
    return (_safe_path(home, str((directory / CLAUDE_CONFIG).relative_to(home))), None)


def prepare_clients(source: Path, home: Path, name: str, command: str) -> list[ClientPlan]:
    """Generate and validate every configured candidate before the first live write."""
    import runpy

    contract = runpy.run_path(str(ROOT / CONFIG_GENERATOR))
    manifest = contract["load_manifest"](ROOT / APM_MANIFEST)
    profile: RuntimeProfile = resolve_profile(manifest, name)
    common = read_regular(ROOT, Path(APM_LOCK), MAX_LOCK)
    if read_regular(source, Path(APM_LOCK), MAX_LOCK) != common:
        raise ProfileError("Host stage lock differs from committed lock")
    lock = yaml.safe_load(common)
    inventories = lock_inventory(lock, manifest)
    # Claude's user-scope artifact is generated in isolation from the same
    # locked declaration catalog; it must contain the complete inventory.
    inventories["claude"] = inventories["opencode"]
    plans = []
    for target in configured_targets(home):
        progress(f"{target}: candidate", "START")
        try:
            full = (_shared_codex_candidate(source, inventories[target]) if target == "codex"
                    else _replay_target(source, target, command, inventories[target], common))
            selected = project_mcp(full, profile, inventories[target], native_disabled=False, target=target)
            path, link = _destinations(home, target)
            receipt = _safe_path(home, f".config/opencode-v2/.runtime-profile-{target}.json")
            plans.append(plan_client(target, path, link, receipt, full, selected))
        except ProfileError:
            progress(f"{target}: candidate", "FAIL")
            raise
        progress(f"{target}: candidate", "PASS")
    return plans


def replay_client_candidates(source: Path, name: str, command: str) -> dict[str, int]:
    """Smoke-test supported native candidates without destination or live writes."""
    import runpy

    contract = runpy.run_path(str(ROOT / CONFIG_GENERATOR))
    manifest = contract["load_manifest"](ROOT / APM_MANIFEST)
    profile = resolve_profile(manifest, name)
    common = read_regular(ROOT, Path(APM_LOCK), MAX_LOCK)
    if read_regular(source, Path(APM_LOCK), MAX_LOCK) != common:
        raise ProfileError("Host stage lock mismatch")
    inventories = lock_inventory(yaml.safe_load(common), manifest)
    inventories["claude"] = inventories["opencode"]
    counts = {}
    failures: list[str] = []
    for target in CLIENT_KEYS:
        if target in UNSUPPORTED_CLIENT_TARGETS:
            continue
        try:
            rows = (_shared_codex_candidate(source, inventories[target]) if target == "codex"
                    else _replay_target(source, target, command, inventories[target], common))
            selected = project_mcp(rows, profile, inventories[target], native_disabled=False, target=target)
            counts[target] = len(selected)
            progress(f"{target}: candidate", "PASS")
        except ProfileError as exc:
            failures.append(str(exc))
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            failures.append(f"{target}: isolated candidate preparation failed (INVALID_STAGE)")
    if failures:
        passed = ", ".join(f"{target}={count}" for target, count in counts.items()) or "none"
        raise ProfileError(f"all-client validation incomplete; passed: {passed}; "
                           + "; ".join(failures))
    return counts


def verify_clients(home: Path, name: str) -> dict[str, int]:
    import runpy

    contract = runpy.run_path(str(ROOT / CONFIG_GENERATOR))
    manifest = contract["load_manifest"](ROOT / APM_MANIFEST)
    profile = resolve_profile(manifest, name)
    inventories = lock_inventory(yaml.safe_load((ROOT / APM_LOCK).read_bytes()), manifest)
    inventories["claude"] = inventories["opencode"]
    counts = {}
    progress("clients: verify", "START")
    try:
        counts = _verify_client_rows(home, profile, inventories)
    except ProfileError:
        progress("clients: verify", "FAIL")
        raise
    progress("clients: verify", "PASS")
    return counts


def _verify_client_rows(home: Path, profile: RuntimeProfile, inventories: dict) -> dict[str, int]:
    counts = {}
    for target in configured_targets(home):
        path, link = _destinations(home, target)
        if link is not None and (not link.is_symlink() or os.readlink(link) != str(path)):
            raise ProfileError(f"{target}: native link verification failed")
        rows = _rows(target, _parse(target, _read(path)))
        receipt = _receipt_data(
            _safe_path(home, f".config/opencode-v2/.runtime-profile-{target}.json"),
            target, path,
        )
        native_mcp_identity(set(rows), inventories[target] & profile.mcp, target=target)
        if (receipt is None or receipt["status"] != "active"
                or receipt["after"] != _hash(rows)):
            raise ProfileError(f"{target}: profile publication is incomplete")
        counts[target] = len(rows)
    return counts
