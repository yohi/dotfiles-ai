"""Offline contract tests for the runtime profile foundation."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "_scripts"))
from profile_resolver import (  # noqa: E402
    PROFILE_ENV,
    ProfileError,
    project_host_models,
    project_mcp,
    resolve_profile,
    select_profile,
)


@pytest.fixture
def manifest():
    return yaml.safe_load((ROOT / "apm.yml").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "env,file_value,expected",
    [
        ({}, "personal", "personal"),
        ({PROFILE_ENV: "work"}, None, "work"),
        ({PROFILE_ENV: "work"}, "work", "work"),
    ],
)
def test_select(env, file_value, expected):
    assert select_profile(env, file_value) == expected


@pytest.mark.parametrize(
    "env,file_value",
    [
        ({}, None),
        ({PROFILE_ENV: ""}, None),
        ({PROFILE_ENV: "Work"}, None),
        ({PROFILE_ENV: "work"}, "personal"),
    ],
)
def test_invalid_selection(env, file_value):
    with pytest.raises(ProfileError):
        select_profile(env, file_value)


def test_profile_matrix(manifest):
    common = {"cf-mcp-portal", "codegraph", "skillport", "nexus", "chronos-graph"}
    personal = resolve_profile(manifest, "personal")
    work = resolve_profile(manifest, "work")
    assert personal.mcp == common | {"cf-mcp-portal-personal"}
    assert work.mcp == common | {
        "cf-mcp-portal-work", "com.atlassian/atlassian-mcp-server", "aws-mcp",
    }
    assert personal.providers == {
        "openai", "claude-agent", "ollama-cloud", "opencode-go", "opencode",
        "google", "cloudflare-ai-gateway", "cloudflare-ai-gateway-custom",
        "cloudflare-ai-gateway-octg",
    }
    assert work.providers == {"amazon-bedrock"}
    assert personal.individual_control is True
    assert work.individual_control is False


@pytest.mark.parametrize("kind", ["unknown", "duplicate", "default", "work_filter"])
def test_invalid_manifest(manifest, kind):
    profiles = manifest["x-runtime-profiles"]
    if kind == "unknown":
        profiles["work"]["mcp"]["enabled"].append("unknown")
    elif kind == "duplicate":
        profiles["work"]["providers"]["enabled"].append("amazon-bedrock")
    elif kind == "default":
        profiles["work"]["models"]["default"] = "openai/gpt-6-luna"
    else:
        profiles["work"]["models"]["disabled"] = ["amazon-bedrock/openai.gpt-5.4"]
    with pytest.raises(ProfileError):
        resolve_profile(manifest, "personal")


@pytest.mark.parametrize("native", [True, False])
def test_mcp_projection(manifest, native):
    personal = resolve_profile(manifest, "personal")
    work = resolve_profile(manifest, "work")
    inventory = personal.mcp | work.mcp
    servers = {key: {"type": "local", "command": ["fixture"]} for key in inventory}
    original = deepcopy(servers)
    projected = project_mcp(servers, work, inventory, native_disabled=native)
    active = {key for key, row in projected.items() if not row.get("disabled", False)}
    assert active == work.mcp
    assert servers == original
    assert project_mcp(servers, work, inventory, native_disabled=native) == projected
    with pytest.raises(ProfileError):
        project_mcp({}, work, inventory, native_disabled=native)


def test_host_projection(manifest):
    personal = resolve_profile(manifest, "personal")
    work = resolve_profile(manifest, "work")
    native = frozenset({"claude-agent"})
    keys = (personal.providers | work.providers) - native
    providers: dict[str, Any] = {key: {} for key in keys}
    providers["amazon-bedrock"] = {
        "models": {model: {"modelID": model} for model in manifest["provider"]["amazon-bedrock"]["whitelist"]}
    }
    providers["openai"] = {"models": {"gpt-6-luna": {"modelID": "gpt-6-luna"}}}
    base = {"providers": providers, "model": "openai/gpt-6-luna", "plugins": ["fixture"]}
    original = deepcopy(base)
    selected = project_host_models(base, work, native)
    assert set(selected["providers"]) == {"amazon-bedrock"}
    assert selected["providers"]["amazon-bedrock"] == providers["amazon-bedrock"]
    assert selected["model"] == work.default_model
    assert selected["policies"] == [
        {"action": "provider.use", "resource": "*", "effect": "deny"},
        {"action": "provider.use", "resource": "amazon-bedrock", "effect": "allow"},
    ]
    assert base == original
    assert project_host_models(base, work, native) == selected
    selected = project_host_models(base, personal, native)
    assert set(selected["providers"]) == personal.providers - native
    assert any(p["resource"] == "claude-agent" and p["effect"] == "allow" for p in selected["policies"])
    del providers["amazon-bedrock"]["models"][work.default_model.split("/", 1)[1]]
    with pytest.raises(ProfileError):
        project_host_models(base, work, native)
