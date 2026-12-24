#!/usr/bin/env python3
"""V3 single entry for the canonical apm.yml manifest and its pinned versions.

This module is the strict reader for the alias-free SSOT that the V3
simplification (design §4.2/§4.3) introduces:

- ``load_manifest(path)`` loads a regular file of at most 2 MiB with strict
  YAML rules matching pinned APM 1.0.1 (req-mf-020(b), req-ext-001): YAML
  anchors/aliases are rejected, duplicate top-level keys are rejected, and
  unknown top-level keys are rejected (APM itself only warns; we fail closed).
- ``read_versions(manifest)`` validates and returns the pinned tool versions
  from the ``x-versions`` extension.

CLI (stdout is data, diagnostics go to stderr):

- ``--versions``                   print the pinned versions as JSON
- ``--bootstrap-version NAME``     print one pinned version (apm|opencode|uv)
                                   using only the Python standard library (runs
                                   before PyYAML is importable, for the Make
                                   bootstrap that prepares ``uv`` before ``uv
                                   sync --locked``, and for the PyYAML-free
                                   offline Host V2 installer)
- ``--manifest PATH``              SSOT path override (default: repo apm.yml)
- ``--target host|sandbox --check``            read-only compatibility check
- ``--target host --apply --stage PATH``       apply from a pre-validated stage
- ``--target sandbox --render --output PATH``  render the isolated sandbox config

The Task 3 renderer (design §4.3) is the single entry point for the native
OpenCode V2 config: ``render_opencode_config(manifest, target)`` is pure and
never generates MCP definitions, ``merge_host_config(...)`` applies the §4.1
ownership rules, and ``validate_config(config)`` enforces the output
structure. Existing safe logic is reused by importlib (sync_models.py,
sync_apm.py, prepare_opencode_v2.py, oc2_native.py) instead of being
duplicated. Secrets are never resolved, echoed, or materialized.

Exit codes (design §4.3): 0 success, 1 contract/IO violation, 2 usage error.
Diagnostics never echo secret values, tokens, or raw configuration.

References for the pinned APM behaviour are recorded in the v3 simplification
design document (§4.2) and verified against microsoft/apm v1.0.1.
"""
from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
import uuid
from pathlib import Path
from types import ModuleType
from typing import Any, NoReturn, cast

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from v3_apply_lock import apply_lock  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = REPO_ROOT / "apm.yml"
MAX_MANIFEST_BYTES = 2 * 1024 * 1024

EXIT_OK = 0
EXIT_CONTRACT = 1
EXIT_USAGE = 2

# Top-level keys of the pinned APM 1.0.1 manifest schema
# (src/apm_cli/models/apm_package.py::_KNOWN_TOP_LEVEL_KEYS, OpenAPM v0.1 §3).
APM_STANDARD_KEYS = frozenset({
    "$schema", "name", "version", "description", "author", "license",
    "default_host", "target", "targets", "type", "scripts", "includes",
    "registries", "replace", "dependencies", "devDependencies", "compilation",
    "policy", "marketplace", "marketplaces", "allowExecutables", "executables",
    "lifecycle", "homepage", "repository", "keywords", "tags", "build",
    "manifestVersion", "schemaVersion",
})

# Vendor extension predicate of pinned APM 1.0.1
# (src/apm_cli/models/extension_keys.py, req-ext-001).
_EXTENSION_KEY_RE = re.compile(r"^x-[a-z][a-z0-9-]*$")

# Project-specific top-level keys that stay only until their consumers are
# replaced by the V3 tasks and deleted in Task 5 (design §5). Task 1's
# inventory names the live consumers:
#   - V1 OpenCode config passthrough (generate-opencode-jsonc.py):
#     default_agent, agent, shell, snapshot, plugin, disabled_providers,
#     permission, compaction, tool_output, share, lsp, instructions, watcher,
#     enabled_providers, experimental
#   - shared model catalog (V1 generator, V2 sync, Sandbox loaders, tests):
#     provider
#   - Host V2 + Sandbox selection (sync_models.py, oc2_native.py): opencode_v2
#   - legacy listing blocks with no remaining reader; Task 5 deletion
#     candidates: skills, exports
# This set must shrink as migration lands: when a key's last consumer is
# retired, remove the key from apm.yml AND from this set together.
LEGACY_PROJECT_KEYS = frozenset({
    "default_agent", "agent", "shell", "snapshot", "plugin", "disabled_providers",
    "permission", "compaction", "tool_output", "share", "lsp", "instructions",
    "watcher", "enabled_providers", "experimental", "provider", "opencode_v2",
    "skills", "exports",
})

VERSION_KEYS = ("apm", "opencode", "uv")
# Strict pinned scalars: exact X.Y.Z or prerelease X.Y.Z-<token>/build
# metadata; no "latest", no ranges, no leading "v", no whitespace.
_VERSION_SCALAR_RE = re.compile(
    r"^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.\-]+)?$"
)


class ManifestContractError(Exception):
    """A manifest that violates the strict V3 SSOT contract (fail closed)."""


# ---------------------------------------------------------------------------
# Strict loading (design §4.3)
# ---------------------------------------------------------------------------

def _read_text(path: Path) -> str:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_MANIFEST_BYTES:
            raise ManifestContractError(
                f"manifest must be a regular file of at most "
                f"{MAX_MANIFEST_BYTES} bytes: {path}"
            )
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ManifestContractError(f"cannot read manifest: {path}") from exc


def _reject_anchors(path: Path, text: str) -> None:
    """Refuse YAML anchors/aliases anywhere in the document (req-mf-020(b)).

    PyYAML expands aliases silently during safe_load, so the token stream is
    scanned without building the document, matching pinned APM 1.0.1
    (models/manifest_io.py::reject_manifest_anchors).
    """
    import yaml  # lazy: the bootstrap path must never import PyYAML

    try:
        for token in yaml.scan(text, Loader=yaml.SafeLoader):
            if isinstance(token, yaml.AnchorToken | yaml.AliasToken):
                kind = "anchor" if isinstance(token, yaml.AnchorToken) else "alias"
                raise ManifestContractError(
                    f"{path} uses a YAML {kind} '{token.value}' on line "
                    f"{token.start_mark.line + 1}; the SSOT must be alias-free"
                )
    except (yaml.YAMLError, RecursionError) as exc:
        raise ManifestContractError(f"{path} is not valid YAML") from exc


def _reject_duplicate_top_keys(path: Path, text: str) -> None:
    """Refuse duplicate mapping keys at every manifest depth.

    Mirrors pinned APM 1.0.1 (models/manifest_io.py
    ::reject_duplicate_manifest_keys); PyYAML alone keeps the last value.
    """
    import yaml  # lazy: see _reject_anchors

    try:
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except (yaml.YAMLError, RecursionError) as exc:
        raise ManifestContractError(f"{path} is not valid YAML") from exc
    def visit(node: yaml.Node) -> None:
        if isinstance(node, yaml.MappingNode):
            first_lines: dict[tuple[str, str], int] = {}
            for key_node, value_node in node.value:
                if (isinstance(key_node, yaml.ScalarNode)
                        and key_node.tag != "tag:yaml.org,2002:merge"):
                    identity = (key_node.tag, key_node.value)
                    line = key_node.start_mark.line + 1
                    if identity in first_lines:
                        raise ManifestContractError(
                            f"{path} declares the mapping key '{key_node.value}' "
                            f"twice (lines {first_lines[identity]} and {line})"
                        )
                    first_lines[identity] = line
                visit(value_node)
        elif isinstance(node, yaml.SequenceNode):
            for child in node.value:
                visit(child)

    if root is not None:
        visit(root)


def _reject_unknown_top_keys(path: Path, data: dict) -> None:
    """Refuse top-level keys that are neither standard, x-*, nor documented
    legacy keys (design §4.3: unknown custom keys fail closed)."""
    unknown = [
        key for key in data
        if not (key in APM_STANDARD_KEYS
                or _EXTENSION_KEY_RE.fullmatch(key)
                or key in LEGACY_PROJECT_KEYS)
    ]
    if unknown:
        raise ManifestContractError(
            f"{path} has unknown top-level key(s) {sorted(unknown)}; "
            "use standard manifest keys, x-[a-z][a-z0-9-]* extensions, or "
            "remove the key"
        )


def load_manifest(path: Path = DEFAULT_MANIFEST) -> dict[str, Any]:
    """Return the strictly-validated SSOT mapping (read-only)."""
    path = Path(path)
    text = _read_text(path)
    _reject_anchors(path, text)
    _reject_duplicate_top_keys(path, text)
    import yaml  # lazy: see _reject_anchors

    try:
        data = yaml.safe_load(text)
    except (yaml.YAMLError, RecursionError) as exc:
        raise ManifestContractError(f"{path} is not valid YAML") from exc
    if not isinstance(data, dict):
        raise ManifestContractError(f"{path} must contain a YAML mapping")
    _reject_unknown_top_keys(path, data)
    return data


# ---------------------------------------------------------------------------
# Pinned versions (design §4.3 / §6)
# ---------------------------------------------------------------------------

def read_versions(manifest: dict[str, Any]) -> dict[str, str]:
    """Validate and return the pinned versions from ``x-versions``.

    The contract: exact keys ``apm``/``opencode``/``uv``, each a strictly
    formed pinned scalar (see _VERSION_SCALAR_RE). Anything else fails closed.
    """
    if not isinstance(manifest, dict):
        raise ManifestContractError("manifest must be a YAML mapping")
    section = manifest.get("x-versions")
    if not isinstance(section, dict):
        raise ManifestContractError("x-versions must be a mapping of pinned versions")
    unexpected = set(section) - set(VERSION_KEYS)
    if unexpected:
        raise ManifestContractError(f"x-versions has unexpected key(s) {sorted(unexpected)}")
    missing = [key for key in VERSION_KEYS if key not in section]
    if missing:
        raise ManifestContractError(f"x-versions lacks required key(s) {missing}")
    versions: dict[str, str] = {}
    for key in VERSION_KEYS:
        value = section[key]
        if not isinstance(value, str) or not _VERSION_SCALAR_RE.fullmatch(value):
            raise ManifestContractError(f"x-versions.{key} is not a pinned version scalar")
        versions[key] = value
    return versions


# ---------------------------------------------------------------------------
# PyYAML-free bootstrap reader (design §6)
# ---------------------------------------------------------------------------

# Accepted bootstrap form is a fixed scalar block:
#   x-versions:
#     apm: "1.0.1"
#     opencode: "2.4.2"
#     uv: "0.11.19"
# Nothing else inside the block: no flow style, no anchors/aliases, no
# trailing comments, no extra keys, no other indentation. Blank lines and
# full-line comments between entries are tolerated only outside the block.
_XVERSIONS_HEADER_RE = re.compile(r"""^(?:x-versions|"x-versions"|'x-versions'):$""")
_XVERSIONS_ENTRY_RE = re.compile(r'^(  [a-z][a-z0-9]+): "([^"]*)"$')
_BLOCK_COMMENT_RE = re.compile(r"^(?:#|\s*$)")


def _bootstrap_service_port(path: Path) -> int:
    """Read the fixed top-level port scalar before the project venv exists."""
    lines = _read_text(path).splitlines()
    matches = [line for line in lines if re.match(
        r"""^(?:x-host-v2-service-port|"x-host-v2-service-port"|'x-host-v2-service-port')\s*:""",
        line,
    )]
    if len(matches) != 1:
        raise ManifestContractError("expected exactly one x-host-v2-service-port scalar")
    match = re.fullmatch(r"x-host-v2-service-port: ([1-9][0-9]{0,4})", matches[0])
    if match is None or not 1024 <= int(match.group(1)) <= 65535:
        raise ManifestContractError("x-host-v2-service-port must be a fixed integer 1024..65535")
    return int(match.group(1))


def _bootstrap_versions(path: Path) -> dict[str, str]:
    """Parse the version block with the standard library only.

    Fail closed on duplicate blocks, duplicate keys, anchors, aliases, flow
    style, unexpected keys, or unpinned values. This reader deliberately does
    NOT validate the rest of the manifest; the full strict load runs once the
    project venv (with PyYAML) exists.
    """
    text = _read_text(path)
    lines = text.splitlines()

    headers = [
        index for index, line in enumerate(lines)
        if _XVERSIONS_HEADER_RE.fullmatch(line)
    ]
    if len(headers) != 1:
        raise ManifestContractError(
            f"{path} must declare exactly one x-versions block "
            f"(found {len(headers)})"
        )
    header = headers[0]

    versions: dict[str, str] = {}
    for line_number, line in enumerate(lines[header + 1:], start=header + 2):
        if _BLOCK_COMMENT_RE.match(line):
            continue
        if line.startswith(" "):
            entry = _XVERSIONS_ENTRY_RE.match(line)
            if entry is None:
                raise ManifestContractError(
                    f"{path} x-versions is not in the fixed bootstrap form "
                    f"(line {line_number})"
                )
            key, value = entry.group(1).strip(), entry.group(2)
            if key not in VERSION_KEYS or key in versions:
                raise ManifestContractError(
                    f"{path} x-versions has unexpected or duplicate key "
                    f"'{key}' (line {line_number})"
                )
            if not _VERSION_SCALAR_RE.fullmatch(value):
                raise ManifestContractError(
                    f"{path} x-versions.{key} is not a pinned version "
                    f"scalar (line {line_number})"
                )
            versions[key] = value
            continue
        # Unindented, non-empty, non-comment line: the block has ended.
        break

    missing = [key for key in VERSION_KEYS if key not in versions]
    if missing:
        raise ManifestContractError(
            f"{path} x-versions lacks required key(s) {missing}"
        )
    return versions


# ---------------------------------------------------------------------------
# OpenCode V2 native rendering (v3 design §4.1/§4.3, plan Task 3)
# ---------------------------------------------------------------------------

# The renderer/merger/validator below are pure functions; every file read or
# write stays in the CLI command handlers. Existing safe logic is reused by
# importlib instead of being duplicated (design §4.3): sync_models.py owns
# the provider/model converters, sync_apm.py owns the plugin selection,
# receipt field rules and JSON hashing, and prepare_opencode_v2.py +
# oc2_native.py own the fail-closed Sandbox selection chain.
#
# The host render reads the x-opencode block (v3 SSOT) and keeps one
# transitional consistency rule per legacy mirror (enabled_providers and
# opencode_v2). The sandbox render reads the legacy opencode_v2 selection
# (its remaining consumer) and compares it against x-opencode.sandbox; the
# migration of that selection source into x-opencode.sandbox is a later task.

class ConfigContractError(RuntimeError):
    """An OpenCode V2 render/merge/validate contract violation (fail closed)."""


_MANAGED_MODEL_KEYS = ("model", "providers", "policies")

_X_OPENCODE_KEYS = frozenset({"host", "sandbox"})
_X_OPENCODE_HOST_KEYS = frozenset({
    "enabled_providers", "native_providers", "default_model",
    "allowed_models",
})
_X_OPENCODE_SANDBOX_KEYS = frozenset({
    "enabled_providers", "default_model",
    "deny_provider_fallback", "deny_guest_auth",
})
_POLICY_EFFECTS = frozenset({"allow", "deny"})
_APM_VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
_CATCH_ALL_DENY = {"action": "provider.use", "resource": "*", "effect": "deny"}

_LAZY_MODULES: dict[str, ModuleType] = {}


def _load_repo_module(
    name: str, relative: str, *, path_prefix: str | None = None,
) -> ModuleType:
    """Load (and cache) a repo helper module by file path, lazily.

    Lazy on purpose: ``--bootstrap-version`` must never import PyYAML or any
    helper module, so these loaders run only inside the target commands.
    """
    module = _LAZY_MODULES.get(name)
    if module is not None:
        return module
    if path_prefix and path_prefix not in sys.path:
        sys.path.insert(0, path_prefix)
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / relative)
    if spec is None or spec.loader is None:
        raise ConfigContractError(f"cannot load the pinned helper module: {relative}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _LAZY_MODULES[name] = module
    return module


def _load_sync_models() -> ModuleType:
    return _load_repo_module(
        "_v3_sync_models", "host/opencode2/sync_models.py",
        path_prefix=str(REPO_ROOT / "host" / "opencode2"),
    )


def _load_sync_apm() -> ModuleType:
    return _load_repo_module(
        "_v3_sync_apm", "host/opencode2/sync_apm.py",
        path_prefix=str(REPO_ROOT / "host" / "opencode2"),
    )


def _load_sandbox_modules() -> tuple[ModuleType, ModuleType]:
    path = str(REPO_ROOT / "sandbox" / "scripts")
    if path not in sys.path:
        sys.path.insert(0, path)
    native = importlib.import_module("oc2_native")
    exporter = importlib.import_module("prepare_opencode_v2")
    return native, exporter


def _string_list(value: object, label: str) -> list[str]:
    if not isinstance(value, list) or any(
            not isinstance(item, str) or not item for item in value):
        raise ConfigContractError(f"{label} must be a list of nonempty strings")
    return list(value)


def _contains_raw_env_reference(value: object) -> bool:
    """True when any string still carries APM's raw ``${env:}`` syntax."""
    if isinstance(value, str):
        return "${env:" in value
    if isinstance(value, dict):
        return any(
            _contains_raw_env_reference(key) or _contains_raw_env_reference(item)
            for key, item in value.items()
        )
    if isinstance(value, (list, tuple)):
        return any(_contains_raw_env_reference(item) for item in value)
    return False


def _validate_model_receipt(prior: dict) -> None:
    """Field checks for model-host-sync-state.json (no filesystem access)."""
    if not isinstance(prior, dict):
        raise ConfigContractError("Host V2 model ownership receipt is not an object")
    if set(prior) - {"source", "managed_sha256"}:
        raise ConfigContractError("Host V2 model ownership receipt contains unsupported fields")
    if prior.get("source") != "apm.yml:opencode_v2":
        raise ConfigContractError("Host V2 model ownership receipt source is invalid")


def _x_opencode_sections(manifest: dict) -> dict:
    """Strict shape checks on the x-opencode block shared by both targets."""
    section = manifest.get("x-opencode")
    if not isinstance(section, dict):
        raise ConfigContractError("x-opencode section is missing from the SSOT")
    unknown = set(section) - _X_OPENCODE_KEYS
    if unknown:
        raise ConfigContractError(f"x-opencode has unexpected key(s) {sorted(unknown)}")
    return section


def _render_host(
    manifest: dict, *, runtime_profile: str | None = None,
) -> dict:
    """Render the Host V2 model/policy/plugin selection from the v3 SSOT."""
    models = _load_sync_models()
    apm = _load_sync_apm()
    section = _x_opencode_sections(manifest)
    host = section.get("host")
    if not isinstance(host, dict):
        raise ConfigContractError("x-opencode.host section is missing from the SSOT")
    unknown = set(host) - _X_OPENCODE_HOST_KEYS
    if unknown:
        raise ConfigContractError(f"x-opencode.host has unexpected key(s) {sorted(unknown)}")

    enabled = _string_list(
        host.get("enabled_providers"), "x-opencode.host.enabled_providers")
    if set(enabled) != set(models.PROVIDERS) or len(enabled) != len(models.PROVIDERS):
        raise ConfigContractError(
            "Host V2 provider parity scope changed; explicit owner decision required")
    legacy = _string_list(manifest.get("enabled_providers"), "enabled_providers")
    if legacy != enabled:
        raise ConfigContractError(
            "Host V2 provider parity scope changed; explicit owner decision required "
            "(legacy enabled_providers must mirror x-opencode.host)")

    native = _string_list(
        host.get("native_providers"), "x-opencode.host.native_providers")
    if set(native) != {models.CLAUDE_AGENT_PROVIDER}:
        raise ConfigContractError(
            "x-opencode.host.native_providers must select exactly [claude-agent]")

    default_model = host.get("default_model")
    if not isinstance(default_model, str) or not default_model:
        raise ConfigContractError("x-opencode.host.default_model must be a model id")
    allowed = _string_list(
        host.get("allowed_models"), "x-opencode.host.allowed_models")
    if (not allowed or len(allowed) != len(set(allowed))
            or default_model not in allowed):
        raise ConfigContractError(
            "x-opencode.host.default_model must be inside x-opencode.host.allowed_models")

    catalog = manifest.get("provider")
    legacy_v2 = manifest.get("opencode_v2")
    if not isinstance(catalog, dict) or not isinstance(legacy_v2, dict):
        raise ConfigContractError(
            "the legacy provider catalog and opencode_v2 selection must stay declared")

    # Transitional parity against the legacy mirrors (design §4.1). The
    # validators are reused verbatim so their fail-closed messages keep the
    # established wording; opencode_v2 stays authoritative until Task 5.
    try:
        legacy_ids, legacy_default = models._validate_model_selection(legacy_v2)
        models._validate_sandbox_provider_selection(legacy_v2)
        builtins = models._builtin_providers(catalog)
        models._validate_selected_models(allowed, catalog, builtins)
    except RuntimeError as exc:
        raise ConfigContractError(str(exc)) from exc
    if legacy_default != default_model:
        raise ConfigContractError(
            "x-opencode.host.default_model does not match the legacy opencode_v2 selection")
    if set(legacy_ids) != set(allowed):
        raise ConfigContractError(
            "x-opencode.host.allowed_models do not match the legacy opencode_v2 selection")

    try:
        providers: dict[str, Any] = dict(builtins)
        providers["ollama-cloud"] = {}  # Native V2 catalog; no V1 whitelist on purpose.
        for provider in (models.UNIFIED, models.CUSTOM, models.OCTG):
            providers[provider] = models._cloudflare_provider(catalog, provider)
    except RuntimeError as exc:
        raise ConfigContractError(str(exc)) from exc
    if set(providers) != set(enabled):
        raise ConfigContractError(
            "Host V2 provider catalog scope changed; explicit owner decision required")

    try:
        plugins = apm.project_host_plugins(
            manifest, runtime_profile=runtime_profile)
    except RuntimeError as exc:
        raise ConfigContractError(str(exc)) from exc
    # project_host_plugins validates the sole Host V2 selection in
    # x-host-v2-plugins; do not maintain a second allowlist here.

    return {
        "model": default_model,
        "providers": providers,
        "policies": [
            dict(_CATCH_ALL_DENY),
            *({"action": "provider.use", "resource": provider, "effect": "allow"}
              for provider in enabled),
            {"action": "provider.use",
             "resource": models.CLAUDE_AGENT_PROVIDER, "effect": "allow"},
        ],
        "plugins": list(plugins),
    }


def _render_sandbox(manifest: dict) -> dict:
    """Render the fail-closed Sandbox V2 config via the verified exporter."""
    native_module, exporter = _load_sandbox_modules()
    section = _x_opencode_sections(manifest)
    sandbox = section.get("sandbox")
    if not isinstance(sandbox, dict):
        raise ConfigContractError("x-opencode.sandbox section is missing from the SSOT")
    unknown = set(sandbox) - _X_OPENCODE_SANDBOX_KEYS
    if unknown:
        raise ConfigContractError(f"x-opencode.sandbox has unexpected key(s) {sorted(unknown)}")
    if (sandbox.get("deny_provider_fallback") is not True
            or sandbox.get("deny_guest_auth") is not True):
        raise ConfigContractError("x-opencode.sandbox deny flags must remain denied")
    selected_providers = _string_list(
        sandbox.get("enabled_providers"), "x-opencode.sandbox.enabled_providers")
    sandbox_default = sandbox.get("default_model")
    if not isinstance(sandbox_default, str) or not sandbox_default:
        raise ConfigContractError("x-opencode.sandbox.default_model must be a model id")

    # Transitional parity (design §4.1): x-opencode.sandbox must mirror the
    # legacy opencode_v2 selection, which stays authoritative for now.
    legacy_v2 = manifest.get("opencode_v2")
    if not isinstance(legacy_v2, dict) or not isinstance(legacy_v2.get("providers"), dict):
        raise ConfigContractError(
            "the legacy opencode_v2 provider selection must stay declared")
    if set(selected_providers) != set(legacy_v2["providers"]):
        raise ConfigContractError(
            "x-opencode.sandbox enabled providers do not match the legacy opencode_v2 selection")
    if legacy_v2.get("default_model") != sandbox_default:
        raise ConfigContractError(
            "x-opencode.sandbox.default_model does not match the legacy opencode_v2 selection")

    catalog = manifest.get("provider")
    if not isinstance(catalog, dict):
        raise ConfigContractError("APM provider catalog is missing")
    try:
        import yaml  # lazy: the bootstrap path must never import PyYAML

        # Re-serialize the parsed manifest deterministically: oc2_native binds
        # its digest to exact bytes and parses node-level structure, while the
        # renderer receives (and must return) only plain Python data.
        raw = yaml.safe_dump(
            manifest, sort_keys=True, allow_unicode=True, width=4096,
            default_flow_style=False,
        ).encode("utf-8")
        native = native_module.parse_apm_native(raw)
        settings = exporter._parse_v2_settings(catalog, native)
        config = (
            exporter._build_v2_config(settings, catalog)
            if settings is not None else None
        )
    except (exporter.ExportError, ValueError) as exc:
        raise ConfigContractError(str(exc)) from exc
    if config is None:
        raise ConfigContractError("no V2 model selection is declared for the Sandbox")
    if config.get("model") != sandbox_default:
        raise ConfigContractError(
            "the rendered Sandbox default model does not match x-opencode.sandbox")
    return cast("dict", config)


def render_opencode_config(
    manifest: dict, target: str, *, runtime_profile: str | None = None,
) -> dict:
    """Render the native OpenCode V2 selection for ``host`` or ``sandbox``.

    Pure function: no MCP definitions are generated, nothing is written, and
    no secret value is resolved (references stay in ``{env:NAME}`` form).
    """
    if not isinstance(manifest, dict):
        raise ConfigContractError("manifest must be a parsed manifest mapping")
    if target == "host":
        rendered = _render_host(manifest, runtime_profile=runtime_profile)
    elif target == "sandbox":
        if runtime_profile is not None:
            raise ConfigContractError("runtime profile applies only to Host rendering")
        rendered = _render_sandbox(manifest)
    else:
        raise ConfigContractError(f"unsupported render target: {target}")
    validate_config(rendered)
    return rendered


def render_profile_host_config(manifest: dict, profile_name: str) -> dict:
    """Render a profile candidate through the canonical Host renderer.

    This is deliberately a pure candidate function, not a live apply path.
    Validate the entire base catalog before narrowing, and validate both
    profile selections against that same catalog.
    """
    from profile_resolver import project_host_models, resolve_profile

    native_ids = frozenset(manifest["x-opencode"]["host"]["native_providers"])
    candidates: dict[str, dict[str, Any]] = {}
    for name in ("personal", "work"):
        base = render_opencode_config(
            manifest, "host", runtime_profile=name)
        candidate = project_host_models(base, resolve_profile(manifest, name), native_ids)
        validate_config(candidate)
        candidates[name] = candidate
    # Resolve the requested name explicitly, rather than falling back.
    resolve_profile(manifest, profile_name)
    return candidates[profile_name]


def merge_host_config(
    current: dict, rendered: dict, staged_servers: dict,
    prior_model: dict | None, prior_apm: dict | None,
) -> dict:
    """Merge the rendered selection into the live config (design §4.1 rules).

    - model/providers/policies: regenerated from SSOT for managed configs;
      without a source receipt, adoption is allowed only when the slice is
      empty or already identical to the render.
    - MCP/plugins: regenerated from the staged SSOT for managed configs;
      without a receipt, existing entries are unmanaged and stop the merge.
      Legacy content hashes are ignored; receipt provenance remains checked.
    - MCP server fields, including enablement and codemode, come directly
      from the native APM stage. Missing disabled means enabled in V2.
    """
    if not isinstance(current, dict):
        raise ConfigContractError("current config must be a mapping")
    if not isinstance(rendered, dict):
        raise ConfigContractError("rendered config must be a mapping")
    if not isinstance(staged_servers, dict):
        raise ConfigContractError("staged MCP servers must be a mapping")
    apm = _load_sync_apm()

    for key in ("model", "providers", "policies"):
        if key not in rendered:
            raise ConfigContractError(f"rendered config lacks the managed key: {key}")

    managed = {key: current[key] for key in _MANAGED_MODEL_KEYS if key in current}
    if prior_model is not None:
        _validate_model_receipt(prior_model)
    else:
        expected_managed = {key: rendered[key] for key in _MANAGED_MODEL_KEYS}
        if managed and managed != expected_managed:
            raise ConfigContractError(
                "unmanaged V2 model/provider/policy settings already exist; "
                "refusing overwrite")

    mcp = current.get("mcp")
    if mcp is not None and not isinstance(mcp, dict):
        raise ConfigContractError("V2 MCP configuration is not an mcp.servers mapping")
    live_servers = mcp.get("servers", {}) if isinstance(mcp, dict) else {}
    if not isinstance(live_servers, dict):
        raise ConfigContractError("V2 MCP configuration is not an mcp.servers mapping")
    live_plugins = current.get("plugins", [])
    if not apm.valid_host_plugin_list(live_plugins):
        raise ConfigContractError("V2 plugins configuration contains invalid entries")
    if prior_apm is not None:
        # Validate provenance here; snapshot paths are checked by CLI preflight.
        try:
            apm._validate_receipt_fields(prior_apm)
        except RuntimeError as exc:
            raise ConfigContractError(str(exc)) from exc
    elif live_servers:
        raise ConfigContractError(
            "unmanaged V2 MCP entries exist; refusing overwrite")
    elif live_plugins:
        raise ConfigContractError(
            "unmanaged V2 plugin entries exist; refusing overwrite")

    servers: dict[str, Any] = {}
    for name, settings in staged_servers.items():
        if not isinstance(name, str) or not name or not isinstance(settings, dict):
            raise ConfigContractError("invalid APM MCP server declaration")
        if settings.get("type") not in ("local", "remote"):
            raise ConfigContractError(f"unsupported MCP type in APM output: {name}")
        if "disabled" in settings and type(settings["disabled"]) is not bool:
            raise ConfigContractError(f"invalid staged MCP disabled state: {name}")
        servers[name] = copy.deepcopy(settings)

    return {
        **current,
        "model": rendered["model"],
        "providers": copy.deepcopy(rendered["providers"]),
        "policies": copy.deepcopy(rendered["policies"]),
        "plugins": list(rendered["plugins"]),
        "mcp": {**(mcp or {}), "servers": servers},
    }


def validate_config(config: dict) -> None:
    """Validate the structure of a rendered or merged OpenCode V2 config."""
    if not isinstance(config, dict):
        raise ConfigContractError("config must be a mapping")
    if _contains_raw_env_reference(config):
        raise ConfigContractError(
            "raw ${env:} references must use the native {env:} form")

    model = config.get("model")
    if model is not None and not isinstance(model, str):
        raise ConfigContractError("config model must be a string")

    providers = config.get("providers")
    if providers is not None:
        if not isinstance(providers, dict):
            raise ConfigContractError("config providers must be a mapping")
        for name, provider in providers.items():
            if not isinstance(name, str) or not name or not isinstance(provider, dict):
                raise ConfigContractError("invalid V2 provider declaration")
            if "package" in provider and not isinstance(provider["package"], str):
                raise ConfigContractError(f"invalid V2 provider package: {name}")
            for field in ("settings", "headers"):
                if field in provider and not isinstance(provider[field], dict):
                    raise ConfigContractError(f"invalid V2 provider {field}: {name}")
            catalog_models = provider.get("models")
            if catalog_models is not None:
                if (not isinstance(catalog_models, dict) or any(
                        not isinstance(model_id, str) or not model_id
                        or not isinstance(value, dict)
                        for model_id, value in catalog_models.items())):
                    raise ConfigContractError(f"invalid V2 provider models: {name}")

    policies = config.get("policies")
    if policies is not None:
        if not isinstance(policies, list) or any(
                not isinstance(entry, dict) for entry in policies):
            raise ConfigContractError("config policies must be a list of mappings")
        for entry in policies:
            if (set(entry) != {"action", "resource", "effect"}
                    or any(not isinstance(entry[key], str) or not entry[key]
                           for key in entry)
                    or entry["effect"] not in _POLICY_EFFECTS):
                raise ConfigContractError("invalid V2 policy declaration")
        if policies and policies[0] != _CATCH_ALL_DENY:
            raise ConfigContractError(
                "V2 policies must start with the fail-closed provider.use deny-all")

    plugins = config.get("plugins")
    if plugins is not None and not _load_sync_apm().valid_host_plugin_list(plugins):
        raise ConfigContractError("config plugins contain invalid entries")

    mcp = config.get("mcp")
    if mcp is not None:
        if not isinstance(mcp, dict) or not isinstance(mcp.get("servers", {}), dict):
            raise ConfigContractError("V2 MCP configuration is not an mcp.servers mapping")
        for name, settings in mcp["servers"].items():
            disabled = settings.get("disabled") if isinstance(settings, dict) else None
            if (not isinstance(name, str) or not name or not isinstance(settings, dict)
                    or settings.get("type") not in ("local", "remote")
                    or (disabled is not None and type(disabled) is not bool)):
                raise ConfigContractError("invalid V2 MCP server declaration")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _fail(message: str) -> NoReturn:
    print(f"generate-config: {message}", file=sys.stderr)
    raise SystemExit(EXIT_CONTRACT)


# ---------------------------------------------------------------------------
# CLI command handlers (Task 3: read-only checks, staged Host apply, isolated
# sandbox render)
# ---------------------------------------------------------------------------

def _resolve_home(args: argparse.Namespace) -> Path:
    home = args.home if args.home is not None else Path(os.environ.get("HOME", ""))
    if not home.is_absolute() or not home.is_dir():
        raise ConfigContractError("HOME must be an existing absolute directory")
    return home


def _read_stage(stage: Path) -> dict:
    """Read and validate the pre-validated APM stage's mcp.servers."""
    apm = _load_sync_apm()
    if stage.is_symlink() or not stage.is_dir():
        raise ConfigContractError("APM stage directory is missing or unsafe")
    try:
        generated = apm.read_object(stage / apm.OPENCODE_JSON_FILE, root=stage)
    except (RuntimeError, OSError, ValueError) as exc:
        raise ConfigContractError(str(exc)) from exc
    mcp = generated.get("mcp")
    if not isinstance(mcp, dict) or not isinstance(mcp.get("servers"), dict):
        raise ConfigContractError("APM stage did not produce native V2 mcp.servers")
    servers: dict = mcp["servers"]
    for name, settings in servers.items():
        if not isinstance(name, str) or not name or not isinstance(settings, dict):
            raise ConfigContractError("invalid APM stage MCP server declaration")
        if settings.get("type") not in ("local", "remote"):
            raise ConfigContractError(f"unsupported MCP type in APM stage output: {name}")
    if _contains_raw_env_reference(servers):
        raise ConfigContractError(
            "APM stage contains raw ${env:} references; native {env:} form is required")
    return servers


def _resolve_apm_version(args: argparse.Namespace, prior_apm: dict | None) -> list[int]:
    if args.apm_version is not None:
        return [int(part) for part in args.apm_version.split(".")]
    if prior_apm is not None:
        return cast("list[int]", prior_apm["apm_version"])
    raise ConfigContractError(
        "no prior APM ownership receipt exists; pass --apm-version X.Y.Z to record one")


def _host_preflight(
    home: Path, *, require_receipt_pair: bool, allow_missing_config: bool = False,
) -> dict:
    """Read-only ownership checks shared by host --check and --apply.

    With ``allow_missing_config`` (only ``--target host --apply``) a validated
    fresh machine is bootstrapped: the missing private area is created after
    the read-only path validation and the missing live config starts from an
    empty base, so the atomic --apply writer deploys the first managed config.
    The read-only --check requires a validated installed area.
    """
    models = _load_sync_models()
    apm = _load_sync_apm()
    models.validate_host_paths(home)
    # path_safety validated every existing ancestor; a missing private leaf
    # may be bootstrapped before the receipts and paths are read (same leaf
    # rule as sync_apm.preflight, so both entry points keep one contract).
    private = models.config_directory(home)
    if allow_missing_config and not private.exists():
        private.mkdir(parents=True)
    config_path, model_state_path = models.target(home)
    state_path = private / apm.APM_STATE_FILE

    config_present = config_path.exists() or config_path.is_symlink()
    if config_present:
        current = apm.read_object(config_path, root=private)
    elif allow_missing_config:
        # The apply writer owns first deployment; the atomic writer deploys
        # the first managed config only after rendering and validation.
        current = {}
    else:
        raise ConfigContractError("missing or unsafe regular JSON file")
    mcp = current.get("mcp", {})
    if not isinstance(mcp, dict) or not isinstance(mcp.get("servers", {}), dict):
        raise ConfigContractError("V2 MCP configuration is not an mcp.servers mapping")
    servers = mcp.get("servers", {})
    plugins = current.get("plugins", [])
    if not apm.valid_host_plugin_list(plugins):
        raise ConfigContractError("V2 plugins configuration contains invalid entries")

    state_present = state_path.exists() or state_path.is_symlink()
    prior_apm = (
        apm.read_object(state_path, root=private)
        if state_present else None
    )
    model_state_present = (
        model_state_path.exists() or model_state_path.is_symlink())
    prior_model = (
        apm.read_object(model_state_path, root=private)
        if model_state_present else None
    )
    if prior_apm is not None:
        try:
            apm.validate_receipt(home, prior_apm, servers)
        except RuntimeError as exc:
            raise ConfigContractError(str(exc)) from exc
    elif servers:
        raise ConfigContractError("unmanaged V2 MCP entries exist; refusing overwrite")
    elif plugins:
        raise ConfigContractError(
            "unmanaged V2 plugin entries exist; refusing overwrite")
    # The two receipts are written by one apply transaction; a half-written
    # pair means the state changed after the last sync or the apply was
    # interrupted (design §4.4). --check fails closed on such states, while
    # --apply still uses the pure merge rules for each owner domain.
    if require_receipt_pair and (prior_apm is None) != (prior_model is None):
        raise ConfigContractError(
            "Host V2 ownership receipts are incomplete; the state changed after "
            "last sync or an apply was interrupted")

    return {
        "current": current,
        "config_present": config_present,
        "servers": servers,
        "plugins": plugins,
        "prior_apm": prior_apm,
        "state_present": state_present,
        "prior_model": prior_model,
        "model_state_present": model_state_present,
        "private": private,
        "config_path": config_path,
        "model_state_path": model_state_path,
        "state_path": state_path,
    }


def _host_check_coherence(
    current: dict, prior_model: dict | None, rendered: dict,
) -> None:
    expected_managed = {key: rendered[key] for key in _MANAGED_MODEL_KEYS}
    existing = {
        key: current[key] for key in _MANAGED_MODEL_KEYS if key in current
    }
    if prior_model is not None:
        _validate_model_receipt(prior_model)
    elif existing and existing != expected_managed:
        raise ConfigContractError(
            "unmanaged V2 model/provider/policy settings already exist; "
            "refusing overwrite")


def _host_check(args: argparse.Namespace) -> None:
    _load_sync_models()
    apm = _load_sync_apm()
    home = _resolve_home(args)
    state = _host_preflight(home, require_receipt_pair=True)
    rendered = render_opencode_config(load_manifest(args.manifest), "host")
    current = state["current"]
    retained = {
        key: value for key, value in current.items()
        if key not in {*_MANAGED_MODEL_KEYS, "plugins", "mcp"}
    }
    live_mcp = current.get("mcp")
    if isinstance(live_mcp, dict):
        retained_mcp = {
            key: value for key, value in live_mcp.items() if key != "servers"
        }
        if retained_mcp:
            retained["mcp"] = retained_mcp
    if _contains_raw_env_reference(retained):
        raise ConfigContractError(
            "raw ${env:} references must use the native {env:} form")
    _host_check_coherence(state["current"], state["prior_model"], rendered)
    for name in ("skills", "commands", apm.AGENTS_FILE):
        try:
            apm.destination_ok(state["private"] / name, state["prior_apm"], name)
        except RuntimeError as exc:
            raise ConfigContractError(str(exc)) from exc
    print(f"CHECK_ONLY: Host V2 settings are compatible; "
          f"providers={len(rendered['providers'])}; "
          f"plugins={len(rendered['plugins'])}; no changes made")


def _validate_stage_symlinks(stage: Path) -> None:
    """Refuse stage links that escape the stage before copytree follows them."""
    stage_root = stage.resolve()
    for current, directories, files in os.walk(stage, followlinks=False):
        for name in (*directories, *files):
            link = Path(current) / name
            if not link.is_symlink():
                continue
            try:
                target = link.resolve()
                target.relative_to(stage_root)
            except (OSError, RuntimeError, ValueError) as exc:
                raise ConfigContractError(
                    "cannot promote the APM stage because a symlink escapes "
                    f"the stage: {link}") from exc


def _host_apply(args: argparse.Namespace) -> None:
    models = _load_sync_models()
    apm = _load_sync_apm()
    home = _resolve_home(args)
    from profile_deploy import prepare_host_projection, require_writer_profile

    runtime_profile = getattr(args, "runtime_profile", None)
    require_writer_profile(home, runtime_profile)
    state = _host_preflight(home, require_receipt_pair=False,
                            allow_missing_config=True)
    stage = args.stage
    staged_servers = _read_stage(stage)
    manifest = load_manifest(args.manifest)
    if runtime_profile is None:
        rendered = render_opencode_config(manifest, "host")
    else:
        rendered, staged_servers = prepare_host_projection(
            args.manifest, stage, manifest, runtime_profile, staged_servers,
            render_profile_host_config,
        )
    merged = merge_host_config(
        state["current"], rendered, staged_servers,
        state["prior_model"], state["prior_apm"],
    )
    validate_config(merged)
    apm_version_value = _resolve_apm_version(args, state["prior_apm"])
    private = state["private"]

    # Stage adapter assets must exist where they are linked from.
    asset_relative = {
        "skills": apm.SKILLS_ADAPTER_PATH,
        "commands": apm.COMMANDS_ADAPTER_PATH,
        apm.AGENTS_FILE: apm.AGENTS_FILE,
    }
    present = {
        name: relative for name, relative in asset_relative.items()
        if (stage / relative).is_dir() and not (stage / relative).is_symlink()
        or (stage / relative).is_file() and not (stage / relative).is_symlink()
    }
    if not present and not staged_servers:
        raise ConfigContractError("APM produced no applicable Host V2 assets")
    for name in ("skills", "commands", apm.AGENTS_FILE):
        if name not in present and (private / name).is_symlink():
            raise ConfigContractError(
                f"previous APM adapter is missing from new output: {name}")
    for name in ("skills", "commands", apm.AGENTS_FILE):
        try:
            apm.destination_ok(private / name, state["prior_apm"], name)
        except RuntimeError as exc:
            raise ConfigContractError(str(exc)) from exc

    # Detect concurrent edits between the preflight reads and the writes.
    # Track presence separately from parsed content: an empty JSON object is
    # distinct from an absent file, and absent receipts must stay absent too.
    for path, prior, was_present in (
        (state["config_path"], state["current"], state["config_present"]),
        (state["state_path"], state["prior_apm"], state["state_present"]),
        (state["model_state_path"], state["prior_model"],
         state["model_state_present"]),
    ):
        is_present = path.exists() or path.is_symlink()
        if is_present != was_present:
            raise ConfigContractError(
                "Host V2 configuration changed during the apply; rerun "
                "after review")
        if not is_present:
            continue
        now = apm.read_object(path, root=private)
        if now != prior:
            raise ConfigContractError(
                "Host V2 configuration changed during the apply; rerun "
                "after review")

    snapshots = home / apm.APM_SNAPSHOT_DIR
    snapshots.mkdir(parents=True, exist_ok=True)
    snapshot = snapshots / f"snapshot-{uuid.uuid4().hex}"
    try:
        _validate_stage_symlinks(stage)
        shutil.copytree(stage, snapshot, symlinks=False)
    except OSError as exc:
        raise ConfigContractError("cannot promote the APM stage to a snapshot") from exc

    adapters_swapped = 0
    for name, relative in present.items():
        dest = private / name
        link = private / f".apm-{name}-{uuid.uuid4().hex}"
        os.symlink(snapshot / relative, link)
        os.replace(link, dest)
        adapters_swapped += 1

    servers = merged["mcp"]["servers"]
    plugins = list(rendered["plugins"])
    model_state = {"source": "apm.yml:opencode_v2"}
    apm_state = {
        "snapshot": str(snapshot),
        "apm_version": apm_version_value,
        "source": apm.APM_SOURCE_FILE,
    }
    if runtime_profile is not None:
        apm_state["projected_mcp"] = sorted(servers)
    # Individual writes are atomic. Snapshot/adapter provenance checks still
    # protect against an interrupted promotion; no config digest is required.
    models.atomic_json(state["config_path"], merged)
    models.atomic_json(state["model_state_path"], model_state)
    models.atomic_json(state["state_path"], apm_state)
    print(f"Host V2 applied: {adapters_swapped} adapters, {len(servers)} MCP servers, "
          f"{len(plugins)} plugins; no credentials were copied.")
    print("Restart opencode. Review MCP entries before enabling any server.")


def _sandbox_check(args: argparse.Namespace) -> None:
    rendered = render_opencode_config(load_manifest(args.manifest), "sandbox")
    print(f"CHECK_ONLY: Sandbox V2 selection is valid; "
          f"providers={len(rendered['providers'])}; no changes made")


def _sandbox_render(args: argparse.Namespace) -> None:
    rendered = render_opencode_config(load_manifest(args.manifest), "sandbox")
    output = args.output
    if output.exists() and output.is_dir():
        raise ConfigContractError("sandbox render output must be a regular file path")
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".sandbox-render-", dir=output.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            # The sorted serialization is the deterministic offline contract
            # of the Sandbox render output.
            json.dump(rendered, stream, sort_keys=True, indent=2,
                      ensure_ascii=False)
            stream.write("\n")
        os.chmod(temp, 0o600)
        os.replace(temp, output)
    finally:
        if os.path.lexists(temp):
            os.unlink(temp)
    print(f"WROTE: sandbox V2 config; providers={len(rendered['providers'])}")


def _validate_target_usage(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.apm_version is not None:
        if _APM_VERSION_RE.fullmatch(args.apm_version) is None:
            parser.error("--apm-version must be a X.Y.Z version")
        if not (args.target == "host" and args.apply):
            parser.error("--apm-version requires --target host --apply")
    if args.runtime_profile is not None and not (args.target == "host" and args.apply):
        parser.error("--runtime-profile requires --target host --apply")
    if args.target is None:
        parser.error("--target host|sandbox is required with --check/--apply/--render")
    if args.target == "host":
        if args.render:
            parser.error("--render requires --target sandbox")
        if args.output is not None:
            parser.error("--output is only valid with --target sandbox --render")
        if args.apply:
            if args.stage is None:
                parser.error("--apply requires --stage PATH")
    else:
        if args.apply:
            parser.error("--apply requires --target host")
        if args.stage is not None:
            parser.error("--stage is only valid with --target host --apply")
        if args.render:
            if args.output is None:
                parser.error("--render requires --output PATH")
        elif args.output is not None:
            parser.error("--output is only valid with --target sandbox --render")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="generate-config",
        description="Strict apm.yml loader, pinned versions and native "
                    "OpenCode V2 config CLI.",
    )
    parser.add_argument(
        "--manifest", type=Path, default=DEFAULT_MANIFEST,
        help="SSOT manifest path (default: <repo>/apm.yml)",
    )
    parser.add_argument(
        "--stage", type=Path,
        help="pre-validated APM stage directory for --target host --apply",
    )
    parser.add_argument(
        "--output", type=Path,
        help="isolated output file for --target sandbox --render",
    )
    parser.add_argument(
        "--home", type=Path, help="HOME override for Host V2 commands",
    )
    parser.add_argument("--runtime-profile", choices=("personal", "work"))
    parser.add_argument(
        "--apm-version", metavar="X.Y.Z",
        help="APM version recorded in a new Host ownership receipt",
    )
    parser.add_argument(
        "--target", choices=("host", "sandbox"),
        help="OpenCode V2 environment for --check/--apply/--render",
    )
    commands = parser.add_mutually_exclusive_group(required=True)
    commands.add_argument(
        "--versions", action="store_true",
        help="print pinned versions as JSON to stdout",
    )
    commands.add_argument(
        "--bootstrap-version", metavar="NAME",
        help="print one pinned version (apm|opencode|uv) with the standard "
             "library only",
    )
    commands.add_argument(
        "--bootstrap-service-port", action="store_true",
        help="print the Host V2 service port with the standard library only",
    )
    commands.add_argument(
        "--check", action="store_true",
        help="read-only compatibility check (requires --target)",
    )
    commands.add_argument(
        "--apply", action="store_true",
        help="apply the staged Host V2 config (requires --target host --stage)",
    )
    commands.add_argument(
        "--render", action="store_true",
        help="render the isolated Sandbox V2 config (requires --target sandbox)",
    )
    args = parser.parse_args(argv)

    if args.bootstrap_service_port:
        try:
            print(_bootstrap_service_port(args.manifest))
        except ManifestContractError as exc:
            _fail(str(exc))
        return EXIT_OK

    if args.bootstrap_version is not None:
        if args.bootstrap_version not in VERSION_KEYS:
            _fail(f"unsupported bootstrap target: {args.bootstrap_version}")
        try:
            versions = _bootstrap_versions(args.manifest)
        except ManifestContractError as exc:
            _fail(str(exc))
        print(versions[args.bootstrap_version])
        return EXIT_OK

    try:
        versions = read_versions(load_manifest(args.manifest))
    except ManifestContractError as exc:
        _fail(str(exc))
    if args.versions:
        print(json.dumps(versions, sort_keys=True, separators=(", ", ": ")))
        return EXIT_OK

    _validate_target_usage(parser, args)
    try:
        if args.target == "host":
            if args.apply:
                lock_home = args.home or Path(os.environ.get("HOME", ""))
                with apply_lock(lock_home):
                    _host_apply(args)
            else:
                _host_check(args)
        else:
            if args.render:
                _sandbox_render(args)
            else:
                _sandbox_check(args)
    except (ManifestContractError, ConfigContractError, RuntimeError,
            OSError, ValueError, ImportError) as exc:
        _fail(str(exc))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
