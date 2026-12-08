"""Offline Native TUI registry-pin configuration contract; no package execution."""
import json
from pathlib import Path
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host/opencode2"))
import sync_tui as tui  # noqa: E402


@pytest.fixture
def profile(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    manifest = yaml.safe_load((ROOT / "apm.yml").read_text())
    path = home / tui.CONFIG
    path.parent.mkdir(parents=True)
    return home, manifest, path


def test_check_apply_idempotent_and_disabled(profile):
    home, manifest, path = profile
    current = {"theme": "system", "plugins": ["other", {"package": "custom", "options": {"x": 1}}]}
    path.write_text(json.dumps(current))
    before = path.read_bytes()
    assert tui.sync(home, manifest=manifest).startswith("CHECK_PASS")
    assert path.read_bytes() == before
    assert tui.sync(home, write=True, manifest=manifest).startswith("APPLIED")
    actual = json.loads(path.read_text())
    assert actual["theme"] == current["theme"]
    assert actual["plugins"][:2] == current["plugins"]
    assert len(actual["plugins"]) == 4
    assert actual["plugins"][2]["package"] == "@yohi/herdr-opencode-child-panes@2.1.0"
    assert actual["plugins"][3]["package"] == "@yohi/opencode-tui-compact@0.1.0"
    assert actual["plugins"][3]["options"]["adaptiveComposer"] is True
    before = path.read_bytes()
    assert tui.sync(home, write=True, manifest=manifest).startswith("UNCHANGED")
    assert path.read_bytes() == before
    manifest[tui.SECTION]["enabled"] = False
    tui.sync(home, write=True, manifest=manifest)
    assert json.loads(path.read_text()) == current


def test_fresh_host_needs_no_checkout_or_installer(profile):
    home, manifest, path = profile
    assert tui.sync(home, manifest=manifest, write=True).startswith("APPLIED")
    assert len(json.loads(path.read_text())["plugins"]) == 2
    assert not (home / "program").exists()
    assert not (home / ".local/share/opencode-v2/tui-plugins").exists()


def test_migrate_installed_herdr_and_compact_checkout(profile):
    home, manifest, path = profile
    old = tui.legacy_paths(home)
    herdr = next(p for p, name in old.items() if name == tui.HERDR and "/node_modules/" in p)
    compact = next(p for p, name in old.items() if name == tui.COMPACT)
    for p in (herdr, compact):
        Path(p).mkdir(parents=True)
        (Path(p) / "sentinel").write_text("keep")
    path.write_text(json.dumps({"plugins": [
        {"package": herdr, "options": {"debug": True}},
        {"package": compact, "options": {"mode": "native", "debug": True}},
    ], "theme": "system"}))
    tui.sync(home, manifest=manifest, write=True)
    actual = json.loads(path.read_text())
    assert actual["plugins"][0] == {
        "package": "@yohi/herdr-opencode-child-panes@2.1.0", "options": {"debug": True},
    }
    assert actual["plugins"][1]["package"] == "@yohi/opencode-tui-compact@0.1.0"
    assert actual["plugins"][1]["options"]["mode"] == "comfortable"
    assert actual["plugins"][1]["options"]["debug"] is True
    assert actual["theme"] == "system"
    assert all((Path(p) / "sentinel").read_text() == "keep" for p in (herdr, compact))


def test_migrate_previous_herdr_checkout(profile):
    home, manifest, path = profile
    old = str(home / "program/private/herdr-opencode-child-panes")
    path.write_text(json.dumps({"plugins": [{"package": old, "options": {"debug": True}}]}))
    tui.sync(home, manifest=manifest, write=True)
    assert json.loads(path.read_text())["plugins"][0] == {
        "package": "@yohi/herdr-opencode-child-panes@2.1.0", "options": {"debug": True},
    }


def test_version_upgrade_retains_options(profile):
    home, manifest, path = profile
    tui.sync(home, manifest=manifest, write=True)
    current = json.loads(path.read_text())
    current["plugins"][0]["options"]["debug"] = True
    path.write_text(json.dumps(current))
    manifest[tui.SECTION]["plugins"][tui.HERDR]["version"] = "2.2.0-alpha.1"
    tui.sync(home, manifest=manifest, write=True)
    assert json.loads(path.read_text())["plugins"][0] == {
        "package": "@yohi/herdr-opencode-child-panes@2.2.0-alpha.1", "options": {"debug": True},
    }


@pytest.mark.parametrize("version", ["latest", "^2.1.0", "2.x", "2.1.0 || 3.0.0", "file:/tmp/plugin", 1])
def test_non_exact_manifest_pin_refused(profile, version):
    home, manifest, path = profile
    manifest[tui.SECTION]["plugins"][tui.HERDR]["version"] = version
    path.write_text('{"plugins":["other"]}')
    before = path.read_bytes()
    with pytest.raises(RuntimeError, match="invalid Host TUI declaration"):
        tui.sync(home, manifest=manifest, write=True)
    assert path.read_bytes() == before


@pytest.mark.parametrize("bad", [
    {"plugins": ["@yohi/herdr-opencode-child-panes@latest"]},
    {"plugins": ["@yohi/opencode-tui-compact"]},
    {"plugins": ["/elsewhere/opencode-tui-compact"]},
    {"plugins": ["@yohi/herdr-opencode-child-panes@2.0.0", "@yohi/herdr-opencode-child-panes@2.1.0"]},
    {"plugins": [42]},
    {"plugins": {}},
])
def test_conflicts_preserve_original(profile, bad):
    home, manifest, path = profile
    path.write_text(json.dumps(bad))
    before = path.read_bytes()
    with pytest.raises(RuntimeError):
        tui.sync(home, manifest=manifest, write=True)
    assert path.read_bytes() == before


def test_mixed_legacy_and_registry_duplicate_refused(profile):
    home, manifest, path = profile
    path.write_text(json.dumps({"plugins": [
        str(home / "program/private/opencode-tui-compact"), "@yohi/opencode-tui-compact@0.1.0",
    ]}))
    before = path.read_bytes()
    with pytest.raises(RuntimeError, match="duplicate managed"):
        tui.sync(home, manifest=manifest, write=True)
    assert path.read_bytes() == before


def test_symlink_and_duplicate_keys_refused(profile):
    home, manifest, path = profile
    outside = home / "outside.json"
    outside.write_text("{}")
    path.symlink_to(outside)
    with pytest.raises(RuntimeError):
        tui.sync(home, manifest=manifest, write=True)
    assert outside.read_text() == "{}"
    path.unlink()
    path.write_text('{"plugins":[],"plugins":[]}')
    with pytest.raises(RuntimeError, match="duplicate JSON key"):
        tui.sync(home, manifest=manifest, write=True)


def test_manifest_missing_is_noop(profile):
    home, manifest, path = profile
    manifest.pop(tui.SECTION)
    path.write_text('{"plugins":["other"]}')
    before = path.read_bytes()
    assert tui.sync(home, manifest=manifest, write=True).startswith("SKIPPED")
    assert path.read_bytes() == before


def test_no_server_or_sandbox_projection():
    manifest = yaml.safe_load((ROOT / "apm.yml").read_text())
    assert set(manifest["x-host-v2-plugins"]["allowlist"]) == {"superpowers", "justice"}
    assert set(manifest["x-oc2-plugins"]["allowlist"]) == {"superpowers"}
    assert set(manifest["x-oc2-phase4"]["allowlist"]) == {"akane", "sibyl"}
