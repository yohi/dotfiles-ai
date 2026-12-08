"""Offline tests for the opt-in Host OpenCode V1/V2 coexistence."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "host/opencode2/opencode2"
HELPER = ROOT / "host/opencode2/path_safety.py"
INSTALLER = ROOT / "host/opencode2/install.sh"

# Previous (2.3.2, bfd3d74) managed generation, extracted byte-exact from the
# git history. The digests must stay equal to the fingerprints embedded in
# install.sh; HostLegacyMigrationTests.test_legacy_fixtures_match_the_
# installer_fingerprints guards against drift between the two files.
LEGACY_FIXTURE_DIR = ROOT / "tests/fixtures/opencode2-legacy-2.3.2"
LEGACY_LAUNCHER = LEGACY_FIXTURE_DIR / "opencode2"
LEGACY_HELPER = LEGACY_FIXTURE_DIR / "path_safety.py"
LEGACY_LAUNCHER_SHA256 = "b2237c699d39dc55b126c29112d3809061062e652903a487ea69cca9945316ef"
LEGACY_HELPER_SHA256 = "4d0f07a5f88b596ff574627828e1ca50e6505347927d62793eabf437e3493701"


FAKE_CLI = '''#!/usr/bin/env python3
import json, os, sys
if sys.argv[1:] == ["--version"]:
    print("opencode v2.4.2")
else:
    keys = ["XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME",
        "OPENCODE_DB", "OPENCODE_CONFIG", "OPENCODE_CONFIG_DIR", "OPENCODE_CONFIG_CONTENT",
        "OPENCODE_DISABLE_PROJECT_CONFIG", "OPENCODE_DISABLE_AUTOUPDATE",
        "OPENCODE_DISABLE_CLAUDE_CODE"]
    print(json.dumps({"args": sys.argv[1:], "env": {k: os.environ.get(k) for k in keys}}))
'''

MOCK_NPM = '''#!/usr/bin/env bash
set -euo pipefail
[[ "$1" == '--prefix' ]]
prefix="$2"
shift 2
[[ "$1" == 'install' ]]
mkdir -p "$prefix/node_modules/.bin"
cp "$FAKE_CLI_SOURCE" "$prefix/node_modules/.bin/opencode"
chmod 755 "$prefix/node_modules/.bin/opencode"
'''

# The untouched 2.3.2 CLI keeps serving the preserved legacy launcher.
FAKE_LEGACY_CLI = '''#!/usr/bin/env python3
import json, sys
print(json.dumps({"args": sys.argv[1:], "cli": "2.3.2"}))
'''


class HostOpenCode2Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.home = Path(self.dir.name) / "home"
        self.home.mkdir()
        self.bin = self.home / ".local/opt/opencode-v2-2.4.2/node_modules/.bin/opencode"
        self.fake = Path(self.dir.name) / "fake-opencode"
        self.fake.write_text(FAKE_CLI)
        self.fake.chmod(0o755)
        self.env = {**os.environ, "HOME": str(self.home), "FAKE_CLI_SOURCE": str(self.fake),
                    "OPENCODE_V2_VERSION": "2.4.2"}

    def _cli(self) -> None:
        self.bin.parent.mkdir(parents=True, exist_ok=True)
        self.bin.write_text(FAKE_CLI)
        self.bin.chmod(0o755)

    def _run(self, script: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(script), *args],
            text=True, capture_output=True,
            cwd=ROOT, env=env or self.env,
            check=False,
        )

    def test_check_does_not_write(self) -> None:
        result = self._run(INSTALLER, "--check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("@opencode/cli@2.4.2", result.stdout)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_check_rejects_non_executable_managed_launcher(self) -> None:
        self._cli()
        launcher = self.home / ".local/bin/opencode"
        launcher.parent.mkdir(parents=True)
        launcher.write_bytes(LAUNCHER.read_bytes())
        launcher.chmod(0o644)

        result = self._run(INSTALLER, "--check")

        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("executable", result.stderr.lower())

    def test_install_repairs_managed_launcher_mode_without_changing_content(self) -> None:
        self._cli()
        launcher = self.home / ".local/bin/opencode"
        launcher.parent.mkdir(parents=True)
        content = LAUNCHER.read_bytes()
        launcher.write_bytes(content)
        launcher.chmod(0o644)

        result = self._run(INSTALLER, "--install")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(launcher.read_bytes(), content)
        self.assertEqual(launcher.stat().st_mode & 0o777, 0o755)

    def test_check_rejects_body_drift_with_a_correct_managed_pin(self) -> None:
        self._cli()
        launcher = self.home / ".local/bin/opencode"
        launcher.parent.mkdir(parents=True)
        launcher.write_bytes(LAUNCHER.read_bytes() + b"\n# body drift\n")
        launcher.chmod(0o755)

        result = self._run(INSTALLER, "--check")

        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("drift", result.stderr.lower())

    def test_check_rejects_cli_resolved_outside_private_prefix(self) -> None:
        outside = Path(self.dir.name) / "outside-opencode"
        marker = Path(self.dir.name) / "outside-cli-was-run"
        outside.write_text(
            "#!/usr/bin/env sh\n"
            f"touch '{marker}'\n"
            "printf '%s\\n' 'opencode v2.4.2'\n",
            encoding="utf-8",
        )
        outside.chmod(0o755)
        self.bin.parent.mkdir(parents=True)
        self.bin.symlink_to(outside)

        result = self._run(INSTALLER, "--check")

        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertFalse(marker.exists(), "check must not execute an untrusted CLI")

    def test_launcher_isolates_xdg_and_overrides_and_preserves_args(self) -> None:
        self._cli()
        env = {**self.env, "OPENCODE_DB": "/tmp/v1.sqlite", "OPENCODE_CONFIG": "/tmp/v1-config.json", "OPENCODE_CONFIG_DIR": "/tmp/v1", "OPENCODE_CONFIG_CONTENT": "secret"}
        result = self._run(LAUNCHER, "run", "hello world", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        obj = json.loads(result.stdout)
        self.assertEqual(obj["args"], ["--standalone", "run", "hello world"])
        for key, suffix in (("XDG_CONFIG_HOME", ".config/opencode-v2"), ("XDG_DATA_HOME", ".local/share/opencode-v2"), ("XDG_CACHE_HOME", ".cache/opencode-v2"), ("XDG_STATE_HOME", ".local/state/opencode-v2")):
            self.assertEqual(obj["env"][key], str(self.home / suffix))
        for key in ("OPENCODE_DB", "OPENCODE_CONFIG", "OPENCODE_CONFIG_DIR", "OPENCODE_CONFIG_CONTENT"):
            self.assertIsNone(obj["env"][key])
        self.assertEqual(obj["env"]["OPENCODE_DISABLE_PROJECT_CONFIG"], "1")
        self.assertEqual(obj["env"]["OPENCODE_DISABLE_CLAUDE_CODE"], "1")
        self.assertEqual(obj["env"]["OPENCODE_DISABLE_AUTOUPDATE"], "1")

    def test_project_config_requires_explicit_opt_in(self) -> None:
        self._cli()
        result = self._run(LAUNCHER, env={**self.env, "OPENCODE2_ALLOW_PROJECT_CONFIG": "1"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNone(json.loads(result.stdout)["env"]["OPENCODE_DISABLE_PROJECT_CONFIG"])
        result = self._run(LAUNCHER, env={**self.env, "OPENCODE2_ALLOW_PROJECT_CONFIG": "anything"})
        self.assertEqual(result.returncode, 64)

    def test_blocks_shared_server_and_destructive_subcommands(self) -> None:
        self._cli()
        for args in (("--server", "http://localhost"), ("--server=http://localhost",), ("upgrade",), ("uninstall",), ("service", "stop"), ("--standalone",)):
            with self.subTest(args=args):
                self.assertEqual(self._run(LAUNCHER, *args).returncode, 64)

    def test_standard_launcher_shared_and_explicit_standalone(self) -> None:
        self._cli()
        result = self._run(INSTALLER, "--install")
        self.assertEqual(result.returncode, 0, result.stderr)
        standard = self.home / ".local/bin/opencode"
        compat = self.home / ".local/bin/opencode2"
        for launcher, args, expected in (
            (standard, ("run", "hello"), ["run", "hello"]),
            (standard, ("--standalone", "run", "hello"), ["--standalone", "run", "hello"]),
            (compat, ("run", "hello"), ["--standalone", "run", "hello"]),
            (standard, ("service", "status"), ["service", "status"]),
            (standard, ("service", "set", "port", "49376"),
             ["service", "set", "port", "49376"]),
        ):
            with self.subTest(launcher=launcher, args=args):
                proc = self._run(launcher, *args)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                obj = json.loads(proc.stdout)
                self.assertEqual(obj["args"], expected)
                self.assertEqual(obj["env"]["XDG_STATE_HOME"],
                                 str(self.home / ".local/state/opencode-v2"))
        for args in (("--server", "http://localhost"), ("service", "set", "remote", "true"),
                     ("service", "set", "env", "HOME"), ("pair", "--remote")):
            self.assertEqual(self._run(standard, *args).returncode, 64)

    def test_shared_service_rejects_unsafe_metadata(self) -> None:
        self._cli()
        result = self._run(INSTALLER, "--install")
        self.assertEqual(result.returncode, 0, result.stderr)
        standard = self.home / ".local/bin/opencode"
        config = self.home / ".config/opencode-v2/opencode/service.json"
        state = self.home / ".local/state/opencode-v2/opencode/service.json"
        for path, obj in (
            (config, {"hostname": "0.0.0.0"}),
            (config, {"remote": {"route": "example"}}),
            (config, {"env": {"XDG_DATA_HOME": "/tmp/v1"}}),
            (state, {"url": "http://example.invalid:49374"}),
        ):
            with self.subTest(path=path, obj=obj):
                path.write_text(json.dumps(obj))
                path.chmod(0o600)
                self.assertNotEqual(self._run(standard, "run", "hello").returncode, 0)
                path.unlink()
        config.write_text(json.dumps({"port": 49376, "env": {"PROVIDER_TOKEN": "example"}}))
        config.chmod(0o600)
        state.write_text(json.dumps({"url": "http://127.0.0.1:49376"}))
        state.chmod(0o600)
        self.assertEqual(self._run(standard, "run", "hello").returncode, 0)
        state.unlink()
        state.symlink_to(config)
        self.assertNotEqual(self._run(standard, "run", "hello").returncode, 0)
        self.assertEqual(self._run(standard, "--standalone", "run", "hello").returncode, 0)

    def test_install_migrates_exact_previous_242_launchers_and_helpers(self) -> None:
        self._cli()
        local_bin = self.home / ".local/bin"
        local_bin.mkdir(parents=True)
        fixtures = ROOT / "tests/fixtures/opencode2-standalone-2.4.2"
        old_launcher = (fixtures / "launcher.txt").read_bytes()
        old_helper = (fixtures / "helper.txt").read_bytes()
        annotation = b"  # nosec S6549 -- bounded by the managed receipt and checkout validation"
        self.assertEqual(old_helper.count(annotation), 1)
        for revision, helper in (
            ("a1ac5741", old_helper.replace(annotation, b"")),
            ("f9fbe4eb", old_helper.replace(b"# nosec S6549", b"# nosec pythonsecurity:S6549")),
            ("c97f12c1", old_helper),
        ):
            with self.subTest(revision=revision):
                for name in ("opencode", "opencode2"):
                    (local_bin / name).write_bytes(old_launcher)
                    (local_bin / name).chmod(0o755)
                for name in ("path_safety.py", "opencode2-path-safety.py"):
                    (local_bin / name).write_bytes(helper)
                    (local_bin / name).chmod(0o644)
                result = self._run(INSTALLER, "--install")
                self.assertEqual(result.returncode, 0, result.stderr)
                for name in ("opencode", "opencode2"):
                    self.assertEqual((local_bin / name).read_bytes(), LAUNCHER.read_bytes())
                for name in ("path_safety.py", "opencode2-path-safety.py"):
                    self.assertEqual((local_bin / name).read_bytes(), HELPER.read_bytes())
                self.assertEqual(self._run(INSTALLER, "--check").returncode, 0)

    def _mock_npm(self) -> None:
        mock_bin = Path(self.dir.name) / "mockbin"
        mock_bin.mkdir(exist_ok=True)
        npm = mock_bin / "npm"
        npm.write_text(MOCK_NPM)
        npm.chmod(0o755)
        self.env["PATH"] = f"{mock_bin}:{os.environ.get('PATH', '')}"

    def test_install_idempotent_and_leaves_v1_unchanged(self) -> None:
        self._mock_npm()
        old_v1 = self.home / ".config/opencode/opencode.json"
        old_v1.parent.mkdir(parents=True)
        old_v1.write_text("V1-sentinel")
        for _ in range(2):
            result = self._run(INSTALLER, "--install")
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(old_v1.read_text(), "V1-sentinel")
        self.assertEqual(self._run(self.home / ".local/bin/opencode2", "--help").returncode, 0)
        config = self.home / ".config/opencode-v2/opencode/opencode.json"
        self.assertEqual(json.loads(config.read_text())["mcp"]["servers"], {})
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)

    def test_install_manages_service_port_and_preserves_native_settings(self) -> None:
        self._cli()
        config = self.home / ".config/opencode-v2/opencode/service.json"
        config.parent.mkdir(parents=True)
        original = {"port": 49374, "password": "test-credential", "env": {"PROVIDER_TOKEN": "test"}}
        config.write_text(json.dumps(original))
        config.chmod(0o600)
        global_config = self.home / ".config/opencode/service.json"
        global_config.parent.mkdir(parents=True)
        global_config.write_text('{"port":49374}')
        result = self._run(INSTALLER, "--install")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(config.read_text()), {**original, "port": 49376})
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)
        before = config.read_bytes()
        result = self._run(INSTALLER, "--install")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(config.read_bytes(), before)
        self.assertEqual(global_config.read_text(), '{"port":49374}')

    def test_install_refuses_service_port_change_with_registration(self) -> None:
        self._cli()
        config = self.home / ".config/opencode-v2/opencode/service.json"
        config.parent.mkdir(parents=True)
        config.write_text('{"port":49374}')
        config.chmod(0o600)
        state = self.home / ".local/state/opencode-v2/opencode/service.json"
        state.parent.mkdir(parents=True)
        state.write_text('{"url":"http://127.0.0.1:49374"}')
        state.chmod(0o600)
        result = self._run(INSTALLER, "--install")
        self.assertEqual(result.returncode, 73, result.stderr)
        self.assertIn("registration exists", result.stderr)
        self.assertEqual(config.read_text(), '{"port":49374}')
        self.assertTrue(state.exists())
        self.assertFalse((self.home / ".local/bin/opencode").exists())

    def test_wrong_version_stops_before_installing_launcher(self) -> None:
        self._mock_npm()
        self.fake.write_text(FAKE_CLI.replace("opencode v2.4.2", "opencode v2.4.3"))
        result = self._run(INSTALLER, "--install")
        self.assertEqual(result.returncode, 69, result.stderr)
        self.assertIn("opencode\\ v2.4.3", result.stderr)
        self.assertFalse(self.bin.exists())
        self.assertFalse((self.home / ".local/bin/opencode2").exists())

    def test_existing_bare_version_is_accepted(self) -> None:
        self._cli()
        self.bin.write_text(FAKE_CLI.replace("opencode v2.4.2", "2.4.2"))
        self._mock_npm()
        result = self._run(INSTALLER, "--install")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.home / ".local/bin/opencode2").exists())

    def test_existing_nonidentical_launcher_is_rejected_before_npm(self) -> None:
        self._mock_npm()
        target = self.home / ".local/bin/opencode2"
        target.parent.mkdir(parents=True)
        target.write_text("foreign owner")
        result = self._run(INSTALLER, "--install")
        self.assertEqual(result.returncode, 73)
        self.assertEqual(target.read_text(), "foreign owner")
        self.assertFalse(self.bin.exists())

    def test_existing_config_symlink_is_rejected(self) -> None:
        self._mock_npm()
        existing_v1 = self.home / ".config/opencode/opencode.json"
        existing_v1.parent.mkdir(parents=True)
        existing_v1.write_text("V1")
        target = self.home / ".config/opencode-v2/opencode/opencode.json"
        target.parent.mkdir(parents=True)
        target.symlink_to(existing_v1)
        result = self._run(INSTALLER, "--install")
        self.assertEqual(result.returncode, 73)
        self.assertEqual(existing_v1.read_text(), "V1")
        self.assertFalse(self.bin.exists())

    def test_install_rejects_parent_symlink_redirecting_v2_config_to_v1(self) -> None:
        self._mock_npm()
        v1 = self.home / ".config/opencode/opencode.json"
        v1.parent.mkdir(parents=True)
        v1.write_text("V1-sentinel")
        config_root = self.home / ".config/opencode-v2"
        config_root.symlink_to(self.home / ".config/opencode", target_is_directory=True)
        result = self._run(INSTALLER, "--install")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(v1.read_text(), "V1-sentinel")
        self.assertFalse(self.bin.exists())
        self.assertFalse((self.home / ".local/bin/opencode2").exists())

    def test_install_rejects_redirected_install_prefix_before_npm(self) -> None:
        self._mock_npm()
        outside = Path(self.dir.name) / "outside-prefix"
        outside.mkdir()
        prefix = self.home / ".local/opt/opencode-v2-2.3.2"
        prefix.parent.mkdir(parents=True)
        prefix.symlink_to(outside, target_is_directory=True)
        result = self._run(INSTALLER, "--install")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertFalse((self.home / ".local/bin/opencode2").exists())

    def test_install_rejects_redirected_launcher_parent(self) -> None:
        self._mock_npm()
        outside = Path(self.dir.name) / "outside-bin"
        outside.mkdir()
        local_bin = self.home / ".local/bin"
        local_bin.parent.mkdir(parents=True)
        local_bin.symlink_to(outside, target_is_directory=True)
        result = self._run(INSTALLER, "--install")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertFalse(self.bin.exists())

    def test_launcher_rejects_dangling_v2_data_root_before_cli(self) -> None:
        self._cli()
        data_root = self.home / ".local/share/opencode-v2"
        data_root.parent.mkdir(parents=True)
        data_root.symlink_to(Path(self.dir.name) / "missing-data", target_is_directory=True)
        result = self._run(LAUNCHER, "--version")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("opencode v2.3.2", result.stdout)

    def test_launcher_rejects_data_directory_redirected_to_v1_before_cli(self) -> None:
        self._cli()
        data_directory = self.home / ".local/share/opencode-v2/opencode"
        data_directory.parent.mkdir(parents=True)
        data_directory.symlink_to(
            self.home / ".local/share/opencode",
            target_is_directory=True,
        )
        result = self._run(LAUNCHER, "--version")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("opencode v2.3.2", result.stdout)

    def test_launcher_rejects_redirected_cache_and_state_directories_before_cli(self) -> None:
        for relative in (
            ".cache/opencode-v2/opencode",
            ".local/state/opencode-v2/opencode",
        ):
            with self.subTest(relative=relative):
                self._cli()
                directory = self.home / relative
                directory.parent.mkdir(parents=True, exist_ok=True)
                directory.symlink_to(
                    self.home / relative.replace("opencode-v2", "opencode").rsplit("/", 1)[0],
                    target_is_directory=True,
                )
                result = self._run(LAUNCHER, "--version")
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("opencode v2.3.2", result.stdout)

    def test_launcher_accepts_npm_executable_symlink_inside_private_prefix(self) -> None:
        self._cli()
        package_cli = self.bin.parent.parent / "@opencode/cli/bin/opencode"
        package_cli.parent.mkdir(parents=True)
        package_cli.write_text(FAKE_CLI)
        package_cli.chmod(0o755)
        self.bin.unlink()
        self.bin.symlink_to("../@opencode/cli/bin/opencode")
        result = self._run(LAUNCHER, "--version")
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["args"], ["--standalone", "--version"])


class HostLegacyMigrationTests(unittest.TestCase):
    """A managed 2.3.2 installation (bfd3d74) must migrate instead of being refused.

    The previous generation's compatibility-name commands (opencode2,
    opencode2-path-safety.py) are preserved byte-exact; the pinned generation
    deploys beside them under the standard names (opencode, path_safety.py).
    """

    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.home = Path(self.dir.name) / "home"
        self.home.mkdir()
        self.bin = self.home / ".local/opt/opencode-v2-2.4.2/node_modules/.bin/opencode"
        self.legacy_bin = self.home / ".local/opt/opencode-v2-2.3.2/node_modules/.bin/opencode"
        self.fake = Path(self.dir.name) / "fake-opencode"
        self.fake.write_text(FAKE_CLI)
        self.fake.chmod(0o755)
        self.env = {**os.environ, "HOME": str(self.home), "FAKE_CLI_SOURCE": str(self.fake),
                    "OPENCODE_V2_VERSION": "2.4.2"}

    def _run(self, script: Path, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(script), *args],
            text=True, capture_output=True,
            cwd=ROOT, env=self.env,
            check=False,
        )

    def _mock_npm(self) -> None:
        mock_bin = Path(self.dir.name) / "mockbin"
        mock_bin.mkdir(exist_ok=True)
        npm = mock_bin / "npm"
        npm.write_text(MOCK_NPM)
        npm.chmod(0o755)
        self.env["PATH"] = f"{mock_bin}:{os.environ.get('PATH', '')}"

    def _seed_legacy(self) -> None:
        """Recreate the environment the 2.3.2 installer left behind."""
        launcher = self.home / ".local/bin/opencode2"
        launcher.parent.mkdir(parents=True, exist_ok=True)
        launcher.write_bytes(LEGACY_LAUNCHER.read_bytes())
        launcher.chmod(0o755)
        helper = self.home / ".local/bin/opencode2-path-safety.py"
        helper.write_bytes(LEGACY_HELPER.read_bytes())
        helper.chmod(0o644)
        self.legacy_bin.parent.mkdir(parents=True, exist_ok=True)
        self.legacy_bin.write_text(FAKE_LEGACY_CLI)
        self.legacy_bin.chmod(0o755)
        config = self.home / ".config/opencode-v2/opencode/opencode.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text('{"legacy-sentinel": true}')
        v1_config = self.home / ".config/opencode/opencode.json"
        v1_config.parent.mkdir(parents=True, exist_ok=True)
        v1_config.write_text("V1-sentinel")

    def _assert_legacy_untouched(self) -> None:
        launcher = self.home / ".local/bin/opencode2"
        self.assertEqual(launcher.read_bytes(), LEGACY_LAUNCHER.read_bytes())
        self.assertEqual(launcher.stat().st_mode & 0o777, 0o755)
        helper = self.home / ".local/bin/opencode2-path-safety.py"
        self.assertEqual(helper.read_bytes(), LEGACY_HELPER.read_bytes())
        self.assertEqual(helper.stat().st_mode & 0o777, 0o644)
        self.assertEqual(self.legacy_bin.read_text(), FAKE_LEGACY_CLI)
        self.assertEqual(
            (self.home / ".config/opencode-v2/opencode/opencode.json").read_text(),
            '{"legacy-sentinel": true}')
        self.assertEqual(
            (self.home / ".config/opencode/opencode.json").read_text(), "V1-sentinel")

    def _assert_nothing_deployed(self) -> None:
        self.assertFalse((self.home / ".local/bin/opencode").exists())
        self.assertFalse((self.home / ".local/bin/path_safety.py").exists())
        self.assertFalse(self.bin.exists())

    def test_legacy_environment_migrates_and_preserves_previous_generation(self) -> None:
        self._mock_npm()
        self._seed_legacy()
        for _ in range(2):
            result = self._run(INSTALLER, "--install")
            self.assertEqual(result.returncode, 0, result.stderr)
            self._assert_legacy_untouched()
            self.assertIn("preserved", result.stdout)
        # The pinned generation ships under the standard names only.
        standard_launcher = self.home / ".local/bin/opencode"
        self.assertEqual(standard_launcher.read_bytes(), LAUNCHER.read_bytes())
        self.assertEqual(standard_launcher.stat().st_mode & 0o777, 0o755)
        standard_helper = self.home / ".local/bin/path_safety.py"
        self.assertEqual(standard_helper.read_bytes(), HELPER.read_bytes())
        self.assertEqual(standard_helper.stat().st_mode & 0o777, 0o644)
        self.assertTrue(self.bin.exists())
        # The preserved legacy commands still serve the untouched 2.3.2 prefix.
        result = self._run(self.home / ".local/bin/opencode2", "--version")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout),
            {"args": ["--standalone", "--version"], "cli": "2.3.2"})
        # The standard launcher serves the freshly installed 2.4.2 prefix.
        result = self._run(standard_launcher, "--version")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "opencode v2.4.2")
        self.legacy_bin.unlink()
        result = self._run(standard_launcher, "--version")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_legacy_check_reports_targets_without_writes(self) -> None:
        self._seed_legacy()
        result = self._run(INSTALLER, "--check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self._assert_legacy_untouched()
        self._assert_nothing_deployed()

    def test_corrupted_legacy_commands_are_refused(self) -> None:
        self._mock_npm()
        self._seed_legacy()
        launcher = self.home / ".local/bin/opencode2"
        launcher.write_bytes(LEGACY_LAUNCHER.read_bytes() + b"# tampered\n")
        result = self._run(INSTALLER, "--install")
        self.assertEqual(result.returncode, 73, result.stderr)
        self._assert_nothing_deployed()
        launcher.write_bytes(LEGACY_LAUNCHER.read_bytes())
        helper = self.home / ".local/bin/opencode2-path-safety.py"
        helper.write_bytes(LEGACY_HELPER.read_bytes() + b"# tampered\n")
        result = self._run(INSTALLER, "--install")
        self.assertEqual(result.returncode, 73, result.stderr)
        self._assert_nothing_deployed()

    def test_orphaned_legacy_helper_cannot_pair_with_new_compat_launcher(self) -> None:
        self._mock_npm()
        self._seed_legacy()
        (self.home / ".local/bin/opencode2").unlink()

        result = self._run(INSTALLER, "--install")

        self.assertEqual(result.returncode, 73, result.stderr)
        self.assertIn("generation mismatch", result.stderr)
        self.assertFalse((self.home / ".local/bin/opencode2").exists())
        self.assertEqual(
            (self.home / ".local/bin/opencode2-path-safety.py").read_bytes(),
            LEGACY_HELPER.read_bytes(),
        )
        self._assert_nothing_deployed()

    def test_symlinked_legacy_command_is_refused(self) -> None:
        self._mock_npm()
        self._seed_legacy()
        launcher = self.home / ".local/bin/opencode2"
        launcher.unlink()
        launcher.symlink_to(LEGACY_LAUNCHER)
        result = self._run(INSTALLER, "--install")
        self.assertEqual(result.returncode, 73, result.stderr)
        self._assert_nothing_deployed()

    def test_previous_generation_content_at_a_standard_name_is_refused(self) -> None:
        self._mock_npm()
        self._seed_legacy()
        standard_launcher = self.home / ".local/bin/opencode"
        standard_launcher.write_bytes(LEGACY_LAUNCHER.read_bytes())
        standard_launcher.chmod(0o755)
        result = self._run(INSTALLER, "--install")
        self.assertEqual(result.returncode, 73, result.stderr)
        self.assertEqual(standard_launcher.read_bytes(), LEGACY_LAUNCHER.read_bytes())
        self.assertFalse((self.home / ".local/bin/path_safety.py").exists())
        self.assertFalse(self.bin.exists())
        standard_launcher.unlink()
        standard_helper = self.home / ".local/bin/path_safety.py"
        standard_helper.write_bytes(LEGACY_HELPER.read_bytes())
        standard_helper.chmod(0o644)
        result = self._run(INSTALLER, "--install")
        self.assertEqual(result.returncode, 73, result.stderr)
        self.assertEqual(standard_helper.read_bytes(), LEGACY_HELPER.read_bytes())
        self.assertFalse((self.home / ".local/bin/opencode").exists())
        self.assertFalse(self.bin.exists())
        self._assert_legacy_untouched()

    def test_legacy_fixtures_match_the_installer_fingerprints(self) -> None:
        source = INSTALLER.read_text()
        for name, fixture, digest in (
            ("legacy_launcher_digest", LEGACY_LAUNCHER, LEGACY_LAUNCHER_SHA256),
            ("legacy_helper_digest", LEGACY_HELPER, LEGACY_HELPER_SHA256),
        ):
            with self.subTest(name=name):
                match = re.search(rf"{name}='([0-9a-f]{{64}})'", source)
                assert match is not None, f"{name} fingerprint missing from install.sh"
                self.assertEqual(match.group(1), digest)
                self.assertEqual(hashlib.sha256(fixture.read_bytes()).hexdigest(), digest)


if __name__ == "__main__":
    unittest.main()
