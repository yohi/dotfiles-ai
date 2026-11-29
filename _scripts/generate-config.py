#!/usr/bin/env python3
"""V3 single entry for the canonical apm.yml manifest and its pinned versions.

This module is the strict reader for the alias-free SSOT that the V3
simplification (design §4.2/§4.3) introduces:

- ``load_manifest(path)`` loads a regular file of at most 2 MiB with strict
  YAML rules matching pinned APM 0.39.1 (req-mf-020(b), req-ext-001): YAML
  anchors/aliases are rejected, duplicate top-level keys are rejected, and
  unknown top-level keys are rejected (APM itself only warns; we fail closed).
- ``read_versions(manifest)`` validates and returns the pinned tool versions
  from the ``x-versions`` extension.

CLI (stdout is data, diagnostics go to stderr; no writes ever):

- ``--versions``                   print the pinned versions as JSON
- ``--bootstrap-version uv``       print the pinned uv version using only the
                                   Python standard library (runs before PyYAML
                                   is importable, for the Make bootstrap that
                                   prepares ``uv`` before ``uv sync --locked``)
- ``--manifest PATH``              SSOT path override (default: repo apm.yml)

Exit codes (design §4.3): 0 success, 1 contract/IO violation, 2 usage error.
Diagnostics never echo secret values or parsed configuration.

References for the pinned APM behaviour are recorded in the v3 simplification
design document (§4.2) against microsoft/apm v0.39.1.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, NoReturn

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = REPO_ROOT / "apm.yml"
MAX_MANIFEST_BYTES = 2 * 1024 * 1024

EXIT_OK = 0
EXIT_CONTRACT = 1
EXIT_USAGE = 2

# Top-level keys of the pinned APM 0.39.1 manifest schema
# (src/apm_cli/models/apm_package.py::_KNOWN_TOP_LEVEL_KEYS, OpenAPM v0.1 §3).
APM_STANDARD_KEYS = frozenset({
    "$schema", "name", "version", "description", "author", "license",
    "default_host", "target", "targets", "type", "scripts", "includes",
    "registries", "replace", "dependencies", "devDependencies", "compilation",
    "policy", "marketplace", "marketplaces", "allowExecutables", "executables",
    "lifecycle", "homepage", "repository", "keywords", "tags", "build",
    "manifestVersion", "schemaVersion",
})

# Vendor extension predicate of pinned APM 0.39.1
# (src/apm_cli/models/extension_keys.py, req-ext-001).
_EXTENSION_KEY_RE = re.compile(r"^x-[a-z][a-z0-9-]*$")

# Project-specific top-level keys that stay only until their consumers are
# replaced by the V3 tasks and deleted in Task 5 (design §5). Task 1's
# inventory names the live consumers:
#   - V1 OpenCode config passthrough (generate-opencode-jsonc.py):
#     default_agent, agent, shell, snapshot, plugin, disabled_providers,
#     permission, compaction, tool_output, share, lsp, instructions, watcher,
#     enabled_providers, experimental
#   - shared model catalog (V1 generator, V2 sync, Sandbox loaders, tests):
#     provider
#   - Host V2 + Sandbox selection (sync_models.py, oc2_native.py): opencode_v2
#   - legacy listing blocks with no remaining reader; Task 5 deletion
#     candidates: skills, exports
# This set must shrink as migration lands: when a key's last consumer is
# retired, remove the key from apm.yml AND from this set together.
LEGACY_PROJECT_KEYS = frozenset({
    "default_agent", "agent", "shell", "snapshot", "plugin", "disabled_providers",
    "permission", "compaction", "tool_output", "share", "lsp", "instructions",
    "watcher", "enabled_providers", "experimental", "provider", "opencode_v2",
    "skills", "exports",
})

VERSION_KEYS = ("apm", "opencode", "uv")
# Strict pinned scalars: exact X.Y.Z or prerelease X.Y.Z-<token>/build
# metadata; no "latest", no ranges, no leading "v", no whitespace.
_VERSION_SCALAR_RE = re.compile(
    r"^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.\-]+)?$"
)


class ManifestContractError(Exception):
    """A manifest that violates the strict V3 SSOT contract (fail closed)."""


# ---------------------------------------------------------------------------
# Strict loading (design §4.3)
# ---------------------------------------------------------------------------

def _read_text(path: Path) -> str:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_MANIFEST_BYTES:
            raise ManifestContractError(
                f"manifest must be a regular file of at most "
                f"{MAX_MANIFEST_BYTES} bytes: {path}"
            )
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ManifestContractError(f"cannot read manifest: {path}") from exc


def _reject_anchors(path: Path, text: str) -> None:
    """Refuse YAML anchors/aliases anywhere in the document (req-mf-020(b)).

    PyYAML expands aliases silently during safe_load, so the token stream is
    scanned without building the document, matching pinned APM 0.39.1
    (models/manifest_io.py::reject_manifest_anchors).
    """
    import yaml  # lazy: the bootstrap path must never import PyYAML

    try:
        for token in yaml.scan(text, Loader=yaml.SafeLoader):
            if isinstance(token, yaml.AnchorToken | yaml.AliasToken):
                kind = "anchor" if isinstance(token, yaml.AnchorToken) else "alias"
                raise ManifestContractError(
                    f"{path} uses a YAML {kind} '{token.value}' on line "
                    f"{token.start_mark.line + 1}; the SSOT must be alias-free"
                )
    except (yaml.YAMLError, RecursionError) as exc:
        raise ManifestContractError(f"{path} is not valid YAML") from exc


def _reject_duplicate_top_keys(path: Path, text: str) -> None:
    """Refuse duplicate top-level manifest keys (req-mf-020(a)).

    Mirrors pinned APM 0.39.1 (models/manifest_io.py
    ::reject_duplicate_manifest_keys); PyYAML alone keeps the last value.
    """
    import yaml  # lazy: see _reject_anchors

    try:
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except (yaml.YAMLError, RecursionError) as exc:
        raise ManifestContractError(f"{path} is not valid YAML") from exc
    if not isinstance(root, yaml.MappingNode):
        return
    first_lines: dict[str, int] = {}
    for key_node, _value_node in root.value:
        if not isinstance(key_node, yaml.ScalarNode) or key_node.tag == "tag:yaml.org,2002:merge":
            continue
        line = key_node.start_mark.line + 1
        if key_node.value in first_lines:
            raise ManifestContractError(
                f"{path} declares the top-level key '{key_node.value}' "
                f"twice (lines {first_lines[key_node.value]} and {line})"
            )
        first_lines[key_node.value] = line


def _reject_unknown_top_keys(path: Path, data: dict) -> None:
    """Refuse top-level keys that are neither standard, x-*, nor documented
    legacy keys (design §4.3: unknown custom keys fail closed)."""
    unknown = [
        key for key in data
        if not (key in APM_STANDARD_KEYS
                or _EXTENSION_KEY_RE.fullmatch(key)
                or key in LEGACY_PROJECT_KEYS)
    ]
    if unknown:
        raise ManifestContractError(
            f"{path} has unknown top-level key(s) {sorted(unknown)}; "
            "use standard manifest keys, x-[a-z][a-z0-9-]* extensions, or "
            "remove the key"
        )


def load_manifest(path: Path = DEFAULT_MANIFEST) -> dict[str, Any]:
    """Return the strictly-validated SSOT mapping (read-only)."""
    path = Path(path)
    text = _read_text(path)
    _reject_anchors(path, text)
    _reject_duplicate_top_keys(path, text)
    import yaml  # lazy: see _reject_anchors

    try:
        data = yaml.safe_load(text)
    except (yaml.YAMLError, RecursionError) as exc:
        raise ManifestContractError(f"{path} is not valid YAML") from exc
    if not isinstance(data, dict):
        raise ManifestContractError(f"{path} must contain a YAML mapping")
    _reject_unknown_top_keys(path, data)
    return data


# ---------------------------------------------------------------------------
# Pinned versions (design §4.3 / §6)
# ---------------------------------------------------------------------------

def read_versions(manifest: dict[str, Any]) -> dict[str, str]:
    """Validate and return the pinned versions from ``x-versions``.

    The contract: exact keys ``apm``/``opencode``/``uv``, each a strictly
    formed pinned scalar (see _VERSION_SCALAR_RE). Anything else fails closed.
    """
    if not isinstance(manifest, dict):
        raise ManifestContractError("manifest must be a YAML mapping")
    section = manifest.get("x-versions")
    if not isinstance(section, dict):
        raise ManifestContractError("x-versions must be a mapping of pinned versions")
    unexpected = set(section) - set(VERSION_KEYS)
    if unexpected:
        raise ManifestContractError(f"x-versions has unexpected key(s) {sorted(unexpected)}")
    missing = [key for key in VERSION_KEYS if key not in section]
    if missing:
        raise ManifestContractError(f"x-versions lacks required key(s) {missing}")
    versions: dict[str, str] = {}
    for key in VERSION_KEYS:
        value = section[key]
        if not isinstance(value, str) or not _VERSION_SCALAR_RE.fullmatch(value):
            raise ManifestContractError(f"x-versions.{key} is not a pinned version scalar")
        versions[key] = value
    return versions


# ---------------------------------------------------------------------------
# PyYAML-free bootstrap reader (design §6)
# ---------------------------------------------------------------------------

# Accepted bootstrap form is a fixed scalar block:
#   x-versions:
#     apm: "0.39.1"
#     opencode: "2.4.2"
#     uv: "0.11.19"
# Nothing else inside the block: no flow style, no anchors/aliases, no
# trailing comments, no extra keys, no other indentation. Blank lines and
# full-line comments between entries are tolerated only outside the block.
_XVERSIONS_HEADER_RE = re.compile(r"^x-versions:$")
_XVERSIONS_ENTRY_RE = re.compile(r'^(  [a-z][a-z0-9]+): "([^"]*)"$')
_BLOCK_COMMENT_RE = re.compile(r"^(#|\s*$)")


def _bootstrap_versions(path: Path) -> dict[str, str]:
    """Parse the version block with the standard library only.

    Fail closed on duplicate blocks, duplicate keys, anchors, aliases, flow
    style, unexpected keys, or unpinned values. This reader deliberately does
    NOT validate the rest of the manifest; the full strict load runs once the
    project venv (with PyYAML) exists.
    """
    text = _read_text(path)
    lines = text.splitlines()

    headers = [
        index for index, line in enumerate(lines)
        if _XVERSIONS_HEADER_RE.match(line)
    ]
    if len(headers) != 1:
        raise ManifestContractError(
            f"{path} must declare exactly one x-versions block "
            f"(found {len(headers)})"
        )
    header = headers[0]

    versions: dict[str, str] = {}
    for line_number, line in enumerate(lines[header + 1:], start=header + 2):
        if _BLOCK_COMMENT_RE.match(line):
            continue
        if line.startswith(" "):
            entry = _XVERSIONS_ENTRY_RE.match(line)
            if entry is None:
                raise ManifestContractError(
                    f"{path} x-versions is not in the fixed bootstrap form "
                    f"(line {line_number})"
                )
            key, value = entry.group(1).strip(), entry.group(2)
            if key not in VERSION_KEYS or key in versions:
                raise ManifestContractError(
                    f"{path} x-versions has unexpected or duplicate key "
                    f"'{key}' (line {line_number})"
                )
            if not _VERSION_SCALAR_RE.fullmatch(value):
                raise ManifestContractError(
                    f"{path} x-versions.{key} is not a pinned version "
                    f"scalar (line {line_number})"
                )
            versions[key] = value
            continue
        # Unindented, non-empty, non-comment line: the block has ended.
        break

    missing = [key for key in VERSION_KEYS if key not in versions]
    if missing:
        raise ManifestContractError(
            f"{path} x-versions lacks required key(s) {missing}"
        )
    return versions


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _fail(message: str) -> NoReturn:
    print(f"generate-config: {message}", file=sys.stderr)
    raise SystemExit(EXIT_CONTRACT)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="generate-config",
        description="Strict apm.yml loader and pinned-version CLI (read-only).",
    )
    parser.add_argument(
        "--manifest", type=Path, default=DEFAULT_MANIFEST,
        help="SSOT manifest path (default: <repo>/apm.yml)",
    )
    commands = parser.add_mutually_exclusive_group(required=True)
    commands.add_argument(
        "--versions", action="store_true",
        help="print pinned versions as JSON to stdout",
    )
    commands.add_argument(
        "--bootstrap-version", metavar="NAME",
        help="print one pinned version with the standard library only",
    )
    args = parser.parse_args(argv)

    if args.bootstrap_version is not None:
        if args.bootstrap_version != "uv":
            _fail(f"unsupported bootstrap target: {args.bootstrap_version}")
        try:
            versions = _bootstrap_versions(args.manifest)
        except ManifestContractError as exc:
            _fail(str(exc))
        print(versions["uv"])
        return EXIT_OK

    try:
        versions = read_versions(load_manifest(args.manifest))
    except ManifestContractError as exc:
        _fail(str(exc))
    print(json.dumps(versions, sort_keys=True, separators=(", ", ": ")))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
