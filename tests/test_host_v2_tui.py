"""Offline Native TUI registry-pin configuration contract; no package execution."""
import json
from pathlib import Path
import sys
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host/opencode2"))
import sync_tui as tui  # noqa: E402


@pytest.fixture
def profile(tmp_path: Path) -> tuple[Path, dict[str, Any], Path]:
    home = tmp_path / "home"
    home.mkdir()
    manifest = yaml.safe_load((ROOT / "apm.yml").read_text())
    path = home / tui.CONFIG
    path.parent.mkdir(parents=True)
    return home, manifest, path


def _pin(manifest, name):
    package = f"@yohi/{name}"
    return f"{package}@{manifest['x-opencode']['plugins'][package]['version']}"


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
    assert len(actual["plugins"]) == 6
    assert actual["plugins"][2]["package"] == _pin(manifest, tui.HERDR)
    assert actual["plugins"][3]["package"] == _pin(manifest, tui.COMPACT)
    assert actual["plugins"][3]["options"]["adaptiveComposer"] is True
    assert actual["plugins"][4] == {
        "package": _pin(manifest, tui.SIBYL),
        "options": {"observer": {
            "enabled": True, "maxVisibleSubagents": 8,
            "showModel": False, "showProvider": False,
            "showLatestText": False, "showReasoningSummary": False,
        }},
    }
    before = path.read_bytes()
    assert tui.sync(home, write=True, manifest=manifest).startswith("UNCHANGED")
    assert path.read_bytes() == before
    manifest[tui.SECTION]["enabled"] = False
    tui.sync(home, write=True, manifest=manifest)
    assert json.loads(path.read_text()) == current


def test_fresh_host_needs_no_checkout_or_installer(profile):
    home, manifest, path = profile
    assert tui.sync(home, manifest=manifest, write=True).startswith("APPLIED")
    assert len(json.loads(path.read_text())["plugins"]) == 4
    assert not (home / "program").exists()
    assert not (home / ".local/share/opencode-v2/tui-plugins").exists()


def test_agent_graph_is_registered_as_tui_plugin(profile):
    home, manifest, path = profile
    assert "opencode-agent-graph" not in manifest["x-host-v2-plugins"]["allowlist"]

    tui.sync(home, manifest=manifest, write=True)

    package = _pin(manifest, tui.AGENT_GRAPH)
    plugins = json.loads(path.read_text())["plugins"]
    assert plugins[-1] == {
        "package": package,
        "options": {},
    }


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
        "package": _pin(manifest, tui.HERDR),
        "options": {"childPanes": {"enabled": True, "maxPanes": 4}, "debug": True},
    }
    assert actual["plugins"][1]["package"] == _pin(manifest, tui.COMPACT)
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
        "package": _pin(manifest, tui.HERDR),
        "options": {"childPanes": {"enabled": True, "maxPanes": 4}, "debug": True},
    }


def test_version_upgrade_retains_options(profile):
    home, manifest, path = profile
    tui.sync(home, manifest=manifest, write=True)
    current = json.loads(path.read_text())
    current["plugins"][0]["options"]["debug"] = True
    path.write_text(json.dumps(current))
    # Synthetic version exercises prerelease pin reconciliation independently of releases.
    manifest["x-opencode"]["plugins"][f"@yohi/{tui.HERDR}"]["version"] = (
        "99.0.0-alpha.1")
    tui.sync(home, manifest=manifest, write=True)
    assert json.loads(path.read_text())["plugins"][0] == {
        "package": _pin(manifest, tui.HERDR),
        "options": {"childPanes": {"enabled": True, "maxPanes": 4}, "debug": True},
    }


def test_tui_plugin_pin_and_options_come_from_shared_plugin_definition(profile):
    home, manifest, path = profile
    definitions = manifest["x-opencode"]["plugins"]
    definitions["@yohi/herdr-opencode-child-panes"].update({
        "version": "99.0.0",
        "options": {"childPanes": {"enabled": True, "maxPanes": 3}},
    })
    definitions["@yohi/sibyl"]["options"] = {"observer": {"enabled": True}}

    tui.sync(home, manifest=manifest, write=True)

    plugins = json.loads(path.read_text())["plugins"]
    assert plugins[0] == {
        "package": "@yohi/herdr-opencode-child-panes@99.0.0",
        "options": {"childPanes": {"enabled": True, "maxPanes": 3}},
    }
    assert plugins[2] == {
        "package": f"@yohi/sibyl@{definitions['@yohi/sibyl']['version']}",
        "options": {"observer": {"enabled": True}},
    }


def test_host_tui_versions_come_from_canonical_package_declarations(
    profile: tuple[Path, dict[str, Any], Path],
) -> None:
    """Use canonical manifest package declarations for generated TUI pins."""
    home, manifest, path = profile
    manifest["x-opencode"]["plugins"]["@yohi/opencode-agent-graph"]["version"] = (
        "99.0.0-alpha.1")
    manifest["x-opencode"]["plugins"]["@yohi/sibyl"]["version"] = "99.0.1"

    tui.sync(home, manifest=manifest, write=True)

    packages = [entry["package"] for entry in json.loads(path.read_text())["plugins"]]
    assert "@yohi/opencode-agent-graph@99.0.0-alpha.1" in packages
    assert "@yohi/sibyl@99.0.1" in packages


def test_host_tui_reads_plugin_pins_from_shared_plugin_definitions(profile):
    home, manifest, path = profile
    manifest["x-opencode"]["plugins"]["@yohi/herdr-opencode-child-panes"][
        "version"] = "99.0.0"

    tui.sync(home, manifest=manifest, write=True)

    packages = [entry["package"] for entry in json.loads(path.read_text())["plugins"]]
    assert "@yohi/herdr-opencode-child-panes@99.0.0" in packages


def test_missing_plugin_version_is_refused(
    profile: tuple[Path, dict[str, Any], Path],
) -> None:
    """Reject a missing canonical plugin pin without changing config."""
    home, manifest, path = profile
    manifest["x-opencode"]["plugins"].pop(f"@yohi/{tui.HERDR}")
    path.write_text('{"plugins":["other"]}')
    before = path.read_bytes()

    with pytest.raises(RuntimeError, match="canonical.*version"):
        tui.sync(home, manifest=manifest, write=True)

    assert path.read_bytes() == before


@pytest.mark.parametrize("version", ["latest", "^1.0.0", "1.x", "1.0.0 || 2.0.0", "file:/tmp/plugin", 1])
def test_non_exact_manifest_pin_refused(profile, version):
    home, manifest, path = profile
    manifest["x-opencode"]["plugins"][f"@yohi/{tui.HERDR}"]["version"] = str(version)
    path.write_text('{"plugins":["other"]}')
    before = path.read_bytes()
    with pytest.raises(RuntimeError, match="invalid canonical plugin version"):
        tui.sync(home, manifest=manifest, write=True)
    assert path.read_bytes() == before


@pytest.mark.parametrize("version", ["latest", "^1.0.0", "1.x", ""])
def test_non_exact_legacy_compact_version_refused_without_changes(profile, version):
    home, manifest, path = profile
    manifest[tui.SECTION] = {
        "enabled": True,
        "plugins": {
            name: ({"version": version, "options": {}} if name == tui.COMPACT
                   else {"options": {}})
            for name in tui.NAMES
        },
    }
    path.write_text('{"theme":"system","plugins":["other"]}')
    before = path.read_bytes()

    for write in (False, True):
        with pytest.raises(RuntimeError, match="invalid legacy Host TUI version"):
            tui.sync(home, manifest=manifest, write=write)
        assert path.read_bytes() == before


def test_exact_legacy_compact_version_is_preserved(profile):
    home, manifest, path = profile
    version = "99.0.0-alpha.1"
    manifest[tui.SECTION] = {
        "enabled": True,
        "plugins": {
            name: ({"version": version, "options": {}} if name == tui.COMPACT
                   else {"options": {}})
            for name in tui.NAMES
        },
    }

    tui.sync(home, manifest=manifest, write=True)

    compact = next(
        plugin for plugin in json.loads(path.read_text())["plugins"]
        if plugin["package"].startswith(f"@yohi/{tui.COMPACT}@")
    )
    assert compact["package"] == f"@yohi/{tui.COMPACT}@{version}"


@pytest.mark.parametrize("bad", [
    {"plugins": ["@yohi/herdr-opencode-child-panes@latest"]},
    {"plugins": ["@yohi/opencode-tui-compact"]},
    {"plugins": ["/elsewhere/opencode-tui-compact"]},
    {"plugins": ["@yohi/sibyl@latest"]},
    {"plugins": ["@yohi/sibyl/tui"]},
    {"plugins": ["@yohi/sibyl@0.0.0", "@yohi/sibyl@0.0.1"]},
    {"plugins": ["@yohi/herdr-opencode-child-panes@0.0.0", "@yohi/herdr-opencode-child-panes@0.0.1"]},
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
        str(home / "program/private/opencode-tui-compact"), _pin(manifest, tui.COMPACT),
    ]}))
    before = path.read_bytes()
    with pytest.raises(RuntimeError, match="duplicate managed"):
        tui.sync(home, manifest=manifest, write=True)
    assert path.read_bytes() == before


def test_sibyl_exact_pin_upgrade_does_not_duplicate(profile):
    home, manifest, path = profile
    path.write_text(json.dumps({"plugins": [
        {"package": "@yohi/sibyl@0.0.0", "options": {"observer": {"showLatestText": True}}},
    ]}))
    tui.sync(home, manifest=manifest, write=True)
    plugins = json.loads(path.read_text())["plugins"]
    assert len(plugins) == 4
    assert plugins[0] == {
        "package": _pin(manifest, tui.SIBYL),
        "options": manifest["x-opencode"]["plugins"]["@yohi/sibyl"]["options"],
    }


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
