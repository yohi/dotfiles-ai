from __future__ import annotations

import sys
from pathlib import Path
from typing import cast

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "_scripts"))
import plugin_catalog  # noqa: E402


def _plugin_version(package: str) -> str:
    manifest = yaml.safe_load((ROOT / "apm.yml").read_text(encoding="utf-8"))
    return cast(str, manifest["x-opencode"]["plugins"][package]["version"])


def test_plugin_definitions_build_pins_and_copy_options():
    version = _plugin_version("@yohi/akane")
    manifest = {
        "x-opencode": {
            "plugins": {
                "@yohi/akane": {
                    "version": version,
                    "options": {"observer": {"enabled": True}},
                },
            },
        },
    }

    definitions = plugin_catalog.definitions(manifest)

    assert definitions["@yohi/akane"] == {
        "package": f"@yohi/akane@{version}",
        "options": {"observer": {"enabled": True}},
    }
    definitions["@yohi/akane"]["options"]["observer"]["enabled"] = False
    assert manifest["x-opencode"]["plugins"]["@yohi/akane"]["options"] == {
        "observer": {"enabled": True},
    }


def test_empty_legacy_plugin_packages_are_rejected():
    with pytest.raises(
            RuntimeError,
            match="x-opencode.plugins must be a nonempty plugin mapping"):
        plugin_catalog.definitions({
            "x-opencode": {"plugins": {"packages": []}},
        })


@pytest.mark.parametrize("plugins", [
    [],
    {"@yohi/akane": {"version": "3.0.1", "options": []}},
    {"@yohi/akane": {"version": "", "options": {}}},
    {"@yohi/akane": {"version": "3.0.1", "unknown": True}},
])
def test_invalid_plugin_definitions_are_rejected(plugins):
    with pytest.raises(RuntimeError, match="plugin"):
        plugin_catalog.definitions({"x-opencode": {"plugins": plugins}})
