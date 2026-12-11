#!/usr/bin/env python3
"""Sync the V1-enabled provider/model catalog into the isolated OpenCode V2 Host."""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from types import ModuleType
from typing import NoReturn, cast

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "_scripts"))
from v3_apply_lock import apply_lock

from path_safety import check_chain, config_directory, validate_host_paths

REPO = Path(__file__).resolve().parents[2]
# V1 enabled_providers is authoritative for Host V2 parity. Do not reuse the
# narrower opencode_v2.providers selection, which belongs to the OC2 Sandbox.
PROVIDERS = (
    "openai", "cloudflare-ai-gateway", "cloudflare-ai-gateway-custom",
    "cloudflare-ai-gateway-octg", "opencode", "ollama-cloud",
    "opencode-go", "amazon-bedrock", "google",
)
# OpenCode V2 includes Claude Agent as a native integration, not an APM
# dependency or a V1 provider catalog entry. Its models are discovered only
# after the user connects the host Claude CLI in /connect.
CLAUDE_AGENT_PROVIDER = "claude-agent"
CUSTOM = "cloudflare-ai-gateway-custom"
UNIFIED = "cloudflare-ai-gateway"
OCTG = "cloudflare-ai-gateway-octg"
BUILTIN_WHITELIST = ("openai", "opencode", "opencode-go", "amazon-bedrock", "google")
SOURCE_URL = "https://gateway.ai.cloudflare.com/v1/${env:OC_CF_ACCOUNT_ID}/${env:OC_CF_GATEWAY_ID}/compat"
SOURCE_TOKEN = "Bearer ${env:OC_CF_API_TOKEN}"
OCTG_URL = "https://gateway.ai.cloudflare.com/v1/${env:OCTG_CF_ACCOUNT_ID}/${env:OCTG_CF_GATEWAY_ID}/custom-octg/v1"
OCTG_TOKEN = "Bearer ${env:OCTG_CF_API_TOKEN}"
SOURCE_ENV_PREFIX = "${env:"
TARGET_ENV_PREFIX = "{env:"
API_KEY_FIELD = "apiKey"
MANAGED_KEYS = ("model", "providers", "policies")


def stop(message: str) -> NoReturn:
    raise RuntimeError(message)


def validate_model_receipt(prior: dict) -> None:
    """Accept the legacy digest field, but validate ownership by source only."""
    if (set(prior) - {"source", "managed_sha256"}
            or prior.get("source") != "apm.yml:opencode_v2"):
        stop("Host V2 model ownership receipt is invalid")


def json_file(path: Path, *, root: Path) -> dict:
    try:
        relative = path.relative_to(root)
    except ValueError:
        stop("JSON file is outside its approved Host V2 root")
    if (not relative.parts or any(part in (".", "..") for part in relative.parts)):
        stop("JSON file path is not a safe child of its Host V2 root")
    checked = check_chain(root, relative.as_posix())
    if checked.is_symlink() or not checked.is_file():
        stop("missing or unsafe JSON file")
    try:
        result = json.loads(checked.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        stop("cannot read a valid JSON object from the approved Host V2 root")
    if not isinstance(result, dict):
        stop("JSON root must be an object")
    return cast(dict, result)


def _str_list(value: object, label: str) -> list[str]:
    if (not isinstance(value, list) or not value
            or any(not isinstance(item, str) or not item for item in value)
            or len(value) != len(set(value))):
        stop(f"{label} must be a unique list of nonempty strings")
    return value


def _variants(info: dict, name: str) -> dict:
    if not isinstance(info, dict) or not isinstance(info.get("name"), str):
        stop(f"invalid model metadata for {name}")
    if set(info) - {"name", "variants"}:
        stop(f"unrecognized source model fields for {name}")
    result = {"name": info["name"]}
    if "variants" not in info:
        return result
    variants = info["variants"]
    if not isinstance(variants, dict) or not variants:
        stop(f"invalid source model variants for {name}")
    entries = []
    for variant_id, fields in variants.items():
        if (not isinstance(variant_id, str) or not variant_id
                or not isinstance(fields, dict) or set(fields) - {"reasoningEffort", "body"}):
            stop(f"unrecognized model variant shape for {name}")
        if "reasoningEffort" in fields and fields["reasoningEffort"] not in {
                "none", "minimal", "low", "medium", "high", "xhigh", "max"}:
            stop(f"unsupported reasoning effort in {name}")
        entry = {}
        if "reasoningEffort" in fields:
            entry["settings"] = {"reasoningEffort": fields["reasoningEffort"]}
        if "body" in fields:
            body = fields["body"]
            if (not isinstance(body, dict) or set(body) != {"thinking"}
                    or not isinstance(body["thinking"], dict)
                    or set(body["thinking"]) != {"type"}
                    or body["thinking"]["type"] not in {"enabled", "disabled"}):
                stop(f"unsupported model body in {name}")
            entry["body"] = body
        if variant_id == "default":
            result.update(entry)
        else:
            entries.append({"id": variant_id, **entry})
    if entries:
        result["variants"] = entries
    return result


def _catalog_models(info: dict, label: str) -> dict:
    raw = info.get("models")
    if not isinstance(raw, dict) or not raw:
        stop(f"missing configured models for {label}")
    if any(not isinstance(key, str) or not key for key in raw):
        stop(f"invalid model key in {label}")
    return {key: _variants(value, f"{label}/{key}") for key, value in raw.items()}


def _gateway_headers(options: dict, token: str, label: str) -> dict:
    headers = options.get("headers")
    if not isinstance(headers, dict):
        stop(f"missing {label} headers")
    required = {
        "Authorization": "",
        "cf-aig-authorization": token,
        "cf-aig-collect-log-payload": "true",
        "cf-aig-max-attempts": "1",
        "cf-aig-skip-cache": "true",
    }
    if headers != required:
        stop(f"{label} endpoint/authentication contract changed; manual review required")
    return {
        key: value.replace(SOURCE_ENV_PREFIX, TARGET_ENV_PREFIX)
        for key, value in headers.items()
    }


def _unified_provider(source: dict) -> dict:
    expected = {
        "accountId": "${env:OC_CF_ACCOUNT_ID}",
        "gatewayId": "${env:OC_CF_GATEWAY_ID}",
        API_KEY_FIELD: "${env:OC_CF_API_TOKEN}",
    }
    if source.get("npm") != "ai-gateway-provider" or source.get("options") != expected:
        stop("Unified Cloudflare gateway contract changed; manual review required")
    return {
        "name": "Cloudflare AI Gateway",
        "package": "@opencode/ai/providers/openai-compatible",
        "env": ["OC_CF_API_TOKEN"],
        "settings": {
            "baseURL": SOURCE_URL.replace(SOURCE_ENV_PREFIX, TARGET_ENV_PREFIX),
            API_KEY_FIELD: "cloudflare-custom-provider",
        },
        "headers": {
            "Authorization": "",
            "cf-aig-authorization": SOURCE_TOKEN.replace(
                SOURCE_ENV_PREFIX, TARGET_ENV_PREFIX,
            ),
        },
        "models": _catalog_models(source, UNIFIED),
    }


def _custom_provider(source: dict) -> dict:
    options = source["options"]
    if (source.get("npm") != "@ai-sdk/openai-compatible"
            or options.get("baseURL") != SOURCE_URL
            or options.get(API_KEY_FIELD) != ""
            or set(options) != {"baseURL", API_KEY_FIELD, "headers"}):
        stop("Cloudflare Custom endpoint/authentication contract changed; manual review required")
    return {
        "name": source.get("name", "Cloudflare AI Gateway (Custom)"),
        "package": "@opencode/ai/providers/openai-compatible",
        "env": ["OC_CF_API_TOKEN"],
        "settings": {
            "baseURL": SOURCE_URL.replace(SOURCE_ENV_PREFIX, TARGET_ENV_PREFIX),
            API_KEY_FIELD: "cloudflare-custom-provider",
        },
        "headers": _gateway_headers(options, SOURCE_TOKEN, CUSTOM),
        "models": _catalog_models(source, CUSTOM),
    }


def _octg_provider(source: dict) -> dict:
    options = source["options"]
    if (source.get("npm") != "@ai-sdk/openai"
            or options.get("baseURL") != OCTG_URL
            or options.get(API_KEY_FIELD) != "cloudflare-custom-provider"
            or set(options) != {API_KEY_FIELD, "baseURL", "headers"}):
        stop("Cloudflare OCTG endpoint/authentication contract changed; manual review required")
    return {
        "name": source.get("name", "Cloudflare AI Gateway (OCTG)"),
        "package": "@opencode/ai/providers/openai/responses",
        "env": ["OCTG_CF_API_TOKEN"],
        "settings": {
            "baseURL": OCTG_URL.replace(SOURCE_ENV_PREFIX, TARGET_ENV_PREFIX),
            API_KEY_FIELD: "cloudflare-custom-provider",
        },
        "headers": _gateway_headers(options, OCTG_TOKEN, OCTG),
        "models": _catalog_models(source, OCTG),
    }


def _cloudflare_provider(catalog: dict, provider: str) -> dict:
    source = catalog.get(provider)
    if not isinstance(source, dict) or not isinstance(source.get("options"), dict):
        stop(f"missing {provider} catalog/options")
    builders = {
        UNIFIED: _unified_provider,
        CUSTOM: _custom_provider,
        OCTG: _octg_provider,
    }
    builder = builders.get(provider)
    if builder is None:
        stop(f"unknown Cloudflare provider: {provider}")
    return builder(source)


_SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "_scripts"


def _v3_config_module() -> ModuleType:
    """Load the single V3 config entrypoint (generate-config.py) by path.

    The script location is derived from this file at import time so an
    overridden REPO (tests) still reads its own apm.yml for the manifest.
    """
    spec = importlib.util.spec_from_file_location(
        "_v3_generate_config", _SCRIPTS_DIR / "generate-config.py")
    if spec is None or spec.loader is None:
        stop("cannot load the V3 config entrypoint")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def expected_config() -> dict:
    """Managed slice rendered from the SSOT by the single V3 entrypoint.

    The conversion chain (built-in whitelists, Cloudflare providers, default
    model and policies) lives in _scripts/generate-config.py, which reuses
    the converters below; this wrapper only projects the managed keys.
    """
    module = _v3_config_module()
    rendered = module.render_opencode_config(
        module.load_manifest(REPO / "apm.yml"), "host")
    return {key: rendered[key] for key in MANAGED_KEYS}


def _validate_model_selection(selected: dict) -> tuple[list[str], str]:
    ids = _str_list(selected.get("allowed_models"), "opencode_v2.allowed_models")
    default = selected.get("default_model")
    if not isinstance(default, str) or default not in ids:
        stop("V2 default_model is absent from allowed_models")
    if selected.get("deny_provider_fallback") is not True or selected.get("deny_guest_auth") is not True:
        stop("V2 SSOT model safety requirements changed")
    return ids, default


def _validate_sandbox_provider_selection(selected: dict) -> None:
    declarations = selected.get("providers")
    if not isinstance(declarations, dict) or set(declarations) != {"openai", CUSTOM}:
        stop("unexpected Sandbox V2 provider selection")
    for provider, auth in (("openai", "docker_openai_oauth"), (CUSTOM, "docker_custom_secret")):
        item = declarations[provider]
        if not isinstance(item, dict) or item.get("enabled") is not True or item.get("auth_method") != auth:
            stop(f"unexpected Sandbox SSOT provider setting: {provider}")


def _builtin_providers(catalog: dict) -> dict:
    builtins = {}
    for provider in BUILTIN_WHITELIST:
        item = catalog.get(provider)
        if not isinstance(item, dict):
            stop(f"missing built-in provider catalog: {provider}")
        ids_for_provider = _str_list(item.get("whitelist"), f"provider.{provider}.whitelist")
        builtins[provider] = {"models": {key: {"modelID": key} for key in ids_for_provider}}
    return builtins


def _validate_selected_models(ids: list[str], catalog: dict, builtins: dict) -> None:
    for model in ids:
        provider, sep, name = model.partition("/")
        if not sep or provider not in ("openai", CUSTOM):
            stop(f"unapproved Sandbox model: {model}")
        if provider == "openai" and name not in builtins["openai"]["models"]:
            stop(f"V2 model missing from OpenAI catalog: {model}")
        if provider == CUSTOM:
            custom_catalog = catalog.get(CUSTOM)
            if not isinstance(custom_catalog, dict) or name not in custom_catalog.get("models", {}):
                stop(f"V2 model missing from Custom provider catalog: {model}")


def target(home: Path) -> tuple[Path, Path]:
    directory = config_directory(home)
    if not directory.is_dir() or directory.is_symlink():
        stop("Host V2 configuration directory missing or unsafe")
    return directory / "opencode.json", directory / "model-host-sync-state.json"


def preflight(home: Path, expected: dict) -> tuple[dict, Path, Path]:
    config_path, state_path = target(home)
    current = json_file(config_path, root=config_path.parent)
    prior = (
        json_file(state_path, root=state_path.parent)
        if state_path.exists() or state_path.is_symlink()
        else None
    )
    existing = {key: current.get(key) for key in MANAGED_KEYS if key in current}
    if prior is None:
        if existing and existing != expected:
            stop("unmanaged V2 model/provider/policy settings already exist; refusing overwrite")
    else:
        validate_model_receipt(prior)
    return current, config_path, state_path


def atomic_json(path: Path, data: dict) -> None:
    fd, temp = tempfile.mkstemp(prefix=".model-host-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    finally:
        if os.path.lexists(temp):
            os.unlink(temp)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--check", action="store_true", help="read-only SSOT and target checks")
    actions.add_argument("--apply", action="store_true", help="write Host V2 model settings only")
    args = parser.parse_args(argv)
    home = Path(os.environ.get("HOME", ""))
    if not home.is_absolute() or not home.is_dir():
        stop("HOME must be an existing absolute directory")
    if args.check:
        validate_host_paths(home)
        expected = expected_config()
        current, _, _ = preflight(home, expected)
        print(f"Host V2 model={expected['model']}; providers={len(expected['providers'])}; "
              f"custom models={len(expected['providers'][CUSTOM]['models'])}")
        print("CHECK_ONLY: Host V2 settings are compatible; no changes made")
        return 0
    with apply_lock(home):
        sys.path.insert(0, str(REPO / "_scripts"))
        from profile_legacy_guard import require_legacy_allowed

        try:
            require_legacy_allowed(REPO, home)
        except (RuntimeError, OSError, ValueError):
            stop("legacy model-only apply is unavailable for a runtime profile")
        validate_host_paths(home)
        expected = expected_config()
        current, config_path, state_path = preflight(home, expected)
        print(f"Host V2 model={expected['model']}; providers={len(expected['providers'])}; "
              f"custom models={len(expected['providers'][CUSTOM]['models'])}")
        updated = {**current, **expected}
        state = {"source": "apm.yml:opencode_v2"}
        atomic_json(config_path, updated)
        atomic_json(state_path, state)
        print("Host V2 provider/model parity configured. Separate authentication is required for each provider; no credentials were copied.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"MODEL_HOST_V2_STOP: {exc}", file=sys.stderr)
        sys.exit(1)
