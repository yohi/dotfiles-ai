"""Offline Native TUI configuration contract; no plugin or APM execution."""
import json
from pathlib import Path
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host/opencode2"))
import sync_tui as tui


@pytest.fixture
def profile(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    manifest = yaml.safe_load((ROOT / "apm.yml").read_text())
    path = home / tui.CONFIG
    path.parent.mkdir(parents=True)
    return home, manifest, path


def provision(home, manifest):
    for name, spec in manifest[tui.SECTION]["plugins"].items():
        root = home / spec["checkout"]
        root.mkdir(parents=True)
        entry = tui.ENTRIES[name]
        (root / "package.json").write_text(json.dumps({
            "name": "@yohi/" + name, "exports": {"./tui": entry},
        }))
        target = root / entry
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()
        if name == "herdr-opencode-child-panes":
            (root / "dist/passive-launcher.js").touch()


def test_check_apply_idempotent_and_disabled(profile):
    home, manifest, path = profile
    provision(home, manifest)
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
    assert actual["plugins"][3]["options"]["adaptiveComposer"] is True
    assert actual["plugins"][2]["package"].endswith("/herdr-opencode-child-panes")
    before = path.read_bytes()
    assert tui.sync(home, write=True, manifest=manifest).startswith("UNCHANGED")
    assert path.read_bytes() == before
    manifest[tui.SECTION]["enabled"] = False
    tui.sync(home, write=True, manifest=manifest)
    assert json.loads(path.read_text()) == current


def test_no_checkouts_optional_and_strict(profile):
    home, manifest, path = profile
    assert tui.sync(home, manifest=manifest, optional=True, write=True).startswith("SKIPPED")
    assert not path.exists()
    with pytest.raises(RuntimeError, match="checkout missing"):
        tui.sync(home, manifest=manifest, write=True)
    assert not path.exists()


def test_partial_or_stale_artifact_refuses(profile):
    home, manifest, path = profile
    provision(home, manifest)
    herdr = home / manifest[tui.SECTION]["plugins"]["herdr-opencode-child-panes"]["checkout"]
    (herdr / "dist/passive-launcher.js").unlink()
    with pytest.raises(RuntimeError, match="artifact missing"):
        tui.sync(home, manifest=manifest, optional=True, write=True)
    assert not path.exists()


def test_existing_options_and_unrelated_keys_preserved(profile):
    home, manifest, path = profile
    provision(home, manifest)
    _, desired = tui.selection(manifest, home)
    original = {"plugins": [{"package": desired["opencode-tui-compact"]["package"],
                             "options": {"mode": "native", "debug": True}}],
                "keybinds": {"example": "none"}}
    path.write_text(json.dumps(original))
    tui.sync(home, manifest=manifest, write=True)
    value = json.loads(path.read_text())
    assert value["keybinds"] == original["keybinds"]
    assert value["plugins"][0]["options"]["mode"] == "comfortable"
    assert value["plugins"][0]["options"]["debug"] is True


@pytest.mark.parametrize("bad", [
    {"plugins": ["@yohi/herdr-opencode-child-panes@2.0.0"]},
    {"plugins": ["/elsewhere/opencode-tui-compact"]},
    {"plugins": [42]},
    {"plugins": {}},
])
def test_conflicts_preserve_original(profile, bad):
    home, manifest, path = profile
    provision(home, manifest)
    path.write_text(json.dumps(bad))
    before = path.read_bytes()
    with pytest.raises(RuntimeError):
        tui.sync(home, manifest=manifest, write=True)
    assert path.read_bytes() == before


def test_symlink_and_duplicate_keys_refused(profile):
    home, manifest, path = profile
    provision(home, manifest)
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
