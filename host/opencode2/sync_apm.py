#!/usr/bin/env python3
"""Stage Microsoft APM output for Host OpenCode V2 without touching V1.

The Host V2 live config is written by _scripts/generate-config.py only
(design §119): this module builds and freezes the APM stage, then delegates
the ownership merge, snapshot promotion, adapter swap and receipts to the
managed writer CLI.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
from typing import NoReturn, cast

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "_scripts"))
from v3_apply_lock import apply_lock

import yaml
from path_safety import check_chain, validate_host_paths

REPO = Path(__file__).resolve().parents[2]
REQUIRED_APM = (0, 37, 0)

# Keep dependency identities from source apm.yml unchanged: the committed lock
# records these selections under APM's normalized package identity.
HOST_V2_APM_EXCLUDED = {
    "anthropics/claude-code//plugins/code-review":
        "Claude Code plugin path is absent upstream; not a Host V2 skill",
}
HOST_V2_PLUGIN_PACKAGE_NAMES = {
    "superpowers": "superpowers",
    "justice": "@yohi/justice",
}
HOST_V2_PLUGIN_IDS = frozenset(HOST_V2_PLUGIN_PACKAGE_NAMES)
APM_SOURCE_FILE = "apm.yml"
APM_LOCK_FILE = "apm.lock.yaml"
OPENCODE_JSON_FILE = "opencode.json"
PRIVATE_CONFIG_DIR = ".config/opencode-v2/opencode"
APM_SNAPSHOT_DIR = ".local/share/opencode-v2/apm-host-snapshots"
APM_STATE_FILE = "apm-host-sync-state.json"
APM_SNAPSHOT_ERROR = "APM snapshot is missing or outside the Host V2 private area"
SKILLS_ADAPTER_PATH = ".agents/skills"
SKILLS_OWNERSHIP_FILE = ".agents/.apm-runtime-skills.json"
COMMANDS_ADAPTER_PATH = ".opencode/commands"
AGENTS_FILE = "AGENTS.md"



def stop(message: str) -> NoReturn:
    raise RuntimeError(message)


def json_hash(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _plugin_selection(source: dict) -> tuple[bool, list[str]] | None:
    if "x-host-v2-plugins" not in source:
        return None
    selection = source["x-host-v2-plugins"]
    if not isinstance(selection, dict) or set(selection) != {"enabled", "allowlist"}:
        stop("x-host-v2-plugins fields are invalid")
    enabled = selection["enabled"]
    allowlist = selection["allowlist"]
    if type(enabled) is not bool:
        stop("x-host-v2-plugins.enabled must be a boolean")
    if (not isinstance(allowlist, list)
            or any(not isinstance(item, str) or not item for item in allowlist)
            or len(allowlist) != len(set(allowlist))):
        stop("x-host-v2-plugins.allowlist must be a unique list of nonempty strings")
    unsupported = set(allowlist) - HOST_V2_PLUGIN_IDS
    if unsupported:
        stop(f"unsupported Host V2 plugin candidate(s): {sorted(unsupported)}")
    if enabled and not allowlist:
        stop("enabled Host V2 plugin selection must include at least one plugin")
    return enabled, allowlist


def _project_plugin_declarations(source: dict, allowlist: list[str]) -> list[str]:
    declarations = source.get("plugin")
    if (not isinstance(declarations, list)
            or any(not isinstance(item, str) or not item for item in declarations)):
        stop("APM plugin declarations must be a list of nonempty strings")
    projected = []
    for plugin_id in allowlist:
        package_name = HOST_V2_PLUGIN_PACKAGE_NAMES[plugin_id]
        matches = [
            item for item in declarations
            if item == package_name or item.startswith(f"{package_name}@")
        ]
        if len(matches) != 1:
            stop(f"enabled {plugin_id} plugin must have exactly one APM plugin declaration")
        projected.append(matches[0])
    return projected


def project_host_plugins(source: dict) -> list[str]:
    """Project only explicitly enabled, allowlisted Host V2 plugins."""
    selection = _plugin_selection(source)
    if selection is None:
        return []
    enabled, allowlist = selection
    if not enabled:
        return []
    return _project_plugin_declarations(source, allowlist)


def read_object(path: Path, *, root: Path) -> dict:
    try:
        relative = path.relative_to(root)
    except ValueError:
        stop("JSON file is outside its approved Host V2 root")
    if (not relative.parts or any(part in (".", "..") for part in relative.parts)):
        stop("JSON file path is not a safe child of its Host V2 root")
    checked = check_chain(root, relative.as_posix())
    if checked.is_symlink() or not checked.is_file():
        stop("missing or unsafe regular JSON file")
    try:
        value = json.loads(checked.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        stop("cannot read a valid JSON object from the approved Host V2 root")
    if not isinstance(value, dict):
        stop("JSON root must be an object")
    return cast(dict, value)


def apm_version(command: str) -> str:
    proc = subprocess.run([command, "--version"], text=True, capture_output=True, timeout=15, check=True)
    match = re.search(
        r"(?<!\d)(\d+\.\d+\.\d+(?:-[0-9A-Za-z][0-9A-Za-z.-]*)?)"
        r"(?![0-9A-Za-z.-])",
        proc.stdout + proc.stderr,
    )
    if not match:
        stop("cannot parse apm --version")
    version = match.group(1)
    core = tuple(int(part) for part in version.split("-", 1)[0].split("."))
    if core < REQUIRED_APM:
        stop("APM 0.37.0 or newer is required; upgrade it separately, not via this script")
    return version


def expected_apm_version() -> str:
    """Read the pinned APM version through the shared strict manifest contract."""
    contract = runpy.run_path(str(REPO / "_scripts/generate-config.py"))
    manifest = contract["load_manifest"](REPO / APM_SOURCE_FILE)
    pinned = contract["read_versions"](manifest)["apm"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", pinned):
        stop("the Host V2 APM pin must be a stable X.Y.Z version")
    return cast(str, pinned)


def _load_apm_source() -> dict:
    source = REPO / APM_SOURCE_FILE
    if source.is_symlink() or not source.is_file() or source.stat().st_size > 2 * 1024 * 1024:
        stop("APM SSOT must be a regular file no larger than 2 MiB")
    try:
        parsed = yaml.safe_load(source.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        stop(f"cannot parse source APM SSOT: {exc}")
    if not isinstance(parsed, dict) or not isinstance(parsed.get("dependencies"), dict):
        stop("APM SSOT lacks dependencies mapping")
    return parsed


def _project_apm_packages(packages: list) -> list:
    projected = []
    for dependency in packages:
        if isinstance(dependency, str) and dependency in HOST_V2_APM_EXCLUDED:
            print(f"APM_HOST_V2_EXCLUDE: {dependency} "
                  f"({HOST_V2_APM_EXCLUDED[dependency]})", file=sys.stderr)
            continue
        projected.append(dependency)
    return projected


def _render_apm_manifest(manifest: dict) -> str:
    class NoAliasDumper(yaml.SafeDumper):
        def ignore_aliases(self, data: object) -> bool:
            return True

    return yaml.dump(
        manifest, Dumper=NoAliasDumper, sort_keys=False, allow_unicode=True,
    )


def prepare_apm_manifest() -> tuple[dict, str, list[str]]:
    """Project only APM-owned fields out of the anchor-bearing source SSOT."""
    parsed = _load_apm_source()
    host_plugins = project_host_plugins(parsed)
    dependencies = parsed["dependencies"]
    packages, servers = dependencies.get("apm"), dependencies.get("mcp")
    if not isinstance(packages, list) or not isinstance(servers, list):
        stop("APM SSOT must contain dependencies.apm and dependencies.mcp lists")
    targets = parsed.get("targets")
    if (not isinstance(targets, list)
            or not all(isinstance(target, str) and target for target in targets)
            or "opencode" not in targets):
        stop("APM SSOT targets must include opencode")
    executables = parsed.get("executables")
    if executables is not None and not isinstance(executables, dict):
        stop("APM SSOT executables policy must be a mapping")
    if not packages and not servers:
        stop("APM SSOT has no dependencies to synchronize")
    if any(not isinstance(item, (str, dict)) for item in [*packages, *servers]):
        stop("APM SSOT dependencies contain an unsupported entry")
    if not isinstance(parsed.get("name"), str) or not parsed["name"]:
        stop("APM SSOT name is missing")
    # Exclude only the confirmed non-existent Claude Code-only plugin
    # reference. Preserve every other dependency identity exactly so the
    # committed lock matches the projected frozen manifest.
    projected_packages = _project_apm_packages(packages)
    if not projected_packages and not servers:
        stop("Host V2 manifest would have no dependencies")
    manifest = {
        "name": parsed["name"],
        "version": str(parsed.get("version", "1.0.0")),
        # Preserve the committed lock's full manifest target contract. The
        # --target opencode install/compile options still limit stage outputs.
        "targets": targets,
        "dependencies": {"apm": projected_packages, "mcp": servers},
    }
    if executables is not None:
        manifest["executables"] = executables
    rendered = _render_apm_manifest(manifest)
    return manifest, rendered, host_plugins


def stage_apm_source(stage: Path, rendered: str) -> None:
    (stage / APM_SOURCE_FILE).write_text(rendered, encoding="utf-8")
    # --frozen reads the committed lock beside the manifest: --root redirects
    # lock writes only, so the stage must hold the repo's lock verbatim.
    lock = REPO / APM_LOCK_FILE
    if not lock.is_file():
        stop("missing apm.lock.yaml; run the APM lock step before --frozen sync")
    shutil.copyfile(lock, stage / APM_LOCK_FILE)
    # APM verifies locked deployed files with `git check-ignore` against the
    # deploy root; the stage is outside the repo, so the repo's gitignore
    # contract needs a bare git worktree beside the staged files. The
    # worktree is process scaffolding and is removed before promotion.
    if not (REPO / ".gitignore").is_file():
        stop("missing .gitignore; the stage replays the repo ignore contract")
    shutil.copyfile(REPO / ".gitignore", stage / ".gitignore")
    subprocess.run(["git", "init", "-q"], cwd=stage, check=True)
    # APM compiles local primitives from cwd/.apm, not from --root. Copy only
    # approved instruction sources; never follow symlinks or copy credentials.
    source = REPO / ".apm/instructions"
    if source.exists() or source.is_symlink():
        if not source.is_dir() or source.is_symlink():
            stop("unsafe source .apm/instructions")
        target = stage / ".apm/instructions"
        target.mkdir(parents=True)
        instructions = list(source.iterdir())
        if len(instructions) > 64:
            stop("too many local APM instruction files")
        for item in instructions:
            if (item.is_symlink() or not item.is_file()
                    or not item.name.endswith(".instructions.md")
                    or item.stat().st_size > 256 * 1024):
                stop("unsafe local APM instruction primitive")
            shutil.copyfile(item, target / item.name)


def normalize_host_v2_stage(stage: Path) -> None:
    """Keep Host V2 SkillPort isolated from the shared default skills path."""
    config_path = stage / OPENCODE_JSON_FILE
    config = read_object(config_path, root=stage)
    mcp = config.get("mcp")
    servers = mcp.get("servers") if isinstance(mcp, dict) else None
    skillport = servers.get("skillport") if isinstance(servers, dict) else None
    if not isinstance(skillport, dict):
        return
    environment = skillport.setdefault("environment", {})
    if not isinstance(environment, dict):
        stop("invalid SkillPort environment in staged V2 config")
    # APM no longer receives the default-expression env entry; use the native
    # private path for V2 only. Other runtimes use SkillPort's own default.
    source_value = "${env:SKILLPORT_SKILLS_DIR:-.agents/skills}"
    if environment.get("SKILLPORT_SKILLS_DIR") not in (None, source_value):
        return
    environment["SKILLPORT_SKILLS_DIR"] = f"{{env:HOME}}/{PRIVATE_CONFIG_DIR}/skills"
    config_path.write_text(
        json.dumps(config, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def _validate_skill_tree(root: Path) -> None:
    for current, directories, files in os.walk(root, followlinks=False):
        for name in (*directories, *files):
            if (Path(current) / name).is_symlink():
                stop(f"symlinked APM skill content is unsafe: {Path(current) / name}")


def _runtime_skill_ownership() -> set[str]:
    adapters = REPO / ".agents"
    receipt = REPO / SKILLS_OWNERSHIP_FILE
    if adapters.is_symlink() or (adapters.exists() and not adapters.is_dir()):
        stop(f"shared runtime skills path is unsafe: {adapters}")
    if not receipt.exists() and not receipt.is_symlink():
        return set()
    if receipt.is_symlink() or not receipt.is_file():
        stop(f"shared runtime skills ownership receipt is unsafe: {receipt}")
    try:
        value = json.loads(receipt.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        stop("cannot read shared runtime skills ownership receipt")
    names = value.get("skills") if isinstance(value, dict) else None
    if (not isinstance(value, dict) or set(value) != {"skills"}
            or not isinstance(names, list)
            or any(not isinstance(name, str) or not name
                   or Path(name).name != name or name in (".", "..")
                   for name in names)
            or len(names) != len(set(names))):
        stop("shared runtime skills ownership receipt is invalid")
    return set(names)


def _previous_snapshot_skill_names(home: Path) -> set[str]:
    """Recover the prior APM-owned skill set when upgrading from no receipt."""
    private = home / PRIVATE_CONFIG_DIR
    state_path = private / APM_STATE_FILE
    if not state_path.exists() and not state_path.is_symlink():
        return set()
    state = read_object(state_path, root=private)
    snapshot_text = state.get("snapshot")
    snapshot_root = home / APM_SNAPSHOT_DIR
    if not isinstance(snapshot_text, str) or not snapshot_text:
        stop("APM snapshot identity is missing")
    snapshot = Path(snapshot_text)
    if (not snapshot.is_absolute() or snapshot.parent != snapshot_root
            or not snapshot.name.startswith("snapshot-")):
        stop(APM_SNAPSHOT_ERROR)
    check_chain(home, snapshot.relative_to(home).as_posix())
    staged_root = snapshot / SKILLS_ADAPTER_PATH
    if not staged_root.exists() and not staged_root.is_symlink():
        return set()
    if staged_root.is_symlink() or not staged_root.is_dir():
        stop("previous APM snapshot skills path is unsafe")
    names: set[str] = set()
    for source in staged_root.iterdir():
        if (source.is_symlink() or not source.is_dir()
                or source.name in ("", ".", "..")):
            stop(f"invalid previous APM skill directory: {source}")
        _validate_skill_tree(source)
        names.add(source.name)
    return names


def refresh_runtime_skills(
    stage: Path, *, previously_managed: set[str] | None = None,
) -> None:
    """Refresh staged skills and remove only entries with APM ownership."""
    staged_root = stage / SKILLS_ADAPTER_PATH
    if staged_root.is_symlink() or (staged_root.exists() and not staged_root.is_dir()):
        stop("staged APM skills path is unsafe")
    staged_skills = (
        sorted(staged_root.iterdir(), key=lambda item: item.name)
        if staged_root.is_dir() else []
    )
    for source in staged_skills:
        if (source.is_symlink() or not source.is_dir()
                or source.name in ("", ".", "..")):
            stop(f"invalid staged APM skill directory: {source}")
        _validate_skill_tree(source)

    adapters = REPO / ".agents"
    runtime = REPO / SKILLS_ADAPTER_PATH
    receipt = REPO / SKILLS_OWNERSHIP_FILE
    for path in (adapters, runtime):
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            stop(f"shared runtime skills path is unsafe: {path}")
    old_managed = _runtime_skill_ownership()
    if previously_managed:
        old_managed.update(previously_managed)
    new_managed = {source.name for source in staged_skills}
    stale_managed = old_managed - new_managed
    for source in staged_skills:
        dest = runtime / source.name
        if dest.is_symlink() or (dest.exists() and not dest.is_dir()):
            stop(f"unsafe shared runtime skill destination: {dest}")
    for name in stale_managed:
        dest = runtime / name
        if dest.is_symlink() or (dest.exists() and not dest.is_dir()):
            stop(f"unsafe stale shared runtime skill destination: {dest}")
        stale_backup_candidate = runtime / (
            f".removed-{name}-{os.getpid()}-{sorted(stale_managed).index(name)}")
        if stale_backup_candidate.exists() or stale_backup_candidate.is_symlink():
            stop("runtime skill removal backup path already exists: "
                 f"{stale_backup_candidate}")

    runtime.mkdir(parents=True, exist_ok=True)
    prepared: list[tuple[Path, Path, Path | None]] = []
    promoted: list[tuple[Path, Path | None]] = []
    removed: list[tuple[Path, Path]] = []
    try:
        for index, source in enumerate(staged_skills):
            dest = runtime / source.name
            temp = Path(tempfile.mkdtemp(
                prefix=f".refresh-{source.name}-", dir=runtime))
            prepared_backup = (
                runtime / f".previous-{source.name}-{os.getpid()}-{index}"
                if dest.exists() else None
            )
            prepared.append((temp, dest, prepared_backup))
            shutil.copytree(source, temp, symlinks=False, dirs_exist_ok=True)
        for _, _, prior_backup in prepared:
            if prior_backup is not None and (
                    prior_backup.exists() or prior_backup.is_symlink()):
                stop(f"runtime skill backup path already exists: {prior_backup}")
        for prepared_temp, dest, prior_backup in prepared:
            if prior_backup is not None:
                os.replace(dest, prior_backup)
            try:
                os.replace(prepared_temp, dest)
            except OSError:
                if prior_backup is not None and prior_backup.exists():
                    os.replace(prior_backup, dest)
                raise
            promoted.append((dest, prior_backup))
        for index, name in enumerate(sorted(stale_managed)):
            dest = runtime / name
            if not dest.exists():
                continue
            stale_backup = runtime / f".removed-{name}-{os.getpid()}-{index}"
            os.replace(dest, stale_backup)
            removed.append((dest, stale_backup))
        fd, temp_receipt = tempfile.mkstemp(
            prefix=".apm-runtime-skills-", dir=adapters)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump({"skills": sorted(new_managed)}, stream, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temp_receipt, 0o600)
            os.replace(temp_receipt, receipt)
        finally:
            if os.path.lexists(temp_receipt):
                os.unlink(temp_receipt)
    except OSError as exc:
        for promoted_dest, promoted_backup in reversed(promoted):
            try:
                if promoted_dest.exists():
                    shutil.rmtree(promoted_dest)
                if promoted_backup is not None and promoted_backup.exists():
                    os.replace(promoted_backup, promoted_dest)
            except OSError as rollback_error:
                print(
                    "APM_HOST_V2_WARNING: runtime rollback failed; "
                    f"preserved backup {promoted_backup}: {rollback_error}",
                    file=sys.stderr,
                )
        for removed_dest, removed_backup in reversed(removed):
            try:
                if removed_backup.exists():
                    os.replace(removed_backup, removed_dest)
            except OSError as rollback_error:
                print(
                    "APM_HOST_V2_WARNING: runtime rollback failed; "
                    f"preserved backup {removed_backup}: {rollback_error}",
                    file=sys.stderr,
                )
        stop(f"cannot atomically refresh shared runtime skills: {exc}")
    else:
        for _, _, promoted_backup in prepared:
            if promoted_backup is not None and promoted_backup.exists():
                try:
                    shutil.rmtree(promoted_backup)
                except OSError as exc:
                    print(f"APM_HOST_V2_WARNING: preserved runtime backup {promoted_backup}: {exc}",
                          file=sys.stderr)
        for _, removed_backup in removed:
            if removed_backup.exists():
                try:
                    shutil.rmtree(removed_backup)
                except OSError as exc:
                    print(f"APM_HOST_V2_WARNING: preserved runtime backup {removed_backup}: {exc}",
                          file=sys.stderr)
    finally:
        for prepared_temp, _, prepared_backup in prepared:
            if prepared_temp.exists():
                shutil.rmtree(prepared_temp)
            if prepared_backup is not None and prepared_backup.exists():
                # A backup left behind means rollback/removal itself failed;
                # preserve it for manual recovery rather than deleting it.
                print(f"APM_HOST_V2_WARNING: preserved runtime backup {prepared_backup}",
                      file=sys.stderr)
        for _, removed_backup in removed:
            if removed_backup.exists():
                print(f"APM_HOST_V2_WARNING: preserved runtime backup {removed_backup}",
                      file=sys.stderr)


def destination_ok(dest: Path, prior: dict | None, name: str) -> None:
    if not dest.exists() and not dest.is_symlink():
        return
    if prior is None or not dest.is_symlink():
        stop(f"unmanaged destination; refusing replacement: {dest}")
    old = Path(prior.get("snapshot", "")) / {
        "skills": SKILLS_ADAPTER_PATH, "commands": COMMANDS_ADAPTER_PATH,
        AGENTS_FILE: AGENTS_FILE,
    }[name]
    if os.readlink(dest) != str(old):
        stop(f"changed adapter; refusing replacement: {dest}")


def _validate_receipt_fields(
    prior: dict, servers: dict, plugins: list[str],
) -> None:
    allowed_fields = {
        "snapshot", "mcp_sha256", "plugins_sha256", "apm_version", "source",
    }
    if set(prior) - allowed_fields:
        stop("APM ownership receipt contains unsupported fields")
    if prior.get("source") != APM_SOURCE_FILE:
        stop("APM ownership receipt source is invalid")
    version = prior.get("apm_version")
    if (not isinstance(version, list) or len(version) != 3
            or any(type(part) is not int or part < 0 for part in version)):
        stop("APM ownership receipt version is invalid")
    mcp_hash = prior.get("mcp_sha256")
    plugin_hash = prior.get("plugins_sha256")
    if not isinstance(mcp_hash, str) or re.fullmatch(r"[0-9a-f]{64}", mcp_hash) is None:
        stop("APM MCP ownership receipt hash is invalid")
    if json_hash(servers) != mcp_hash:
        stop("V2 MCP entries changed since last APM sync; refusing overwrite")
    if plugin_hash is None:
        if plugins:
            stop("unmanaged V2 plugin entries exist; refusing overwrite")
    elif (not isinstance(plugin_hash, str)
          or re.fullmatch(r"[0-9a-f]{64}", plugin_hash) is None
          or json_hash(plugins) != plugin_hash):
        stop("V2 plugins changed since last APM sync; refusing overwrite")

def _validate_receipt_snapshot(home: Path, prior: dict, servers: dict) -> None:
    snapshot_text = prior.get("snapshot")
    snapshot_root = home / APM_SNAPSHOT_DIR
    if not isinstance(snapshot_text, str) or not snapshot_text:
        stop("APM snapshot identity is missing")
    snapshot = Path(snapshot_text)
    if (not snapshot.is_absolute() or snapshot.parent != snapshot_root
            or not snapshot.name.startswith("snapshot-")):
        stop(APM_SNAPSHOT_ERROR)
    relative = snapshot.relative_to(home).as_posix()
    check_chain(home, relative)
    if not snapshot.is_dir():
        stop(APM_SNAPSHOT_ERROR)
    staged = read_object(snapshot / OPENCODE_JSON_FILE, root=snapshot_root)
    staged_mcp = staged.get("mcp")
    if (not isinstance(staged_mcp, dict)
            or not isinstance(staged_mcp.get("servers"), dict)
            or set(staged_mcp["servers"]) != set(servers)):
        stop("APM snapshot MCP ownership mismatch")
    staged_plugins = staged.get("plugins", [])
    if not isinstance(staged_plugins, list):
        stop("APM snapshot Plugin structure is invalid")


def validate_receipt(
    home: Path, prior: dict, servers: dict, plugins: list[str],
) -> None:
    _validate_receipt_fields(prior, servers, plugins)
    _validate_receipt_snapshot(home, prior, servers)


def preflight(
    home: Path, *, allow_missing_config: bool = False,
) -> tuple[dict, dict, dict, list[str], dict, str, list[str]]:
    """Run the Host V2 ownership, adapter, and SSOT checks.

    With ``allow_missing_config`` (the --apply writer) a validated fresh
    machine is bootstrapped: the read-only path validation happens first, and
    only then the missing private area is created and the missing live
    config is treated as empty so the atomic writer deploys it. The
    read-only --check keeps requiring an installed, non-symlinked area.
    """
    validate_host_paths(home)
    private = home / PRIVATE_CONFIG_DIR
    config_path = private / OPENCODE_JSON_FILE
    if allow_missing_config and (not private.is_dir() or private.is_symlink()):
        # check_chain rejected every symlink and V1 overlap above, so this
        # leaf is either absent or absent under absent real directories.
        private.mkdir(parents=True)
    if not private.is_dir() or private.is_symlink():
        stop("V2 private configuration directory is unsafe")
    if config_path.exists() or config_path.is_symlink():
        config = read_object(config_path, root=private)
    elif allow_missing_config:
        config = {}
    else:
        stop("missing or unsafe regular JSON file")
    mcp = config.get("mcp", {})
    if not isinstance(mcp, dict) or not isinstance(mcp.get("servers", {}), dict):
        stop("V2 MCP configuration is not an mcp.servers mapping")
    servers = mcp.get("servers", {})
    plugins = config.get("plugins", [])
    if not isinstance(plugins, list) or any(not isinstance(x, str) for x in plugins):
        stop("V2 plugins configuration is not a list of strings")
    state_path = private / APM_STATE_FILE
    prior = (
        read_object(state_path, root=private)
        if state_path.exists() or state_path.is_symlink()
        else None
    )
    if prior is not None:
        validate_receipt(home, prior, servers, plugins)
    elif servers:
        stop("unmanaged V2 MCP entries exist; refusing overwrite")
    elif plugins:
        stop("unmanaged V2 plugin entries exist; refusing overwrite")
    for name, settings in servers.items():
        if (not isinstance(name, str) or not name or not isinstance(settings, dict)
                or settings.get("type") not in ("local", "remote")
                or type(settings.get("disabled")) is not bool):
            stop(f"V2 MCP server structure is invalid: {name}")
    for name in ("skills", "commands", AGENTS_FILE):
        destination_ok(private / name, prior, name)
    manifest, rendered, host_plugins = prepare_apm_manifest()
    return config, mcp, servers, plugins, manifest, rendered, host_plugins


def refresh_codegraph_mcp(home: Path) -> None:
    """Refresh only CodeGraph's Host V2 command, retaining MCP enablement."""
    validate_host_paths(home)
    manifest, _, _ = prepare_apm_manifest()
    matches = [item for item in manifest["dependencies"]["mcp"]
               if isinstance(item, dict) and item.get("name") == "codegraph"]
    if (len(matches) != 1 or matches[0].get("command") != "codegraph"
            or matches[0].get("args") != ["serve", "--mcp"]
            or "cwd" in matches[0]):
        stop("CodeGraph SSOT must use the official direct 'codegraph serve --mcp' entrypoint")
    private = home / PRIVATE_CONFIG_DIR
    if not private.is_dir() or private.is_symlink():
        stop("Host V2 private configuration directory is unsafe")
    config_path = private / OPENCODE_JSON_FILE
    state_path = private / APM_STATE_FILE
    config = read_object(config_path, root=private)
    state = read_object(state_path, root=private)
    mcp = config.get("mcp")
    if not isinstance(mcp, dict) or not isinstance(mcp.get("servers"), dict):
        stop("Host V2 has no mcp.servers")
    servers = mcp["servers"]
    if state.get("source") != APM_SOURCE_FILE or json_hash(servers) != state.get("mcp_sha256"):
        stop("APM-managed MCP state changed; refusing overwrite")
    snapshot_text = state.get("snapshot")
    root = home / APM_SNAPSHOT_DIR
    if not isinstance(snapshot_text, str) or not snapshot_text:
        stop("APM snapshot identity is missing")
    snapshot = Path(snapshot_text)
    if (not snapshot.is_absolute() or snapshot.is_symlink()
            or snapshot.parent != root or not snapshot.name.startswith("snapshot-")
            or not snapshot.is_dir()):
        stop(APM_SNAPSHOT_ERROR)
    staged = read_object(snapshot / OPENCODE_JSON_FILE, root=root)
    staged_mcp = staged.get("mcp")
    if (not isinstance(staged_mcp, dict)
            or not isinstance(staged_mcp.get("servers"), dict)
            or set(staged_mcp["servers"]) != set(servers)):
        stop("APM snapshot MCP ownership mismatch")
    existing = servers.get("codegraph")
    if not isinstance(existing, dict) or existing.get("type") != "local":
        stop("CodeGraph is not an APM-managed local MCP")
    command = existing.get("command")
    args = existing.get("args")
    if isinstance(command, list):
        if (len(command) != 3 or command[1:] != ["serve", "--mcp"]
                or not isinstance(command[0], str)):
            stop("CodeGraph MCP command has unexpected structure")
        executable = command[0]
    elif isinstance(command, str) and args == ["serve", "--mcp"]:
        executable = command
    else:
        stop("CodeGraph MCP command has unexpected structure")
    legacy = (executable in ("_scripts/codegraph-bootstrap.sh",
                             "./_scripts/codegraph-bootstrap.sh")
              or executable.endswith("/_scripts/codegraph-bootstrap.sh"))
    if not legacy and executable != "codegraph":
        stop("CodeGraph MCP is not on the known bootstrap or official entrypoint")
    # Keep every other CodeGraph attribute (including disabled/codemode/env)
    # and every other MCP entry intact. Convert into native V2 command list.
    updated = {k: v for k, v in existing.items() if k not in ("command", "args", "cwd")}
    updated["command"] = ["codegraph", "serve", "--mcp"]
    if updated == existing:
        print("NO_CHANGE: CodeGraph already uses codegraph serve --mcp")
        return
    newer = dict(servers)
    newer["codegraph"] = updated
    # Check for concurrent edits before replacing either owned state file.
    if (read_object(config_path, root=private) != config
            or read_object(state_path, root=private) != state):
        stop("Host V2 configuration changed during CodeGraph update")
    config["mcp"] = {**mcp, "servers": newer}
    new_state = {**state, "mcp_sha256": json_hash(newer)}
    # The files are individually atomic; a failure between the two writes
    # leaves a mismatched receipt and blocks later APM-managed changes.
    for target, data in ((config_path, config), (state_path, new_state)):
        fd, tmp = tempfile.mkstemp(prefix=".codegraph-sync-", dir=private)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(data, stream, indent=2, ensure_ascii=False)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, target)
        finally:
            if os.path.lexists(tmp):
                os.unlink(tmp)
    print("UPDATED: Host V2 CodeGraph now uses codegraph serve --mcp")
    print("All MCP enablement flags preserved; no index initialization or network calls.")


def _run_managed_writer(
    stage: Path, home: Path, version: str,
) -> None:
    """Delegate the live V2 config write to the single managed writer CLI.

    Design §119: _scripts/generate-config.py is the only Host V2 writer of
    the private opencode.json; it owns the ownership merge, the snapshot
    promotion, the adapter swap, and both receipts. sync_apm only builds and
    freezes the APM stage that the writer consumes via the pre-validated
    --target host --apply --stage PATH contract.
    """
    generator = REPO / "_scripts" / "generate-config.py"
    if generator.is_symlink() or not generator.is_file():
        stop("managed Host V2 writer is missing or unsafe")
    command = [
        sys.executable, "-B", str(generator), "--target", "host", "--apply",
        "--stage", str(stage), "--home", str(home),
        "--apm-version", version,
    ]
    lock_fd = os.environ.get("DOTFILES_V3_LOCK_FD")
    try:
        pass_fds = (int(lock_fd),) if lock_fd is not None else ()
    except ValueError:
        stop("invalid shared apply lock descriptor; refusing to write")
    result = subprocess.run(
        command, cwd=REPO, text=True, capture_output=True, check=False,
        pass_fds=pass_fds,
    )
    if result.stdout:
        sys.stdout.write(result.stdout)
    if result.returncode != 0:
        stop(f"managed Host V2 writer failed: {result.stderr.strip()}")


def apply(apm: str, home: Path, version: str) -> None:
    _, _, _, _, _, rendered, _ = preflight(home, allow_missing_config=True)
    previously_managed = _runtime_skill_ownership()
    previously_managed.update(_previous_snapshot_skill_names(home))

    # APM's --root redirects project package, MCP and lockfile outputs to stage.
    # The seed forces native V2 mcp.servers layout rather than legacy V1 mcp.
    # Validate the source before writing any stage files or invoking APM.
    snapshots = home / APM_SNAPSHOT_DIR
    snapshots.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".stage-", dir=snapshots))
    try:
        stage_apm_source(stage, rendered)
        (stage / ".opencode").mkdir()
        (stage / OPENCODE_JSON_FILE).write_text('{"mcp":{"servers":{}}}\n', encoding="utf-8")
        for args in (["install", "--frozen", "--root", str(stage), "--target", "opencode"],
                     ["compile", "--root", str(stage), "--target", "opencode"]):
            # --root redirects writes only; it cannot redirect manifest input.
            subprocess.run([apm, *args], cwd=stage, check=True)
        normalize_host_v2_stage(stage)
        # The staged git worktree exists only to back APM's deployed-file
        # gitignore check while APM runs; it is not part of the snapshot.
        shutil.rmtree(stage / ".git", ignore_errors=True)
        # Ownership merge, snapshot promotion, adapter swap and both receipts
        # belong to the single managed writer, not to this stage builder.
        _run_managed_writer(stage, home, version)
        # Refresh only after the managed writer has validated and published
        # the stage. The prior snapshot/receipt identify stale owned skills;
        # unrelated runtime entries remain untouched.
        refresh_runtime_skills(stage, previously_managed=previously_managed)
    finally:
        # The stage was either consumed into the snapshot by the writer or is
        # abandoned after a failure; it is unpublished process scaffolding.
        shutil.rmtree(stage, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true", help="read-only compatibility check")
    group.add_argument("--apply", action="store_true", help="explicit APM staging and V2-only sync")
    group.add_argument("--refresh-codegraph", action="store_true",
                       help="repair only CodeGraph MCP entry from SSOT without reinstalling APM")
    args = parser.parse_args()
    home = Path(os.environ.get("HOME", ""))
    if not home.is_absolute() or not home.is_dir():
        stop("HOME must be an existing absolute directory")
    validate_host_paths(home)
    if not (REPO / APM_SOURCE_FILE).is_file():
        stop("run from the dotfiles-ai checkout")
    if args.check:
        apm = os.environ.get("HOST_V2_APM_BIN", "apm")
        version = apm_version(apm)
        expected_version = expected_apm_version()
        if version != expected_version:
            stop(f"APM version {version} does not match the manifest pin "
                 f"{expected_version}")
        print(f"APM {version}; source={REPO / 'apm.yml'}; target=opencode")
        manifest, rendered, host_plugins = preflight(home)[4:]
        print(f"CHECK_ONLY: APM-only manifest valid; "
              f"{len(manifest['dependencies']['apm'])} packages, "
              f"{len(manifest['dependencies']['mcp'])} MCP entries, "
              f"selected plugins={len(host_plugins)}; "
              f"normalized SHA-256={hashlib.sha256(rendered.encode()).hexdigest()}")
        print("No files changed; this does not resolve or execute dependencies.")
        return 0
    with apply_lock(home):
        if args.refresh_codegraph:
            refresh_codegraph_mcp(home)
            return 0
        apm = os.environ.get("HOST_V2_APM_BIN", "apm")
        version = apm_version(apm)
        expected_version = expected_apm_version()
        if version != expected_version:
            stop(f"APM version {version} does not match the manifest pin "
                 f"{expected_version}")
        print(f"APM {version}; source={REPO / 'apm.yml'}; target=opencode")
        apply(apm, home, version)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError) as exc:
        print(f"APM_HOST_V2_STOP: {exc}", file=sys.stderr)
        sys.exit(1)
