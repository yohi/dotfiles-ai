import json
import os
import subprocess
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]

# V3-R2-F002: the Antigravity MCP sync is an isolated-stage frozen APM replay.
# The fake APM still writes the deployed project config, but now into the
# staged replay directory that the runner hands over through --root.
FAKE_APM = """#!/bin/sh
printf '%s\\n' "$*" >> "$APM_CALL_LOG"
root=""
prev=""
while [ "$#" -gt 0 ]; do
  if [ "$prev" = "--root" ]; then root="$1"; fi
  prev="$1"
  shift
done
[ -n "$root" ] || exit 42
mkdir -p "$root/.agents"
printf '{"mcpServers":{"registry-server":{"command":"mock"}}}\\n' > "$root/.agents/mcp_config.json"
"""


def test_antigravity_sync_installs_project_mcp_before_linking_global_config(
    tmp_path: Path,
) -> None:
    apm_root = tmp_path / "project"
    (apm_root / "apm_modules").mkdir(parents=True)
    (apm_root / "apm.yml").write_text(
        "name: fixture\ntargets:\n  - opencode\n  - codex\n"
        "dependencies:\n  apm: [example]\n  mcp: [example]\n",
        encoding="utf-8",
    )
    (apm_root / "apm.lock.yaml").write_text(
        "# committed lock\n", encoding="utf-8")
    (apm_root / ".gitignore").write_text(
        "apm_modules/\n.agents/\n", encoding="utf-8")
    lock_sha_expectation = (apm_root / "apm.lock.yaml").read_bytes()
    config_dir = tmp_path / "home" / ".gemini" / "antigravity-cli"
    mcp_config = apm_root / ".agents" / "mcp_config.json"
    custom_config = tmp_path / "custom-mcp.json"
    custom_config.write_text("{}\n", encoding="utf-8")
    config_dir.mkdir(parents=True)
    (config_dir / "mcp_config.json").symlink_to(custom_config)
    apm_call_log = tmp_path / "apm-call.txt"
    fake_apm = tmp_path / "fake-apm"
    fake_apm.write_text(FAKE_APM, encoding="utf-8")
    fake_apm.chmod(0o755)

    result = subprocess.run(
        [
            "make",
            "--no-print-directory",
            "sync-antigravity-mcp",
            "setup-antigravity-mcp",
            f"ANTIGRAVITY_CONFIG_DIR={config_dir}",
            f"ANTIGRAVITY_PROJECT_MCP_CONFIG={mcp_config}",
        ],
        cwd=REPO_ROOT,
        env={
            **os.environ,
            "APM_CALL_LOG": str(apm_call_log),
            "HOST_V2_APM_BIN": str(fake_apm),
            "ANTIGRAVITY_MCP_REPO": str(apm_root),
        },
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    global_mcp_config = config_dir / "mcp_config.json"
    assert global_mcp_config.is_symlink(), (
        f"stdout={result.stdout}; exists={global_mcp_config.exists()}; "
        f"symlink={global_mcp_config.is_symlink()}; "
        f"entries={list(config_dir.iterdir()) if config_dir.exists() else []}"
    )
    assert global_mcp_config.resolve() == mcp_config.resolve()
    backups = list(config_dir.glob("mcp_config.json.bak.*"))
    assert len(backups) == 1
    assert backups[0].is_symlink()
    assert backups[0].resolve() == custom_config.resolve()
    apm_args = apm_call_log.read_text(encoding="utf-8")
    assert "--frozen" in apm_args, (
        "the replay must run frozen; the committed lock may not be rewritten")
    assert "--only mcp" in apm_args
    assert "--target antigravity" in apm_args
    assert "--force" not in apm_args
    installed_config = json.loads(mcp_config.read_text(encoding="utf-8"))
    assert "registry-server" in installed_config["mcpServers"]
    assert (apm_root / "apm.lock.yaml").read_bytes() == lock_sha_expectation, (
        "the committed lock must stay byte-identical")
