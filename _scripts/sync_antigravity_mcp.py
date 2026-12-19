#!/usr/bin/env python3
"""Regenerate the Antigravity MCP config via a frozen APM stage replay.

V3-R2-F002: the Antigravity MCP configuration must be produced by the apm.yml
SSOT without touching the committed lock. Reproducing a locked state with
``--frozen`` fails closed unless APM has recorded the target's ownership in
that lock, and a frozen replay never rewrites the lock, so the flow is:

1. stage the SSOT manifest, the committed lock, and the repo ignore contract
   verbatim into an isolated directory beside ``.tmp`` (the stage replays the
   repo gitignore through a bare git worktree, following the Host V2 stage
   contract), with ``apm_modules`` visible to the replay;
2. run ``apm install --frozen --only mcp --target antigravity --root STAGE``
   and require success, a byte-identical staged lock, and a regular staged
   artifact;
3. deploy only that verified artifact to the repository's
   ``.agents/mcp_config.json``, atomically, refusing foreign symlinks.

Never install dependencies here: the locked SSOT replay is the only writer,
and ``apm.lock.yaml`` stays untouched by construction.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import NoReturn

from apm_runtime import isolated_apm_env

REPO_DEFAULT = Path(__file__).resolve().parents[1]
MANIFEST = "apm.yml"
LOCK = "apm.lock.yaml"
IGNORE = ".gitignore"
MODULES = "apm_modules"
STAGE_PREFIX = ".antigravity-mcp-stage-"
# Version token used for the raw pin comparison, including prerelease and
# build metadata.
_SEMVER_TOKEN = (
    r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
    r"(?:-(?:0|[1-9][0-9]*|[0-9A-Za-z-]*[A-Za-z-][0-9A-Za-z-]*)"
    r"(?:\.(?:0|[1-9][0-9]*|[0-9A-Za-z-]*[A-Za-z-][0-9A-Za-z-]*))*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
)
_VERSION_TOKEN = re.compile(
    rf"(?<![\w.+-])({_SEMVER_TOKEN})(?![\w.+-])")
_PIN_TOKEN = re.compile(_SEMVER_TOKEN)


def stop(message: str) -> NoReturn:
    print(f"ANTIGRAVITY_MCP_SYNC_STOP: {message}", file=sys.stderr, flush=True)
    raise SystemExit(1)


def _repo() -> Path:
    """The APM root (SSOT, committed lock, installed modules).

    A-1: ANTIGRAVITY_APM_ROOT — the root the explicit antigravity compile
    uses — is honored here so the MCP replay and the compile share one root;
    ANTIGRAVITY_MCP_REPO (the offline test harness seam) keeps precedence,
    and the script-parent default only applies without any override."""
    override = (os.environ.get("ANTIGRAVITY_MCP_REPO", "")
                or os.environ.get("ANTIGRAVITY_APM_ROOT", ""))
    repo = Path(override) if override else REPO_DEFAULT
    if not repo.is_absolute() or not repo.is_dir():
        stop("the APM root override (ANTIGRAVITY_MCP_REPO / "
             "ANTIGRAVITY_APM_ROOT) must be an existing absolute directory")
    return repo


def _apm() -> list[str]:
    """A-1: the APM invocation for the replay — the same one the compile
    resolves: $APM_COMMAND (shlex-split, may carry arguments) wins, then the
    Host V2 harness override $HOST_V2_APM_BIN, then plain ``apm``."""
    explicit = os.environ.get("APM_COMMAND", "").strip()
    if explicit:
        try:
            return shlex.split(explicit)
        except ValueError as exc:
            stop(f"APM_COMMAND must be a shlex-parsable command string: {exc}")
    host = os.environ.get("HOST_V2_APM_BIN", "")
    return [host] if host else ["apm"]


def _manifest_pin(repo: Path) -> str:
    """Read and validate the required ``x-versions.apm`` SSOT pin."""
    try:
        text = (repo / MANIFEST).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        stop(f"the APM SSOT is not readable as text: {exc}")
    blocks = list(re.finditer(
        r"^(?:x-versions|['\"]x-versions['\"]):[ \t]*(?:#.*)?\n"
        r"((?:[ \t]+[^\n]*(?:\n|$))*)", text, re.MULTILINE))
    if len(blocks) != 1:
        stop("the APM SSOT must declare exactly one x-versions pin block")
    block_text = blocks[0].group(1)
    mapping_lines = [
        line for line in block_text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if not mapping_lines:
        stop("the APM SSOT must declare exactly one x-versions.apm pin")
    entry_indent = min(
        len(line) - len(line.lstrip(" \t")) for line in mapping_lines)
    entries = [
        entry for entry in re.finditer(
        r"^([ \t]+)(?:apm|['\"]apm['\"]):[ \t]*"
        r"(?:(['\"])(.*?)\2|([^#\s][^#]*?))[ \t]*(?:#.*)?$",
        block_text, re.MULTILINE)
        if len(entry.group(1)) == entry_indent
    ]
    if len(entries) != 1:
        stop("the APM SSOT must declare exactly one x-versions.apm pin")
    entry = entries[0]
    value = entry.group(3) if entry.group(3) is not None else entry.group(4)
    if value is None or _PIN_TOKEN.fullmatch(value.strip()) is None:
        stop("the APM SSOT must declare a valid x-versions.apm pin")
    return value.strip()


def _verify_apm_version(repo: Path, apm: list[str]) -> None:
    """A-1: inline pin verification — the executed APM must match the SSOT's
    x-versions.apm pin (raw string compare) before any staging or replay,
    stopping fail-closed on mismatch."""
    pin = _manifest_pin(repo)
    result = subprocess.run([*apm, "--version"], cwd=repo, text=True,
                            capture_output=True, check=False)
    if result.returncode != 0:
        print(result.stderr, file=sys.stderr, end="", flush=True)
        stop(f"the APM version probe failed (exit={result.returncode}); "
             "refusing to replay without a verifiable APM version")
    token = _VERSION_TOKEN.search(result.stdout)
    executed = token.group(1) if token else None
    if executed != pin:
        stop(f"the APM version in use ({executed or 'not detected'}) does not "
             f"match the SSOT x-versions pin ({pin}); install the pinned "
             "version before regenerating the Antigravity MCP config")


def _regular_file(path: Path, label: str) -> None:
    if path.is_symlink() or not path.is_file():
        stop(f"{label} must be a regular file: {path}")
    if path.stat().st_size > 2 * 1024 * 1024:
        stop(f"{label} must be no larger than 2 MiB: {path}")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _stage(repo: Path) -> Path:
    manifest = repo / MANIFEST
    lock = repo / LOCK
    ignore = repo / IGNORE
    modules = repo / MODULES
    _regular_file(manifest, "the APM SSOT")
    _regular_file(lock, "the committed APM lock")
    _regular_file(ignore, "the repo ignore contract")
    if modules.is_symlink() or not modules.is_dir():
        stop(f"missing {MODULES}; run the APM dependency install once "
             "(the locked replay reads the package manifests) ")
    parent = repo / ".tmp"
    parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=STAGE_PREFIX, dir=parent))
    # E-3/M-21: from this point the stage directory must never leak: every
    # staging failure (copy, git init, symlink) removes it before raising.
    try:
        (stage / ".agents").mkdir()
        shutil.copyfile(manifest, stage / MANIFEST)
        shutil.copyfile(lock, stage / LOCK)
        shutil.copyfile(ignore, stage / IGNORE)
        # APM validates locked deployed files with `git check-ignore` against the
        # deploy root: a bare worktree beside the staged files replays the repo
        # ignore contract (the same scaffolding the Host V2 stage uses).
        subprocess.run(["git", "init", "-q"], cwd=stage, check=True)
        os.symlink(modules.resolve(), stage / MODULES)
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    return stage


def _deploy(repo: Path, source: Path) -> None:
    parent = repo / ".agents"
    if parent.is_symlink():
        stop(f"the deploy directory must not be a symlink: {parent}")
    parent.mkdir(parents=True, exist_ok=True)
    if parent.is_symlink() or not parent.is_dir():
        stop(f"the deploy directory must be a regular directory: {parent}")

    destination = parent / "mcp_config.json"
    try:
        destination_mode = destination.lstat().st_mode
    except FileNotFoundError:
        destination_mode = None
    if destination_mode is not None and not stat.S_ISREG(destination_mode):
        stop(f"the deploy path must be a regular file, not a symlink: "
             f"{destination}")

    if source.is_symlink() or not source.is_file():
        stop(f"the verified artifact must be a regular file: {source}")
    data = source.read_bytes()
    fd, temporary_name = tempfile.mkstemp(
        prefix=".mcp_config.json.tmp-", dir=parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(temporary, destination)
    finally:
        if os.path.lexists(temporary):
            temporary.unlink()


def _sync_locked(repo: Path) -> int:
    apm = _apm()
    # A-1: the pin check runs before any staging so a wrong-version APM can
    # neither replay nor deploy.
    _verify_apm_version(repo, apm)
    stage = _stage(repo)
    lock_bytes = (repo / LOCK).read_bytes()
    try:
        command = [*apm, "install", "--frozen", "--only", "mcp",
                   "--target", "antigravity", "--root", str(stage)]
        lock_fd = int(os.environ["DOTFILES_V3_LOCK_FD"])
        with isolated_apm_env() as environment:
            result = subprocess.run(command, cwd=stage, text=True,
                                    capture_output=True, check=False,
                                    pass_fds=(lock_fd,), env=environment)
        if result.stdout:
            sys.stdout.write(result.stdout)
        # APM 0.40 may omit environment-dependent servers on success.
        # Preserve upstream diagnostics even when the replay exits zero.
        if result.stderr:
            print(result.stderr, file=sys.stderr, end="", flush=True)
        if result.returncode != 0:
            stop(f"the frozen MCP replay failed (exit={result.returncode}); "
                 "nothing was deployed; record the SSOT ownership once with a "
                 "non-frozen APM install, then commit apm.lock.yaml")
        staged_lock = (stage / LOCK).read_bytes()
        if staged_lock != lock_bytes:
            stop("the frozen replay rewrote the staged lock; refusing deploy")
        artifact = stage / ".agents" / "mcp_config.json"
        if artifact.is_symlink() or not artifact.is_file():
            stop("the frozen replay produced no regular MCP config artifact")
        try:
            parsed = json.loads(artifact.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            stop(f"the staged MCP config is not valid JSON: {exc}")
        if not isinstance(parsed, dict) or not isinstance(
                parsed.get("mcpServers"), dict):
            stop("the staged MCP config does not carry an mcpServers mapping")
        _deploy(repo, artifact)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    servers = len(parsed.get("mcpServers", {}))
    if servers == 0:
        print("SYNCED: the replay produced no eligible MCP servers (empty mcpServers "
              "deployed); apm.lock.yaml unchanged", flush=True)
    else:
        print(f"SYNCED: Antigravity MCP config regenerated ({servers} servers) "
              "by the frozen stage replay; apm.lock.yaml unchanged", flush=True)
    return 0


def main() -> int:
    from profile_legacy_guard import legacy_writer_lock

    repo = _repo()
    guarded = legacy_writer_lock(repo, Path.home())
    try:
        guarded.__enter__()
    except (RuntimeError, OSError, ValueError) as exc:
        stop(str(exc))
    try:
        return _sync_locked(repo)
    finally:
        guarded.__exit__(None, None, None)


if __name__ == "__main__":
    sys.exit(main())
