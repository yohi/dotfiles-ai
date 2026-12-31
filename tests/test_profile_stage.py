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
from profile_stage import _open_candidate_parent, candidate_servers, lock_inventory, read_profile_value, read_regular, replay_host, run  # noqa: E402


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
    freedom_pin = next(
        item for item in base["plugins"]
        if isinstance(item, str) and item.startswith("@yohi/freedom@")
    )
    freedom = next(
        item for item in selected["plugins"]
        if item == freedom_pin
        or isinstance(item, dict) and item.get("package") == freedom_pin
    )
    other_base = [item for item in base["plugins"] if item != freedom_pin]
    other_selected = [item for item in selected["plugins"] if item != freedom]
    assert other_selected == other_base
    if name == "personal":
        assert freedom == {
            "package": freedom_pin,
            "options": {"policy": manifest["x-freedom-permission-v3"]["policy"]},
        }
    else:
        assert freedom == freedom_pin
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
    expected = frozenset(
        entry if isinstance(entry, str) else entry["name"]
        for entry in manifest["dependencies"]["mcp"]
    )
    assert inventory["opencode"] == expected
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
    assert set(rows) == expected & profile.mcp
    assert all(not row.get("disabled", False) for row in rows.values())
    assert path.read_bytes() == original
    with pytest.raises(ProfileError):
        candidate_servers(tmp_path, target, profile, frozenset())


def test_plan_no_deployment(tmp_path, monkeypatch):
    # Use real repository manifest/lock in an isolated root to avoid reading
    # the developer's local .env.
    for name in ("apm.yml", "apm.lock.yaml"):
        (tmp_path / name).write_bytes((ROOT / name).read_bytes())
    (tmp_path / "opencode").mkdir()
    (tmp_path / "opencode/justice.source.jsonc").write_bytes((ROOT / "opencode/justice.source.jsonc").read_bytes())
    monkeypatch.setenv("DOTFILES_AI_PROFILE", "work")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}
    report = run(tmp_path, None, None)
    assert report["providers"] == ["amazon-bedrock"]
    assert report["status"] == "PLAN_ONLY"
    assert report["deployed"] is False
    manifest = yaml.safe_load((tmp_path / "apm.yml").read_text())
    profile = resolve_profile(manifest, "work")
    inventory = lock_inventory(
        yaml.safe_load((tmp_path / "apm.lock.yaml").read_bytes()), manifest,
    )
    assert len(report["targets"]["opencode"]["enabled"]) == len(
        profile.mcp & inventory["opencode"]
    )
    assert len(report["targets"]["antigravity"]["enabled"]) == len(
        profile.mcp & inventory["antigravity"]
    )
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()} == before
    assert os.environ["DOTFILES_AI_PROFILE"] == "work"


@pytest.mark.parametrize("registry_native", [False, True])
def test_isolated_frozen_host_replay(tmp_path, monkeypatch, manifest, lock, registry_native):
    # Exercise the real stage builder with a fixture APM executable; no network.
    inventory = lock_inventory(lock, manifest)["opencode"]
    rows = {key: {"type": "local", "command": ["fixture"]} for key in inventory}
    logical = "com.atlassian/atlassian-mcp-server"
    if registry_native and logical in rows:
        rows["atlassian-mcp-server"] = rows.pop("com.atlassian/atlassian-mcp-server")
    data = json.dumps({"mcp": {"servers": rows}})
    fake = tmp_path / "apm"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import pathlib, sys\n"
        "if sys.argv[1] == '--version':\n"
        f"    print('APM CLI version {manifest['x-versions']['apm']}')\n"
        "elif sys.argv[1] == 'install':\n"
        "    assert '--frozen' in sys.argv\n"
        f"    pathlib.Path('opencode.json').write_text({data!r})\n"
        "elif sys.argv[1] == 'compile':\n"
        "    pass\n"
        "else:\n"
        "    raise SystemExit(2)\n",
        encoding="utf-8",
    )
    fake.chmod(0o700)
    monkeypatch.setenv("HOST_V2_APM_BIN", str(fake))
    monkeypatch.setenv("DOTFILES_AI_PROFILE", "work")
    before = (ROOT / "apm.lock.yaml").read_bytes()
    # Redirect only the .env read so a developer's personal profile declaration
    # cannot affect this fixture. No live client configuration is accessed.
    monkeypatch.setattr("profile_stage.read_profile_value", lambda root: None)
    report = replay_host()
    assert report["status"] == "FROZEN_HOST_CANDIDATE_CHECKED"
    assert report["candidate_active_count"] == len(resolve_profile(manifest, "work").mcp)
    assert report["deployed"] is False
    assert (ROOT / "apm.lock.yaml").read_bytes() == before


def test_all_client_smoke_uses_shared_project_and_skips_compile(tmp_path, monkeypatch, manifest, lock):
    import profile_clients

    inventories = lock_inventory(lock, manifest)
    native = {key: {"type": "local", "command": ["fixture"]} for key in inventories["opencode"]}
    host_json = json.dumps({"mcp": {"servers": native}})
    codex_toml = "\n".join(
        f'[mcp_servers."{key}"]\ncommand = "fixture"\n' for key in sorted(inventories["codex"])
    )
    fake = tmp_path / "apm"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import pathlib, sys\n"
        "if sys.argv[1] == '--version':\n"
        f"    print('APM CLI version {manifest['x-versions']['apm']}')\n"
        "elif sys.argv[1] == 'install':\n"
        "    assert '--frozen' in sys.argv and sys.argv[-1] == 'opencode,codex'\n"
        f"    pathlib.Path('opencode.json').write_text({host_json!r})\n"
        f"    pathlib.Path('.codex/config.toml').write_text({codex_toml!r})\n"
        "else:\n"
        "    raise SystemExit(2)\n"
    )
    fake.chmod(0o700)
    monkeypatch.setenv("HOST_V2_APM_BIN", str(fake))
    monkeypatch.setenv("DOTFILES_AI_PROFILE", "work")
    monkeypatch.setattr("profile_stage.read_profile_value", lambda root: None)

    def replay(_source, target, _command, expected, _lock):
        assert target == "claude"
        return {name: {"command": "fixture"} for name in expected}

    monkeypatch.setattr(profile_clients, "_replay_target", replay)
    report = replay_host(all_clients=True)
    assert report["status"] == "FROZEN_ALL_CLIENT_CANDIDATES_CHECKED"
    work = resolve_profile(manifest, "work")
    assert report["client_mcp_counts"] == {
        "codex": len(work.mcp & inventories["codex"]),
        "claude": len(work.mcp & inventories["opencode"]),
    }
    assert report["deployed"] is False


def test_profile_source_retains_all_locked_package_declarations(manifest, lock):
    contract = runpy.run_path(str(ROOT / "_scripts/generate-config.py"))
    apm = contract["_load_sync_apm"]()
    complete, rendered, _ = apm.prepare_apm_manifest(complete_locked_sources=True)
    assert complete["dependencies"]["apm"] == manifest["dependencies"]["apm"]
    assert yaml.safe_load(rendered)["dependencies"]["apm"] == manifest["dependencies"]["apm"]
    excluded = "anthropics/claude-code//plugins/code-review"
    assert excluded in complete["dependencies"]["apm"]
    row = next(item for item in lock["dependencies"]
               if item["repo_url"] == "anthropics/claude-code"
               and item.get("virtual_path") == "plugins/code-review")
    assert row["resolved_commit"]
    assert complete["dependencies"]["mcp"] == manifest["dependencies"]["mcp"]
    legacy, _, _ = apm.prepare_apm_manifest()
    assert excluded not in legacy["dependencies"]["apm"]


@pytest.mark.parametrize("kind", ["absolute", "parent", "leaf-link", "dir-link", "root-link", "fifo", "oversize"])
def test_read_regular_rejects_unsafe_paths(tmp_path, kind):
    root = tmp_path / "stage"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret").write_bytes(b"fixture-secret")
    relative = Path("data")
    if kind == "absolute":
        relative = outside / "secret"
    elif kind == "parent":
        relative = Path("../outside/secret")
    elif kind == "leaf-link":
        (root / relative).symlink_to(outside / "secret")
    elif kind == "dir-link":
        (root / "link").symlink_to(outside, target_is_directory=True)
        relative = Path("link/secret")
    elif kind == "root-link":
        alias = tmp_path / "alias"
        alias.symlink_to(root, target_is_directory=True)
        root = alias
    elif kind == "fifo":
        os.mkfifo(root / relative)
    else:
        (root / relative).write_bytes(b"too long")
    with pytest.raises(ProfileError):
        read_regular(root, relative, 4)


def test_read_regular_accepts_bounded_nested_file(tmp_path):
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested/data").write_bytes(b"ok")
    assert read_regular(tmp_path, Path("nested/data"), 2) == b"ok"


@pytest.mark.parametrize("kind", ["absolute", "relative-root", "root-parent", "relative-parent", "empty"])
def test_candidate_parent_validates_at_descriptor_boundary(tmp_path, monkeypatch, kind):
    root = tmp_path
    relative = Path("nested/file")
    if kind == "absolute":
        relative = tmp_path / "file"
    elif kind == "relative-root":
        root = Path("stage")
    elif kind == "root-parent":
        root = tmp_path / ".."
    elif kind == "relative-parent":
        relative = Path("../file")
    else:
        relative = Path(".")
    def unexpected_open(*args, **kwargs):
        pytest.fail("invalid candidate reached os.open")

    monkeypatch.setattr(os, "open", unexpected_open)
    with pytest.raises(ProfileError, match="unsafe candidate"):
        _open_candidate_parent(root, relative)


def test_candidate_root_rejects_symlink_ancestor(tmp_path):
    real = tmp_path / "real"
    (real / "nested").mkdir(parents=True)
    (real / "nested/file").write_bytes(b"data")
    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)
    root = alias / "nested"
    with pytest.raises(ProfileError):
        read_regular(root, Path("file"), 4)
