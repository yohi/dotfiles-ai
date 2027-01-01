"""Offline tests of profile publication guards and canonical Host projection."""
from __future__ import annotations

import errno
import hashlib
import json
import os
import runpy
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
APM_PIN = yaml.safe_load((ROOT / "apm.yml").read_text(encoding="utf-8"))[
    "x-versions"]["apm"]
sys.path.insert(0, str(ROOT / "_scripts"))
sys.path.insert(0, str(ROOT / "host/opencode2"))
import path_safety  # noqa: E402
from path_safety import (  # noqa: E402
    RUNTIME_PROFILE_RECEIPT, read_runtime_profile, require_runtime_profile, runtime_config_hashes,
)
import profile_deploy  # noqa: E402
from profile_deploy import prepare_host_projection, require_writer_profile  # noqa: E402
from profile_resolver import ProfileError, resolve_profile  # noqa: E402
from profile_stage import lock_inventory  # noqa: E402


def test_progress_forwarding_emits_only_allowlisted_events(capsys):
    raw = "\n".join([
        "PROFILE_PROGRESS: opencode,codex: install START",
        'mcp_servers.codegraph = {"command": "declaration-leak"}',
        "API_TOKEN=cred-like-value",
        "PROFILE_PROGRESS: codex: publish FAIL (3.2s)",
        "APM_HOST_V2_STOP: managed Host V2 writer failed",
        "Traceback (most recent call last):",
    ])

    profile_deploy._forward_progress(raw)

    err = capsys.readouterr().err
    assert "PROFILE_PROGRESS: opencode,codex: install START" in err
    assert "PROFILE_PROGRESS: codex: publish FAIL (3.2s)" in err
    assert "declaration-leak" not in err
    assert "cred-like-value" not in err
    assert "APM_HOST_V2_STOP" not in err
    assert "Traceback" not in err


def test_progress_forwarder_rejects_malformed_labels(capsys):
    for line in (
        "PROFILE_PROGRESS: opencode: UNEXPECTED extra (1.0s)",
        "xPROFILE_PROGRESS: opencode: START",
        "PROFILE_PROGRESS: opencode\ninjected: START",
        "PROFILE_PROGRESS: bad status IN PROGRESS",
    ):
        profile_deploy._forward_line(line)

    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("raw,code,expected", [
    ("", 1, "UNCLASSIFIED_HOST_FAILURE"),
    ("APM_HOST_V2_STOP: codex: existing MCP table needs owner reconciliation", 1,
     "CODEX_MCP_OWNER_RECONCILIATION_REQUIRED"),
    ("APM_HOST_V2_STOP: claude: existing MCP table changed outside profile writer", 1,
     "CLAUDE_MCP_OWNERSHIP_DRIFT"),
    ("APM_HOST_V2_STOP: antigravity: existing global config must use the canonical link", 1,
     "ANTIGRAVITY_NONCANONICAL_CLIENT_LINK"),
    ("APM_HOST_V2_STOP: Claude frozen replay changed the native MCP render", 1,
     "CLAUDE_NATIVE_RENDER_DRIFT"),
    ("APM_HOST_V2_STOP: Claude registry render differs from verified project endpoint", 1,
     "CLAUDE_REGISTRY_RENDER_MISMATCH"),
    ("APM_HOST_V2_STOP: claude: MCP stage inventory mismatch; private-value", 1,
     "CLAUDE_MCP_INVENTORY_MISMATCH"),
    ("APM_HOST_V2_STOP: unsafe client ownership receipt mode", 1,
     "INVALID_CLIENT_RECEIPT"),
    ("APM_HOST_V2_STOP: claude: existing MCP table changed outside profile writer secret", 1,
     "UNCLASSIFIED_HOST_FAILURE"),
    ("", -15, "APM_SIGNAL"),
    (f"APM_HOST_V2_STOP: APM version 0.39.0 does not match the manifest pin {APM_PIN}", 1,
     "APM_VERSION_MISMATCH"),
    ("ProfileError: codex: isolated frozen MCP replay failed (exit=1; "
     "reason=NETWORK_RESOLUTION_FAILED)", 1, "NETWORK_RESOLUTION_FAILED"),
    ("profile or lock changed: opencode: isolated replay modified the common lock", 1,
     "COMMON_LOCK_DRIFT"),
    ("generate-config: lock drift; private-detail-token", 1, "UNCLASSIFIED_HOST_FAILURE"),
])
def test_sync_failure_reason_is_allowlisted(raw, code, expected):
    assert profile_deploy._sync_failure_reason(raw, code, False) == expected
    assert profile_deploy._sync_failure_reason(raw, code, True) == "APM_TIMEOUT"


def test_sync_child_failure_carries_safe_summary(tmp_path, monkeypatch, capsys):
    from profile_process import ProcessResult

    monkeypatch.setenv("DOTFILES_V3_LOCK_FD", "99")
    raw = ("PROFILE_PROGRESS: opencode,codex: install FAIL (5.0s)\n"
           "ProfileError: opencode,codex: isolated frozen MCP replay failed "
           "(exit=1; reason=AUTHENTICATION_FAILED)\n"
           "private-child-token")

    def bounded(command, **kwargs):
        assert kwargs.get("pass_fds") == (99,)
        assert kwargs.get("timeout", 0) >= 300
        return ProcessResult(command, 1, "", raw, False)

    monkeypatch.setattr(profile_deploy, "run_bounded_streaming", bounded)

    with pytest.raises(ProfileError, match="exit=1, reason=AUTHENTICATION_FAILED") as exc:
        profile_deploy._run_sync_child("personal")

    message = str(exc.value)
    assert "remains pending" in message
    assert "rerun make sync" in message
    err = capsys.readouterr().err
    assert "SYNC_STOP" not in err
    assert "private-child-token" not in err
    assert "PROFILE_PROGRESS: profile sync: shared project and configured clients FAIL" in err

    monkeypatch.setattr(profile_deploy, "run_bounded_streaming",
                        lambda command, **kwargs: ProcessResult(command, 0, "", "", False))
    profile_deploy._run_sync_child("personal")
    err = capsys.readouterr().err
    assert "PROFILE_PROGRESS: profile sync: shared project and configured clients PASS" in err


def write_receipt(home, value):
    path = home / RUNTIME_PROFILE_RECEIPT
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    path.chmod(0o600)
    return path


def test_runtime_receipt_blocks_incomplete_or_drift(tmp_path, monkeypatch):
    monkeypatch.delenv("DOTFILES_AI_PROFILE", raising=False)
    monkeypatch.delenv("OPENCODE2_ALLOW_PROJECT_CONFIG", raising=False)
    require_runtime_profile(tmp_path)
    config = tmp_path / ".config/opencode-v2/opencode/opencode.json"
    config.parent.mkdir(parents=True)
    config.write_text("{}", encoding="utf-8")
    justice = config.parent / "justice.jsonc"
    justice.write_text("{}", encoding="utf-8")
    justice.chmod(0o600)
    write_receipt(tmp_path, {"profile": "work", "status": "pending"})
    with pytest.raises(RuntimeError, match="incomplete"):
        require_runtime_profile(tmp_path)
    with pytest.raises(ProfileError, match="legacy"):
        require_writer_profile(tmp_path, None)
    write_receipt(tmp_path, {
        "profile": "work", "status": "active", **runtime_config_hashes(tmp_path),
    })
    require_runtime_profile(tmp_path)
    monkeypatch.setenv("DOTFILES_AI_PROFILE", "personal")
    with pytest.raises(RuntimeError, match="differs"):
        require_runtime_profile(tmp_path)
    monkeypatch.setenv("DOTFILES_AI_PROFILE", "work")
    monkeypatch.setenv("OPENCODE2_ALLOW_PROJECT_CONFIG", "1")
    with pytest.raises(RuntimeError, match="overrides"):
        require_runtime_profile(tmp_path)
    monkeypatch.delenv("OPENCODE2_ALLOW_PROJECT_CONFIG")
    justice.write_text('{"changed": true}', encoding="utf-8")
    with pytest.raises(RuntimeError, match="changed"):
        require_runtime_profile(tmp_path)
    justice.write_text("{}", encoding="utf-8")
    config.write_text('{"changed": true}', encoding="utf-8")
    with pytest.raises(RuntimeError, match="changed"):
        require_runtime_profile(tmp_path)


def test_unsafe_receipt(tmp_path):
    path = write_receipt(tmp_path, {"profile": "work", "status": "pending"})
    path.chmod(0o644)
    with pytest.raises(RuntimeError, match="unsafe"):
        read_runtime_profile(tmp_path)


def test_explicit_profile_requires_receipt(tmp_path, monkeypatch):
    monkeypatch.setenv("DOTFILES_AI_PROFILE", "work")
    with pytest.raises(RuntimeError, match="not deployed"):
        require_runtime_profile(tmp_path)
    with pytest.raises(ProfileError, match="pending"):
        require_writer_profile(tmp_path, "work")


@pytest.mark.parametrize("name", ["personal", "work"])
def test_host_writer_projection_preserves_stage(tmp_path, name):
    contract = runpy.run_path(str(ROOT / "_scripts/generate-config.py"))
    manifest = contract["load_manifest"](ROOT / "apm.yml")
    lock_bytes = (ROOT / "apm.lock.yaml").read_bytes()
    (tmp_path / "apm.lock.yaml").write_bytes(lock_bytes)
    inventory = lock_inventory(yaml.safe_load(lock_bytes), manifest)["opencode"]
    rows = {key: {"type": "local", "command": ["fixture"]} for key in inventory}
    original = json.dumps(rows, sort_keys=True)
    rendered, projected = prepare_host_projection(
        ROOT / "apm.yml", tmp_path, manifest, name, rows,
        contract["render_profile_host_config"],
    )
    selected = inventory & resolve_profile(manifest, name).mcp
    assert len([r for r in projected.values() if not r.get("disabled", False)]) == len(selected)
    assert set(projected) == selected
    assert json.dumps(rows, sort_keys=True) == original
    contract["validate_config"]({**rendered, "mcp": {"servers": projected}})
    assert (tmp_path / "apm.lock.yaml").read_bytes() == lock_bytes
    if name == "work":
        assert set(rendered["providers"]) == {"amazon-bedrock"}
    (tmp_path / "apm.lock.yaml").write_bytes(b"invalid")
    with pytest.raises(ProfileError, match="lock mismatch"):
        prepare_host_projection(
            ROOT / "apm.yml", tmp_path, manifest, name, rows,
            contract["render_profile_host_config"],
        )


@pytest.mark.parametrize("legacy_first", [False, True])
def test_canonical_writer_switches_profile_without_changing_raw_stage(tmp_path, monkeypatch, legacy_first):
    import argparse

    home = tmp_path / "home"
    home.mkdir()
    stage = tmp_path / "stage"
    stage.mkdir()
    contract = runpy.run_path(str(ROOT / "_scripts/generate-config.py"))
    manifest = contract["load_manifest"](ROOT / "apm.yml")
    lock_bytes = (ROOT / "apm.lock.yaml").read_bytes()
    (stage / "apm.lock.yaml").write_bytes(lock_bytes)
    inventory = lock_inventory(yaml.safe_load(lock_bytes), manifest)["opencode"]
    rows = {key: {"type": "local", "command": ["fixture"]} for key in inventory}
    raw = json.dumps({"mcp": {"servers": rows}})
    (stage / "opencode.json").write_text(raw, encoding="utf-8")
    monkeypatch.setattr("profile_deploy.read_profile_value", lambda root: None)
    monkeypatch.setattr("profile_deploy.require_profile_quiescence", lambda root: None)
    apm = contract["_load_sync_apm"]()
    for index, name in enumerate(("personal", "work", "personal")):
        monkeypatch.setenv("DOTFILES_AI_PROFILE", name)
        write_receipt(home, {"profile": name, "status": "pending"})
        contract["_host_apply"](argparse.Namespace(
            manifest=ROOT / "apm.yml", stage=stage, home=home,
            runtime_profile=name, apm_version=APM_PIN,
        ))
        path = home / ".config/opencode-v2/opencode/opencode.json"
        current = json.loads(path.read_text())
        live = current["mcp"]["servers"]
        expected = inventory & resolve_profile(manifest, name).mcp
        assert set(live) == expected
        assert len(live) == len(expected)
        assert all(not row.get("disabled", False) for row in live.values())
        state_path = path.parent / apm.APM_STATE_FILE
        state = json.loads(state_path.read_text())
        assert state["projected_mcp"] == sorted(expected)
        assert (Path(state["snapshot"]) / "opencode.json").read_text() == raw
        apm.validate_receipt(home, state, live)
        with pytest.raises(RuntimeError, match="ownership mismatch"):
            apm.validate_receipt(home, state, {**live, "foreign": {}})
        with pytest.raises(RuntimeError, match="ownership mismatch"):
            apm.validate_receipt(home, state, {k: v for k, v in live.items() if k != next(iter(live))})
        with pytest.raises(RuntimeError, match="ownership mismatch"):
            apm.validate_receipt(home, {**state, "projected_mcp": [*sorted(expected), "foreign"]},
                                 {**live, "foreign": {}})
        with pytest.raises(RuntimeError, match="receipt is invalid"):
            apm.validate_receipt(home, {**state, "projected_mcp": ["duplicate", "duplicate"]}, live)
        if legacy_first and index == 0:
            # Emulate the prior Profile writer's complete disabled-row table
            # and old receipt, then let the next canonical sync migrate it.
            current["mcp"]["servers"] = {
                k: v if k in expected else {**v, "disabled": True} for k, v in rows.items()
            }
            del state["projected_mcp"]
            path.write_text(json.dumps(current))
            state_path.write_text(json.dumps(state))
            apm.validate_receipt(home, state, current["mcp"]["servers"])
            with pytest.raises(RuntimeError, match="ownership mismatch"):
                apm.validate_receipt(home, state, live)
        if name == "work":
            assert set(current["providers"]) == {"amazon-bedrock"}
        assert (stage / "opencode.json").read_text() == raw
        assert read_runtime_profile(home) == {"profile": name, "status": "pending"}


def _service_registration(home):
    path = home / path_safety.PRIVATE_STATE_DIR / "service-test.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"url": "http://127.0.0.1:49376", "password": "fixture-secret"}))
    path.chmod(0o600)
    launcher = home / ".local/bin/opencode"
    launcher.parent.mkdir(parents=True)
    launcher.write_text("#!/bin/sh\nexit 0\n")
    launcher.chmod(0o700)
    return path, launcher


class _FixtureSocket:
    def __init__(self, result):
        self.result = result

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def settimeout(self, _timeout):
        pass

    def connect_ex(self, endpoint):
        assert endpoint == ("127.0.0.1", 49376)
        return self.result


@pytest.mark.parametrize("port_result", [errno.ECONNREFUSED, 0, errno.ETIMEDOUT])
def test_retained_service_registration_requires_stopped_and_closed(tmp_path, monkeypatch, port_result):
    path, launcher = _service_registration(tmp_path)
    before = path.read_bytes()
    checks = []

    def native_status(command, **kwargs):
        assert command == [str(launcher), "service", "status"]
        assert kwargs["timeout"] == 10
        assert kwargs["env"]["HOME"] == str(tmp_path)
        assert kwargs["env"]["OPENCODE2_ALLOW_PROJECT_CONFIG"] == "0"
        return subprocess.CompletedProcess(command, 0, b"stopped\n", b"")

    monkeypatch.setattr(path_safety.subprocess, "run", native_status)
    monkeypatch.setattr(path_safety.socket, "socket", lambda *_args: _FixtureSocket(port_result))
    monkeypatch.setattr(path_safety, "_require_no_private_processes", lambda home: checks.append(home))
    if port_result == errno.ECONNREFUSED:
        path_safety.require_profile_quiescence(tmp_path)
        assert checks == [tmp_path]
    else:
        with pytest.raises(path_safety.ProfileQuiescenceError, match="endpoint"):
            path_safety.require_profile_quiescence(tmp_path)
        assert checks == []
    assert path.read_bytes() == before


@pytest.mark.parametrize("code,stdout,stderr", [
    (0, b"http://127.0.0.1:49376\n", b""),
    (1, b"stopped\n", b""),
    (0, b"unknown\n", b""),
    (0, b"stopped\n", b"fixture-secret"),
])
def test_uncertain_native_status_fails_closed(tmp_path, monkeypatch, code, stdout, stderr):
    path, _ = _service_registration(tmp_path)
    before = path.read_bytes()
    monkeypatch.setattr(
        path_safety.subprocess, "run",
        lambda command, **_kwargs: subprocess.CompletedProcess(command, code, stdout, stderr),
    )
    with pytest.raises(path_safety.ProfileQuiescenceError) as err:
        path_safety.require_profile_quiescence(tmp_path)
    assert "fixture-secret" not in str(err.value)
    assert path.read_bytes() == before


def test_status_timeout_fails_closed(tmp_path, monkeypatch):
    _service_registration(tmp_path)

    def timeout(command, **_kwargs):
        raise subprocess.TimeoutExpired(command, 10)

    monkeypatch.setattr(path_safety.subprocess, "run", timeout)
    with pytest.raises(path_safety.ProfileQuiescenceError, match="probe failed"):
        path_safety.require_profile_quiescence(tmp_path)


def test_stopped_service_still_checks_private_processes(tmp_path, monkeypatch):
    _service_registration(tmp_path)
    monkeypatch.setattr(path_safety, "_require_native_service_stopped", lambda home: None)
    monkeypatch.setattr(path_safety, "_require_registration_endpoints_closed", lambda paths: None)

    def running(_home):
        raise path_safety.ProfileQuiescenceError("exit running private OpenCode sessions")

    monkeypatch.setattr(path_safety, "_require_no_private_processes", running)
    with pytest.raises(path_safety.ProfileQuiescenceError, match="exit running"):
        path_safety.require_profile_quiescence(tmp_path)


def test_profile_cli_reports_safe_quiescence_reason(monkeypatch, capsys):
    import profile_deploy

    monkeypatch.setattr(sys, "argv", ["profile_deploy.py"])

    def blocked(_home):
        raise path_safety.ProfileQuiescenceError("native service status is uncertain")

    monkeypatch.setattr(profile_deploy, "apply_profile", blocked)
    assert profile_deploy.main() == 1
    assert "PROFILE_SYNC_STOP: native service status is uncertain" in capsys.readouterr().err


@pytest.mark.parametrize("argv,exe,comm,deny_argv,deny_exe,blocked", [
    (b"/usr/bin/chrome\0", "/usr/bin/chrome", b"chrome", False, True, False),
    (b"/usr/bin/chrome\0", "/usr/bin/chrome", b"chrome", True, True, False),
    (b"/usr/bin/node\0other.js\0", "/usr/bin/node", b"node", False, True, False),
    (b"/usr/bin/node\0PRIVATE/bin/opencode\0", "/usr/bin/node", b"node", False, True, True),
    (b"opencode\0", "PRIVATE/bin/opencode", b"opencode", True, False, True),
    (b"opencode\0", "/usr/bin/bun", b"opencode", False, True, True),
    (b"opencode\0", "/usr/bin/bun", b"opencode", True, True, True),
    (b"/usr/bin/bun\0", "/usr/bin/bun", b"bun", True, True, True),
    (b"other\0", "/usr/bin/other", b"", True, True, True),
    (b"/usr/bin/opencode\0", "/usr/bin/opencode", b"opencode", False, False, False),
])
def test_process_quiescence_uses_independent_evidence(
    tmp_path, monkeypatch, argv, exe, comm, deny_argv, deny_exe, blocked,
):
    home = tmp_path / "home"
    home.mkdir()
    proc = tmp_path / "proc"
    pid = proc / str(os.getpid() + 1000000)
    pid.mkdir(parents=True)
    prefix = str(home / f".local/opt/opencode-v2-{path_safety.VERSION}")
    (pid / "cmdline").write_bytes(argv.replace(b"PRIVATE", os.fsencode(prefix)))
    (pid / "comm").write_bytes(comm + b"\n")
    (pid / "exe").symlink_to(exe.replace("PRIVATE", prefix))
    real_open = Path.open
    real_readlink = os.readlink

    def guarded_open(path, *args, **kwargs):
        if deny_argv and path == pid / "cmdline":
            raise PermissionError("fixture")
        return real_open(path, *args, **kwargs)

    def guarded_readlink(path, *args, **kwargs):
        if deny_exe and Path(path) == pid / "exe":
            raise PermissionError("fixture")
        return real_readlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded_open)
    monkeypatch.setattr(os, "readlink", guarded_readlink)
    if blocked:
        with pytest.raises(path_safety.ProfileQuiescenceError, match=f"PID {pid.name}"):
            path_safety._require_no_private_processes(home, proc)
    else:
        path_safety._require_no_private_processes(home, proc)


def test_disappeared_process_is_not_a_blocker(tmp_path):
    path_safety._require_process_quiescent(tmp_path / "123", "/private/")


def test_proc_visibility_required(tmp_path):
    with pytest.raises(path_safety.ProfileQuiescenceError, match="Linux process visibility"):
        path_safety._require_no_private_processes(tmp_path, tmp_path / "missing-proc")


@pytest.mark.parametrize("argv,comm,exe,blocked", [
    ([b"/home/user/.local/bin/sbx", b"exec", b"-it", b"oc2-v2"], b"sbx", "/usr/bin/sbx", True),
    ([b"/usr/bin/sbx", b"version"], b"sbx", "/usr/bin/sbx", False),
    ([b"/usr/bin/other", b"exec"], b"other", "/usr/bin/other", False),
])
def test_profile_quiescence_rejects_active_sandbox_exec(
    tmp_path, monkeypatch, argv, comm, exe, blocked,
):
    home = tmp_path / "home"
    home.mkdir()
    proc = tmp_path / "proc"
    pid = proc / str(os.getpid() + 1000000)
    pid.mkdir(parents=True)
    (pid / "cmdline").write_bytes(b"\0".join(argv) + b"\0")
    (pid / "comm").write_bytes(comm + b"\n")
    (pid / "exe").symlink_to(exe)
    monkeypatch.setattr(path_safety, "_process_args", lambda _path: argv)
    monkeypatch.setattr(path_safety, "_process_executable", lambda _path: exe)
    monkeypatch.setattr(path_safety, "_owned_process", lambda _path: True)
    monkeypatch.setattr(path_safety, "_require_process_quiescent", lambda *_args: None)
    if blocked:
        with pytest.raises(path_safety.ProfileQuiescenceError, match="Sandbox"):
            path_safety._require_no_private_processes(home, proc)
    else:
        path_safety._require_no_private_processes(home, proc)


def test_profile_quiescence_rejects_unreadable_sandbox_process_evidence(
    tmp_path, monkeypatch,
):
    pid = tmp_path / "1234567"
    pid.mkdir()
    (pid / "comm").write_bytes(b"sbx\n")
    monkeypatch.setattr(path_safety, "_owned_process", lambda _path: True)
    monkeypatch.setattr(path_safety, "_process_args", lambda _path: None)
    monkeypatch.setattr(path_safety, "_process_executable", lambda _path: None)
    with pytest.raises(path_safety.ProfileQuiescenceError, match="Sandbox"):
        path_safety._require_sandbox_exec_quiescent(pid)


@pytest.mark.parametrize("hostname,port", [
    ("example.invalid", 49376), ("127.0.0.2", 49376),
    ("127.0.0.1", 0), ("::1", 65536),
])
def test_loopback_probe_rejects_invalid_destination_before_socket(monkeypatch, hostname, port):
    def unexpected(*args):
        pytest.fail("invalid destination reached socket creation")

    monkeypatch.setattr(path_safety.socket, "socket", unexpected)
    with pytest.raises(ValueError):
        path_safety._probe_loopback(hostname, port)


def test_loopback_probe_ipv6_uses_literal_address(monkeypatch):
    class FixtureSocket(_FixtureSocket):
        def connect_ex(self, endpoint):
            assert endpoint == ("::1", 49376)
            return errno.ECONNREFUSED

    def create(family, kind):
        assert family == path_safety.socket.AF_INET6
        assert kind == path_safety.socket.SOCK_STREAM
        return FixtureSocket(errno.ECONNREFUSED)

    monkeypatch.setattr(path_safety.socket, "socket", create)
    assert path_safety._probe_loopback("::1", 49376) == errno.ECONNREFUSED


def test_justice_preflight_preserves_unknown_content(tmp_path, monkeypatch):
    config = tmp_path / ".config/opencode-v2/opencode"
    config.mkdir(parents=True)
    path = config / "justice.jsonc"
    path.write_bytes(b"owner local edits")
    with pytest.raises(ProfileError, match="back up and reconcile"):
        profile_deploy._justice_preflight(tmp_path, b"candidate")
    assert path.read_bytes() == b"owner local edits"
    old = b"previous tracked configuration"
    path.write_bytes(old)
    blob = hashlib.sha1(f"blob {len(old)}".encode("ascii") + bytes(1) + old,
                       usedforsecurity=False).hexdigest()
    monkeypatch.setattr(profile_deploy, "_LEGACY_JUSTICE_BLOBS", frozenset({blob}))
    assert profile_deploy._justice_preflight(tmp_path, b"candidate") == old
    path.write_bytes(b"previous managed projection")
    write_receipt(tmp_path, {
        "profile": "work", "status": "pending",
        "justice_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    })
    assert profile_deploy._justice_preflight(tmp_path, b"candidate") == path.read_bytes()


def test_justice_publication_rechecks_bytes(tmp_path, monkeypatch):
    directory = tmp_path / "opencode"
    directory.mkdir()
    monkeypatch.setattr(profile_deploy, "ROOT", tmp_path)
    monkeypatch.setattr(profile_deploy, "config_directory", lambda _home: directory)
    path = directory / "justice.jsonc"
    path.write_bytes(b"previous")
    with pytest.raises(ProfileError, match="changed"):
        profile_deploy._publish_justice(tmp_path, b"stale", b"candidate")
    assert path.read_bytes() == b"previous"
    profile_deploy._publish_justice(tmp_path, b"previous", b"candidate")
    assert path.read_bytes() == b"candidate"
    assert path.stat().st_mode & 0o777 == 0o600
