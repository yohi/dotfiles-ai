"""Runtime-profile integration with the real manifest and Host renderer."""
from __future__ import annotations

import json
import os
from pathlib import Path
import runpy
import sys
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "_scripts"))
from profile_resolver import ProfileError, resolve_profile  # noqa: E402
from profile_stage import candidate_servers, lock_inventory, read_profile_value, run  # noqa: E402


@pytest.fixture
def manifest():
    return yaml.safe_load((ROOT / "apm.yml").read_text(encoding="utf-8"))


@pytest.fixture
def lock():
    return yaml.safe_load((ROOT / "apm.lock.yaml").read_text(encoding="utf-8"))


@pytest.mark.parametrize("name,providers", [("personal", 9), ("work", 1)])
def test_canonical_host_renderer(manifest, name, providers):
    contract = runpy.run_path(str(ROOT / "_scripts/generate-config.py"))
    base = contract["render_opencode_config"](manifest, "host")
    selected = contract["render_profile_host_config"](manifest, name)
    profile = resolve_profile(manifest, name)
    assert selected["model"] == profile.default_model
    assert selected["plugins"] == base["plugins"]
    allowed = {r["resource"] for r in selected["policies"] if r["effect"] == "allow"}
    assert allowed == profile.providers
    assert len(allowed) == providers
    assert selected["policies"][0] == {"action": "provider.use", "resource": "*", "effect": "deny"}


@pytest.mark.parametrize("value,expected", [
    ("DOTFILES_AI_PROFILE=personal\n", "personal"),
    ('export DOTFILES_AI_PROFILE="work" # comment\n', "work"),
    ("# DOTFILES_AI_PROFILE=work\n", None),
])
def test_read_literal_profile(tmp_path, value, expected):
    (tmp_path / ".env").write_text(value, encoding="utf-8")
    assert read_profile_value(tmp_path) == expected


@pytest.mark.parametrize("value", [
    "DOTFILES_AI_PROFILE=$(touch /tmp/profile-fixture)\n",
    "DOTFILES_AI_PROFILE=personal\nDOTFILES_AI_PROFILE=work\n",
    "DOTFILES_AI_PROFILE=\n",
])
def test_reject_nonliteral_profile(tmp_path, value):
    (tmp_path / ".env").write_text(value, encoding="utf-8")
    with pytest.raises(ProfileError):
        read_profile_value(tmp_path)


def test_target_inventory(manifest, lock):
    inventory = lock_inventory(lock, manifest)
    assert len(inventory["opencode"]) == 9
    assert inventory["codex"] == inventory["opencode"]
    assert inventory["antigravity"] == inventory["opencode"] - {"nexus", "chronos-graph"}
    lock["mcp_target_servers"]["opencode"].pop()
    with pytest.raises(ProfileError):
        lock_inventory(lock, manifest)


@pytest.mark.parametrize("name", ["personal", "work"])
@pytest.mark.parametrize("target", ["opencode", "codex", "antigravity"])
def test_native_candidate(tmp_path, manifest, lock, name, target):
    profile = resolve_profile(manifest, name)
    expected = lock_inventory(lock, manifest)[target]
    if target == "opencode":
        path = tmp_path / "opencode.json"
        config: dict[str, Any] = {"mcp": {"servers": {
            key: {"type": "local", "command": ["fixture"]} for key in expected
        }}}
        path.write_text(json.dumps(config), encoding="utf-8")
    elif target == "antigravity":
        path = tmp_path / ".agents/mcp_config.json"
        path.parent.mkdir()
        path.write_text(json.dumps({"mcpServers": {
            key: {"command": "fixture"} for key in expected
        }}), encoding="utf-8")
    else:
        path = tmp_path / ".codex/config.toml"
        path.parent.mkdir()
        path.write_text("\n".join(
            f'[mcp_servers."{key}"]\ncommand = "fixture"\n' for key in sorted(expected)
        ), encoding="utf-8")
    original = path.read_bytes()
    rows = candidate_servers(tmp_path, target, profile, expected)
    assert {key for key, row in rows.items() if not row.get("disabled", False)} == expected & profile.mcp
    assert path.read_bytes() == original
    with pytest.raises(ProfileError):
        candidate_servers(tmp_path, target, profile, frozenset())


def test_plan_no_deployment(tmp_path, monkeypatch):
    # Use real repository manifest/lock in an isolated root to avoid reading
    # the developer's local .env.
    for name in ("apm.yml", "apm.lock.yaml"):
        (tmp_path / name).write_bytes((ROOT / name).read_bytes())
    monkeypatch.setenv("DOTFILES_AI_PROFILE", "work")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    report = run(tmp_path, None, None)
    assert report["providers"] == ["amazon-bedrock"]
    assert report["status"] == "PLAN_ONLY"
    assert report["deployed"] is False
    assert len(report["targets"]["opencode"]["enabled"]) == 8
    assert len(report["targets"]["antigravity"]["enabled"]) == 6
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
    assert os.environ["DOTFILES_AI_PROFILE"] == "work"
