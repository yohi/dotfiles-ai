import json
import os
import subprocess
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]


def test_setup_opencode_leaves_apm_managed_config_to_host_owner(
    tmp_path: Path,
) -> None:
    """v3: opencode.json / AGENTS.md / skills / commands in the V2 private
    config dir are owned by host/opencode2/sync_apm.py (APM stage adapter,
    design §119 single writer). setup-opencode must not replace them."""
    config_dir = tmp_path / "config" / "opencode"
    opencode_home = tmp_path / ".opencode"
    omo_dir = tmp_path / ".omo"
    config_dir.mkdir(parents=True)
    previous_mcp_config = tmp_path / "previous-opencode.json"
    previous_mcp_config.write_text('{"mcp":{}}\n', encoding="utf-8")
    (config_dir / "opencode.json").symlink_to(previous_mcp_config)
    apm_mcp_config = tmp_path / "project" / "opencode.json"
    apm_mcp_config.parent.mkdir()
    apm_mcp_config.write_text(
        json.dumps({"mcp": {"filesystem": {"command": ["npx", "${env:PWD}"]}}}),
        encoding="utf-8",
    )
    env = os.environ.copy()
    env["HOME"] = str(tmp_path)
    result = subprocess.run(
        [
            "make",
            "--no-print-directory",
            "setup-opencode",
            f"OPENCODE_CONFIG_DIR={config_dir}",
            f"OPENCODE_CONFIG_PATH={config_dir / 'opencode.jsonc'}",
            f"OPENCODE_MCP_CONFIG_PATH={config_dir / 'opencode.json'}",
            f"OPENCODE_APM_MCP_CONFIG_SOURCE={apm_mcp_config}",
            f"OPENCODE_TUI_CONFIG_PATH={config_dir / 'tui.json'}",
            f"OPENCODE_ANTIGRAVITY_PATH={config_dir / 'antigravity.json'}",
            f"OPENCODE_AGENTS_PATH={config_dir / 'AGENTS.md'}",
            f"OPENCODE_HOME={opencode_home}",
            f"OPENCODE_COMMANDS_PATH={opencode_home / 'commands'}",
            f"OPENCODE_SKILLS_PATH={opencode_home / 'skills'}",
            f"OPENCODE_DOCS_PATH={config_dir / 'docs'}",
            f"OMO_CONFIG_DIR={omo_dir}",
            f"OMO_CONFIG_PATH={omo_dir / 'omo.jsonc'}",
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    # The existing user symlink is preserved verbatim: APM output ownership
    # moved to sync_apm.py, and setup-opencode never rewrites opencode.json.
    global_mcp_config = config_dir / "opencode.json"
    assert global_mcp_config.is_symlink()
    assert global_mcp_config.resolve() == previous_mcp_config.resolve()
    assert list(config_dir.glob("opencode.json.bak.*")) == []
    assert not (config_dir / "AGENTS.md").exists()
    # The dotfiles-owned user config is still deployed as usual.
    assert (config_dir / "opencode.jsonc").resolve() == (
        REPO_ROOT / "opencode" / "opencode.jsonc"
    ).resolve()
