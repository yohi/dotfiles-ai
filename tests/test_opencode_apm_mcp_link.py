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
                     "opencode/tui.json", "opencode/justice.source.jsonc",
                     "opencode/opencode-quota/settings.jsonc"):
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
    justice = config_dir / "justice.jsonc"
    assert not justice.exists()  # canonical profile sync publishes the runtime file
    assert (checkout / "opencode/justice.source.jsonc").is_file()
    backups = list((home / ".config/opencode-v2").glob(
        ".config-root-backup-*/previous-config/opencode.json"))
    assert len(backups) == 1 and backups[0].read_text() == content
    receipt = home / ".config/opencode-v2/.dotfiles-config-root"
    assert receipt.stat().st_mode & 0o777 == 0o600
    result = migrate(home, checkout)
    assert result.returncode == 0 and "UNCHANGED" in result.stdout


def test_migration_preserves_reconciliation_backup_and_justice(tmp_path: Path) -> None:
    home, checkout, config_dir = migration_fixture(tmp_path)
    backup = config_dir / "apm-reconcile-backup-kyj1w4y4"
    backup.mkdir()
    (backup / "opencode.json").write_bytes(b'{"historical":true}\n')
    justice_bytes = (checkout / "opencode/justice.source.jsonc").read_bytes()
    (config_dir / "justice.jsonc").write_bytes(justice_bytes)
    cli_bytes = b'{"plugins":[{"package":"/local/herdr","options":{}}]}\n'
    (config_dir / "cli.json").write_bytes(cli_bytes)
    snapshot = home / ".local/share/opencode-v2/apm-host-snapshots/snapshot-fixture"
    for relative in (".agents/skills", ".opencode/commands"):
        (snapshot / relative).mkdir(parents=True)
    (snapshot / "AGENTS.md").write_text("instructions")
    (config_dir / "apm-host-sync-state.json").write_text(
        '{"snapshot": "' + str(snapshot) + '"}\n')
    (config_dir / "model-host-sync-state.json").write_text('{"source":"apm.yml:opencode_v2"}\n')
    (config_dir / "opencode.json").write_text('{"mcp":{"servers":{}}}\n')
    for name, relative in (("skills", ".agents/skills"),
                           ("commands", ".opencode/commands"),
                           ("AGENTS.md", "AGENTS.md")):
        (config_dir / name).symlink_to(snapshot / relative)
    (checkout / "opencode/docs").mkdir()
    (config_dir / "docs").symlink_to(checkout / "opencode/docs")
    (config_dir / "opencode.jsonc").symlink_to(checkout / "opencode/opencode.jsonc")
    (config_dir / "tui.json").symlink_to(checkout / "opencode/tui.jsonc")

    result = migrate(home, checkout)
    assert result.returncode == 0, result.stdout + result.stderr
    assert config_dir.is_symlink()
    assert (config_dir / "justice.jsonc").read_bytes() == justice_bytes
    assert (config_dir / "justice.jsonc").resolve() == checkout / "opencode/justice.jsonc"
    assert not (config_dir / "justice.jsonc").is_symlink()
    assert (config_dir / "cli.json").read_bytes() == cli_bytes
    assert (config_dir / "commands").readlink() == snapshot / ".opencode/commands"
    assert not (config_dir / backup.name).exists()
    saved = list((home / ".config/opencode-v2").glob(
        ".config-root-backup-*/previous-config/apm-reconcile-backup-kyj1w4y4"))
    assert len(saved) == 1
    assert (saved[0] / "opencode.json").read_bytes() == b'{"historical":true}\n'
    assert (saved[0].parent / "justice.jsonc").read_bytes() == justice_bytes
    assert migrate(home, checkout).returncode == 0


def test_migration_preserves_private_service_config(tmp_path: Path) -> None:
    home, checkout, config_dir = migration_fixture(tmp_path)
    service = config_dir / "service.json"
    content = b'{"port":49376,"password":"test-credential","env":{"PROVIDER_TOKEN":"test"}}\n'
    service.write_bytes(content)
    service.chmod(0o600)
    result = migrate(home, checkout)
    assert result.returncode == 0, result.stdout + result.stderr
    assert config_dir.is_symlink()
    assert service.resolve() == checkout / "opencode/service.json"
    assert service.read_bytes() == content
    assert service.stat().st_mode & 0o777 == 0o600
    saved = list((home / ".config/opencode-v2").glob(
        ".config-root-backup-*/previous-config/service.json"))
    assert len(saved) == 1 and saved[0].read_bytes() == content
    result = migrate(home, checkout)
    assert result.returncode == 0 and "UNCHANGED" in result.stdout


def test_migration_refuses_unsafe_service_config(tmp_path: Path) -> None:
    home, checkout, config_dir = migration_fixture(tmp_path)
    service = config_dir / "service.json"
    outside = home / "outside-service.json"
    content = b'{"port":49376}\n'
    outside.write_bytes(content)
    outside.chmod(0o600)
    service.symlink_to(outside)
    result = migrate(home, checkout)
    assert result.returncode != 0
    assert service.is_symlink()
    assert outside.read_bytes() == content
    service.unlink()
    service.write_bytes(content)
    service.chmod(0o644)
    result = migrate(home, checkout)
    assert result.returncode != 0
    assert service.read_bytes() == content
    assert not config_dir.is_symlink()
    assert not (checkout / "opencode/service.json").exists()
    assert not (home / ".config/opencode-v2/.dotfiles-config-root").exists()


def test_migration_refuses_symlinked_reconciliation_backup(tmp_path: Path) -> None:
    home, checkout, config_dir = migration_fixture(tmp_path)
    outside = tmp_path / "outside-backup"
    outside.mkdir()
    sentinel = outside / "sentinel"
    sentinel.write_text("untouched")
    (config_dir / "apm-reconcile-backup-foreign").symlink_to(outside)
    result = migrate(home, checkout)
    assert result.returncode != 0 and "unsafe existing APM reconciliation backup" in result.stderr
    assert not config_dir.is_symlink()
    assert sentinel.read_text() == "untouched"
    assert not (home / ".config/opencode-v2/.dotfiles-config-root").exists()


def test_migration_refuses_justice_destination_conflict(tmp_path: Path) -> None:
    home, checkout, config_dir = migration_fixture(tmp_path)
    (config_dir / "justice.jsonc").write_bytes(b'{"old":true}')
    (checkout / "opencode/justice.jsonc").write_bytes(b'{"new":true}')
    result = migrate(home, checkout)
    assert result.returncode != 0 and "existing repo runtime entry conflicts with old config: justice.jsonc" in result.stderr
    assert not config_dir.is_symlink()
    assert (config_dir / "justice.jsonc").read_bytes() == b'{"old":true}'
    assert (checkout / "opencode/justice.jsonc").read_bytes() == b'{"new":true}'


def test_migration_exposes_tracked_quota_settings(tmp_path: Path) -> None:
    home, checkout, config_dir = migration_fixture(tmp_path)
    tracked = checkout / "opencode/opencode-quota/settings.jsonc"
    old = config_dir / "opencode-quota/settings.jsonc"
    old.parent.mkdir()
    shutil.copy2(tracked, old)
    result = migrate(home, checkout)
    assert result.returncode == 0, result.stdout + result.stderr
    assert old.resolve() == tracked
    assert old.read_bytes() == tracked.read_bytes()


def test_migration_refuses_conflicting_quota_settings(tmp_path: Path) -> None:
    home, checkout, config_dir = migration_fixture(tmp_path)
    old = config_dir / "opencode-quota/settings.jsonc"
    old.parent.mkdir()
    old.write_text('{"sidebar":{"show":true}}')
    result = migrate(home, checkout)
    assert result.returncode != 0 and "quota settings differ" in result.stderr
    assert not config_dir.is_symlink()
    assert old.read_text() == '{"sidebar":{"show":true}}'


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
