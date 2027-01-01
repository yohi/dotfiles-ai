"""Shared OpenCode plugin pin and options definitions from apm.yml."""
from __future__ import annotations

import json
from copy import deepcopy
from typing import TypedDict


class PluginDefinition(TypedDict):
    package: str
    options: dict[str, object]


def definitions(manifest: dict) -> dict[str, PluginDefinition]:
    """Validate and normalize canonical and pre-migration plugin declarations."""
    opencode = manifest.get("x-opencode")
    plugins = opencode.get("plugins") if isinstance(opencode, dict) else None
    if not isinstance(plugins, dict):
        raise RuntimeError("x-opencode.plugins must be a nonempty plugin mapping")

    if set(plugins) == {"packages"} and isinstance(plugins["packages"], list):
        if not plugins["packages"]:
            raise RuntimeError("x-opencode.plugins must be a nonempty plugin mapping")
        legacy: dict[str, PluginDefinition] = {}
        for item in plugins["packages"]:
            package_pin = item if isinstance(item, str) else (
                item.get("package") if isinstance(item, dict) else None
            )
            options = item.get("options", {}) if isinstance(item, dict) else {}
            if not isinstance(package_pin, str) or not package_pin:
                raise RuntimeError("invalid legacy x-opencode plugin package pin")
            if not isinstance(options, dict):
                raise RuntimeError("invalid legacy x-opencode plugin options")
            try:
                json.dumps(options, allow_nan=False)
            except (TypeError, ValueError) as exc:
                raise RuntimeError("invalid legacy x-opencode plugin options") from exc
            separator_index = package_pin.rfind("@") if package_pin.startswith("@") else (
                package_pin.find("@")
            )
            if separator_index <= (1 if package_pin.startswith("@") else 0):
                package = package_pin
            else:
                package = package_pin[:separator_index]
            if not package:
                raise RuntimeError("invalid legacy x-opencode plugin package pin")
            if package in legacy:
                raise RuntimeError(
                    "duplicate legacy plugin declaration; "
                    "expected exactly one APM plugin declaration")
            legacy[package] = {
                "package": package_pin,
                "options": deepcopy(options),
            }
        return legacy

    if not plugins:
        raise RuntimeError("x-opencode.plugins must be a nonempty plugin mapping")

    result: dict[str, PluginDefinition] = {}
    for package, spec in plugins.items():
        if (not isinstance(package, str) or not package or not isinstance(spec, dict)
                or set(spec) - {"version", "options"}
                or "version" not in spec
                or not isinstance(spec["version"], str) or not spec["version"]):
            raise RuntimeError(f"invalid x-opencode plugin definition: {package}")
        options = spec.get("options", {})
        if (not isinstance(options, dict)
                or any(not isinstance(key, str) or not key for key in options)):
            raise RuntimeError(f"invalid x-opencode plugin options: {package}")
        try:
            json.dumps(options, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"invalid x-opencode plugin options: {package}") from exc
        result[package] = {
            "package": f"{package}@{spec['version']}",
            "options": deepcopy(options),
        }
    return result
