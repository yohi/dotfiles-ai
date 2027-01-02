#!/usr/bin/env python3
"""Stage Microsoft APM output for Host OpenCode V2 without touching V1.

The Host V2 live config is written by _scripts/generate-config.py only
(design §119): this module builds and freezes the APM stage, then delegates
the ownership merge, snapshot promotion, adapter swap and receipts to the
managed writer CLI.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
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
import time
from typing import Any, Callable, NoReturn, cast
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "_scripts"))
from apm_runtime import isolated_apm_env  # noqa: E402
from plugin_catalog import definitions as plugin_definitions  # noqa: E402
from profile_process import run_bounded  # noqa: E402
from v3_apply_lock import apply_lock

import yaml
from path_safety import check_chain, config_directory, validate_host_paths
from sync_tui import sync as sync_native_tui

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
    "opencode-quota": "@slkiser/opencode-quota",
    "freedom": "@yohi/freedom",
    "akane": "@yohi/akane",
    "aegis": "@yohi/aegis",
}
HOST_V2_PLUGIN_IDS = frozenset(HOST_V2_PLUGIN_PACKAGE_NAMES)
FREEDOM_PERMISSION_V3_KEY = "x-freedom-permission-v3"
FREEDOM_PERMISSION_V3_PACKAGE = "@yohi/freedom@0.10.0"
FREEDOM_NEXUS_APM_PACKAGE = "@yohi/nexus@3.0.1"
FREEDOM_DEPLOYED_PIN = re.compile(r"@yohi/freedom@\d+\.\d+\.\d+")
FREEDOM_PRIMARY_AGENT_ID = "freedom/murrue"
FREEDOM_DOCUMENT_AGENT_IDS = frozenset({"freedom/athrun", "freedom/lacus"})
FREEDOM_NEXUS_AGENT_IDS = frozenset({
    "freedom/kira",
    "freedom/andrew",
    "freedom/meyrin",
    "freedom/athrun",
    "freedom/mu",
})
FREEDOM_NEXUS_TOOL_IDS = frozenset({
    "semantic_search",
    "grep_search",
    "hybrid_search",
    "get_context",
    "get_file_outline",
    "get_symbol_source",
    "get_symbol_context",
    "index_status",
})
FREEDOM_WORKTREE_TOOLS = frozenset({
    "opencode_worktree_list",
    "opencode_worktree_create",
    "opencode_session_move",
})
HostPlugin = str | dict[str, object]
APM_SOURCE_FILE = "apm.yml"
APM_LOCK_FILE = "apm.lock.yaml"
OPENCODE_JSON_FILE = "opencode.json"
PRIVATE_CONFIG_DIR = ".config/opencode-v2/opencode"
APM_SNAPSHOT_DIR = ".local/share/opencode-v2/apm-host-snapshots"
APM_STATE_FILE = "apm-host-sync-state.json"
APM_SNAPSHOT_ERROR = "APM snapshot is missing or outside the Host V2 private area"
HOST_WRITER_TIMEOUT = 5 * 60
SKILLS_ADAPTER_PATH = ".agents/skills"
SKILLS_OWNERSHIP_FILE = ".agents/.apm-runtime-skills.json"
COMMANDS_ADAPTER_PATH = ".opencode/commands"
AGENTS_FILE = "AGENTS.md"



def stop(message: str) -> NoReturn:
    raise RuntimeError(message)


def _progress_stage(label: str, action: Callable[[], None]) -> None:
    """Emit fixed progress events around one write stage; never raw output."""
    from profile_clients import progress

    progress(label, "START")
    try:
        action()
    except BaseException:
        progress(label, "FAIL")
        raise
    progress(label, "PASS")


def _writer_failure_reason(result: Any) -> str:
    """Map a managed writer failure to a fixed category, not raw stderr."""
    if getattr(result, "timed_out", False):
        return "WRITER_TIMEOUT"
    code = result.returncode
    if code < 0:
        return "WRITER_SIGNAL"
    if code == 1:
        return "WRITER_CONTRACT_FAILURE"
    if code == 2:
        return "WRITER_USAGE_FAILURE"
    return "UNCLASSIFIED_WRITER_FAILURE"


def _valid_justice_presets(value: object) -> bool:
    """The supported Justice 6.7.0 preset option, without arbitrary options."""
    if (not isinstance(value, dict)
            or not {"enabled"} <= set(value) <= {"enabled", "disabled"}
            or type(value["enabled"]) is not bool):
        return False
    disabled = value.get("disabled", [])
    return (isinstance(disabled, list) and len(disabled) <= 64
            and all(isinstance(item, str)
                    and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}", item)
                    is not None for item in disabled))


def _valid_delegation_role(value: object) -> bool:
    ids = [value] if isinstance(value, str) else value
    return (isinstance(ids, list) and 1 <= len(ids) <= 4
            and all(isinstance(item, str)
                    and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}", item)
                    is not None for item in ids))


def _valid_justice_delegation(value: object) -> bool:
    """Match Justice 6.8.0's strict delegation option."""
    if (not isinstance(value, dict)
            or not {"enabled"} <= set(value) <= {"enabled", "roles"}
            or type(value["enabled"]) is not bool):
        return False
    roles = value.get("roles", {})
    return (isinstance(roles, dict)
            and set(roles) <= {"explorer", "implementer", "task-reviewer", "final-reviewer"}
            and all(_valid_delegation_role(item) for item in roles.values()))


def _valid_justice_session_state(value: object) -> bool:
    """Match Justice 6.16.0's strict `sessionState` option."""
    return (isinstance(value, dict) and set(value) == {"enabled"}
            and type(value["enabled"]) is bool)


def _valid_justice_diagnostics(value: object) -> bool:
    """Match Justice's strict `diagnostics` option."""
    return _valid_justice_session_state(value)


def _valid_justice_follow_session_move(value: object) -> bool:
    """Match Justice's strict `followSessionMove` option."""
    return _valid_justice_session_state(value)


def _valid_justice_options(value: object) -> bool:
    return (isinstance(value, dict) and bool(value)
            and set(value) <= {"presets", "delegation", "followSessionMove", "sessionState", "diagnostics"}
            and ("presets" not in value or _valid_justice_presets(value["presets"]))
            and ("delegation" not in value or _valid_justice_delegation(value["delegation"]))
            and ("followSessionMove" not in value
                 or _valid_justice_follow_session_move(value["followSessionMove"]))
            and ("sessionState" not in value
                 or _valid_justice_session_state(value["sessionState"]))
            and ("diagnostics" not in value
                 or _valid_justice_diagnostics(value["diagnostics"])))


def _declared_git_plugin_identities(source: dict) -> frozenset[tuple[str, str]]:
    """Bind Git Plugin identities to exact declarations and resolved lock commits."""
    try:
        definitions = plugin_definitions(source)
        lock_path = REPO / APM_LOCK_FILE
        if lock_path.is_symlink() or not lock_path.is_file():
            return frozenset()
        lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, RuntimeError, yaml.YAMLError):
        return frozenset()
    if not isinstance(lock, dict) or not isinstance(lock.get("dependencies"), list):
        return frozenset()

    identities: set[tuple[str, str]] = set()
    for package_name, definition in definitions.items():
        target = definition.get("package")
        prefix = f"{package_name}@"
        if not isinstance(target, str) or not target.startswith(prefix):
            continue
        declared_source = target[len(prefix):]
        if not declared_source.startswith("git+https://"):
            continue
        if any(ord(char) < 32 or ord(char) == 127 for char in declared_source):
            continue
        try:
            parsed = urlsplit(declared_source[4:])
            host = parsed.hostname
            port = parsed.port
        except ValueError:
            continue
        path_parts = parsed.path.strip("/").split("/")
        if (parsed.scheme != "https" or not host or parsed.username is not None
                or parsed.password is not None or port is not None or parsed.query
                or not parsed.fragment or len(path_parts) != 2
                or not path_parts[1].endswith(".git")):
            continue
        repo_url = f"{path_parts[0]}/{path_parts[1][:-4]}"
        matches = [
            item for item in lock["dependencies"]
            if isinstance(item, dict)
            and item.get("name") == package_name
            and isinstance(item.get("host"), str)
            and item["host"].lower() == host.lower()
            and item.get("repo_url") == repo_url
            and item.get("resolved_ref") == parsed.fragment
            and isinstance(item.get("resolved_commit"), str)
            and re.fullmatch(r"[0-9a-f]{40}", item["resolved_commit"]) is not None
        ]
        if len(matches) == 1:
            identities.add((target, matches[0]["resolved_commit"]))
    return frozenset(identities)


def _declared_host_plugin_identities(
    source: dict,
    *,
    git_plugin_identities: frozenset[tuple[str, str]],
) -> frozenset[tuple[str, str]] | None:
    """Resolve selected Host Plugin identities from APM declarations and lock."""
    selection = source.get("x-host-v2-plugins")
    allowlist = selection.get("allowlist") if isinstance(selection, dict) else None
    if (not isinstance(allowlist, list)
            or any(not isinstance(item, str) for item in allowlist)
            or len(allowlist) != len(set(allowlist))):
        return None
    try:
        definitions = plugin_definitions(source)
    except RuntimeError:
        return None
    identities: set[tuple[str, str]] = set()
    for plugin_id in allowlist:
        if plugin_id not in HOST_V2_PLUGIN_PACKAGE_NAMES:
            return None
        package_name = HOST_V2_PLUGIN_PACKAGE_NAMES[plugin_id]
        definition = definitions.get(package_name)
        target = definition.get("package") if isinstance(definition, dict) else None
        if not isinstance(target, str) or not target.startswith(f"{package_name}@"):
            return None
        if target.startswith(f"{package_name}@git+"):
            if not any(identity[0] == target for identity in git_plugin_identities):
                return None
        else:
            version = target.rsplit("@", maxsplit=1)[-1]
            if re.fullmatch(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?", version) is None:
                return None
        identities.add(("package", target))
    return frozenset(identities)


def _valid_freedom_policy(
    value: object,
    *,
    git_plugin_identities: frozenset[tuple[str, str]] = frozenset(),
    expected_plugin_identities: frozenset[tuple[str, str]] | None = None,
) -> bool:
    """Accept the fixed v3 Nexus policy and the scoped upstream opt-ins."""
    if (not isinstance(value, dict)
            or set(value) != {"version", "profiles", "agents", "observe"}
            or type(value["version"]) is not int
            or value["version"] != 3
            or not isinstance(value["profiles"], dict)
            or value["profiles"]
            or type(value["observe"]) is not bool
            or value["observe"]):
        return False
    agents = value["agents"]
    allowed_agent_sets = {
        FREEDOM_NEXUS_AGENT_IDS | extra
        for extra in (
            frozenset(),
            frozenset({FREEDOM_PRIMARY_AGENT_ID}),
            frozenset({"freedom/lacus"}),
            frozenset({FREEDOM_PRIMARY_AGENT_ID, "freedom/lacus"}),
        )
    }
    if not isinstance(agents, dict) or set(agents) not in allowed_agent_sets:
        return False
    for agent, override in agents.items():
        if agent == FREEDOM_PRIMARY_AGENT_ID:
            if not isinstance(override, dict) or set(override) - {"worktree"}:
                return False
            if ("worktree" in override
                    and not _valid_murrue_worktree(
                        override["worktree"], git_plugin_identities=git_plugin_identities,
                        expected_plugin_identities=expected_plugin_identities,
                    )):
                return False
            continue
        if agent == "freedom/lacus":
            if (not isinstance(override, dict) or set(override) != {"documents"}
                    or not _valid_freedom_documents(
                        override["documents"],
                        git_plugin_identities=git_plugin_identities,
                        expected_plugin_identities=expected_plugin_identities,
                    )):
                return False
            continue
        allowed_keys = (
            {"mcp", "documents"} if agent in FREEDOM_DOCUMENT_AGENT_IDS else {"mcp"}
        )
        if (not isinstance(override, dict) or "mcp" not in override
                or set(override) - allowed_keys):
            return False
        if ("documents" in override
                and not _valid_freedom_documents(
                    override["documents"],
                    git_plugin_identities=git_plugin_identities,
                    expected_plugin_identities=expected_plugin_identities,
                )):
            return False
        rules = override["mcp"]
        if not isinstance(rules, list) or len(rules) != len(FREEDOM_NEXUS_TOOL_IDS):
            return False
        tools: list[str] = []
        for rule in rules:
            if (not isinstance(rule, dict)
                    or set(rule) != {"server", "tool", "effect"}
                    or rule["server"] != "nexus"
                    or rule["effect"] != "allow"
                    or not isinstance(rule["tool"], str)
                    or rule["tool"] not in FREEDOM_NEXUS_TOOL_IDS):
                return False
            tools.append(rule["tool"])
        if set(tools) != FREEDOM_NEXUS_TOOL_IDS or len(set(tools)) != len(tools):
            return False
    return True


def _valid_murrue_worktree(
    value: object,
    *,
    git_plugin_identities: frozenset[tuple[str, str]] = frozenset(),
    expected_plugin_identities: frozenset[tuple[str, str]] | None = None,
) -> bool:
    """Validate Freedom 0.10.0's fail-closed native worktree configuration."""
    if (not isinstance(value, dict)
            or not {"projects", "plugins"} <= set(value) <= {"projects", "plugins", "recovered"}):
        return False
    projects = value["projects"]
    if not isinstance(projects, list) or not projects:
        return False
    roots: list[str] = []
    for project in projects:
        if (not isinstance(project, dict) or set(project) != {"root", "directory"}
                or not isinstance(project["root"], str)
                or not os.path.isabs(project["root"])
                or ".." in Path(project["root"]).parts
                or not isinstance(project["directory"], str)
                or not project["directory"]
                or "\x00" in project["directory"]
                or ".." in Path(project["directory"]).parts):
            return False
        roots.append(project["root"])
    if len(roots) != len(set(roots)):
        return False
    plugin_ids = _plugin_identities(
        value["plugins"], git_plugin_identities=git_plugin_identities,
    )
    if (plugin_ids is None
            or (expected_plugin_identities is not None
                and plugin_ids != expected_plugin_identities)):
        return False
    recovered = value.get("recovered", [])
    return (isinstance(recovered, list)
            and all(isinstance(item, str)
                    and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", item) is not None
                    for item in recovered)
            and len(recovered) == len(set(recovered)))


def _valid_freedom_documents(
    value: object,
    *,
    git_plugin_identities: frozenset[tuple[str, str]] = frozenset(),
    expected_plugin_identities: frozenset[tuple[str, str]] | None = None,
) -> bool:
    """Bind specialist document writes to explicit project and plugin identities."""
    if not isinstance(value, dict) or set(value) != {"projects", "plugins"}:
        return False
    projects = value["projects"]
    if not isinstance(projects, list) or not projects:
        return False
    roots: list[str] = []
    for root in projects:
        if (not isinstance(root, str) or not os.path.isabs(root)
                or ".." in Path(root).parts or "\x00" in root):
            return False
        roots.append(root)
    if len(roots) != len(set(roots)):
        return False
    plugins = _plugin_identities(
        value["plugins"], git_plugin_identities=git_plugin_identities,
    )
    return (plugins is not None
            and (expected_plugin_identities is None
                 or plugins == expected_plugin_identities))


def _plugin_identities(
    plugins: object,
    *,
    git_plugin_identities: frozenset[tuple[str, str]] = frozenset(),
) -> frozenset[tuple[str, str]] | None:
    """Validate exact plugin identity shapes and reject duplicate identities."""
    if not isinstance(plugins, list) or not plugins:
        return None
    identities: set[tuple[str, str]] = set()
    for plugin in plugins:
        if not isinstance(plugin, dict):
            return None
        npm_package = (
            set(plugin) == {"type", "target", "version"}
            and plugin["type"] == "package"
            and isinstance(plugin["target"], str)
            and isinstance(plugin["version"], str)
            and re.fullmatch(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?", plugin["version"])
            and plugin["target"].endswith(f"@{plugin['version']}")
            and (not plugin["target"].startswith("@yohi/freedom@")
                 or (plugin["target"] == FREEDOM_PERMISSION_V3_PACKAGE
                     and plugin["version"] == "0.10.0"))
        )
        git_package = (
            set(plugin) == {"type", "target", "version"}
            and plugin["type"] == "package"
            and isinstance(plugin["target"], str)
            and isinstance(plugin["version"], str)
            and re.fullmatch(r"[0-9a-f]{40}", plugin["version"]) is not None
            and (plugin["target"], plugin["version"]) in git_plugin_identities
        )
        if npm_package or git_package:
            identity = ("package", plugin["target"])
        elif (set(plugin) == {"type", "path"}
                and plugin["type"] == "local"
                and isinstance(plugin["path"], str)
                and os.path.isabs(plugin["path"])
                and ".." not in Path(plugin["path"]).parts):
            identity = ("local", plugin["path"])
        else:
            return None
        if identity in identities:
            return None
        identities.add(identity)
    return frozenset(identities)


def _validate_freedom_nexus_binding(source: dict) -> None:
    """Require the Nexus declaration that the v3 allow rules depend on.

    ``dependencies.mcp`` must be a list holding one server named exactly
    ``nexus``, with no other name that normalizes to that namespace. Its
    command and args must match the pinned contract, and ``codemode`` must be
    ``False``. Any violation raises ``RuntimeError`` through ``stop``.
    """
    dependencies = source.get("dependencies")
    servers = dependencies.get("mcp") if isinstance(dependencies, dict) else None
    if not isinstance(servers, list):
        stop(f"{FREEDOM_PERMISSION_V3_KEY} requires APM dependencies.mcp")
    normalized_nexus = [
        entry for entry in servers
        if isinstance(entry, dict) and isinstance(entry.get("name"), str)
        and re.sub(r"[^a-zA-Z0-9_-]", "_", entry["name"]) == "nexus"
    ]
    nexus = [entry for entry in servers
             if isinstance(entry, dict) and entry.get("name") == "nexus"]
    if len(normalized_nexus) != 1 or len(nexus) != 1:
        stop(f"{FREEDOM_PERMISSION_V3_KEY} Nexus namespace is missing or colliding")
    server = nexus[0]
    if (server.get("command") != "npx"
            or server.get("args") != ["-y", FREEDOM_NEXUS_APM_PACKAGE, "http-bridge"]):
            stop(f"{FREEDOM_PERMISSION_V3_KEY} requires the pinned Nexus 3.0.1 APM contract")
    # The built-in Freedom profiles deny `execute`, so Code Mode MCP tools are
    # unreachable. Only direct tools make the allow rules effective.
    if server.get("codemode") is not False:
        stop(f"{FREEDOM_PERMISSION_V3_KEY} requires codemode: false on the Nexus server")


def _freedom_permission_v3(source: dict) -> tuple[bool, dict[str, object] | None]:
    """Validate the Freedom-only SSOT block and return its policy if enabled."""
    if FREEDOM_PERMISSION_V3_KEY not in source:
        return False, None
    selection = source[FREEDOM_PERMISSION_V3_KEY]
    if (not isinstance(selection, dict)
            or not {"enabled"} <= set(selection) <= {"enabled", "policy"}
            or type(selection["enabled"]) is not bool):
        stop(f"{FREEDOM_PERMISSION_V3_KEY} fields are invalid")
    enabled = selection["enabled"]
    policy = None
    if "policy" in selection:
        candidate = selection["policy"]
        git_plugin_identities = _declared_git_plugin_identities(source)
        expected_plugin_identities = _declared_host_plugin_identities(
            source, git_plugin_identities=git_plugin_identities,
        )
        agents = candidate.get("agents") if isinstance(candidate, dict) else None
        has_identity_opt_in = (
            isinstance(agents, dict)
            and any(
                isinstance(override, dict)
                and bool({"worktree", "documents"} & set(override))
                for override in agents.values()
            )
        )
        if has_identity_opt_in and expected_plugin_identities is None:
            stop(f"{FREEDOM_PERMISSION_V3_KEY}.policy is invalid")
        if not _valid_freedom_policy(
            candidate,
            git_plugin_identities=git_plugin_identities,
            expected_plugin_identities=expected_plugin_identities,
        ):
            stop(f"{FREEDOM_PERMISSION_V3_KEY}.policy is invalid")
        policy = cast(dict[str, object], candidate)
    if enabled:
        if policy is None:
            stop(f"{FREEDOM_PERMISSION_V3_KEY}.policy is required when enabled")
        _validate_freedom_nexus_binding(source)
    return enabled, policy


def _valid_deployed_freedom(package: str, options: dict) -> bool:
    """Accept the shape of a Freedom entry written by this or an earlier SSOT.

    This also validates the live config that the next sync replaces, so it must
    not depend on the current pin or tool list. The projection from apm.yml is
    where the policy content is enforced.
    """
    policy = options.get("policy")
    return (FREEDOM_DEPLOYED_PIN.fullmatch(package) is not None
            and set(options) == {"policy"}
            and isinstance(policy, dict)
            and type(policy.get("version")) is int)


def _valid_aegis_audit(value: object) -> bool:
    return (isinstance(value, dict) and set(value) == {"enabled", "path"}
            and value["enabled"] is True
            and value["path"] == "{env:HOME}/.local/state/opencode-v2/aegis-audit.jsonl")


def _valid_host_plugin(entry: object) -> bool:
    if isinstance(entry, str):
        return bool(entry)
    if not isinstance(entry, dict) or set(entry) != {"package", "options"}:
        return False
    package = entry["package"]
    options = entry["options"]
    if not isinstance(package, str) or not package or not isinstance(options, dict):
        return False
    justice = HOST_V2_PLUGIN_PACKAGE_NAMES["justice"]
    freedom = HOST_V2_PLUGIN_PACKAGE_NAMES["freedom"]
    if package.startswith((f"{justice}-", f"{freedom}-")):
        return False
    if package == justice or package.startswith(f"{justice}@"):
        return _valid_justice_options(options)
    if package == freedom or package.startswith(f"{freedom}@"):
        return _valid_deployed_freedom(package, options)
    return True


def valid_host_plugin_list(value: object) -> bool:
    """Accept legacy strings and {package, options} plugin entries."""
    return isinstance(value, list) and all(_valid_host_plugin(entry) for entry in value)


def _validate_plugin_options(selection: dict) -> None:
    validators = (
        ("justice_presets", _valid_justice_presets),
        ("justice_delegation", _valid_justice_delegation),
        ("justice_follow_session_move", _valid_justice_follow_session_move),
        ("justice_session_state", _valid_justice_session_state),
        ("justice_diagnostics", _valid_justice_diagnostics),
    )
    for name, validator in validators:
        if name in selection and not validator(selection[name]):
            stop(f"x-host-v2-plugins.{name} is invalid")


def _empty_legacy_plugin_declaration(source: dict) -> bool:
    opencode = source.get("x-opencode")
    plugins = opencode.get("plugins") if isinstance(opencode, dict) else None
    return (isinstance(plugins, dict) and set(plugins) == {"packages"}
            and isinstance(plugins["packages"], list) and not plugins["packages"])


def _aegis_audit_config(source: dict) -> dict[str, object] | None:
    opencode = source.get("x-opencode")
    if not isinstance(opencode, dict) or not isinstance(opencode.get("plugins"), dict):
        return None
    if _empty_legacy_plugin_declaration(source):
        return None
    try:
        definition = plugin_definitions(source).get(HOST_V2_PLUGIN_PACKAGE_NAMES["aegis"])
    except RuntimeError as exc:
        stop(str(exc))
    if definition is None:
        return None
    options = definition["options"]
    config = options.get("config")
    if config is None:
        return None
    if not isinstance(config, dict) or set(config) != {"audit"}:
        stop("x-opencode.plugins.@yohi/aegis.options.config is invalid")
    audit = config["audit"]
    if not _valid_aegis_audit(audit):
        stop("x-opencode.plugins.@yohi/aegis.options.config.audit is invalid")
    return cast(dict[str, object], audit)


def _validate_aegis_selection(
    source: dict, selection: dict, allowlist: list[str],
) -> dict[str, object] | None:
    legacy = selection.get("aegis_audit")
    canonical = _aegis_audit_config(source)
    if legacy is not None and canonical is not None and legacy != canonical:
        stop("Aegis audit settings conflict between x-opencode.plugins and x-host-v2-plugins")
    if "aegis_audit" in selection and not _valid_aegis_audit(legacy):
        stop("x-host-v2-plugins.aegis_audit is invalid")
    if "aegis" in allowlist and canonical is None and legacy is None:
        stop("Aegis audit settings are required via x-host-v2-plugins.aegis_audit or x-opencode.plugins")
    if "aegis" not in allowlist and "aegis_audit" in selection:
        stop("x-host-v2-plugins.aegis_audit requires aegis in the allowlist")
    return canonical if canonical is not None else legacy


def _plugin_selection(source: dict) -> tuple[bool, list[str]] | None:
    if "x-host-v2-plugins" not in source:
        return None
    selection = source["x-host-v2-plugins"]
    required = {"enabled", "allowlist"}
    optional = {
        "justice_presets", "justice_delegation", "justice_follow_session_move",
        "justice_session_state", "justice_diagnostics", "aegis_audit",
    }
    if (not isinstance(selection, dict)
            or not required <= set(selection) <= required | optional):
        stop("x-host-v2-plugins fields are invalid")
    _validate_plugin_options(selection)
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
    _validate_aegis_selection(source, selection, allowlist)
    if enabled and not allowlist:
        stop("enabled Host V2 plugin selection must include at least one plugin")
    return enabled, allowlist


def _project_plugin_declarations(
    source: dict, allowlist: list[str], *,
    freedom_policy: dict[str, object] | None = None,
) -> list[HostPlugin]:
    try:
        declarations = plugin_definitions(source)
    except RuntimeError as exc:
        if _empty_legacy_plugin_declaration(source):
            declarations = {}
        else:
            stop(str(exc))
    projected: list[HostPlugin] = []
    selection = source["x-host-v2-plugins"]
    for plugin_id in allowlist:
        package_name = HOST_V2_PLUGIN_PACKAGE_NAMES[plugin_id]
        definition = declarations.get(package_name)
        if definition is None:
            stop(f"enabled {plugin_id} plugin must have exactly one APM plugin declaration")
        package_pin = definition["package"]
        options = deepcopy(definition["options"])
        if plugin_id == "freedom" and "policy" in options:
            stop("Freedom Permission v3 policy must not be defined in shared x-opencode plugin options")
        if plugin_id == "justice":
            for key, source_key in (
                ("presets", "justice_presets"),
                ("delegation", "justice_delegation"),
                ("followSessionMove", "justice_follow_session_move"),
                ("sessionState", "justice_session_state"),
                ("diagnostics", "justice_diagnostics"),
            ):
                if source_key in selection:
                    options[key] = deepcopy(selection[source_key])
        elif plugin_id == "aegis":
            audit = _validate_aegis_selection(source, selection, allowlist)
            if audit is None:
                stop("Aegis audit settings are required via x-host-v2-plugins.aegis_audit or x-opencode.plugins")
            options["config"] = {"audit": deepcopy(audit)}
        elif plugin_id == "freedom" and freedom_policy is not None:
            if package_pin != FREEDOM_PERMISSION_V3_PACKAGE:
                stop(
                    "Freedom Permission v3 requires the pinned "
                    f"{FREEDOM_PERMISSION_V3_PACKAGE} package"
                )
            options["policy"] = deepcopy(freedom_policy)
        if options:
            projected.append({"package": package_pin, "options": options})
        else:
            projected.append(package_pin)
    return projected


def project_host_plugins(
    source: dict, *, runtime_profile: str | None = None,
) -> list[HostPlugin]:
    """Project only explicitly enabled, allowlisted Host V2 plugins."""
    if runtime_profile not in (None, "personal", "work"):
        stop("Host V2 runtime profile is invalid")
    freedom_enabled, freedom_policy = _freedom_permission_v3(source)
    selection = _plugin_selection(source)
    if selection is None:
        if freedom_enabled:
            stop(f"{FREEDOM_PERMISSION_V3_KEY} requires Host V2 Freedom selection")
        return []
    enabled, allowlist = selection
    if not enabled:
        if freedom_enabled:
            stop(f"{FREEDOM_PERMISSION_V3_KEY} requires enabled Host V2 plugin selection")
        return []
    if freedom_enabled and "freedom" not in allowlist:
        stop(f"{FREEDOM_PERMISSION_V3_KEY} requires Freedom in the Host V2 allowlist")
    policy = freedom_policy if freedom_enabled and runtime_profile == "personal" else None
    return _project_plugin_declarations(source, allowlist, freedom_policy=policy)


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


def _validate_apm_manifest_metadata(parsed: dict) -> tuple[list, dict | None]:
    targets = parsed.get("targets")
    if (not isinstance(targets, list)
            or not all(isinstance(target, str) and target for target in targets)
            or "opencode" not in targets):
        stop("APM SSOT targets must include opencode")
    executables = parsed.get("executables")
    if executables is not None and not isinstance(executables, dict):
        stop("APM SSOT executables policy must be a mapping")
    if not isinstance(parsed.get("name"), str) or not parsed["name"]:
        stop("APM SSOT name is missing")
    return targets, executables


def prepare_apm_manifest(
    *, complete_locked_sources: bool = False,
    runtime_profile: str | None = None,
) -> tuple[dict, str, list[HostPlugin]]:
    """Project only APM-owned fields out of the anchor-bearing source SSOT."""
    parsed = _load_apm_source()
    host_plugins = project_host_plugins(parsed, runtime_profile=runtime_profile)
    dependencies = parsed["dependencies"]
    packages, servers = dependencies.get("apm"), dependencies.get("mcp")
    if not isinstance(packages, list) or not isinstance(servers, list):
        stop("APM SSOT must contain dependencies.apm and dependencies.mcp lists")
    targets, executables = _validate_apm_manifest_metadata(parsed)
    if not packages and not servers:
        stop("APM SSOT has no dependencies to synchronize")
    if any(not isinstance(item, (str, dict)) for item in [*packages, *servers]):
        stop("APM SSOT dependencies contain an unsupported entry")
    # Legacy Host-only staging retains its existing exclusion. Profile
    # staging also feeds APM's strict MCP-only preflight, which inspects
    # every locked package source, including those without MCPs. The
    # code-review package is present at its locked commit even though its
    # path was absent at a newer upstream revision (CI 48743801068).
    # Keep the complete declaration set; the pinned frozen install must
    # restore and verify it, never resolve the moving upstream ref.
    projected_packages = list(packages) if complete_locked_sources else _project_apm_packages(packages)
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


def stage_shared_commands(stage: Path) -> None:
    """One writer for commands: add local command originals to the APM snapshot."""
    source = REPO / "agent-commands"
    if not source.exists():
        return
    if source.is_symlink() or not source.is_dir():
        stop("unsafe shared command source")
    target = check_chain(stage, COMMANDS_ADAPTER_PATH)
    target.mkdir(parents=True, exist_ok=True)
    for item in sorted(source.glob("*.md")):
        if item.is_symlink() or not item.is_file():
            stop("unsafe shared command source file")
        dest = check_chain(stage, f"{COMMANDS_ADAPTER_PATH}/{item.name}")
        if dest.exists():
            if not dest.is_file():
                stop("unsafe staged command destination")
            # APM owns an existing same-name command; never overwrite it.
            continue
        shutil.copyfile(item, dest)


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
    private = config_directory(home)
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


def _validate_receipt_fields(prior: dict) -> None:
    """Validate provenance; accept legacy hash fields without consulting them."""
    allowed_fields = {
        "snapshot", "mcp_sha256", "plugins_sha256", "apm_version", "source",
        "projected_mcp",
    }
    if set(prior) - allowed_fields:
        stop("APM ownership receipt contains unsupported fields")
    if prior.get("source") != APM_SOURCE_FILE:
        stop("APM ownership receipt source is invalid")
    version = prior.get("apm_version")
    if (not isinstance(version, list) or len(version) != 3
            or any(type(part) is not int or part < 0 for part in version)):
        stop("APM ownership receipt version is invalid")
    if "projected_mcp" in prior:
        names = prior["projected_mcp"]
        if (not isinstance(names, list)
                or any(not isinstance(name, str) or not name for name in names)
                or len(names) != len(set(names))):
            stop("APM projected MCP ownership receipt is invalid")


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
            or not isinstance(staged_mcp.get("servers"), dict)):
        stop("APM snapshot MCP ownership mismatch")
    raw_names = set(staged_mcp["servers"])
    # Legacy receipts own the entire raw inventory. Profile receipts instead
    # record the exact published native keys, without changing the raw snapshot.
    owned_names = set(prior["projected_mcp"]) if "projected_mcp" in prior else raw_names
    if not owned_names <= raw_names or set(servers) != owned_names:
        stop("APM snapshot MCP ownership mismatch")
    staged_plugins = staged.get("plugins", [])
    if not isinstance(staged_plugins, list):
        stop("APM snapshot Plugin structure is invalid")


def validate_receipt(
    home: Path, prior: dict, servers: dict,
) -> None:
    _validate_receipt_fields(prior)
    _validate_receipt_snapshot(home, prior, servers)


def preflight(
    home: Path, *, allow_missing_config: bool = False,
    runtime_profile: str | None = None,
) -> tuple[dict, dict, dict, list[HostPlugin], dict, str, list[HostPlugin]]:
    """Run the Host V2 ownership, adapter, and SSOT checks.

    With ``allow_missing_config`` (the --apply writer) a validated fresh
    machine is bootstrapped: the read-only path validation happens first, and
    only then the missing private area is created and the missing live
    config is treated as empty so the atomic writer deploys it. The
    read-only --check requires a validated installed area.
    """
    validate_host_paths(home)
    private = config_directory(home)
    config_path = private / OPENCODE_JSON_FILE
    if allow_missing_config and not private.exists():
        # Fresh unlinked hosts are supported before explicit root migration.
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
    if not valid_host_plugin_list(plugins):
        stop("V2 plugins configuration contains invalid entries")
    state_path = private / APM_STATE_FILE
    prior = (
        read_object(state_path, root=private)
        if state_path.exists() or state_path.is_symlink()
        else None
    )
    if prior is not None:
        validate_receipt(home, prior, servers)
    elif servers:
        stop("unmanaged V2 MCP entries exist; refusing overwrite")
    elif plugins:
        stop("unmanaged V2 plugin entries exist; refusing overwrite")
    for name, settings in servers.items():
        if (not isinstance(name, str) or not name or not isinstance(settings, dict)
                or settings.get("type") not in ("local", "remote")
                or ("disabled" in settings and type(settings["disabled"]) is not bool)):
            stop(f"V2 MCP server structure is invalid: {name}")
    for name in ("skills", "commands", AGENTS_FILE):
        destination_ok(private / name, prior, name)
    manifest, rendered, host_plugins = prepare_apm_manifest(
        runtime_profile=runtime_profile)
    return config, mcp, servers, plugins, manifest, rendered, host_plugins


def _run_managed_writer(
    stage: Path, home: Path, version: str, runtime_profile: str | None = None,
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
    if runtime_profile is not None:
        command.extend(("--runtime-profile", runtime_profile))
    lock_fd = os.environ.get("DOTFILES_V3_LOCK_FD")
    try:
        pass_fds = (int(lock_fd),) if lock_fd is not None else ()
    except ValueError:
        stop("invalid shared apply lock descriptor; refusing to write")
    started = time.monotonic()
    result = run_bounded(
        command, cwd=REPO, text=True, timeout=HOST_WRITER_TIMEOUT,
        pass_fds=pass_fds, stdin=subprocess.DEVNULL,
    )
    if result.stdout:
        sys.stdout.write(result.stdout)
    if result.returncode != 0:
        elapsed = time.monotonic() - started
        stop(f"managed Host V2 writer failed (exit={result.returncode}, "
             f"reason={_writer_failure_reason(result)}, elapsed={elapsed:.1f}s); "
             "the runtime profile remains pending; inspect the receipt and "
             "rerun make sync after resolving the cause")


def apply(apm: str, home: Path, version: str, runtime_profile: str | None = None) -> None:
    from profile_deploy import require_writer_profile

    require_writer_profile(home, runtime_profile)
    print(sync_native_tui(home))
    _, _, _, _, _, rendered, _ = preflight(
        home, allow_missing_config=True, runtime_profile=runtime_profile)
    if runtime_profile is not None:
        _, rendered, _ = prepare_apm_manifest(
            complete_locked_sources=True, runtime_profile=runtime_profile)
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
        if runtime_profile is not None:
            from profile_clients import replay_project_stage

            replay_project_stage(stage, apm, with_codex=True, compile_host=True)
        else:
            with isolated_apm_env() as environment:
                for args in (["install", "--frozen", "--root", str(stage), "--target", "opencode"],
                             ["compile", "--root", str(stage), "--target", "opencode"]):
                    # Preserve the legacy writer's exact invocation contract.
                    subprocess.run([apm, *args], cwd=stage, env=environment, check=True)
        normalize_host_v2_stage(stage)
        stage_shared_commands(stage)
        client_plans = []
        if runtime_profile is not None:
            from profile_clients import prepare_clients

            client_plans = prepare_clients(stage, home, runtime_profile, apm)
        # The staged git worktree exists only to back APM's deployed-file
        # gitignore check while APM runs; it is not part of the snapshot.
        shutil.rmtree(stage / ".git", ignore_errors=True)
        # Ownership merge, snapshot promotion, adapter swap and both receipts
        # belong to the single managed writer, not to this stage builder.
        _progress_stage("opencode: host-writer", lambda: _run_managed_writer(
            stage, home, version, runtime_profile))
        # Refresh only after the managed writer has validated and published
        # the stage. The prior snapshot/receipt identify stale owned skills;
        # unrelated runtime entries remain untouched.
        _progress_stage("opencode: runtime-skills",
                        lambda: refresh_runtime_skills(stage,
                                                       previously_managed=previously_managed))
        print(sync_native_tui(home, write=True))
        if runtime_profile is not None:
            from profile_clients import publish_client

            for plan in client_plans:
                publish_client(plan)
    finally:
        # The stage was either consumed into the snapshot by the writer or is
        # abandoned after a failure; it is unpublished process scaffolding.
        shutil.rmtree(stage, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true", help="read-only compatibility check")
    group.add_argument("--apply", action="store_true", help="explicit APM staging and V2-only sync")
    parser.add_argument("--runtime-profile", choices=("personal", "work"))
    args = parser.parse_args()
    if args.runtime_profile is not None and not args.apply:
        parser.error("--runtime-profile requires --apply")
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
        print(sync_native_tui(home))
        print(f"CHECK_ONLY: APM-only manifest valid; "
              f"{len(manifest['dependencies']['apm'])} packages, "
              f"{len(manifest['dependencies']['mcp'])} MCP entries, "
              f"selected plugins={len(host_plugins)}; "
              f"normalized SHA-256={hashlib.sha256(rendered.encode()).hexdigest()}")
        print("No files changed; this does not resolve or execute dependencies.")
        return 0
    with apply_lock(home):
        apm = os.environ.get("HOST_V2_APM_BIN", "apm")
        version = apm_version(apm)
        expected_version = expected_apm_version()
        if version != expected_version:
            stop(f"APM version {version} does not match the manifest pin "
                 f"{expected_version}")
        print(f"APM {version}; source={REPO / 'apm.yml'}; target=opencode")
        apply(apm, home, version, args.runtime_profile)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError) as exc:
        print(f"APM_HOST_V2_STOP: {exc}", file=sys.stderr)
        sys.exit(1)
