from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "_scripts"))
import plugin_catalog  # noqa: E402


def test_plugin_definitions_build_pins_and_copy_options():
    manifest = {
        "x-opencode": {
            "plugins": {
                "@yohi/akane": {
                    "version": "3.0.1",
                    "options": {"observer": {"enabled": True}},
                },
            },
        },
    }

    definitions = plugin_catalog.definitions(manifest)

    assert definitions["@yohi/akane"] == {
        "package": "@yohi/akane@3.0.1",
        "options": {"observer": {"enabled": True}},
    }
    definitions["@yohi/akane"]["options"]["observer"]["enabled"] = False
    assert manifest["x-opencode"]["plugins"]["@yohi/akane"]["options"] == {
        "observer": {"enabled": True},
    }


@pytest.mark.parametrize("plugins", [
    [],
    {"@yohi/akane": {"version": "3.0.1", "options": []}},
    {"@yohi/akane": {"version": "", "options": {}}},
    {"@yohi/akane": {"version": "3.0.1", "unknown": True}},
])
def test_invalid_plugin_definitions_are_rejected(plugins):
    with pytest.raises(RuntimeError, match="plugin"):
        plugin_catalog.definitions({"x-opencode": {"plugins": plugins}})
