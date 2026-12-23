"""Client publication ownership and retry tests (no live APM or services)."""
from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest
import tomllib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "_scripts"))
import profile_clients  # noqa: E402
from profile_clients import plan_client, publish_client, replay_failure_reason  # noqa: E402
from profile_resolver import ProfileError, project_mcp, resolve_profile  # noqa: E402
from profile_stage import lock_inventory  # noqa: E402
import yaml  # noqa: E402


@pytest.mark.parametrize("target,key", [("claude", "mcpServers"), ("antigravity", "mcpServers")])
def test_switch_preserves_unrelated_data(tmp_path, target, key):
    path = tmp_path / "native.json"
    receipt = tmp_path / "receipt.json"
    full = {"personal": {"command": "p"}, "work": {"command": "w"}}
    path.write_text(json.dumps({"unrelated": {"keep": True}, key: full}), encoding="utf-8")
    personal = plan_client(target, path, None, receipt, full, {"personal": full["personal"]})
    publish_client(personal)
    work = plan_client(target, path, None, receipt, full, {"work": full["work"]})
    publish_client(work)
    assert json.loads(path.read_text()) == {"unrelated": {"keep": True}, key: {"work": full["work"]}}
    repeat = plan_client(target, path, None, receipt, full, {"work": full["work"]})
    assert repeat.before == repeat.after
    path.write_text(json.dumps({key: {"foreign": {}}}), encoding="utf-8")
    with pytest.raises(ProfileError, match="changed"):
        plan_client(target, path, None, receipt, full, {})


def test_codex_canonical_link_and_roundtrip(tmp_path):
    path = tmp_path / "project/config.toml"
    receipt = tmp_path / "receipt.json"
    link = tmp_path / "home/config.toml"
    full = {"one": {"command": "test", "args": ["a"]}}
    plan = plan_client("codex", path, link, receipt, full, full)
    publish_client(plan)
    assert link.is_symlink()
    assert link.resolve() == path
    assert tomllib.loads(path.read_text())["mcp_servers"] == full
    publish_client(plan_client("codex", path, link, receipt, full, {}))
    assert tomllib.loads(path.read_text())["mcp_servers"] == {}


def test_foreign_table_not_adopted(tmp_path):
    path = tmp_path / "native.json"
    path.write_text('{"mcpServers":{"foreign":{"command":"keep"}}}', encoding="utf-8")
    with pytest.raises(ProfileError, match="reconciliation"):
        plan_client("claude", path, None, tmp_path / "receipt.json", {}, {})
    assert "foreign" in path.read_text()


def test_pending_recovery_accepts_only_proven_before_or_after(tmp_path):
    path = tmp_path / "native.json"
    receipt = tmp_path / "receipt.json"
    full = {"personal": {"command": "p"}, "work": {"command": "w"}}
    path.write_text(json.dumps({"mcpServers": full}), encoding="utf-8")
    plan = plan_client("claude", path, None, receipt, full, {"work": full["work"]})
    receipt.write_text(json.dumps({
        "target": "claude", "path": str(path), "status": "pending",
        "before": plan.before_hash, "after": plan.after_hash,
    }), encoding="utf-8")
    receipt.chmod(0o600)
    publish_client(plan_client("claude", path, None, receipt, full, {"work": full["work"]}))
    assert json.loads(path.read_text())["mcpServers"] == {"work": full["work"]}


def test_concurrent_edit_refused(tmp_path):
    path = tmp_path / "native.json"
    receipt = tmp_path / "receipt.json"
    plan = plan_client("claude", path, None, receipt, {}, {})
    path.write_text('{"user_edit":true}', encoding="utf-8")
    with pytest.raises(ProfileError, match="changed"):
        publish_client(plan)
    assert json.loads(path.read_text()) == {"user_edit": True}
    assert not receipt.exists()


@pytest.mark.parametrize("target", ["codex", "claude", "antigravity"])
def test_native_registry_key_preserved_through_client_switch(tmp_path, target):
    manifest = yaml.safe_load((ROOT / "apm.yml").read_text())
    personal = resolve_profile(manifest, "personal")
    work = resolve_profile(manifest, "work")
    work_with_registry = replace(
        work, mcp=work.mcp | {"com.atlassian/atlassian-mcp-server"},
    )
    full = {"atlassian-mcp-server": {"url": "https://example.invalid/mcp"},
            "codegraph": {"command": "fixture"}}
    expected = frozenset({"com.atlassian/atlassian-mcp-server", "codegraph"})
    path = tmp_path / ("config.toml" if target == "codex" else "native.json")
    receipt = tmp_path / "receipt.json"
    for profile, active in (
        (personal, {"codegraph"}),
        (work_with_registry, set(full)),
        (personal, {"codegraph"}),
    ):
        selected = project_mcp(full, profile, expected, native_disabled=False, target=target)
        publish_client(plan_client(target, path, None, receipt, full, selected))
        if target == "codex":
            rows = tomllib.loads(path.read_text())["mcp_servers"]
        else:
            rows = json.loads(path.read_text())["mcpServers"]
        assert set(rows) == active
        assert "com.atlassian/atlassian-mcp-server" not in rows


def _fixture_source(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "apm.yml").write_text("name: fixture\n")
    (source / "apm.lock.yaml").write_bytes(b"fixture-lock\n")
    (source / ".gitignore").write_text("apm_modules/\n")
    (source / "apm_modules").mkdir()
    instructions = source / ".apm/instructions"
    instructions.mkdir(parents=True)
    (instructions / "root.instructions.md").write_text("locked instruction\n")
    return source


@pytest.mark.parametrize("target", ["codex", "antigravity"])
def test_project_replay_hydrates_complete_frozen_stage(tmp_path, monkeypatch, target):
    source = _fixture_source(tmp_path)
    lock = (source / "apm.lock.yaml").read_bytes()
    calls = []
    user_apm_home = tmp_path / "user-apm"
    user_apm_home.mkdir()
    sentinel = user_apm_home / "config.json"
    sentinel.write_text('{"user-state":"preserve"}', encoding="utf-8")
    monkeypatch.setenv("APM_HOME", str(user_apm_home))

    def run(command, *, cwd, **kwargs):
        if command[0] == "git":
            return subprocess.CompletedProcess(command, 0)
        expected_command = ["fixture-apm", "install", "--frozen"]
        if target == "antigravity":
            expected_command.extend(["--only", "mcp"])
        expected_command.extend(["--target", target, "--root", str(cwd)])
        assert command == expected_command
        assert (cwd / "apm.lock.yaml").read_bytes() == lock
        assert (cwd / ".apm/instructions/root.instructions.md").read_text() == "locked instruction\n"
        assert (cwd / "apm_modules").is_dir()
        if target == "codex":
            (cwd / ".codex/config.toml").write_text('[mcp_servers.codegraph]\ncommand = "fixture"\n')
        else:
            (cwd / ".agents/mcp_config.json").write_text('{"mcpServers":{"codegraph":{"command":"fixture"}}}')
        calls.append((cwd, kwargs.get("env")))
        assert kwargs.get("env") is not None
        return profile_clients.ProcessResult(command, 0, b"", b"")

    monkeypatch.setattr(profile_clients.subprocess, "run", run)
    monkeypatch.setattr(profile_clients, "run_bounded", run)
    rows = profile_clients._replay_target(source, target, "fixture-apm", frozenset({"codegraph"}), lock)
    assert rows == {"codegraph": {"command": "fixture"}}
    assert len(calls) == 1
    stage, environment = calls[0]
    assert not stage.exists()
    assert environment is not None
    assert environment["APM_HOME"] != str(user_apm_home)
    isolated_home = Path(environment["APM_HOME"])
    assert not isolated_home.exists()
    assert sentinel.read_text(encoding="utf-8") == '{"user-state":"preserve"}'
    assert (source / "apm.lock.yaml").read_bytes() == lock


def test_replay_failure_does_not_disclose_native_output(tmp_path, monkeypatch):
    source = _fixture_source(tmp_path)

    def run(command, **kwargs):
        if command[0] == "git":
            return subprocess.CompletedProcess(command, 0)
        return profile_clients.ProcessResult(
            command, 1, b"private-stdout-token",
            b"ownership is not recorded in apm.lock.yaml; private-stderr-token",
        )

    monkeypatch.setattr(profile_clients.subprocess, "run", run)
    monkeypatch.setattr(profile_clients, "run_bounded", run)
    lock_bytes = (source / "apm.lock.yaml").read_bytes()
    expected = frozenset({"codegraph"})
    with pytest.raises(ProfileError, match="UNRECORDED_TARGET_OWNERSHIP") as err:
        profile_clients._replay_target(source, "codex", "fixture-apm", expected, lock_bytes)
    assert "private-stdout-token" not in str(err.value)
    assert "private-stderr-token" not in str(err.value)


def test_all_client_replay_reports_independent_results(tmp_path, monkeypatch):
    source = tmp_path / "stage"
    source.mkdir()
    (source / "apm.lock.yaml").write_bytes((ROOT / "apm.lock.yaml").read_bytes())
    calls = []

    def replay(_source, target, _command, expected, _lock):
        calls.append(target)
        if target == "claude":
            raise ProfileError("claude: UNRECORDED_TARGET_OWNERSHIP")
        return {name: {"command": "fixture"} for name in expected}

    def codex(_source, expected):
        calls.append("codex")
        return {name: {"command": "fixture"} for name in expected}

    monkeypatch.setattr(profile_clients, "_replay_target", replay)
    monkeypatch.setattr(profile_clients, "_shared_codex_candidate", codex)
    manifest = yaml.safe_load((ROOT / "apm.yml").read_text())
    work = resolve_profile(manifest, "work")
    inventories = lock_inventory(
        yaml.safe_load((ROOT / "apm.lock.yaml").read_bytes()), manifest,
    )
    expected = {
        "codex": len(work.mcp & inventories["codex"]),
        "antigravity": len(work.mcp & inventories["antigravity"]),
    }
    with pytest.raises(
        ProfileError,
        match=f"passed: codex={expected['codex']}, antigravity={expected['antigravity']}",
    ) as err:
        profile_clients.replay_client_candidates(source, "work", "fixture-apm")
    assert calls == ["codex", "claude", "antigravity"]
    assert "claude: UNRECORDED_TARGET_OWNERSHIP" in str(err.value)


def test_unclassified_failure_is_safe():
    result = subprocess.CompletedProcess(["fixture"], 2, b"secret", b"secret")
    assert replay_failure_reason(result) == "UNCLASSIFIED_APM_FAILURE"


def test_publish_client_reports_stage_progress(tmp_path, capsys):
    path = tmp_path / "native.json"
    receipt = tmp_path / "receipt.json"
    full = {"personal": {"command": "p"}}
    path.write_text(json.dumps({"mcpServers": full}), encoding="utf-8")
    plan = plan_client("claude", path, None, receipt, full, full)

    publish_client(plan)

    err = capsys.readouterr().err
    assert "PROFILE_PROGRESS: claude: publish START" in err
    assert "PROFILE_PROGRESS: claude: publish PASS" in err

    path.write_text(json.dumps({"user_edit": True}), encoding="utf-8")
    with pytest.raises(ProfileError, match="changed"):
        publish_client(plan)

    err = capsys.readouterr().err
    assert "PROFILE_PROGRESS: claude: publish FAIL" in err
    assert "user_edit" not in err


def test_verify_clients_reports_stage_progress(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(profile_clients, "configured_targets", lambda home: [])

    assert profile_clients.verify_clients(tmp_path, "work") == {}

    err = capsys.readouterr().err
    assert "PROFILE_PROGRESS: clients: verify START" in err
    assert "PROFILE_PROGRESS: clients: verify PASS" in err


def test_verify_clients_reports_fail_progress(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(profile_clients, "configured_targets", lambda home: ["codex"])

    def boom(home, target):
        raise ProfileError(f"{target}: verification failed")

    monkeypatch.setattr(profile_clients, "_destinations", boom)
    with pytest.raises(ProfileError):
        profile_clients.verify_clients(tmp_path, "work")

    err = capsys.readouterr().err
    assert "PROFILE_PROGRESS: clients: verify FAIL" in err


def test_prepare_clients_reports_candidate_progress(tmp_path, monkeypatch, capsys):
    (tmp_path / "apm.lock.yaml").write_bytes((ROOT / "apm.lock.yaml").read_bytes())
    monkeypatch.setattr(profile_clients, "configured_targets", lambda home: ["codex"])
    monkeypatch.setattr(
        profile_clients, "_shared_codex_candidate",
        lambda source, expected: {name: {"command": "fixture"} for name in expected},
    )
    monkeypatch.setattr(
        profile_clients, "_destinations",
        lambda home, target: (tmp_path / "native.toml", None),
    )

    plans = profile_clients.prepare_clients(
        tmp_path, tmp_path, "work", "fixture-apm")

    err = capsys.readouterr().err
    assert "PROFILE_PROGRESS: codex: candidate START" in err
    assert "PROFILE_PROGRESS: codex: candidate PASS" in err
    assert plans[0].target == "codex"


def test_replay_step_uses_bounded_noninteractive_runner(monkeypatch, tmp_path):
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return profile_clients.ProcessResult(command, 0, b"", b"")

    monkeypatch.setattr(profile_clients, "run_bounded", run, raising=False)
    profile_clients.run_replay_step("fixture-apm", ["install", "--frozen"], tmp_path, "fixture")

    assert len(calls) == 1
    command, kwargs = calls[0]
    assert command == ["fixture-apm", "install", "--frozen"]
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert kwargs["timeout"] >= 60


def test_replay_timeout_is_classified_without_child_output(monkeypatch, tmp_path):
    def timed_out(command, **_kwargs):
        return profile_clients.ProcessResult(
            command, 124, b"private-output-token", b"private-error-token", timed_out=True,
        )

    monkeypatch.setattr(profile_clients, "run_bounded", timed_out)
    with pytest.raises(ProfileError, match=r"exit=124; reason=APM_TIMEOUT") as error:
        profile_clients.run_replay_step("fixture-apm", ["install"], tmp_path, "fixture")

    assert "private-output-token" not in str(error.value)
    assert "private-error-token" not in str(error.value)


@pytest.mark.parametrize("compile_host", [False, True])
def test_shared_project_replay_one_install(tmp_path, monkeypatch, capsys, compile_host):
    source = _fixture_source(tmp_path)
    calls = []
    user_apm_home = tmp_path / "user-apm"
    user_apm_home.mkdir()
    sentinel = user_apm_home / "config.json"
    sentinel.write_text('{"user-state":"preserve"}', encoding="utf-8")
    monkeypatch.setenv("APM_HOME", str(user_apm_home))

    def run(command, *, cwd, **kwargs):
        calls.append((command, kwargs.get("env")))
        assert cwd == source
        assert "--root" in command
        if command[1] == "install":
            assert command[2] == "--frozen"
            assert command[-1] == "opencode,codex"
            assert (source / ".codex/config.toml").read_text() == "[mcp_servers]\n"
            (source / ".codex/config.toml").write_text('[mcp_servers.codegraph]\ncommand = "fixture"\n')
        return profile_clients.ProcessResult(command, 0, b"private-token", b"")

    monkeypatch.setattr(profile_clients.subprocess, "run", run)
    monkeypatch.setattr(profile_clients, "run_bounded", run)
    profile_clients.replay_project_stage(source, "fixture-apm", with_codex=True, compile_host=compile_host)
    assert [command[1] for command, _ in calls] == (
        ["install", "compile"] if compile_host else ["install"])
    environments = [env for _, env in calls]
    assert all(env is not None for env in environments)
    apm_homes = [env["APM_HOME"] for env in environments if env is not None]
    assert len(set(apm_homes)) == 1
    assert apm_homes[0] != str(user_apm_home)
    assert not Path(apm_homes[0]).exists()
    assert sentinel.read_text(encoding="utf-8") == '{"user-state":"preserve"}'
    assert profile_clients._shared_codex_candidate(source, frozenset({"codegraph"})) == {
        "codegraph": {"command": "fixture"},
    }
    log = capsys.readouterr().err
    assert "PROFILE_PROGRESS: opencode,codex: install START" in log
    assert "PROFILE_PROGRESS: opencode,codex: install PASS" in log
    assert "private-token" not in log


def test_shared_project_replay_cleans_apm_home_after_failure(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify a failed replay removes its temporary APM home."""
    source = _fixture_source(tmp_path)
    apm_homes = []

    def fail(
            command: Sequence[str], *, cwd: Path,
            env: dict[str, str] | None, stdin: int, timeout: float,
    ) -> profile_clients.ProcessResult:
        """Return a failed process result for the mocked replay."""
        assert cwd == source
        assert env is not None
        apm_homes.append(env["APM_HOME"])
        return profile_clients.ProcessResult(command, 1, b"", b"")

    monkeypatch.setattr(profile_clients.subprocess, "run", fail)
    monkeypatch.setattr(profile_clients, "run_bounded", fail)

    with pytest.raises(ProfileError, match="isolated frozen MCP replay failed"):
        profile_clients.replay_project_stage(
            source, "fixture-apm", with_codex=True, compile_host=False)

    assert len(apm_homes) == 1
    assert not Path(apm_homes[0]).exists()


def test_shared_project_replay_rejects_lock_drift(tmp_path, monkeypatch):
    source = _fixture_source(tmp_path)

    def run(command, **kwargs):
        (source / "apm.lock.yaml").write_bytes(b"changed")
        return profile_clients.ProcessResult(command, 0, b"", b"")

    monkeypatch.setattr(profile_clients.subprocess, "run", run)
    monkeypatch.setattr(profile_clients, "run_bounded", run)
    with pytest.raises(ProfileError, match="modified the common lock"):
        profile_clients.replay_project_stage(source, "fixture-apm", with_codex=True, compile_host=False)


@pytest.mark.parametrize("detail,expected", [
    ("package manifest not found at /private/path", "LOCKED_PACKAGE_MANIFEST_MISSING"),
    ("cannot parse package manifest", "LOCKED_PACKAGE_MANIFEST_INVALID"),
    ("MCP server 'fixture' config differs from apm.lock.yaml", "LOCKED_MCP_CONFIG_MISMATCH"),
    ("MCP server 'fixture' is no longer declared in apm.yml", "LOCKED_MCP_DECLARATION_MISSING"),
    ("MCP server 'fixture' target 'claude' ownership is not recorded in apm.lock.yaml",
     "UNRECORDED_TARGET_OWNERSHIP"),
])
def test_specific_frozen_reason_precedes_generic_headline(detail, expected):
    result = subprocess.CompletedProcess(
        ["fixture"], 1, b"--frozen: apm.lock.yaml is out of sync with apm.yml.",
        (detail + " fixture-secret").encode(),
    )
    assert replay_failure_reason(result) == expected


def _claude_lock_fixture(expected, configs):
    return {
        "lockfile_version": "1", "apm_version": "0.40.0", "dependencies": [],
        "mcp_servers": sorted(expected), "mcp_configs": configs,
        "mcp_target_servers": {"claude": sorted(expected)},
        "deployments": [
            {"kind": "uri", "target": "mcp", "runtime": "claude", "scope": "user",
             "value": name, "owners": ["."], "active_owner": ".",
             "content_hash": "sha256:" + "a" * 64}
            for name in sorted(expected)
        ],
    }


def test_claude_projection_preserves_real_root_catalog(tmp_path):
    source = _fixture_source(tmp_path)
    manifest = yaml.safe_load((ROOT / "apm.yml").read_text())
    common = (ROOT / "apm.lock.yaml").read_bytes()
    (source / "apm.yml").write_text(yaml.safe_dump(manifest))
    (source / "apm.lock.yaml").write_bytes(common)
    expected = frozenset(yaml.safe_load(common)["mcp_servers"])
    scoped, lock = profile_clients._claude_scope_manifest(source, common, expected)
    assert scoped["targets"] == ["claude"]
    assert scoped["dependencies"] == {"mcp": manifest["dependencies"]["mcp"]}
    assert scoped["executables"] == manifest["executables"]
    assert lock["dependencies"]
    assert (source / "apm.lock.yaml").read_bytes() == common


@pytest.mark.parametrize("fault", [
    "declaration", "dependency", "ownership", "scope", "hash", "provenance", "extra",
])
def test_claude_scoped_lock_rejects_drift(fault):
    expected = frozenset({"fixture"})
    configs = {"fixture": {"name": "fixture", "registry": False, "command": "fixture"}}
    common = {"apm_version": "0.40.0", "mcp_configs": configs}
    derived = _claude_lock_fixture(expected, {k: dict(v) for k, v in configs.items()})
    if fault == "declaration":
        derived["mcp_configs"]["fixture"]["command"] = "other"
    elif fault == "dependency":
        derived["dependencies"] = [{"repo_url": "fixture/other"}]
    elif fault == "ownership":
        derived["mcp_target_servers"] = {"codex": ["fixture"]}
    elif fault == "scope":
        derived["deployments"][0]["scope"] = "project"
    elif fault == "hash":
        derived["deployments"][0]["content_hash"] = None
    elif fault == "provenance":
        derived["mcp_config_provenance"] = {"fixture": "other"}
    else:
        derived["unexpected"] = True
    encoded = yaml.safe_dump(derived).encode()
    with pytest.raises(ProfileError):
        profile_clients._validate_claude_scope_lock(encoded, common, expected)


def test_claude_scoped_bootstrap_then_frozen_replay(tmp_path, monkeypatch):
    source = _fixture_source(tmp_path)
    expected = frozenset({"fixture"})
    configs = {"fixture": {"name": "fixture", "registry": False, "transport": "stdio",
                           "command": "fixture"}}
    common = yaml.safe_dump({
        "apm_version": "0.40.0", "mcp_configs": configs,
        "mcp_servers": ["fixture"], "dependencies": [{"repo_url": "locked/package"}],
    }).encode()
    (source / "apm.yml").write_text(yaml.safe_dump({
        "name": "fixture", "dependencies": {"mcp": list(configs.values())},
    }))
    (source / "apm.lock.yaml").write_bytes(common)
    calls = []

    def run(command, *, cwd, env, **kwargs):
        mode = command[2]
        calls.append((mode, cwd))
        assert command[1:] == ["install", mode, "--global", "--only", "mcp", "--target", "claude"]
        assert env["HOME"] == str(cwd)
        metadata = Path(env["APM_HOME"])
        assert metadata == cwd / ".apm"
        assert not (metadata / "apm_modules").exists()
        assert yaml.safe_load((metadata / "apm.yml").read_text())["dependencies"] == {
            "mcp": list(configs.values()),
        }
        native = cwd / ".claude.json"
        assert not native.exists()
        if mode == "--no-frozen":
            assert not (metadata / "apm.lock.yaml").exists()
            (metadata / "apm.lock.yaml").write_text(yaml.safe_dump(_claude_lock_fixture(expected, configs)))
        else:
            assert mode == "--frozen"
            assert (metadata / "apm.lock.yaml").is_file()
        native.write_text('{"mcpServers":{"fixture":{"type":"stdio","command":"fixture"}}}')
        return profile_clients.ProcessResult(command, 0, b"", b"")

    monkeypatch.setattr(profile_clients.subprocess, "run", run)
    monkeypatch.setattr(profile_clients, "run_bounded", run)
    rows = profile_clients._replay_target(source, "claude", "fixture-apm", expected, common)
    assert rows == {"fixture": {"type": "stdio", "command": "fixture"}}
    assert [mode for mode, _cwd in calls] == ["--no-frozen", "--frozen"]
    assert all(not cwd.exists() for _, cwd in calls)
    assert (source / "apm.lock.yaml").read_bytes() == common


def test_claude_registry_rejects_different_endpoint(tmp_path, monkeypatch):
    logical = profile_clients.REGISTRY_DECLARATION
    expected = frozenset({logical})
    common = {"mcp_configs": {logical: {"name": logical}}}
    monkeypatch.setattr(profile_clients, "_shared_codex_candidate",
                        lambda *_args: {"atlassian-mcp-server": {"url": "https://example.invalid/mcp"}})
    rows = {"atlassian-mcp-server": {"type": "http", "url": "https://other.invalid/mcp"}}
    with pytest.raises(ProfileError, match="registry render differs"):
        profile_clients._validate_claude_registry(tmp_path, rows, expected, common)
