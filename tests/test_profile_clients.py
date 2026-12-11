"""Client publication ownership and retry tests (no live APM or services)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import tomllib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "_scripts"))
from profile_clients import plan_client, publish_client  # noqa: E402
from profile_resolver import ProfileError, project_mcp, resolve_profile  # noqa: E402
import yaml  # noqa: E402


@pytest.mark.parametrize("target,key", [("claude", "mcpServers"), ("antigravity", "mcpServers")])
def test_switch_preserves_unrelated_data(tmp_path, target, key):
    path = tmp_path / "native.json"
    receipt = tmp_path / "receipt.json"
    full = {"personal": {"command": "p"}, "work": {"command": "w"}}
    path.write_text(json.dumps({"unrelated": {"keep": True}, key: full}), encoding="utf-8")
    personal = plan_client(target, path, None, receipt, full, {"personal": full["personal"]})
    publish_client(personal)
    work = plan_client(target, path, None, receipt, full, {"work": full["work"]})
    publish_client(work)
    assert json.loads(path.read_text()) == {"unrelated": {"keep": True}, key: {"work": full["work"]}}
    repeat = plan_client(target, path, None, receipt, full, {"work": full["work"]})
    assert repeat.before == repeat.after
    path.write_text(json.dumps({key: {"foreign": {}}}), encoding="utf-8")
    with pytest.raises(ProfileError, match="changed"):
        plan_client(target, path, None, receipt, full, {})


def test_codex_canonical_link_and_roundtrip(tmp_path):
    path = tmp_path / "project/config.toml"
    receipt = tmp_path / "receipt.json"
    link = tmp_path / "home/config.toml"
    full = {"one": {"command": "test", "args": ["a"]}}
    plan = plan_client("codex", path, link, receipt, full, full)
    publish_client(plan)
    assert link.is_symlink() and link.resolve() == path
    assert tomllib.loads(path.read_text())["mcp_servers"] == full
    publish_client(plan_client("codex", path, link, receipt, full, {}))
    assert tomllib.loads(path.read_text())["mcp_servers"] == {}


def test_foreign_table_not_adopted(tmp_path):
    path = tmp_path / "native.json"
    path.write_text('{"mcpServers":{"foreign":{"command":"keep"}}}', encoding="utf-8")
    with pytest.raises(ProfileError, match="reconciliation"):
        plan_client("claude", path, None, tmp_path / "receipt.json", {}, {})
    assert "foreign" in path.read_text()


def test_pending_recovery_accepts_only_proven_before_or_after(tmp_path):
    path = tmp_path / "native.json"
    receipt = tmp_path / "receipt.json"
    full = {"personal": {"command": "p"}, "work": {"command": "w"}}
    path.write_text(json.dumps({"mcpServers": full}), encoding="utf-8")
    plan = plan_client("claude", path, None, receipt, full, {"work": full["work"]})
    receipt.write_text(json.dumps({
        "target": "claude", "path": str(path), "status": "pending",
        "before": plan.before_hash, "after": plan.after_hash,
    }), encoding="utf-8")
    receipt.chmod(0o600)
    publish_client(plan_client("claude", path, None, receipt, full, {"work": full["work"]}))
    assert json.loads(path.read_text())["mcpServers"] == {"work": full["work"]}


def test_concurrent_edit_refused(tmp_path):
    path = tmp_path / "native.json"
    receipt = tmp_path / "receipt.json"
    plan = plan_client("claude", path, None, receipt, {}, {})
    path.write_text('{"user_edit":true}', encoding="utf-8")
    with pytest.raises(ProfileError, match="changed"):
        publish_client(plan)
    assert json.loads(path.read_text()) == {"user_edit": True}
    assert not receipt.exists()


@pytest.mark.parametrize("target", ["codex", "claude", "antigravity"])
def test_native_registry_key_preserved_through_client_switch(tmp_path, target):
    manifest = yaml.safe_load((ROOT / "apm.yml").read_text())
    personal = resolve_profile(manifest, "personal")
    work = resolve_profile(manifest, "work")
    full = {"atlassian-mcp-server": {"url": "https://example.invalid/mcp"},
            "codegraph": {"command": "fixture"}}
    expected = frozenset({"com.atlassian/atlassian-mcp-server", "codegraph"})
    path = tmp_path / ("config.toml" if target == "codex" else "native.json")
    receipt = tmp_path / "receipt.json"
    for profile, active in ((personal, {"codegraph"}), (work, set(full)), (personal, {"codegraph"})):
        selected = project_mcp(full, profile, expected, native_disabled=False, target=target)
        publish_client(plan_client(target, path, None, receipt, full, selected))
        if target == "codex":
            rows = tomllib.loads(path.read_text())["mcp_servers"]
        else:
            rows = json.loads(path.read_text())["mcpServers"]
        assert set(rows) == active
        assert "com.atlassian/atlassian-mcp-server" not in rows
