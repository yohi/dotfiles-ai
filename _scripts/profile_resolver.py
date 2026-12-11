"""Pure runtime profile resolution/projection. No live config writer.

Inputs must come from the strict manifest loader and verified APM stage.
Activation is intentionally separate from this module (Issue #204).
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

PROFILE_ENV = "DOTFILES_AI_PROFILE"
PROFILE_NAMES = frozenset({"personal", "work"})
# APM 0.40.0 SafeMCPInstaller does not pass an explicit name for an
# unscoped registry path; MCPClientAdapter.determine_config_key returns
# its final component. Self-defined names remain untouched.
# This is an explicit, reviewed alias, not a generic basename heuristic.
REGISTRY_NATIVE_ALIASES = {
    "atlassian-mcp-server": "com.atlassian/atlassian-mcp-server",
}


class ProfileError(RuntimeError):
    """Invalid or incomplete profile contract."""


@dataclass(frozen=True)
class RuntimeProfile:
    name: str
    mcp: frozenset[str]
    providers: frozenset[str]
    individual_control: bool
    default_model: str
    disabled_models: frozenset[str]


def _mapping(value: Any, keys: set[str], label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != keys:
        raise ProfileError(f"invalid {label} mapping")
    return value


def _ids(value: Any, label: str) -> frozenset[str]:
    if not isinstance(value, list) or any(
        not isinstance(x, str) or not x or x != x.strip() for x in value
    ):
        raise ProfileError(f"invalid {label} IDs")
    result = frozenset(value)
    if len(result) != len(value):
        raise ProfileError(f"duplicate {label} IDs")
    return result


def select_profile(env: Mapping[str, str], file_value: str | None) -> str:
    """Accept already-read values; never source a shell file here."""
    process_value = env.get(PROFILE_ENV)
    if process_value is not None and file_value is not None and process_value != file_value:
        raise ProfileError("conflicting runtime profile declarations")
    selected = process_value if process_value is not None else file_value
    if selected is None or selected not in PROFILE_NAMES:
        raise ProfileError("set DOTFILES_AI_PROFILE to personal or work")
    return selected


def _catalog_ids(manifest: Mapping[str, Any]) -> tuple[frozenset[str], frozenset[str]]:
    try:
        mcp = manifest["dependencies"]["mcp"]
        host = manifest["x-opencode"]["host"]
        if not isinstance(mcp, list):
            raise ProfileError("invalid MCP catalog")
        ids = [entry if isinstance(entry, str) else entry["name"] for entry in mcp]
        servers = _ids(ids, "MCP catalog")
        builtin = _ids(host["enabled_providers"], "provider catalog")
        native = _ids(host["native_providers"], "native provider catalog")
        if builtin & native:
            raise ProfileError("overlapping provider catalog")
        return servers, builtin | native
    except (KeyError, TypeError) as exc:
        raise ProfileError("invalid profile source catalog") from exc


def _model_provider(value: Any) -> str:
    if not isinstance(value, str) or value != value.strip():
        raise ProfileError("invalid model ID")
    provider, sep, model = value.partition("/")
    if not sep or not provider or not model:
        raise ProfileError("invalid model ID")
    return provider


def resolve_profile(manifest: Mapping[str, Any], name: str) -> RuntimeProfile:
    """Validate both declarations so a malformed inactive profile cannot hide."""
    if name not in PROFILE_NAMES:
        raise ProfileError("unknown runtime profile")
    servers, providers = _catalog_ids(manifest)
    profiles = _mapping(manifest.get("x-runtime-profiles"), set(PROFILE_NAMES), "profiles")
    resolved: dict[str, RuntimeProfile] = {}
    for profile_name, raw in profiles.items():
        item = _mapping(raw, {"mcp", "providers", "models"}, "profile")
        mcp = _ids(_mapping(item["mcp"], {"enabled"}, "mcp")["enabled"], "MCP")
        enabled = _ids(_mapping(item["providers"], {"enabled"}, "providers")["enabled"], "provider")
        if not mcp <= servers or not enabled or not enabled <= providers:
            raise ProfileError("unknown MCP/provider ID or empty provider selection")
        models = _mapping(item["models"], {"individual_control", "default", "disabled"}, "models")
        individual = models["individual_control"]
        disabled = _ids(models["disabled"], "disabled model")
        default = models["default"]
        if type(individual) is not bool or (not individual and disabled):
            raise ProfileError("invalid model control mode")
        if _model_provider(default) not in enabled or default in disabled:
            raise ProfileError("default model is outside the profile")
        if any(_model_provider(model) not in enabled for model in disabled):
            raise ProfileError("disabled model is outside the profile")
        resolved[profile_name] = RuntimeProfile(
            profile_name, mcp, enabled, individual, default, disabled,
        )
    return resolved[name]


def native_mcp_identity(
    native_keys: set[str], expected_ids: frozenset[str], *, target: str,
) -> dict[str, str]:
    """Map native keys to locked declaration IDs without rewriting native rows.

    Accept the explicit pinned registry spelling (or its full declaration ID)
    only when that declaration is expected. Reject collisions, unknown keys
    and every missing declaration. Never disclose untrusted native key text.
    """
    identity: dict[str, str] = {}
    seen: set[str] = set()
    duplicates: set[str] = set()
    unexpected = 0
    for key in native_keys:
        logical = REGISTRY_NATIVE_ALIASES.get(key, key)
        if key in expected_ids and key != logical and logical in expected_ids:
            # A future self-defined declaration colliding with the registry's
            # native name needs an explicit contract change.
            duplicates.add(logical)
            continue
        if logical not in expected_ids:
            unexpected += 1
            continue
        if logical in seen:
            duplicates.add(logical)
        seen.add(logical)
        identity[key] = logical
    missing = expected_ids - seen
    if missing or duplicates or unexpected:
        raise ProfileError(
            f"{target}: MCP stage inventory mismatch; "
            f"missing={','.join(sorted(missing)) or 'none'}; "
            f"duplicate={','.join(sorted(duplicates)) or 'none'}; "
            f"unexpected_count={unexpected}"
        )
    return identity


def project_mcp(
    servers: Mapping[str, dict[str, Any]],
    profile: RuntimeProfile,
    expected_ids: frozenset[str],
    *,
    native_disabled: bool,
    target: str = "MCP",
) -> dict[str, dict[str, Any]]:
    """Project verified managed rows only, never unmanaged client config.

    The adapter must supply the actual expected target inventory (including
    documented target exclusions), not infer it from the artifact itself.
    All clients receive only admitted rows. For OpenCode, native_disabled
    additionally validates the native disabled flag; it does not retain excluded rows.
    """
    identity = native_mcp_identity(set(servers), expected_ids, target=target)
    result: dict[str, dict[str, Any]] = {}
    for server_id, row in servers.items():
        if not isinstance(row, dict):
            raise ProfileError("invalid staged MCP row")
        if native_disabled and "disabled" in row and type(row["disabled"]) is not bool:
            raise ProfileError("invalid staged MCP disabled flag")
        if identity[server_id] in profile.mcp:
            if native_disabled and row.get("disabled") is True:
                raise ProfileError("profile requires an APM-disabled MCP")
            result[server_id] = deepcopy(row)
    return result


def project_host_models(
    rendered: Mapping[str, Any],
    profile: RuntimeProfile,
    native_ids: frozenset[str],
) -> dict[str, Any]:
    """Narrow the existing validated Host render; do not create provider routes."""
    catalog = rendered.get("providers")
    if not isinstance(catalog, dict) or set(catalog) & native_ids:
        raise ProfileError("invalid rendered provider catalog")
    if not profile.providers <= (set(catalog) | native_ids):
        raise ProfileError("profile provider absent from rendered catalog")
    selected = {key: deepcopy(value) for key, value in catalog.items() if key in profile.providers}
    for full_id in profile.disabled_models:
        provider, model = full_id.split("/", 1)
        entry = selected.get(provider)
        models = entry.get("models") if isinstance(entry, dict) else None
        if not isinstance(models, dict) or model not in models:
            raise ProfileError("disabled model absent from static rendered catalog")
        del models[model]
    provider, model = profile.default_model.split("/", 1)
    entry = selected.get(provider)
    if not isinstance(entry, dict) or not isinstance(entry.get("models"), dict):
        raise ProfileError("default model must be in the static rendered catalog")
    if model not in entry["models"]:
        raise ProfileError("default model absent from rendered catalog")
    return {
        **deepcopy(dict(rendered)),
        "model": profile.default_model,
        "providers": selected,
        "policies": [
            {"action": "provider.use", "resource": "*", "effect": "deny"},
            *(
                {"action": "provider.use", "resource": key, "effect": "allow"}
                for key in sorted(profile.providers)
            ),
        ],
    }
