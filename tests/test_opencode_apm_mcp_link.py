import os
import subprocess
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
V2_FIXED_CONFIG_ROOT = ".config/opencode-v2/opencode"


def test_setup_opencode_leaves_apm_managed_config_to_host_owner(
    tmp_path: Path,
) -> None:
    """v3: opencode.json / AGENTS.md / skills / commands in the V2 private
    config dir are owned by host/opencode2/sync_apm.py (APM stage adapter,
    design §119 single writer). setup-opencode must not replace them.

    A-8 / M-20: the link mechanism is exercised on the default fixed config
    root under a tmp HOME (the only root the V2 launcher reads)."""
    home = tmp_path / "home"
    home.mkdir()
    config_dir = home / V2_FIXED_CONFIG_ROOT
    config_dir.mkdir(parents=True)
    # The APM-managed opencode.json is deployed by sync_apm.py as a regular
    # file (chmod 600); setup-opencode is a different writer and must keep it.
    managed_mcp_config = config_dir / "opencode.json"
    managed_bytes = '{"mcp":{}}\n'
    managed_mcp_config.write_text(managed_bytes, encoding="utf-8")
    managed_mcp_config.chmod(0o600)
    env = os.environ.copy()
    env["HOME"] = str(home)
    result = subprocess.run(
        [
            "make",
            "--no-print-directory",
            "setup-opencode",
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    # The APM-managed config is preserved verbatim: ownership stayed with
    # sync_apm.py, and setup-opencode never rewrites opencode.json.
    assert managed_mcp_config.read_text(encoding="utf-8") == managed_bytes, (
        "the APM-managed opencode.json must stay untouched by setup-opencode")
    assert managed_mcp_config.stat().st_mode & 0o777 == 0o600
    assert list(config_dir.glob("opencode.json.bak.*")) == []
    assert not (config_dir / "AGENTS.md").exists()
    # The dotfiles-owned user config is still deployed to the fixed root.
    assert (config_dir / "opencode.jsonc").resolve() == (
        REPO_ROOT / "opencode" / "opencode.jsonc"
    ).resolve()


def test_setup_opencode_refuses_a_non_default_config_dir_before_writes(
    tmp_path: Path,
) -> None:
    """A-8 / M-20: the V2 launcher reads only the fixed config root
    (XDG_CONFIG_HOME=$HOME/.config/opencode-v2), so overriding
    OPENCODE_CONFIG_DIR would deploy config the launcher never reads.
    Such an override must fail closed before any write."""
    home = tmp_path / "home"
    home.mkdir()
    redirected = tmp_path / "elsewhere-config"
    env = os.environ.copy()
    env["HOME"] = str(home)
    result = subprocess.run(
        [
            "make",
            "--no-print-directory",
            "setup-opencode",
            f"OPENCODE_CONFIG_DIR={redirected}",
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0, result.stdout + result.stderr
    output = result.stdout + result.stderr
    assert "OPENCODE_CONFIG_DIR" in output
    assert "固定" in output, "the refusal must name the fixed root contract"
    assert not redirected.exists(), "no write may happen before the refusal"
    assert not (home / ".opencode").exists()
    assert not (home / ".omo").exists()
