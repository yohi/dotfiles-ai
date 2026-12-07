import os
import shutil
import subprocess
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
V2_FIXED_CONFIG_ROOT = ".config/opencode-v2/opencode"


def migration_fixture(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Never populate the real checkout when testing a linked config root."""
    home = tmp_path / "home"
    home.mkdir()
    checkout = tmp_path / "checkout"
    for relative in ("host/opencode2/path_safety.py",
                     "host/opencode2/link_config_root.py",
                     "_scripts/v3_apply_lock.py", "opencode/opencode.jsonc",
                     "opencode/tui.json"):
        dest = checkout / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / relative, dest)
    config_dir = home / V2_FIXED_CONFIG_ROOT
    config_dir.mkdir(parents=True)
    return home, checkout, config_dir


def migrate(home: Path, checkout: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["python3", str(checkout / "host/opencode2/link_config_root.py"),
         "--home", str(home)],
        cwd=checkout, capture_output=True, text=True, check=False,
    )


def test_setup_opencode_leaves_apm_managed_config_to_host_owner(tmp_path: Path) -> None:
    home, checkout, config_dir = migration_fixture(tmp_path)
    managed = config_dir / "opencode.json"
    content = '{"mcp":{}}\n'
    managed.write_text(content)
    managed.chmod(0o600)
    (config_dir / "opencode.jsonc").symlink_to(checkout / "opencode/opencode.jsonc")
    (config_dir / "tui.json").symlink_to(checkout / "opencode/tui.jsonc")
    result = migrate(home, checkout)
    assert result.returncode == 0, result.stdout + result.stderr
    assert config_dir.is_symlink()
    assert config_dir.resolve() == checkout / "opencode"
    assert managed.read_text() == content
    assert managed.stat().st_mode & 0o777 == 0o600
    assert (config_dir / "opencode.jsonc").is_file()
    assert (config_dir / "tui.json").is_file()
    backups = list((home / ".config/opencode-v2").glob(
        ".config-root-backup-*/previous-config/opencode.json"))
    assert len(backups) == 1 and backups[0].read_text() == content
    receipt = home / ".config/opencode-v2/.dotfiles-config-root"
    assert receipt.stat().st_mode & 0o777 == 0o600
    result = migrate(home, checkout)
    assert result.returncode == 0 and "UNCHANGED" in result.stdout


def test_migration_refuses_unknown_config_without_writes(tmp_path: Path) -> None:
    home, checkout, config_dir = migration_fixture(tmp_path)
    unknown = config_dir / "custom.json"
    unknown.write_text("{}")
    result = migrate(home, checkout)
    assert result.returncode != 0 and "unclassified" in result.stderr
    assert not config_dir.is_symlink()
    assert unknown.read_text() == "{}"
    assert not (home / ".config/opencode-v2/.dotfiles-config-root").exists()


def test_migration_refuses_retargeted_root(tmp_path: Path) -> None:
    home, checkout, config_dir = migration_fixture(tmp_path)
    assert migrate(home, checkout).returncode == 0
    outside = tmp_path / "elsewhere" / "opencode"
    outside.mkdir(parents=True)
    (outside / "opencode.jsonc").write_text("{}")
    config_dir.unlink()
    config_dir.symlink_to(outside, target_is_directory=True)
    result = migrate(home, checkout)
    assert result.returncode != 0
    assert config_dir.resolve() == outside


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
