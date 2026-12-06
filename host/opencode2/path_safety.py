#!/usr/bin/env python3
"""Validate Host V2 path roots before configuration or runtime operations."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys


VERSION = "2.4.2"
PRIVATE_ROOTS = (
    ".config/opencode-v2",
    ".local/share/opencode-v2",
    ".local/share/opencode-v2/apm-host-snapshots",
    ".cache/opencode-v2",
    ".local/state/opencode-v2",
    f".local/opt/opencode-v2-{VERSION}",
)
V1_ROOTS = (
    ".config/opencode",
    ".local/share/opencode",
    ".cache/opencode",
    ".local/state/opencode",
    ".local/opt/opencode",
)
PRIVATE_CONFIG_DIR = ".config/opencode-v2/opencode"
PRIVATE_DATA_DIR = ".local/share/opencode-v2/opencode"
APM_SNAPSHOT_DIR = ".local/share/opencode-v2/apm-host-snapshots"
PRIVATE_CACHE_DIR = ".cache/opencode-v2/opencode"
PRIVATE_STATE_DIR = ".local/state/opencode-v2/opencode"
PRIVATE_DIRECTORIES = (
    PRIVATE_CONFIG_DIR,
    PRIVATE_DATA_DIR,
    APM_SNAPSHOT_DIR,
    PRIVATE_CACHE_DIR,
    ".cache/opencode-v2/npm",
    PRIVATE_STATE_DIR,
)
PRIVATE_FILES = (
    f"{PRIVATE_CONFIG_DIR}/opencode.json",
    f"{PRIVATE_CONFIG_DIR}/model-host-sync-state.json",
    f"{PRIVATE_CONFIG_DIR}/apm-host-sync-state.json",
)


def fail(message: str) -> None:
    raise RuntimeError(message)


def absolute_home(home: Path) -> Path:
    if not home.is_absolute() or home.is_symlink() or not home.is_dir():
        fail("HOME must be an existing, non-symlink absolute directory")
    return home.absolute()


def check_chain(home: Path, relative: str, *, leaf_may_be_symlink: bool = False) -> Path:
    """Reject symlinked ancestors, including dangling links, below HOME."""
    root = absolute_home(home)
    current = root
    parts = Path(relative).parts
    for index, part in enumerate(parts):
        current = current / part
        is_leaf = index == len(parts) - 1
        if current.is_symlink() and not (is_leaf and leaf_may_be_symlink):
            fail(f"Host V2 path contains a symlink: {current}")
        if current.exists() and not is_leaf and not current.is_dir():
            fail(f"Host V2 path ancestor is not a directory: {current}")
    return current


def overlaps(left: Path, right: Path) -> bool:
    return left == right or left in right.parents or right in left.parents


def _validate_private_roots(root: Path) -> None:
    private = [check_chain(root, item) for item in PRIVATE_ROOTS]
    for path in private:
        if path.exists() and not path.is_dir():
            fail(f"Host V2 private root is not a directory: {path}")
        if path.resolve(strict=False) != path:
            fail(f"Host V2 private root resolves outside its dedicated path: {path}")

    v1 = [(root / item).resolve(strict=False) for item in V1_ROOTS]
    for private_path in private:
        resolved_private = private_path.resolve(strict=False)
        if any(overlaps(resolved_private, v1_path) for v1_path in v1):
            fail(f"Host V2 private root overlaps an OpenCode V1 path: {private_path}")


def _validate_private_directories(root: Path) -> None:
    for relative in PRIVATE_DIRECTORIES:
        directory = check_chain(root, relative)
        if directory.exists() and not directory.is_dir():
            fail(f"Host V2 private path is not a directory: {directory}")


def _validate_private_files(root: Path) -> None:
    for relative in PRIVATE_FILES:
        path = check_chain(root, relative)
        if path.is_symlink() or (path.exists() and not path.is_file()):
            fail(f"Host V2 configuration file is unsafe: {path}")


def _validate_launcher_destinations(root: Path) -> None:
    standard = check_chain(root, ".local/bin/opencode")
    if standard.is_symlink():
        fail(f"Host V2 launcher destination is a symlink: {standard}")
    if standard.exists() and not standard.is_file():
        fail(f"Host V2 launcher destination is not a regular file: {standard}")
    launcher = check_chain(root, ".local/bin/opencode2")
    if launcher.is_symlink():
        fail(f"Host V2 launcher destination is a symlink: {launcher}")
    if launcher.exists() and not launcher.is_file():
        fail(f"Host V2 launcher destination is not a regular file: {launcher}")
    helper = root / ".local/bin/opencode2-path-safety.py"
    if helper.is_symlink() or (helper.exists() and not helper.is_file()):
        fail(f"Host V2 launcher helper destination is unsafe: {helper}")


def _validate_legacy_prefixes(root: Path) -> None:
    """Reject redirected (symlinked) opencode-v2-* private prefixes."""
    opt = root / ".local" / "opt"
    if not opt.is_dir():
        return
    for prefix in sorted(opt.glob("opencode-v2-*")):
        if prefix.is_symlink():
            fail(f"Host V2 private prefix is a symlink: {prefix}")
        if prefix.exists() and not prefix.is_dir():
            fail(f"Host V2 private prefix is not a directory: {prefix}")


def validate_host_paths(home: Path) -> None:
    """Validate all dedicated roots and reject overlap with OpenCode V1."""
    root = absolute_home(home)
    _validate_private_roots(root)
    _validate_private_directories(root)
    _validate_private_files(root)
    _validate_launcher_destinations(root)
    _validate_legacy_prefixes(root)


def validate_cli(home: Path) -> Path:
    """Allow npm's executable symlink only when it resolves inside the V2 prefix."""
    validate_host_paths(home)
    root = absolute_home(home)
    prefix = root / f".local/opt/opencode-v2-{VERSION}"
    cli = prefix / "node_modules/.bin/opencode"
    check_chain(root, f".local/opt/opencode-v2-{VERSION}/node_modules/.bin")
    if cli.is_symlink():
        target = cli.resolve(strict=False)
        if not cli.exists() or target != cli.resolve(strict=True):
            fail("Host V2 npm executable is a dangling symlink")
        if target != prefix and prefix not in target.parents:
            fail("Host V2 npm executable resolves outside its private prefix")
    if not cli.is_file() or not os.access(cli, os.X_OK):
        fail("Host V2 executable is missing or not executable")
    return cli


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--check-cli", action="store_true")
    args = parser.parse_args(argv)
    if args.check_cli:
        validate_cli(args.home)
    else:
        validate_host_paths(args.home)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError) as exc:
        print(f"HOST_V2_PATH_STOP: {exc}", file=sys.stderr)
        sys.exit(1)
