from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "_scripts"))
from profile_legacy_guard import (  # noqa: E402
    require_legacy_allowed,
    read_profile_value,
    run_managed_link,
)
from profile_resolver import ProfileError  # noqa: E402
from v3_apply_lock import apply_lock  # noqa: E402


def test_legacy_allowed_without_profile_declaration(tmp_path, monkeypatch):
    monkeypatch.delenv("DOTFILES_AI_PROFILE", raising=False)
    home = tmp_path / "home"
    home.mkdir()
    require_legacy_allowed(tmp_path, home)


@pytest.mark.parametrize("value", ["work", "personal", "unknown", "", '"work'])
def test_env_profile_declaration_blocks_legacy_writer(tmp_path, monkeypatch, value):
    monkeypatch.delenv("DOTFILES_AI_PROFILE", raising=False)
    home = tmp_path / "home"
    home.mkdir()
    (tmp_path / ".env").write_text(
        f"DOTFILES_AI_PROFILE={value}\n", encoding="utf-8",
    )
    with pytest.raises((RuntimeError, ProfileError)):
        require_legacy_allowed(tmp_path, home)


def test_environment_profile_blocks_legacy_writer(tmp_path, monkeypatch):
    monkeypatch.setenv("DOTFILES_AI_PROFILE", "personal")
    home = tmp_path / "home"
    home.mkdir()
    with pytest.raises(RuntimeError):
        require_legacy_allowed(tmp_path, home)


def test_profile_literal_reader_does_not_evaluate_env_shell(tmp_path):
    marker = tmp_path / "should-not-exist"
    (tmp_path / ".env").write_text(
        f"export DOTFILES_AI_PROFILE='personal' # literal\n"
        f"touch {marker}\n",
        encoding="utf-8",
    )
    assert read_profile_value(tmp_path) == "personal"
    assert not marker.exists()


def test_profile_guard_import_does_not_require_yaml(tmp_path):
    script = """
import importlib.abc
import sys
class BlockYaml(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == \"yaml\" or fullname.startswith(\"yaml.\"):
            raise AssertionError(\"profile guard must not import YAML\")
sys.meta_path.insert(0, BlockYaml())
sys.path.insert(0, sys.argv[1])
import profile_legacy_guard
assert profile_legacy_guard.read_profile_value(__import__(\"pathlib\").Path(sys.argv[2])) is None
"""
    subprocess.run(
        [sys.executable, "-c", script, str(ROOT / "_scripts"), str(tmp_path)],
        check=True,
    )


@pytest.mark.parametrize("status", ["active", "pending"])
def test_runtime_profile_receipt_blocks_legacy_writer(tmp_path, monkeypatch, status):
    monkeypatch.delenv("DOTFILES_AI_PROFILE", raising=False)
    home = tmp_path / "home"
    receipt = home / ".config/opencode-v2/.runtime-profile.json"
    receipt.parent.mkdir(parents=True)
    receipt.write_text(json.dumps({"profile": "personal", "status": status}))
    receipt.chmod(0o600)
    with pytest.raises(RuntimeError):
        require_legacy_allowed(tmp_path, home)


def test_invalid_receipt_fails_closed(tmp_path, monkeypatch):
    monkeypatch.delenv("DOTFILES_AI_PROFILE", raising=False)
    home = tmp_path / "home"
    receipt = home / ".config/opencode-v2/.runtime-profile.json"
    receipt.parent.mkdir(parents=True)
    receipt.write_text("{")
    receipt.chmod(0o600)
    with pytest.raises((RuntimeError, ValueError)):
        require_legacy_allowed(tmp_path, home)


def test_legacy_writer_lock_conflicts_with_apply_writer(tmp_path, monkeypatch):
    for name in (
        "DOTFILES_AI_PROFILE",
        "DOTFILES_V3_LOCK_FD",
        "DOTFILES_V3_SHARED_LOCK_FD",
    ):
        monkeypatch.delenv(name, raising=False)
    script = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from v3_apply_lock import apply_lock
with apply_lock(Path(sys.argv[2])):
    print("LOCKED", flush=True)
    sys.stdin.readline()
"""
    env = os.environ.copy()
    process = subprocess.Popen(
        [sys.executable, "-c", script, str(ROOT / "_scripts"), str(tmp_path)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, env=env,
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline().strip() == "LOCKED"
        with pytest.raises(RuntimeError, match="another apply/sync"):
            from profile_legacy_guard import legacy_writer_lock

            with legacy_writer_lock(ROOT, tmp_path):
                pytest.fail("legacy writer entered during a profile apply")
    finally:
        if process.stdin is not None:
            process.stdin.write("\n")
            process.stdin.flush()
        process.wait(timeout=10)


def test_managed_mcp_link_refuses_profile_without_canonical_lock(tmp_path, monkeypatch):
    monkeypatch.delenv("DOTFILES_AI_PROFILE", raising=False)
    monkeypatch.delenv("DOTFILES_V3_LOCK_FD", raising=False)
    root = tmp_path / "repo"
    home = tmp_path / "home"
    root.mkdir()
    home.mkdir()
    (root / ".env").write_text("DOTFILES_AI_PROFILE=personal\n")
    receipt = home / ".config/opencode-v2/.runtime-profile.json"
    receipt.parent.mkdir(parents=True)
    receipt.write_text(json.dumps({"profile": "personal", "status": "pending"}))
    receipt.chmod(0o600)
    target = tmp_path / "linked"
    with pytest.raises(RuntimeError, match="canonical sync lock"):
        run_managed_link(
            root, home,
            [sys.executable, "-c", "from pathlib import Path; Path(r'{}').touch()".format(target)],
        )
    assert not target.exists()


def test_managed_mcp_link_runs_under_matching_canonical_lock(tmp_path, monkeypatch):
    for name in (
        "DOTFILES_AI_PROFILE",
        "DOTFILES_V3_LOCK_FD",
        "DOTFILES_V3_SHARED_LOCK_FD",
    ):
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / "repo"
    home = tmp_path / "home"
    root.mkdir()
    home.mkdir()
    (root / ".env").write_text("DOTFILES_AI_PROFILE=personal\n")
    receipt = home / ".config/opencode-v2/.runtime-profile.json"
    receipt.parent.mkdir(parents=True)
    receipt.write_text(json.dumps({"profile": "personal", "status": "pending"}))
    receipt.chmod(0o600)
    target = tmp_path / "linked"
    command = [
        sys.executable, "-c",
        "from pathlib import Path; Path(r'{}').touch()".format(target),
    ]
    with apply_lock(home):
        assert run_managed_link(root, home, command) == 0
    assert target.is_file()
