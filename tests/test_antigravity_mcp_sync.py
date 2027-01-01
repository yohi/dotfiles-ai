"""V3-R2-F002 offline contract tests for the Antigravity MCP frozen replay.

The canonical sync must regenerate the Antigravity MCP configuration from the
apm.yml SSOT through an isolated-stage frozen APM replay (Approach A): the
staged lock stays byte-identical to the repository lock, only the frozen-
verified artifact is deployed, and a failed replay deploys nothing.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

import importlib.util
import pytest
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
APM_PIN = yaml.safe_load(
    (PROJECT_ROOT / "apm.yml").read_text(encoding="utf-8")
)["x-versions"]["apm"]
ANTIGRAVITY_MK = PROJECT_ROOT / "_mk" / "antigravity.mk"
RUNNER_PATH = PROJECT_ROOT / "_scripts" / "sync_antigravity_mcp.py"
sys.path.insert(0, str(PROJECT_ROOT / "_scripts"))
FAKE_PROJECT_CONFIG = (
    b'{\n  "mcpServers": {\n'
    b'    "codegraph": {"command": "codegraph", "args": ["serve", "--mcp"]},\n'
    b'    "skillport": {"serverUrl": "https://portal.invalid/mcp"}\n'
    b'  }\n}\n'
)

FAKE_APM = '''#!/usr/bin/env python3
import hashlib, json, os, pathlib, sys
args = sys.argv[1:]
trace = pathlib.Path(os.environ["FAKE_ANTIGRAVITY_TRACE"])
record = {"argv": args, "apm_home": os.environ.get("APM_HOME")}
def finish(code):
    trace.write_text(json.dumps(record))
    sys.exit(code)
if args and args[0] == "--version":
    print(os.environ.get("FAKE_APM_VERSION", "apm __APM_PIN__"))
    finish(0)
if os.environ.get("FAKE_APM_FAIL") == args[0]:
    finish(25)
root = pathlib.Path(args[args.index("--root") + 1])
if root != pathlib.Path.cwd() or not (root / "apm.yml").is_file():
    finish(42)
lock = root / "apm.lock.yaml"
record["staged_lock_sha256"] = (hashlib.sha256(lock.read_bytes()).hexdigest()
                                if lock.is_file() else None)
if args[0] == "install":
    if os.environ.get("FAKE_MCP_WARNING"):
        print(os.environ["FAKE_MCP_WARNING"], file=sys.stderr)
    if not (root / ".agents").is_dir():
        finish(43)
    (root / ".agents" / "mcp_config.json").write_bytes(
        os.environ["FAKE_MCP_CONFIG"].encode())
finish(0)
'''

RUNNER_SPEC = importlib.util.spec_from_file_location(
    "antigravity_mcp_runner", RUNNER_PATH)


def _load_runner():
    if RUNNER_SPEC is None or RUNNER_SPEC.loader is None:
        raise AssertionError("the frozen replay runner script must exist")
    module = importlib.util.module_from_spec(RUNNER_SPEC)
    RUNNER_SPEC.loader.exec_module(module)
    return module


def _make_dry(target: str, *variables: str) -> str:
    result = subprocess.run(
        ["make", "--no-print-directory", "-n", target, *variables],
        cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


# -- make-level frozen contracts ---------------------------------------------
def test_sync_antigravity_mcp_runs_the_frozen_stage_replay() -> None:
    """F-002: the Antigravity MCP sync must be a frozen stage replay driven by
    the dedicated runner, never a direct non-frozen APM install."""
    dry = _make_dry("sync-antigravity-mcp")
    source = ANTIGRAVITY_MK.read_text(encoding="utf-8")
    assert "sync-antigravity-mcp-body" in dry, (
        "the guarded public target must delegate to its protected body")
    assert 'python3 -B "$(REPO_ROOT)/_scripts/sync_antigravity_mcp.py"' in source, (
        "the MCP sync must delegate to the isolated-stage frozen replay runner")
    assert "apm install --only mcp --target antigravity" not in source, (
        "a direct non-frozen APM install must not remain the MCP sync path")
    assert "--force" not in RUNNER_PATH.read_text(encoding="utf-8"), (
        "a forced install projection must not exist")


def test_sync_antigravity_mcp_exports_apm_command_and_root() -> None:
    """A-1: the make recipe must seam the runner to the same APM invocation
    ($APM_COMMAND shell string, shared with the compile) and the same APM
    root ($ANTIGRAVITY_APM_ROOT) that the explicit compile uses. The make
    default ("apm") must NOT be forced onto the runner: an unspecified
    APM_COMMAND is exported cleared so the runner's HOST_V2_APM_BIN
    precedence (today's behavior, used by the make-level harness contract)
    stays intact."""
    source = ANTIGRAVITY_MK.read_text(encoding="utf-8")
    assert 'ANTIGRAVITY_APM_ROOT="$(ANTIGRAVITY_APM_ROOT)"' in source, (
        "the recipe must export ANTIGRAVITY_APM_ROOT to the runner so the "
        "generated MCP output and the compile --root select the same root")
    assert 'APM_COMMAND="$(ANTIGRAVITY_RUNNER_APM_COMMAND)"' in source, (
        "an unspecified APM_COMMAND must be exported cleared, not defaulted, "
        "so the runner keeps its HOST_V2_APM_BIN fallback")
    assert 'ANTIGRAVITY_RUNNER_APM_COMMAND = $(if $(filter file,$(origin APM_COMMAND)),,$(APM_COMMAND))' in source
    assert '$(APM_COMMAND) compile --target antigravity --root "$(ANTIGRAVITY_APM_ROOT)"' in source
    custom = _make_dry(
        "sync-antigravity-mcp",
        "APM_COMMAND=custom-apm --flag",
        "ANTIGRAVITY_APM_ROOT=/tmp/custom-apm-root",
    )
    assert "sync-antigravity-mcp-body" in custom, (
        "explicit Make variables must be propagated through the recursive "
        "guarded target")
    explicit_default = _make_dry("sync-antigravity-mcp", "APM_COMMAND=apm")
    assert "sync-antigravity-mcp-body" in explicit_default, (
        "explicit Make variables must be propagated through the recursive "
        "guarded target")


def test_sync_antigravity_replaces_full_install_with_frozen_replay() -> None:
    """F-002: the APM target sync must drop the non-frozen full install
    (SSOT replay rewrites the lock) and keep the explicit-only compile."""
    source = ANTIGRAVITY_MK.read_text(encoding="utf-8")
    assert "@$(MAKE) --no-print-directory sync-antigravity-mcp" in source, (
        "the public sync must call the guarded Antigravity MCP target")
    assert "apm install --target antigravity" not in source, (
        "the non-frozen full install must be replaced by the frozen replay")
    assert 'python3 -B "$(REPO_ROOT)/_scripts/sync_antigravity_mcp.py"' in source, (
        "the MCP regeneration must run inside the APM target sync")
    assert "compile --target antigravity" in source, (
        "the explicit-only instruction compile is preserved")
    assert "setup-antigravity" in source, "the link-only setup stays"
    assert "--force" not in RUNNER_PATH.read_text(encoding="utf-8")


def test_setup_fallback_names_the_frozen_replay_not_a_compile_assumption() -> None:
    """F-002: the deploy fallback must not claim that 'apm compile' produces
    the MCP config (confirmed false by the F-003 probe)."""
    text = ANTIGRAVITY_MK.read_text(encoding="utf-8")
    assert "generated by 'apm compile'" not in text, (
        "the compile assumption must not be documented as the producer")
    assert "compile --target antigravity" in text, (
        "the explicit-only compile stays documented for instructions")


# -- runner contracts (isolated-stage frozen replay) --------------------------
# Harness-only variables: the ambient agent environment must never leak into
# the runner contracts (an ambient APM_COMMAND would flip the APM seam, for
# example), so the fixture strips them before applying its own overrides.
_HARNESS_VARS = (
    "APM_COMMAND", "ANTIGRAVITY_MCP_REPO", "ANTIGRAVITY_APM_ROOT",
    "HOST_V2_APM_BIN", "APM_HOME", "FAKE_ANTIGRAVITY_TRACE", "FAKE_MCP_CONFIG",
    "FAKE_MCP_WARNING",
)


class ReplayFixture:
    """A fixture repo carrying the SSOT, the committed lock, and a fake APM."""

    def __init__(self, tmp: Path) -> None:
        self.repo = tmp / "repo"
        (self.repo).mkdir()
        (self.repo / "apm.yml").write_text(
            "name: dotfiles-ai\ntargets:\n  - opencode\n  - codex\n"
            f"x-versions:\n  apm: \"{APM_PIN}\"\n"
            "dependencies:\n  apm: [example]\n  mcp:\n"
            '    - name: codegraph\n      command: codegraph\n'
            '      args: [serve, --mcp]\n    - "io.example/registry-server"\n',
            encoding="utf-8",
        )
        self.lock = self.repo / "apm.lock.yaml"
        self.lock.write_text("# committed lock\nruntime: fixture\n",
                             encoding="utf-8")
        (self.repo / ".gitignore").write_text("apm_modules/\n.agents/\n",
                                              encoding="utf-8")
        (self.repo / "apm_modules").mkdir()
        (self.repo / ".tmp").mkdir()
        self.apm = tmp / "fake-apm"
        self.trace = tmp / "fake-apm-trace.json"
        self.apm.write_text(
            FAKE_APM.replace("__APM_PIN__", APM_PIN), encoding="utf-8")
        self.apm.chmod(0o755)
        self.env = {
            **{k: v for k, v in os.environ.items() if k not in _HARNESS_VARS},
            "ANTIGRAVITY_MCP_REPO": str(self.repo),
            "HOST_V2_APM_BIN": str(self.apm),
            "FAKE_ANTIGRAVITY_TRACE": str(self.trace),
            "FAKE_APM_VERSION": f"apm {APM_PIN}",
            "FAKE_MCP_CONFIG": FAKE_PROJECT_CONFIG.decode(),
        }

    def lock_sha(self) -> str:
        return hashlib.sha256(self.lock.read_bytes()).hexdigest()

    def deploy_path(self) -> Path:
        return self.repo / ".agents" / "mcp_config.json"

    def run(self, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-B", str(RUNNER_PATH)],
            env=self.env if env is None else env, text=True,
            capture_output=True, timeout=120,
            check=False,
        )


def test_frozen_replay_deploys_only_the_verified_staged_artifact(
        tmp_path: Path) -> None:
    """The runner stages the SSOT and the committed lock verbatim, runs the
    frozen MCP replay there, and deploys the verified artifact byte-exact."""
    fixture = ReplayFixture(tmp_path)
    unrelated = fixture.repo / ".agents" / "elsewhere.json"
    unrelated.parent.mkdir()
    unrelated.write_text("foreign", encoding="utf-8")
    lock_before = fixture.lock.read_bytes()
    result = fixture.run()
    assert result.returncode == 0, result.stdout + result.stderr

    record = json.loads(fixture.trace.read_text(encoding="utf-8"))
    stage_root = Path(record["argv"][7])
    assert record["argv"] == [
        "install", "--frozen", "--only", "mcp", "--target", "antigravity",
        "--root", str(stage_root),
    ], "the replay must pass the exact frozen MCP flags"
    assert "--force" not in record["argv"]
    assert stage_root.is_absolute(), "the replay must run in an isolated stage"
    assert stage_root != fixture.repo.resolve(), (
        "the replay must never operate directly on the repository root")
    assert stage_root.parent.name == ".tmp", (
        "the isolated stage must live beside the staged SSOT copy")
    assert record["staged_lock_sha256"] == fixture.lock_sha(), (
        "the stage must carry the committed lock verbatim")
    assert fixture.lock.read_bytes() == lock_before, (
        "the committed lock must stay byte-identical")
    assert not list((fixture.repo / ".tmp").glob(".antigravity-mcp-stage-*")), (
        "the isolated stage must be cleaned up")
    assert fixture.deploy_path().read_bytes() == FAKE_PROJECT_CONFIG, (
        "only the frozen-verified staged artifact may be deployed")
    assert fixture.deploy_path().stat().st_mode & 0o777 == 0o600, (
        "the deployed MCP config must be readable only by its owner")
    assert unrelated.read_text(encoding="utf-8") == "foreign", (
        "deployment must not alter unrelated files")


def test_frozen_replay_uses_temporary_apm_home(tmp_path: Path) -> None:
    """Verify replay removes its temporary APM home without altering user state."""
    fixture = ReplayFixture(tmp_path)
    user_apm_home = tmp_path / "user-apm"
    user_apm_home.mkdir()
    sentinel = user_apm_home / "config.json"
    sentinel.write_text('{"user-state":"preserve"}', encoding="utf-8")
    test_home = tmp_path / "test-home"
    test_home.mkdir()

    result = fixture.run({
        **fixture.env,
        "HOME": str(test_home),
        "APM_HOME": str(user_apm_home),
    })

    assert result.returncode == 0, result.stdout + result.stderr
    record = json.loads(fixture.trace.read_text(encoding="utf-8"))
    isolated_home = Path(record["apm_home"])
    assert isolated_home != user_apm_home
    assert not isolated_home.exists()
    assert sentinel.read_text(encoding="utf-8") == '{"user-state":"preserve"}'


def test_successful_replay_preserves_upstream_skip_warning(tmp_path: Path) -> None:
    fixture = ReplayFixture(tmp_path)
    warning = "Warning: skipped environment-dependent MCP server"
    result = fixture.run({**fixture.env, "FAKE_MCP_WARNING": warning})
    assert result.returncode == 0, result.stdout + result.stderr
    assert warning in result.stderr
    assert fixture.deploy_path().read_bytes() == FAKE_PROJECT_CONFIG


def test_staging_failure_cleans_the_mktemp_stage(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """E-3/M-21: the stage must be created under cleanup protection: a
    failure between mkdtemp and the replay (copy failure here) removes the
    ``.tmp/.antigravity-mcp-stage-*`` directory instead of leaking residue."""
    fixture = ReplayFixture(tmp_path)
    runner = _load_runner()

    def broken_copyfile(source, destination, **kwargs):
        raise OSError("injected staging failure")

    # The runner is exercised in-process (the same main()) so the injected
    # copy failure fires inside _stage, after mkdtemp.
    monkeypatch.setattr(runner.shutil, "copyfile", broken_copyfile)
    with mock.patch.dict(os.environ, fixture.env, clear=False):
        with pytest.raises(OSError, match="injected staging failure"):
            runner.main()
    monkeypatch.undo()
    assert not list((fixture.repo / ".tmp").glob(".antigravity-mcp-stage-*")), (
        "a failed staging must not leak the mkdtemp stage directory")


def test_failed_frozen_replay_deploys_nothing(tmp_path: Path) -> None:
    """A failed replay is fail-closed: no deploy directory, no config, and an
    untouched committed lock."""
    fixture = ReplayFixture(tmp_path)
    env = {**fixture.env, "FAKE_APM_FAIL": "install"}
    result = subprocess.run(
        [sys.executable, "-B", str(RUNNER_PATH)], env=env, text=True,
        capture_output=True, timeout=120, check=False,
    )
    assert result.returncode != 0, result.stdout
    assert "fail" in result.stderr.lower() or "refused" in result.stderr.lower(), (
        "the failure must explain that the frozen replay was refused")
    assert not (fixture.repo / ".agents").exists(), (
        "a failed replay must not deploy anything")


def test_replay_refuses_to_deploy_over_a_symlinked_config(
        tmp_path: Path) -> None:
    """A symlink or non-regular file at the deploy path must stop the sync
    instead of being silently replaced."""
    fixture = ReplayFixture(tmp_path)
    deploy_parent = fixture.repo / ".agents"
    deploy_parent.mkdir()
    sentinel = deploy_parent / "elsewhere.json"
    sentinel.write_text("foreign", encoding="utf-8")
    deploy = fixture.deploy_path()
    deploy.symlink_to(sentinel)
    result = fixture.run()
    assert result.returncode != 0, result.stdout
    assert "symlink" in result.stderr.lower(), (
        "the refusal must name the unsafe deploy path")
    assert os.readlink(deploy) == str(sentinel), (
        "the foreign symlink must stay untouched")
    assert sentinel.read_text(encoding="utf-8") == "foreign"
    assert not list((fixture.repo / ".tmp").glob(".antigravity-mcp-stage-*"))


def test_replay_refuses_to_deploy_over_a_dangling_symlink(
        tmp_path: Path) -> None:
    fixture = ReplayFixture(tmp_path)
    deploy_parent = fixture.repo / ".agents"
    deploy_parent.mkdir()
    deploy = fixture.deploy_path()
    target = deploy_parent / "missing-target.json"
    deploy.symlink_to(target)

    result = fixture.run()

    assert result.returncode != 0
    assert deploy.is_symlink()
    assert os.readlink(deploy) == str(target)


def test_replay_refuses_a_symlinked_deploy_directory(tmp_path: Path) -> None:
    fixture = ReplayFixture(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "sentinel"
    sentinel.write_text("foreign", encoding="utf-8")
    (fixture.repo / ".agents").symlink_to(outside, target_is_directory=True)

    result = fixture.run()

    assert result.returncode != 0
    assert sentinel.read_text(encoding="utf-8") == "foreign"
    assert not (outside / "mcp_config.json").exists()
    assert (fixture.repo / ".agents").is_symlink()


def test_replay_refuses_a_non_file_deploy_target(tmp_path: Path) -> None:
    fixture = ReplayFixture(tmp_path)
    deploy = fixture.deploy_path()
    deploy.mkdir(parents=True)

    result = fixture.run()

    assert result.returncode != 0
    assert "regular file" in result.stderr.lower()
    assert deploy.is_dir()
    assert not list(deploy.parent.glob(".mcp_config.json.tmp-*"))
    assert not list((fixture.repo / ".tmp").glob(".antigravity-mcp-stage-*"))


def test_deploy_failure_cleans_private_temporary_file(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = ReplayFixture(tmp_path)
    parent = fixture.repo / ".agents"
    parent.mkdir()
    source = tmp_path / "verified.json"
    source.write_bytes(FAKE_PROJECT_CONFIG)
    runner = _load_runner()

    def fail_replace(*_args, **_kwargs):
        raise OSError("injected replace failure")

    monkeypatch.setattr(runner.os, "replace", fail_replace)
    with pytest.raises(OSError, match="injected replace failure"):
        runner._deploy(fixture.repo, source)

    assert not list(parent.glob(".mcp_config.json.tmp-*"))
    assert not fixture.deploy_path().exists()


def test_replay_replaces_an_existing_regular_config(tmp_path: Path) -> None:
    """The sync owns the deploy path for regular files: stale content is
    replaced atomically with the frozen-verified artifact."""
    fixture = ReplayFixture(tmp_path)
    deploy_parent = fixture.repo / ".agents"
    deploy_parent.mkdir()
    deploy = fixture.deploy_path()
    deploy.write_text('{"mcpServers": {"stale": {}}}', encoding="utf-8")
    (deploy_parent / "owner-file").write_text("foreign", encoding="utf-8")
    result = fixture.run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert deploy.read_bytes() == FAKE_PROJECT_CONFIG, (
        "the stale config must be replaced by the frozen-verified artifact")
    assert (deploy_parent / "owner-file").read_text(encoding="utf-8") == "foreign"
    assert deploy.stat().st_mode & 0o777 == 0o600


def test_apm_command_wins_over_the_host_bin_and_splits_arguments(
        tmp_path: Path) -> None:
    """A-1: $APM_COMMAND is the runner's primary APM seam (the same shell
    string the compile recipe uses): it wins over HOST_V2_APM_BIN and is
    shlex-split so it may carry APM arguments."""
    fixture = ReplayFixture(tmp_path)
    wrapper = tmp_path / "wrapped-apm"
    wrapper.write_text(
        "#!/bin/sh\n"
        '[ "$1" = "--wrapped" ] || { echo "the APM_COMMAND arguments were '
        'not split into argv" >&2; exit 41; }\n'
        'shift\n'
        f'exec "{fixture.apm}" "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    env = {
        **fixture.env,
        "APM_COMMAND": f"{wrapper} --wrapped",
        # A deliberately broken host override: if the runner still preferred
        # HOST_V2_APM_BIN over APM_COMMAND, the replay would fail here.
        "HOST_V2_APM_BIN": "/nonexistent/apm-bin",
    }
    result = fixture.run(env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert fixture.deploy_path().read_bytes() == FAKE_PROJECT_CONFIG, (
        "the replay driven by $APM_COMMAND must deploy the frozen artifact")


def test_antigravity_apm_root_is_honored_behind_mcp_repo(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A-1: without the harness override, the runner stages and deploys from
    the APM root shared with the compile ($ANTIGRAVITY_APM_ROOT); the
    script-parent default only applies when neither override is set.

    Exercised in-process with REPO_DEFAULT sandboxed: the pre-implementation
    default branch (and any ambient env) must never be able to reach the
    real repository."""
    (tmp_path / "apm-root").mkdir()
    (tmp_path / "apm-root-runner").mkdir()
    (tmp_path / "script-default-root").mkdir()
    apm_root = ReplayFixture(tmp_path / "apm-root")
    fixture = ReplayFixture(tmp_path / "apm-root-runner")
    runner = _load_runner()
    monkeypatch.setattr(runner, "REPO_DEFAULT", tmp_path / "script-default-root")
    monkeypatch.delenv("ANTIGRAVITY_MCP_REPO", raising=False)
    monkeypatch.delenv("ANTIGRAVITY_APM_ROOT", raising=False)
    env = {
        **fixture.env,
        "ANTIGRAVITY_APM_ROOT": str(apm_root.repo),
        "APM_COMMAND": str(fixture.apm),
    }
    del env["ANTIGRAVITY_MCP_REPO"], env["HOST_V2_APM_BIN"]
    with mock.patch.dict(os.environ, env, clear=False):
        returncode = runner.main()

    assert returncode == 0
    record = json.loads(fixture.trace.read_text(encoding="utf-8"))
    stage_root = Path(record["argv"][7])
    assert stage_root.parent == apm_root.repo / ".tmp", (
        "the stage must be built beside the APM root the compile used")
    assert (apm_root.repo / ".agents" / "mcp_config.json").read_bytes() == (
        FAKE_PROJECT_CONFIG), (
        "the verified artifact must deploy into $ANTIGRAVITY_APM_ROOT")
    assert not (fixture.repo / ".agents").exists(), (
        "the harness repo must stay untouched once it is not the APM root")
    assert not list((tmp_path / "script-default-root").rglob("mcp_config.json")), (
        "the script-default branch must stay untouched behind the override")


def test_antigravity_mcp_repo_keeps_precedence_over_apm_root(
        tmp_path: Path) -> None:
    """A-1: ANTIGRAVITY_MCP_REPO (the harness/test seam) keeps precedence
    over ANTIGRAVITY_APM_ROOT, so the make recipe's always-exported default
    root can never hijack an explicitly pointed harness repo."""
    (tmp_path / "apm-root").mkdir()
    (tmp_path / "repo-runner").mkdir()
    apm_root = ReplayFixture(tmp_path / "apm-root")
    fixture = ReplayFixture(tmp_path / "repo-runner")
    env = {
        **fixture.env,
        "ANTIGRAVITY_APM_ROOT": str(apm_root.repo),
    }
    result = fixture.run(env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (fixture.repo / ".agents" / "mcp_config.json").read_bytes() == (
        FAKE_PROJECT_CONFIG), (
        "the deploy must follow ANTIGRAVITY_MCP_REPO")
    assert not (apm_root.repo / ".agents").exists(), (
        "ANTIGRAVITY_APM_ROOT must stay untouched behind MCP_REPO")
    record = json.loads(fixture.trace.read_text(encoding="utf-8"))
    assert Path(record["argv"][7]).parent == fixture.repo / ".tmp", (
        "the stage must be built beside the MCP_REPO root")


def test_apm_pin_mismatch_stops_fail_closed_before_the_replay(
        tmp_path: Path) -> None:
    """A-1: the runner verifies the executed APM version against the SSOT's
    x-versions.apm pin (inline regex parse, no host imports) before staging
    or replaying: a mismatch stops fail-closed and deploys nothing."""
    fixture = ReplayFixture(tmp_path)
    env = {**fixture.env, "FAKE_APM_VERSION": "0.37.0"}
    result = fixture.run(env)

    assert result.returncode != 0, result.stdout
    stderr = result.stderr
    assert "pin" in stderr.lower(), stderr
    assert "0.37.0" in stderr and APM_PIN in stderr, (
        "the refusal must name the executed and the pinned versions")
    assert not (fixture.repo / ".agents").exists(), (
        "a pin mismatch must never reach the replay or a deploy")
    assert not list((fixture.repo / ".tmp").glob(".antigravity-mcp-stage-*")), (
        "the pin check must stop before any staging happens")
    record = json.loads(fixture.trace.read_text(encoding="utf-8"))
    assert record["argv"] == ["--version"], (
        "the pin verification must run before the frozen replay (the fake's "
        "trace would otherwise hold the install argv)")


def test_apm_pin_match_lets_the_replay_run(tmp_path: Path) -> None:
    """A-1: a matching pin is verified inline and the frozen replay proceeds
    normally."""
    fixture = ReplayFixture(tmp_path)
    env = {**fixture.env, "FAKE_APM_VERSION": f"apm {APM_PIN}"}
    result = fixture.run(env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert fixture.deploy_path().read_bytes() == FAKE_PROJECT_CONFIG


@pytest.mark.parametrize(
    "manifest",
    [
        "name: dotfiles-ai\nx-versions:\n",
        "name: dotfiles-ai\nx-versions:\n  other: 0.40.0\n",
        "name: dotfiles-ai\nx-versions:\n  apm: not-a-version\n",
        "name: dotfiles-ai\nx-versions:\n  apm: 1.0.1-..\n",
        "name: dotfiles-ai\nx-versions:\n  apm: 1.0.1+build..meta\n",
        "name: dotfiles-ai\nx-versions:\n  apm: 01.39.1\n",
        "name: dotfiles-ai\nx-versions:\n  apm: 1.0.1\n  'apm': 1.0.1\n",
        "name: dotfiles-ai\nx-versions:\n  other:\n    apm: 0.40.0\n",
        "name: dotfiles-ai\nx-versions:\n  apm: 1.0.1\n"
        "x-versions:\n  apm: 1.0.1\n",
    ],
)
def test_apm_replay_rejects_missing_or_invalid_pin(
        tmp_path: Path, manifest: str) -> None:
    fixture = ReplayFixture(tmp_path)
    (fixture.repo / "apm.yml").write_text(manifest, encoding="utf-8")

    result = fixture.run()

    assert result.returncode != 0
    assert "pin" in result.stderr.lower()
    assert not (fixture.repo / ".agents").exists()
    if fixture.trace.exists():
        assert json.loads(fixture.trace.read_text(encoding="utf-8"))["argv"] == [
            "--version"], "invalid pins must stop before frozen replay"


def test_apm_replay_accepts_a_quoted_pin_key(tmp_path: Path) -> None:
    fixture = ReplayFixture(tmp_path)
    manifest = (fixture.repo / "apm.yml").read_text(encoding="utf-8")
    (fixture.repo / "apm.yml").write_text(
        manifest.replace("x-versions:", '"x-versions":')
        .replace("  apm:", '  "apm":'), encoding="utf-8")

    result = fixture.run()

    assert result.returncode == 0, result.stdout + result.stderr
    assert fixture.deploy_path().read_bytes() == FAKE_PROJECT_CONFIG


def test_apm_replay_rejects_prerelease_for_stable_pin(tmp_path: Path) -> None:
    fixture = ReplayFixture(tmp_path)
    prerelease = f"apm {APM_PIN}-rc.1"
    result = fixture.run({**fixture.env, "FAKE_APM_VERSION": prerelease})

    assert result.returncode != 0
    assert prerelease.removeprefix("apm ") in result.stderr
    assert APM_PIN in result.stderr
    assert not (fixture.repo / ".agents").exists()


def test_apm_replay_rejects_v_prefixed_runtime_version(tmp_path: Path) -> None:
    fixture = ReplayFixture(tmp_path)
    result = fixture.run({**fixture.env, "FAKE_APM_VERSION": f"apm v{APM_PIN}"})

    assert result.returncode != 0
    assert "pin" in result.stderr.lower()
    assert not (fixture.repo / ".agents").exists()


def test_apm_replay_rejects_unicode_runtime_version_digits(
        tmp_path: Path) -> None:
    fixture = ReplayFixture(tmp_path)
    result = fixture.run({**fixture.env, "FAKE_APM_VERSION": "apm 1٠.39.1"})

    assert result.returncode != 0
    assert "not detected" in result.stderr.lower()
    assert not (fixture.repo / ".agents").exists()


def test_apm_replay_rejects_unicode_digit_adjacent_to_runtime_version(
        tmp_path: Path) -> None:
    fixture = ReplayFixture(tmp_path)
    result = fixture.run({**fixture.env, "FAKE_APM_VERSION": f"apm {APM_PIN}٠"})

    assert result.returncode != 0
    assert "not detected" in result.stderr.lower()
    assert not (fixture.repo / ".agents").exists()


def test_apm_replay_rejects_unicode_pin_digits_before_probing(
        tmp_path: Path) -> None:
    fixture = ReplayFixture(tmp_path)
    manifest = (fixture.repo / "apm.yml").read_text(encoding="utf-8")
    (fixture.repo / "apm.yml").write_text(
        manifest.replace(APM_PIN, APM_PIN.replace(".", "٠.", 1)), encoding="utf-8")

    result = fixture.run()

    assert result.returncode != 0
    assert "valid x-versions.apm pin" in result.stderr
    assert not fixture.trace.exists(), "an invalid Unicode pin is rejected first"
    assert not (fixture.repo / ".agents").exists()


def test_apm_replay_rejects_unicode_prerelease_pin_digits_before_probing(
        tmp_path: Path) -> None:
    fixture = ReplayFixture(tmp_path)
    manifest = (fixture.repo / "apm.yml").read_text(encoding="utf-8")
    (fixture.repo / "apm.yml").write_text(
        manifest.replace(APM_PIN, f"{APM_PIN}-alpha.1٠"), encoding="utf-8")

    result = fixture.run()

    assert result.returncode != 0
    assert "valid x-versions.apm pin" in result.stderr
    assert not fixture.trace.exists()
    assert not (fixture.repo / ".agents").exists()


def test_plan_keeps_the_frozen_antigravity_target_sync(tmp_path: Path) -> None:
    """Regression guard: the canonical plan still contains the Antigravity
    profile step whose target now performs the frozen MCP replay."""
    spec = importlib.util.spec_from_file_location(
        "sync_apm_all_f002",
        PROJECT_ROOT / "_scripts" / "sync_apm_all.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["sync_apm_all_f002"] = module
    spec.loader.exec_module(module)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "apm.yml").write_text(
        "name: dotfiles-ai\ntargets:\n  - opencode\n  - codex\n"
        "dependencies:\n  apm: [example]\n  mcp: [example]\n",
        encoding="utf-8")
    original = getattr(module, "REPO")
    setattr(module, "REPO", repo)
    try:
        (tmp_path / "home" / ".gemini" / "antigravity-cli").mkdir(parents=True)
        steps, skipped = module.build_steps({"opencode", "codex"},
                                            tmp_path / "home")
    finally:
        setattr(module, "REPO", original)
    names = [step.name for step in steps]
    assert "Antigravity: APM target sync" in names, (
        "the canonical plan keeps the Antigravity profile step")
    assert "Antigravity" not in skipped
