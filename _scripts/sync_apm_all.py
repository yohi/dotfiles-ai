#!/usr/bin/env python3
"""Explicit one-command apm.yml sync for installed, enabled host environments.

No startup hook, git pull, CLI upgrade, credential import, or Sandbox mutation.
The entire plan is checked before applying; a failed step stops subsequent steps.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
import os
import shlex
import shutil
import subprocess
import sys

import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "_scripts"))
from v3_apply_lock import apply_lock  # noqa: E402

SUPPORTED_TARGETS = frozenset({"opencode", "codex", "claude", "gemini", "antigravity"})
# E-1/M-07: opencode/opencode.jsonc is an owner-edited tracked user asset with
# no generator left in the repo, so it is deliberately absent from here: its
# edits must not trip the tracked-generated protection.
GENERATED_FILES = (
    "opencode.json", "codex/config.toml",
    "gemini/settings.json", "apm.lock.yaml",
)
TARGET_NOT_ENABLED = "not enabled in apm.yml targets"


class SyncStopped(RuntimeError):
    """A prerequisite or one step failed; do not continue other environments."""


@dataclass(frozen=True)
class Step:
    name: str
    command: tuple[str, ...]


def source_targets() -> set[str]:
    source = REPO / "apm.yml"
    if source.is_symlink() or not source.is_file() or source.stat().st_size > 2 * 1024 * 1024:
        raise SyncStopped("missing or unsafe apm.yml (regular file <= 2 MiB required)")
    try:
        data = yaml.safe_load(source.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise SyncStopped(f"cannot parse apm.yml: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("dependencies"), dict):
        raise SyncStopped("apm.yml lacks dependencies")
    deps = data["dependencies"]
    if not isinstance(deps.get("mcp"), list) or not isinstance(deps.get("apm"), list):
        raise SyncStopped("apm.yml lacks APM/MCP dependency lists")
    targets = data.get("targets")
    if (not isinstance(targets, list) or not targets
            or any(not isinstance(t, str) or not t for t in targets)
            or len(set(targets)) != len(targets)):
        raise SyncStopped("apm.yml targets must be a unique, non-empty list")
    unsupported = set(targets) - SUPPORTED_TARGETS
    if unsupported:
        raise SyncStopped(f"unsupported target(s): {sorted(unsupported)}")
    return set(targets)


def paths(home: Path) -> dict[str, Path]:
    return {
        "opencode": home / ".config/opencode-v2/opencode",
        "codex": home / ".codex",
        "host_v2": home / ".config/opencode-v2/opencode/opencode.json",
        "claude": home / ".claude",
        "gemini": home / ".gemini",
        "antigravity": home / ".gemini/antigravity-cli",
        "skillport": home / ".skillport",
    }


def _add_standard_steps(
    targets: set[str],
    state: dict[str, Path],
    home: Path,
    apm: str,
    steps: list[Step],
    skipped: dict[str, str],
    agent_targets: set[str],
    skill_adapters: set[str],
) -> None:
    def mk(target: str, *variables: str) -> tuple[str, ...]:
        return ("make", "--no-print-directory", target, *variables)

    active = targets & {"opencode", "codex"}
    if "codex" in active and state["codex"].is_dir():
        steps.append(Step("codex: seed existing APM configuration", mk("sync-codex-apm-seed")))
    steps.extend((
        Step("APM: install declared standard targets", (apm, "install")),
        Step("APM: compile declared standard targets", (apm, "compile")),
    ))
    if "opencode" in active:
        if state["opencode"].is_dir():
            steps.extend((
                Step("OpenCode V2: link user config", mk("setup-opencode")),
                Step("OpenCode V2: refresh meta prompt", mk("inject-meta-prompt-opencode")),
            ))
            agent_targets.add("opencode")
            skill_adapters.add("opencode")
        else:
            skipped["OpenCode V2"] = "target enabled but no existing profile; not activated"
    else:
        skipped["OpenCode V2"] = TARGET_NOT_ENABLED

    if "codex" in active:
        if state["codex"].is_dir():
            agent_targets.add("codex")
            steps.extend((
                Step("Codex: regenerate MCP from SSOT", mk("sync-codex-mcp")),
                Step("Codex: link generated configuration", mk("sync-codex")),
                Step("Codex: refresh meta prompt", mk("inject-meta-prompt-codex")),
            ))
        else:
            skipped["Codex"] = "target enabled but no existing profile; not installed or activated"
    else:
        skipped["Codex"] = TARGET_NOT_ENABLED


def _add_optional_profile_steps(
    targets: set[str],
    state: dict[str, Path],
    home: Path,
    steps: list[Step],
    skipped: dict[str, str],
    agent_targets: set[str],
    skill_adapters: set[str],
) -> None:
    def mk(target: str, *variables: str) -> tuple[str, ...]:
        return ("make", "--no-print-directory", target, *variables)

    def py(script: str, arg: str) -> tuple[str, ...]:
        return (sys.executable, str(REPO / script), arg)

    if state["claude"].is_dir() or (home / ".claude.json").is_file():
        steps.append(Step("Claude Code: APM user-scope MCP and settings", mk("setup-claude")))
        agent_targets.add("claude")
        skill_adapters.add("claude")
    else:
        skipped["Claude Code"] = "no existing profile; not installed or activated"
    if "gemini" in targets:
        if state["gemini"].is_dir() or shutil.which("gemini"):
            steps.append(Step("Gemini CLI: regenerate MCP configuration", py("_scripts/generate-gemini-codex-mcp.py", "--gemini-only")))
            agent_targets.add("gemini")
        else:
            skipped["Gemini CLI"] = "target enabled but CLI/profile missing; not installed automatically"
    else:
        skipped["Gemini CLI"] = TARGET_NOT_ENABLED
    if state["antigravity"].is_dir():
        steps.append(Step("Antigravity: APM target sync", mk("sync-antigravity")))
    else:
        skipped["Antigravity"] = "no existing profile; not installed or activated"


def build_steps(targets: set[str], home: Path, apm: str = "apm") -> tuple[list[Step], dict[str, str]]:
    def mk(target: str, *variables: str) -> tuple[str, ...]:
        return ("make", "--no-print-directory", target, *variables)

    def py(script: str, arg: str) -> tuple[str, ...]:
        return (sys.executable, str(REPO / script), arg)

    steps: list[Step] = []
    skipped: dict[str, str] = {}
    active_standard = targets & {"opencode", "codex"}
    state = paths(home)
    agent_targets: set[str] = set()
    skill_adapters: set[str] = set()
    if active_standard:
        _add_standard_steps(
            targets, state, home, apm, steps, skipped, agent_targets, skill_adapters,
        )
    else:
        skipped["OpenCode V2 / Codex"] = "neither target enabled in apm.yml"

    # Existing, configured Claude profiles are synchronized even though they
    # are managed through the separate APM user-scope target, not the root
    # targets list. Never install a new Claude profile implicitly.
    # An already-configured Antigravity profile is a distinct opt-in from
    # adding the root APM default target; respect its existing installation.
    _add_optional_profile_steps(
        targets, state, home, steps, skipped, agent_targets, skill_adapters,
    )

    if active_standard or agent_targets:
        if skill_adapters:
            selected_adapters = " ".join(sorted(skill_adapters))
            steps.append(Step(
                "Skills: native adapters",
                mk("setup-skill-adapters", f"SKILL_ADAPTERS={selected_adapters}"),
            ))
        steps.append(Step("Rules: refresh generated agent instructions", mk("sync-agents-rules")))
        if agent_targets:
            selected_targets = " ".join(sorted(agent_targets))
            steps.append(Step(
                "Commands: update linked agent commands",
                mk("link-agent-commands", f"AGENT_TARGETS={selected_targets}"),
            ))

    if state["host_v2"].is_file() and not state["host_v2"].is_symlink():
        steps.extend((
            Step("Host V2: sync model and providers", py("host/opencode2/sync_models.py", "--apply")),
            Step("Host V2: sync APM/MCP/skills", py("host/opencode2/sync_apm.py", "--apply")),
        ))
    else:
        skipped["Host OpenCode V2"] = "not installed (or unsafe config); never installed automatically"
    skipped["SkillPort"] = "no dedicated APM target; not deployed by bulk sync"
    skipped["OC2 Sandbox live runtime"] = "requires separate Owner approval; live Sandboxes never modified"
    return steps, skipped


def protect_tracked_generated() -> None:
    # Avoid overwriting unsaved edits to generated files; other dirty files,
    # including the SSOT itself, are allowed. Never fetch or reset git state.
    proc = subprocess.run(
        ["git", "diff", "--name-only", "--", *GENERATED_FILES], cwd=REPO,
        text=True, capture_output=True, check=False,
    )
    if proc.returncode != 0:
        raise SyncStopped(f"cannot inspect tracked generated files: {proc.stderr.strip()}")
    if proc.stdout.strip():
        raise SyncStopped(f"generated files have unstaged edits: {proc.stdout.strip()}")
    proc = subprocess.run(
        ["git", "diff", "--cached", "--name-only", "--", *GENERATED_FILES],
        cwd=REPO, text=True, capture_output=True, check=False,
    )
    if proc.returncode != 0 or proc.stdout.strip():
        raise SyncStopped("generated files have staged edits, or staged-state check failed")


def _require_sync_tools(steps: list[Step], apm: str) -> None:
    if any(step.command[0] == "make" for step in steps) and not shutil.which("make"):
        raise SyncStopped("make is required")
    needs_apm = (
        any(step.command[0] == apm for step in steps)
        or any(step.name.startswith("Host V2: sync APM") for step in steps)
    )
    if needs_apm and not shutil.which(apm) and not Path(apm).is_file():
        raise SyncStopped(f"APM executable missing: {apm}; no installation attempted")


def _check_host_v2_steps(steps: list[Step]) -> None:
    if not any(step.name.startswith("Host V2:") for step in steps):
        return
    for item in ("host/opencode2/sync_models.py", "host/opencode2/sync_apm.py"):
        if not (REPO / item).is_file():
            raise SyncStopped(f"Host V2 sync component missing: {item}")
    for item in ("sync_models.py", "sync_apm.py"):
        result = subprocess.run(
            [sys.executable, str(REPO / "host/opencode2" / item), "--check"],
            cwd=REPO, text=True, capture_output=True, check=False,
        )
        if result.returncode != 0:
            raise SyncStopped(f"Host V2 {item} --check rejected: {result.stderr.strip()}")


def _lock_pass_fds() -> tuple[int, ...]:
    """Keep Make's inherited apply-lock descriptor open in child writers."""
    value = os.environ.get("DOTFILES_V3_LOCK_FD")
    if value is None:
        return ()
    try:
        descriptor = int(value)
        os.fstat(descriptor)
    except (OSError, ValueError) as exc:
        raise SyncStopped("invalid inherited apply-lock descriptor") from exc
    return (descriptor,)


def preflight(targets: set[str], steps: list[Step], home: Path, apm: str) -> None:
    if not home.is_absolute() or not home.is_dir() or home.is_symlink():
        raise SyncStopped("HOME must be an existing, non-symlink absolute directory")
    _require_sync_tools(steps, apm)
    if ("opencode" in targets or "codex" in targets) and not (REPO / "Makefile").is_file():
        raise SyncStopped("repository Makefile missing")
    protect_tracked_generated()
    _check_host_v2_steps(steps)


def print_profiles(targets: set[str], home: Path) -> int:
    """Read-only configured-profile judgment for the canonical Make flow.

    It reuses the same SSOT, ownership, and tracked-edit protection checks as
    the bulk-sync planner with zero side effects and prints shell assignments
    that the ``make sync`` chain consumes to deploy approved and configured
    host profiles. Installs nothing, writes nothing, activates nothing that
    is absent.
    """
    if not (REPO / "Makefile").is_file():
        raise SyncStopped("repository Makefile missing")
    protect_tracked_generated()
    state = paths(home)
    agent_targets: set[str] = set()
    deploy_claude = state["claude"].is_dir() or (home / ".claude.json").is_file()
    # Existing, configured Claude profiles are synchronized even though they
    # are managed through the separate APM user-scope target; Antigravity is a
    # distinct opt-in with its existing installation. Nothing is installed
    # implicitly for absent profiles.
    # E-2/M-08: opencode/codex are unconditional approved targets — the same
    # sync provisions their repo-side shared catalogs, so the once-evaluated
    # profile snapshot must not gate them on an existing home directory (the
    # first sync on a fresh HOME would otherwise omit their deployment).
    agent_targets.update(
        target for target in ("opencode", "codex") if target in targets
    )
    agent_targets.update(
        target for target in ("gemini",)
        if target in targets and state[target].is_dir()
    )
    if deploy_claude:
        agent_targets.add("claude")
    else:
        print("SKIPPED [Claude]: no existing profile; not activated", file=sys.stderr, flush=True)
    deploy_antigravity = state["antigravity"].is_dir()
    if not deploy_antigravity:
        print("SKIPPED [Antigravity]: no existing profile; not activated", file=sys.stderr, flush=True)
    targets_line = " ".join(sorted(agent_targets))
    print(f"V3_SYNC_AGENT_TARGETS={shlex.quote(targets_line)}", flush=True)
    print(f"V3_SYNC_CLAUDE={int(deploy_claude)}", flush=True)
    print(f"V3_SYNC_ANTIGRAVITY={int(deploy_antigravity)}", flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--check", action="store_true", help="read-only plan and compatibility checks")
    actions.add_argument("--apply", action="store_true", help="explicitly apply to enabled installed environments")
    actions.add_argument("--print-profiles", action="store_true",
                         help="read-only configured-profile judgment for make sync (prints shell assignments)")
    args = parser.parse_args(argv)
    home = Path(os.environ.get("HOME", ""))
    apm = os.environ.get("HOST_V2_APM_BIN", "apm")
    try:
        targets = source_targets()
        if args.print_profiles:
            if not home.is_absolute() or not home.is_dir() or home.is_symlink():
                raise SyncStopped("HOME must be an existing, non-symlink absolute directory")
            print(f"SSOT: apm.yml; enabled targets: {', '.join(sorted(targets))}",
                  file=sys.stderr, flush=True)
            return print_profiles(targets, home)
        steps, skipped = build_steps(targets, home, apm)
        print("SSOT: apm.yml; enabled targets:", ", ".join(sorted(targets)), flush=True)
        for name, why in skipped.items():
            print(f"SKIPPED [{name}]: {why}", flush=True)
        for step in steps:
            print(f"PLANNED [{step.name}]", flush=True)
        preflight(targets, steps, home, apm)
        if args.check:
            print(f"CHECK_PASS: {len(steps)} steps planned, no writes, no provider or MCP calls", flush=True)
            return 0
        from profile_legacy_guard import require_legacy_allowed

        with apply_lock(home):
            require_legacy_allowed(REPO, home)
            for i, step in enumerate(steps):
                print(f"RUN [{i+1}/{len(steps)}] {step.name}", flush=True)
                proc = subprocess.run(
                    step.command, cwd=REPO, check=False,
                    pass_fds=_lock_pass_fds(),
                )
                if proc.returncode != 0:
                    print(f"FAILED [{step.name}]: exit={proc.returncode}", file=sys.stderr, flush=True)
                    print(f"PARTIAL: {i} completed; {len(steps)-i-1} NOT_RUN; no automatic rollback", file=sys.stderr, flush=True)
                    return 1
                print(f"APPLIED [{step.name}]", flush=True)
            print(f"SYNC_COMPLETE: {len(steps)} steps succeeded; skipped targets listed above", flush=True)
            return 0
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"SYNC_APM_ALL_STOP: {exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
