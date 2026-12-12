"""Explicit runtime profile transaction through the existing Host writer.

All configured MCP clients are prepared in isolation and published before
the Host receipt becomes active. Legacy writers cannot overwrite the profile.
"""
from __future__ import annotations

import json
import os
import re
import runpy
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from profile_process import run_bounded_streaming
from profile_resolver import ProfileError, project_mcp, resolve_profile, select_profile
from profile_stage import MAX_LOCK, lock_inventory, read_profile_value, read_regular, run
from v3_apply_lock import apply_lock

ROOT = Path(__file__).resolve().parents[1]
HOST = ROOT / "host/opencode2"
PATH_HELPER = "path_safety.py"
SYNC_PROGRESS_LABEL = "profile sync: shared project and configured clients"
HOST_SYNC_TIMEOUT = 60 * 60
# Forwarding rule: only fixed progress events cross the subprocess boundary.
# Raw stdout/stderr, MCP declarations and secret-like values are never emitted.
_PROGRESS_EVENT = re.compile(
    r"PROFILE_PROGRESS: [A-Za-z0-9,_: -]+ (?:START|PASS|FAIL)(?: \(\d+\.\d+s\))?\Z")
# Allowlisted host failure phrases mapped to stable categories; anything else
# stays an unclassified category so raw child text can never surface.
_SYNC_FAILURE_REASONS = (
    ("does not match the manifest pin", "APM_VERSION_MISMATCH"),
    ("isolated replay modified the common lock", "COMMON_LOCK_DRIFT"),
    ("replay modified the common lock", "COMMON_LOCK_DRIFT"),
    ("sync recovery step failed", "SYNC_RECOVERY_FAILURE"),
)
_SYNC_FAILURE_RECOVERY = (
    "the runtime profile remains pending; fix the cause, verify the receipt is still "
    "pending, and rerun make sync"
)
if str(HOST) not in sys.path:
    sys.path.insert(0, str(HOST))
from path_safety import (  # noqa: E402
    RUNTIME_PROFILE_RECEIPT,
    ProfileQuiescenceError,
    check_chain,
    config_directory,
    read_runtime_profile,
    require_profile_quiescence,
    require_runtime_profile,
    runtime_config_hashes,
    validate_host_paths,
)


def require_writer_profile(home: Path, requested: str | None) -> None:
    """Called by both canonical Host writers before any live configuration write."""
    receipt = read_runtime_profile(home)
    if requested is None:
        if receipt is not None or "DOTFILES_AI_PROFILE" in os.environ:
            raise ProfileError("legacy Host apply refused; use explicit profile sync")
        # A declared .env profile also opts out of the legacy path.
        if read_profile_value(ROOT) is not None:
            raise ProfileError("legacy Host apply refused; use explicit profile sync")
        return
    if receipt != {"profile": requested, "status": "pending"}:
        raise ProfileError("profile writer requires a matching pending receipt")
    if select_profile(os.environ, read_profile_value(ROOT)) != requested:
        raise ProfileError("profile selection changed before writer")
    require_profile_quiescence(home)


def prepare_host_projection(
    manifest_path: Path, stage: Path, manifest: dict, name: str,
    servers: dict, render: Callable[[dict, str], dict],
) -> tuple[dict, dict]:
    """Preserve the raw snapshot and existing ownership inventory."""
    profile = resolve_profile(manifest, name)
    common = read_regular(manifest_path.parent, Path("apm.lock.yaml"), MAX_LOCK)
    if read_regular(stage, Path("apm.lock.yaml"), MAX_LOCK) != common:
        raise ProfileError("profile Host stage lock mismatch")
    lock = yaml.safe_load(common)
    if not isinstance(lock, dict):
        raise ProfileError("invalid profile Host lock")
    inventory = lock_inventory(lock, manifest)["opencode"]
    projected = project_mcp(servers, profile, inventory, native_disabled=True, target="opencode")
    return render(manifest, name), projected


def _write_receipt(home: Path, value: dict) -> None:
    path = check_chain(home, RUNTIME_PROFILE_RECEIPT)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Validate any existing receipt before replacing it.
    read_runtime_profile(home)
    fd, tmp = tempfile.mkstemp(prefix=".runtime-profile-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)


def _require_guarded_install(home: Path) -> None:
    """Do not publish a receipt that an old managed launcher would ignore."""
    for name, template in (
        ("opencode", "opencode2"), ("opencode2", "opencode2"),
        (PATH_HELPER, PATH_HELPER), ("opencode2-path-safety.py", PATH_HELPER),
    ):
        installed = check_chain(home, f".local/bin/{name}")
        if (not installed.is_file()
                or installed.read_bytes() != (HOST / template).read_bytes()):
            raise ProfileError("install the current guarded launchers with make update-opencode first")
        if name in {"opencode", "opencode2"} and not os.access(installed, os.X_OK):
            raise ProfileError("guarded launcher is not executable")


def _require_user_overlay(home: Path) -> None:
    import json5

    directory = config_directory(home)
    if directory != ROOT / "opencode":
        raise ProfileError("run make setup-opencode to link this checkout first")
    raw = read_regular(directory, Path("opencode.jsonc"), 2 * 1024 * 1024)
    overlay = json5.loads(raw.decode("utf-8"))
    if not isinstance(overlay, dict) or set(overlay) & {
        "model", "providers", "provider", "policies", "mcp", "plugins", "plugin",
        "enabled_providers", "disabled_providers",
    }:
        raise ProfileError("user overlay contains profile-owned settings")


def _make(home: Path, *targets: str) -> None:
    descriptor = int(os.environ["DOTFILES_V3_LOCK_FD"])
    result = subprocess.run(
        ["make", "--no-print-directory", *targets], cwd=ROOT,
        env={**os.environ, "HOME": str(home)}, pass_fds=(descriptor,),
        capture_output=True, check=False,
    )
    if result.returncode:
        raise ProfileError("non-MCP setup/link step failed: " + targets[0])


def _forward_line(line: str) -> None:
    """Forward only well-formed fixed progress events to the parent stream."""
    if _PROGRESS_EVENT.fullmatch(line):
        print(line, file=sys.stderr, flush=True)


def _forward_progress(raw: str) -> None:
    for line in raw.splitlines():
        _forward_line(line)


def _sync_failure_reason(raw: str, returncode: int, timed_out: bool) -> str:
    """Map a host sync failure to a fixed category; never raw child text."""
    if timed_out:
        return "APM_TIMEOUT"
    if returncode < 0:
        return "APM_SIGNAL"
    for phrase, reason in _SYNC_FAILURE_REASONS:
        if phrase in raw:
            return reason
    match = re.search(r"\breason=([A-Z][A-Z0-9_]+)\b", raw)
    if match:
        return match.group(1)
    return "UNCLASSIFIED_HOST_FAILURE"


def _run_sync_child(name: str) -> None:
    """Run the Host sync child with filtered progress and a bounded lifetime."""
    from profile_clients import progress

    started = time.monotonic()
    progress(SYNC_PROGRESS_LABEL, "START")
    descriptor = int(os.environ["DOTFILES_V3_LOCK_FD"])
    child_env = {**os.environ, "DOTFILES_AI_PROFILE": name}
    result = run_bounded_streaming(
        [sys.executable, "-B", str(HOST / "sync_apm.py"), "--apply",
         "--runtime-profile", name],
        cwd=ROOT, env=child_env, pass_fds=(descriptor,),
        timeout=HOST_SYNC_TIMEOUT, on_line=_forward_line,
    )
    elapsed = time.monotonic() - started
    if result.returncode != 0:
        progress(SYNC_PROGRESS_LABEL, "FAIL", elapsed)
        reason = _sync_failure_reason(
            _as_text(result.stderr), result.returncode, result.timed_out)
        raise ProfileError(
            f"{SYNC_PROGRESS_LABEL}: host sync failed (exit={result.returncode}, "
            f"reason={reason}); {_SYNC_FAILURE_RECOVERY}")
    progress(SYNC_PROGRESS_LABEL, "PASS", elapsed)


def _as_text(stream: str | bytes) -> str:
    if isinstance(stream, bytes):
        return stream.decode("utf-8", errors="replace")
    return stream


def apply_profile(home: Path) -> dict[str, Any]:
    """Explicit guarded multi-client transaction. Failure leaves pending."""
    from profile_clients import configured_targets, verify_clients

    planned = run(ROOT, None, None)
    name = planned["profile"]
    validate_host_paths(home)
    with apply_lock(home):
        _require_guarded_install(home)
        require_profile_quiescence(home)
        runpy.run_path(str(ROOT / "_scripts/sync_apm_all.py"))["protect_tracked_generated"]()
        # All local profile preflight is complete; no native launch may now
        # pass until the existing writer and all of its post-apply steps finish.
        _write_receipt(home, {"profile": name, "status": "pending"})
        _make(home, "setup-opencode")
        _require_user_overlay(home)
        _run_sync_child(name)
        if run(ROOT, None, None) != planned:
            raise ProfileError("profile or lock changed; runtime profile remains pending")
        _make(home, "setup-skillport")
        _make(home, "sync-codex")
        targets = configured_targets(home)
        if "claude" in targets:
            _make(home, "sync-claude", "setup-claude-links")
        if "antigravity" in targets:
            _make(home, "setup-antigravity")
        _make(home, "link-agent-commands", "AGENT_TARGETS=" + " ".join(["opencode", *targets]))
        _make(home, "sync-agents-rules")
        counts = verify_clients(home, name)
        if run(ROOT, None, None) != planned:
            raise ProfileError("profile or lock changed during final publication")
        _require_user_overlay(home)
        require_profile_quiescence(home)
        value = {"profile": name, "status": "active", **runtime_config_hashes(home)}
        _write_receipt(home, value)
        require_runtime_profile(home)
    return {**planned, "status": "PROFILE_APPLIED", "deployed": True,
            "client_mcp_counts": counts, "claude_user_scope": ("APPLIED" if "claude" in counts else "NOT_CONFIGURED")}


def main() -> int:
    try:
        if sys.argv[1:] == ["--mode"]:
            contract = runpy.run_path(str(ROOT / "_scripts/generate-config.py"))
            manifest = contract["load_manifest"](ROOT / "apm.yml")
            if "x-runtime-profiles" in manifest:
                print("profile")
            else:
                require_writer_profile(Path.home(), None)
                print("legacy")
            return 0
        if sys.argv[1:]:
            print("usage: profile_deploy.py [--mode]", file=sys.stderr)
            return 2
        report = apply_profile(Path.home())
    except (ProfileError, ProfileQuiescenceError) as exc:
        print(f"PROFILE_SYNC_STOP: {exc}", file=sys.stderr)
        return 1
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, yaml.YAMLError):
        print("PROFILE_SYNC_STOP: preflight or deployment failed; inspect the receipt "
              "and rerun explicit sync after resolving the cause", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
