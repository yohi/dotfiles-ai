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
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_DEFAULT = Path(__file__).resolve().parents[1]
MANIFEST = "apm.yml"
LOCK = "apm.lock.yaml"
IGNORE = ".gitignore"
MODULES = "apm_modules"
STAGE_PREFIX = ".antigravity-mcp-stage-"


def stop(message: str):
    print(f"ANTIGRAVITY_MCP_SYNC_STOP: {message}", file=sys.stderr, flush=True)
    raise SystemExit(1)


def _repo() -> Path:
    """The repository root, overridable for offline contract tests."""
    override = os.environ.get("ANTIGRAVITY_MCP_REPO", "")
    repo = Path(override) if override else REPO_DEFAULT
    if not repo.is_absolute() or not repo.is_dir():
        stop("ANTIGRAVITY_MCP_REPO must be an existing absolute directory")
    return repo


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
    (stage / ".agents").mkdir()
    shutil.copyfile(manifest, stage / MANIFEST)
    shutil.copyfile(lock, stage / LOCK)
    shutil.copyfile(ignore, stage / IGNORE)
    # APM validates locked deployed files with `git check-ignore` against the
    # deploy root: a bare worktree beside the staged files replays the repo
    # ignore contract (the same scaffolding the Host V2 stage uses).
    subprocess.run(["git", "init", "-q"], cwd=stage, check=True)
    os.symlink(modules.resolve(), stage / MODULES)
    return stage


def _deploy(repo: Path, source: Path) -> None:
    parent = repo / ".agents"
    parent.mkdir(parents=True, exist_ok=True)
    destination = parent / "mcp_config.json"
    if destination.is_symlink():
        stop(f"the deploy path must be a regular file, not a symlink: "
             f"{destination}")
    data = source.read_bytes()
    temporary = destination.parent / f".mcp_config.json.tmp-{os.getpid()}"
    try:
        with open(temporary, "wb") as handle:
            handle.write(data)
        os.chmod(temporary, 0o644)
        os.replace(temporary, destination)
    finally:
        if temporary.exists():
            temporary.unlink()


def main() -> int:
    repo = _repo()
    apm = os.environ.get("HOST_V2_APM_BIN", "apm")
    stage = _stage(repo)
    lock_bytes = (repo / LOCK).read_bytes()
    try:
        command = [apm, "install", "--frozen", "--only", "mcp",
                   "--target", "antigravity", "--root", str(stage)]
        result = subprocess.run(command, cwd=stage, text=True,
                                capture_output=True, check=False)
        if result.stdout:
            sys.stdout.write(result.stdout)
        if result.returncode != 0:
            print(result.stderr, file=sys.stderr, end="", flush=True)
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
        print("SYNCED: the SSOT declares no MCP servers (empty mcpServers "
              "deployed); apm.lock.yaml unchanged", flush=True)
    else:
        print(f"SYNCED: Antigravity MCP config regenerated ({servers} servers) "
              "by the frozen stage replay; apm.lock.yaml unchanged", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
