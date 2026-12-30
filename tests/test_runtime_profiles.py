"""Offline contract tests for the runtime profile foundation."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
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
    native_mcp_identity,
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
        "cf-mcp-portal-work", "aws-mcp",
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
    assert set(projected) == work.mcp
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
        "models": {
            model: {"modelID": model}
            for model in manifest["x-opencode"]["providers"]["amazon-bedrock"]["whitelist"]
        }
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


@pytest.mark.parametrize("name", ["personal", "work"])
@pytest.mark.parametrize("native_disabled", [True, False])
def test_registry_native_alias_projection(manifest, name, native_disabled):
    personal = resolve_profile(manifest, "personal")
    work = resolve_profile(manifest, "work")
    resolved = resolve_profile(manifest, name)
    logical = "com.atlassian/atlassian-mcp-server"
    profile = replace(resolved, mcp=resolved.mcp | ({logical} if name == "work" else set()))
    inventory = personal.mcp | work.mcp | {logical}
    native = "atlassian-mcp-server"
    rows = {key: {"type": "remote", "url": "https://example.invalid/mcp"}
            for key in inventory}
    rows[native] = rows.pop(logical)
    original = deepcopy(rows)
    projected = project_mcp(rows, profile, inventory, native_disabled=native_disabled,
                            target="opencode" if native_disabled else "codex")
    active = {key for key, row in projected.items() if not row.get("disabled", False)}
    assert set(native_mcp_identity(active, profile.mcp, target="fixture").values()) == profile.mcp
    assert logical not in projected
    assert (native in active) == (name == "work")
    assert set(projected) == active
    assert (native in projected) == (name == "work")
    assert rows == original


@pytest.mark.parametrize("kind", ["missing", "duplicate", "foreign", "wrong_registry"])
def test_native_registry_identity_rejects_incomplete_or_ambiguous(kind):
    logical = "com.atlassian/atlassian-mcp-server"
    native = "atlassian-mcp-server"
    expected = frozenset({logical, "codegraph"})
    keys = {native, "codegraph"}
    if kind == "missing":
        keys.remove(native)
    elif kind == "duplicate":
        keys.add(logical)
    elif kind == "foreign":
        keys.add("untrusted-secret-like-key")
    else:
        keys.remove(native)
        keys.add("other/atlassian-mcp-server")
    with pytest.raises(ProfileError, match="opencode: MCP stage inventory mismatch") as err:
        native_mcp_identity(keys, expected, target="opencode")
    assert "untrusted-secret-like-key" not in str(err.value)
    if kind == "missing":
        assert "missing=" + logical in str(err.value)
    if kind == "duplicate":
        assert "duplicate=" + logical in str(err.value)
    if kind in {"foreign", "wrong_registry"}:
        assert "unexpected_count=1" in str(err.value)


def test_alias_collision_with_future_declaration_rejected():
    expected = frozenset({"atlassian-mcp-server", "com.atlassian/atlassian-mcp-server"})
    keys = set(expected)
    with pytest.raises(ProfileError, match="inventory mismatch"):
        native_mcp_identity(keys, expected, target="opencode")
