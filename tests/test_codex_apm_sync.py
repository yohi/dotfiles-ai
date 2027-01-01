import os
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml


REPO_ROOT = Path(__file__).resolve().parents[1]


def test_setup_codex_preserves_existing_config_and_links_apm_output(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    global_config = home / ".codex" / "config.toml"
    global_config.parent.mkdir(parents=True)
    original_config = (
        'model = "private-model"\n[projects."/workspace"]\ntrust_level = "trusted"\n'
    )
    global_config.write_text(original_config, encoding="utf-8")

    apm_root = tmp_path / "project"
    apm_call_log = tmp_path / "apm-call.txt"
    fake_apm = tmp_path / "fake-apm"
    fake_apm.write_text(
        "#!/bin/sh\n"
        'printf \'%s\\n\' "$*" > "$APM_CALL_LOG"\n'
        'root="$PWD"\n'
        'while [ "$#" -gt 0 ]; do\n'
        '  if [ "$1" = "--root" ]; then shift; root="$1"; fi\n'
        "  shift\n"
        "done\n"
        'printf \'\\n[mcp_servers.registry-server]\\ncommand = "mock"\\nargs = []\\n\' >> "$root/.codex/config.toml"\n',
        encoding="utf-8",
    )
    fake_apm.chmod(0o755)

    result = subprocess.run(
        [
            "make",
            "--no-print-directory",
            "setup-codex",
            f"HOME_DIR={home}",
            f"CODEX_APM_ROOT={apm_root}",
            f"APM_COMMAND={fake_apm}",
        ],
        cwd=REPO_ROOT,
        env={**os.environ, "APM_CALL_LOG": str(apm_call_log)},
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    apm_config = apm_root / ".codex" / "config.toml"
    assert global_config.is_symlink()
    assert global_config.resolve() == apm_config.resolve()
    installed_config = tomllib.loads(apm_config.read_text(encoding="utf-8"))
    assert installed_config["model"] == "private-model"
    assert installed_config["projects"]["/workspace"]["trust_level"] == "trusted"
    assert "registry-server" in installed_config["mcp_servers"]
    apm_args = apm_call_log.read_text(encoding="utf-8")
    assert "--only mcp" in apm_args
    # F-003: the frozen replay is scoped to the Codex target so APM stops
    # regenerating retired repository-root artifacts (V1 opencode.json).
    assert "--target codex" in apm_args
    assert "--frozen" in apm_args
    backups = list(global_config.parent.glob("config.toml.bak.*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == original_config


def test_setup_codex_replays_frozen_mcp_on_existing_project_config(
    tmp_path: Path,
) -> None:
    """F-003: an already-generated .codex/config.toml no longer disables the
    APM sync. setup-codex replays the frozen MCP projection (--target codex:
    no lockfile rewrite, no retired root artifacts) so SSOT MCP changes reach
    the deployed project output."""
    home = tmp_path / "home"
    global_config = home / ".codex" / "config.toml"
    global_config.parent.mkdir(parents=True)
    global_config.write_text('model = "user-model"\n', encoding="utf-8")
    apm_root = tmp_path / "project"
    apm_config = apm_root / ".codex" / "config.toml"
    apm_config.parent.mkdir(parents=True)
    apm_config.write_text(
        'model = "user-model"\n', encoding="utf-8")

    apm_call_log = tmp_path / "apm-call.txt"
    fake_apm = tmp_path / "fake-apm"
    fake_apm.write_text(
        "#!/bin/sh\n"
        'printf \'%s\\n\' "$*" > "$APM_CALL_LOG"\n'
        'root="$PWD"\n'
        'while [ "$#" -gt 0 ]; do\n'
        '  if [ "$1" = "--root" ]; then shift; root="$1"; fi\n'
        "  shift\n"
        "done\n"
        'printf \'\\n[mcp_servers.registry-server]\\ncommand = "mock"\\nargs = []\\n\' >> "$root/.codex/config.toml"\n',
        encoding="utf-8",
    )
    fake_apm.chmod(0o755)

    result = subprocess.run(
        [
            "make",
            "--no-print-directory",
            "setup-codex",
            f"HOME_DIR={home}",
            f"CODEX_APM_ROOT={apm_root}",
            f"APM_COMMAND={fake_apm}",
        ],
        cwd=REPO_ROOT,
        env={**os.environ, "APM_CALL_LOG": str(apm_call_log)},
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    apm_args = apm_call_log.read_text(encoding="utf-8") if apm_call_log.exists() else ""
    assert "--frozen" in apm_args, ("the existing project output must be "
                                    "refreshed through the frozen replay")
    assert "--only mcp" in apm_args
    assert "--target codex" in apm_args
    assert global_config.is_symlink()
    assert global_config.resolve() == apm_config.resolve()
    installed_config = tomllib.loads(apm_config.read_text(encoding="utf-8"))
    assert installed_config["model"] == "user-model", (
        "the existing Codex settings must be preserved by the replay")
    assert "registry-server" in installed_config["mcp_servers"]
    backups = list(global_config.parent.glob("config.toml.bak.*"))
    assert len(backups) == 1


def test_apm_manifest_targets_cover_linked_mcp_clients() -> None:
    manifest = yaml.safe_load((REPO_ROOT / "apm.yml").read_text(encoding="utf-8"))
    assert {"opencode", "codex"}.issubset(set(manifest["targets"]))
    # antigravity is explicit-only in apm-cli (triggers UnknownTargetError if declared in apm.yml targets)
    assert "antigravity" not in manifest["targets"]


def test_setup_codex_backs_up_a_conflicting_config_symlink(tmp_path: Path) -> None:
    home = tmp_path / "home"
    global_config = home / ".codex" / "config.toml"
    global_config.parent.mkdir(parents=True)
    custom_config = tmp_path / "custom-config.toml"
    custom_config.write_text('model = "custom-model"\n', encoding="utf-8")
    global_config.symlink_to(custom_config)

    apm_root = tmp_path / "project"
    apm_config = apm_root / ".codex" / "config.toml"
    apm_config.parent.mkdir(parents=True)
    apm_config.write_text('model = "apm-model"\n', encoding="utf-8")

    # F-003: setup-codex always replays the APM MCP projection, so this
    # backup-contract test stubs APM instead of running the real CLI
    # (an empty CODEX_APM_ROOT carries no lockfile for --frozen).
    fake_apm = tmp_path / "fake-apm"
    fake_apm.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_apm.chmod(0o755)

    result = subprocess.run(
        [
            "make",
            "--no-print-directory",
            "setup-codex",
            f"HOME_DIR={home}",
            f"CODEX_APM_ROOT={apm_root}",
            f"APM_COMMAND={fake_apm}",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert global_config.is_symlink()
    assert global_config.resolve() == apm_config.resolve()
    backups = list(global_config.parent.glob("config.toml.bak.*"))
    assert len(backups) == 1
    assert backups[0].is_symlink()
    assert backups[0].resolve() == custom_config.resolve()


@pytest.mark.parametrize(
    "target, install_marker",
    [
        # V3-R2-F002: the Antigravity targets install through the isolated
        # frozen replay runner instead of a direct apm install.
        ("sync-antigravity", "sync_antigravity_mcp.py"),
        ("sync-antigravity-mcp", "sync_antigravity_mcp.py"),
        ("sync-codex-apm-mcp", "apm install"),
    ],
)
def test_apm_install_targets_seed_codex_config_first(
    tmp_path: Path,
    target: str,
    install_marker: str,
) -> None:
    home = tmp_path / "home"
    global_config = home / ".codex" / "config.toml"
    global_config.parent.mkdir(parents=True)
    global_config.write_text('model = "user-model"\n', encoding="utf-8")
    apm_config = tmp_path / "project" / ".codex" / "config.toml"

    result = subprocess.run(
        [
            "make",
            "--no-print-directory",
            "-n",
            target,
            f"HOME_DIR={home}",
            f"CODEX_APM_ROOT={tmp_path / 'project'}",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    seed_command = f'cp -p "{global_config}" "{apm_config}"'
    assert seed_command in result.stdout
    assert result.stdout.index(seed_command) < result.stdout.index(
        install_marker)
    if install_marker == "apm install":
        assert "--frozen" in result.stdout, (
            "the Codex MCP projection must stay a frozen replay")


@pytest.mark.parametrize(
    "target",
    [
        "apm-install",
        "sync-agents-run",
        "sync-mcp",
        "sync-apm-all",
    ],
)
def test_v3_sync_delegation_aliases_dry_run_without_install(
    tmp_path: Path,
    target: str,
) -> None:
    """v3: legacy entries thin-delegate to the locked canonical sync. A
    dry-run must execute nothing: no seed copy, no implicit apm install."""
    result = subprocess.run(
        [
            "make",
            "--no-print-directory",
            "-n",
            target,
            f"HOME_DIR={tmp_path / 'home'}",
            f"CODEX_APM_ROOT={tmp_path / 'project'}",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "apm install" not in result.stdout
    assert "cp -p" not in result.stdout
    assert "sync-impl" in result.stdout
