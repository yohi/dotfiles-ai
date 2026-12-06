from __future__ import annotations

import argparse
import contextlib
import getpass
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import oc2  # noqa: E402
import oc2_session  # noqa: E402
import oc2_workspace  # noqa: E402


SANDBOX = "oc2-daily-acceptance"
SANDBOX_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
OTHER_SANDBOX_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
IMAGE_ID = "sha256:" + "c" * 64
FIXTURE_NAME = "oc2-daily-acceptance.txt"
FIXTURE_CONTENT = b"OC2_DAILY_ACCEPTANCE_FIXTURE_V1"
TEST_SBX_IMAGE_IDENTITY = oc2.SbxNativeImageIdentity(
    requested_kit_reference=oc2.SHELL_WORKLOAD,
    resolved_kit_digest="sha256:" + "a" * 64,
    create_image_reference=(
        "docker.io/docker/sbx-kit-shell@sha256:" + "a" * 64
    ),
    template_id="sha256:" + "a" * 64,
    evidence_source="sbx template ls --all --digests --no-trunc --json",
    verification_status="VERIFIED",
)
TEST_SBX_ASSEMBLED_IMAGE_IDENTITY = oc2.SbxAssembledImageIdentity(
    sandbox_id=SANDBOX_ID,
    assembled_image_reference="sandbox-kit-assembled:768d7bc1d116dfc1",
    observed_assembled_image_digest=IMAGE_ID,
    observed_kit_references=(
        oc2.SHELL_WORKLOAD,
        "/tmp/oc2-kits-test/oc2-credentials",
        "/tmp/oc2-kits-test/oc2-opencode-cli",
    ),
    evidence_source=(
        "sbx inspect --json; "
        "sbx template ls --all --digests --no-trunc --json"
    ),
    verification_status="VERIFIED",
)


class FakeSandboxRunner:
    """Offline sbx boundary; Guest files live only in a temporary test directory."""

    def __init__(self, guest_root: Path) -> None:
        self.user = getpass.getuser()
        self.guest_root = guest_root
        self.calls: list[tuple[str, ...]] = []
        self.created = False
        self.sandbox_id = SANDBOX_ID
        self.remote: str | None = None
        self.create_args: tuple[str, ...] | None = None
        self.pull_supported = True
        self.template_result = (0, "[]", "")

    def sbx(
        self, *args: str, capture: bool = False, tty: bool = False,
        timeout: int | None = 180,
    ) -> str:
        del tty, timeout
        self.calls.append(args)
        if args == ("version",):
            return "sbx version v0.49.2 test\n"
        if args == ("create", "--help"):
            return "  --pull  image pull policy\n" if self.pull_supported else ""
        if args == ("ls", "-q"):
            return SANDBOX + "\n" if self.created else ""
        if args == ("ls", "--format", "json"):
            rows = [{
                "name": SANDBOX,
                "agent": "shell",
                "id": self.sandbox_id,
            }] if self.created else []
            return json.dumps(rows)
        if args[:2] == ("inspect", SANDBOX):
            return json.dumps({"name": SANDBOX, "runtime_mounts": []})
        if args[:1] == ("create",):
            self.create_args = args
            self.created = True
            return ""
        if args[:1] == ("exec",):
            return self._exec(args[1:], capture=capture)
        if args[:1] == ("cp",):
            self._copy(args[1], args[2])
            return ""
        raise AssertionError(f"unexpected fake sbx command: {args!r}")

    def sbx_detailed_result(self, *args: str) -> tuple[int, str, str]:
        self.calls.append(args)
        if args == (
            "--no-input", "template", "ls", "--all", "--digests", "--no-trunc",
            "--json",
        ):
            return self.template_result
        if args == ("--no-input", "inspect", SANDBOX, "--json"):
            return 0, json.dumps({"name": SANDBOX, "runtime_mounts": []}), ""
        raise AssertionError(f"unexpected fake sbx result command: {args!r}")

    def destination_status(self, name: str, destination: str) -> int:
        if name != SANDBOX:
            raise AssertionError("unexpected Sandbox name")
        self.remote = destination
        return 10 if self.guest_root.exists() else 0

    def directory_status(self, name: str, destination: str) -> int:
        if name != SANDBOX:
            raise AssertionError("unexpected Sandbox name")
        return 10 if self.remote == destination and self.guest_root.is_dir() else 0

    def _exec(self, args: tuple[str, ...], *, capture: bool) -> str:
        if args[0] != SANDBOX:
            raise AssertionError("unexpected Sandbox name")
        command = args[1:]
        if command[:2] == ("mkdir", "-p"):
            return ""
        if command[:2] == ("chmod", "-R"):
            return ""
        if command[:1] == ("sha256sum",):
            path = self._guest_path(command[1])
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            return f"{digest}  {command[1]}\n"
        if command[0] == "python3" and "-c" in command:
            code_index = command.index("-c")
            script = command[code_index + 1]
            guest_args = list(command[code_index + 2:])
            guest_args = [
                str(self._guest_path(value)) if value.startswith(oc2.ROOT + "/projects/")
                else value
                for value in guest_args
            ]
            result = subprocess.run(
                [sys.executable, "-I", "-c", script, *guest_args],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
            if result.returncode != 0:
                raise oc2.Stop("fake Guest command failed")
            return result.stdout if capture else ""
        raise AssertionError(f"unexpected fake Guest command: {command!r}")

    def _copy(self, source: str, destination: str) -> None:
        if source.startswith(SANDBOX + ":"):
            if self.remote is None or source != f"{SANDBOX}:{self.remote}":
                raise AssertionError("collection source is not the recorded Session path")
            shutil.copytree(self.guest_root, Path(destination))
            return
        prefix = SANDBOX + ":"
        if not destination.startswith(prefix):
            raise AssertionError("workspace copy is not addressed to the Sandbox")
        self.remote = destination[len(prefix):]
        shutil.copytree(Path(source), self.guest_root)

    def _guest_path(self, remote_path: str) -> Path:
        if self.remote is None or not remote_path.startswith(self.remote + "/"):
            raise AssertionError("Guest path is outside the recorded Session workspace")
        relative = remote_path[len(self.remote) + 1:]
        return self.guest_root.joinpath(*Path(relative).parts)


class SandboxAcceptanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="oc2-sandbox-acceptance-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.workspace = self.root / "temporary-worktree"
        self.workspace.mkdir()
        subprocess.run(["git", "init", "-q", str(self.workspace)], check=True)
        subprocess.run(
            ["git", "-C", str(self.workspace), "config", "user.name", "OC2 Test"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(self.workspace), "config", "user.email", "oc2-test@example.invalid"],
            check=True,
        )
        self.host_file = self.workspace / "main.py"
        self.host_file.write_text("print('host baseline')\n", encoding="utf-8")
        subprocess.run(
            ["git", "-C", str(self.workspace), "add", "main.py"], check=True,
        )
        subprocess.run(
            ["git", "-C", str(self.workspace), "commit", "-qm", "fixture"],
            check=True,
        )
        self.state_root = self.root / "sessions"
        self.guest_root = self.root / "fake-guest"
        self.runner = FakeSandboxRunner(self.guest_root)
        self.operator_calls: list[tuple[str, ...]] = []
        self.image_missing = False

    def _operator(self, _user: str, *args: str, timeout: int = 30) -> str:
        del timeout
        self.operator_calls.append(args)
        if args[:3] == ("docker", "image", "inspect"):
            if self.image_missing:
                raise oc2.Stop("local image is missing")
            return IMAGE_ID + "\n"
        return ""

    def _invoke(
        self,
        *extra: str,
        resolve_identity: bool = True,
    ) -> tuple[int, str]:
        output = io.StringIO()
        argv = [
            "--sandbox-acceptance-no-provider",
            "--sandbox", SANDBOX,
            "--workspace", str(self.workspace),
            "--state-root", str(self.state_root),
            *extra,
        ]
        resolver_patch = (
            patch.object(
                oc2,
                "resolve_sbx_native_workload_image_identity",
                return_value=TEST_SBX_IMAGE_IDENTITY,
            )
            if resolve_identity else contextlib.nullcontext()
        )
        with (
            patch.object(oc2, "Runner", return_value=self.runner),
            patch.object(oc2, "run_operator", side_effect=self._operator),
            resolver_patch,
             patch.object(
                 oc2,
                 "verify_sbx_native_sandbox_image_identity",
                 return_value=TEST_SBX_ASSEMBLED_IMAGE_IDENTITY,
             ),
            patch.object(
                oc2.shutil, "which",
                side_effect=lambda name: "/usr/bin/sbx" if name == "sbx" else None,
            ),
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(output),
        ):
            try:
                status = oc2.main(argv)
            except SystemExit as exc:
                status = int(exc.code)
        return status, output.getvalue()

    def test_explicit_acceptance_cli_is_advertised_without_running_a_sandbox(self) -> None:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            try:
                oc2.main(["--help"])
            except SystemExit as exc:
                self.assertEqual(exc.code, 0)
        self.assertIn("--sandbox-acceptance-no-provider", output.getvalue())

    def test_launch_resume_collect_reuses_session_without_provider_or_tui(self) -> None:
        protected_calls = (
            ("requires_external_inference",),
            ("configure_cloudflare_provider",),
            ("export_v2_config",),
            ("oauth_helper_source",),
            ("ensure_cloudflare_credential",),
            ("launch",),
        )
        with contextlib.ExitStack() as stack:
            spies = {
                name: stack.enter_context(patch.object(
                    oc2, name,
                    side_effect=AssertionError(f"{name} must not run in acceptance mode"),
                ))
                for (name,) in protected_calls
            }
            launch_status, launch_output = self._invoke()
            self.assertEqual(launch_status, 0, launch_output)
            self.assertIn("OC2_SANDBOX_ACCEPTANCE_LAUNCHED", launch_output)
            self.assertIn(
                f"kit={TEST_SBX_IMAGE_IDENTITY.resolved_kit_digest}",
                launch_output,
            )
            self.assertIn(
                "assembled="
                + TEST_SBX_ASSEMBLED_IMAGE_IDENTITY.assembled_image_reference
                + "@"
                + TEST_SBX_ASSEMBLED_IMAGE_IDENTITY.observed_assembled_image_digest,
                launch_output,
            )
            self.assertNotIn("image=None", launch_output)

            first = oc2_session.load(self.state_root, self.workspace)
            self.assertEqual(first.generation, 1)
            self.assertEqual(first.sandbox_id, SANDBOX_ID)
            self.assertTrue(first.sandbox_acceptance_no_provider)
            self.assertEqual(
                first.create_image_reference,
                TEST_SBX_IMAGE_IDENTITY.create_image_reference,
            )
            self.assertEqual(
                first.resolved_kit_digest,
                TEST_SBX_IMAGE_IDENTITY.resolved_kit_digest,
            )
            self.assertEqual(
                first.observed_assembled_image_digest,
                TEST_SBX_ASSEMBLED_IMAGE_IDENTITY.observed_assembled_image_digest,
            )
            self.assertTrue(first.has_verified_sbx_image_identity)
            self.assertEqual(
                (self.guest_root / FIXTURE_NAME).read_bytes(), FIXTURE_CONTENT,
            )

            resume_status, resume_output = self._invoke()
            self.assertEqual(resume_status, 0, resume_output)
            self.assertIn("OC2_SANDBOX_ACCEPTANCE_RESUMED", resume_output)
            resumed = oc2_session.load(self.state_root, self.workspace)
            self.assertEqual(resumed.session_id, first.session_id)
            self.assertEqual(resumed.generation, first.generation)
            self.assertEqual(resumed.sandbox_id, first.sandbox_id)

            collect_status, collect_output = self._invoke("--collect")
            self.assertEqual(collect_status, 0, collect_output)
            self.assertIn("COLLECTED_FOR_REVIEW", collect_output)
            collected = oc2_session.load(self.state_root, self.workspace)
            self.assertEqual(collected.session_id, first.session_id)
            self.assertEqual(collected.generation, first.generation)
            self.assertTrue(collected.collected)
            self.assertFalse(collected.applied)
            self.assertTrue(collected.has_verified_sbx_image_identity)
            artifact = collected.directory / "collected" / FIXTURE_NAME
            self.assertEqual(artifact.read_bytes(), FIXTURE_CONTENT)

            evidence_path = collected.directory / "collected-evidence.json"
            evidence = json.loads(evidence_path.read_bytes())
            self.assertEqual(evidence["session_id"], first.session_id)
            self.assertEqual(evidence["generation"], first.generation)
            self.assertEqual(evidence["sandbox_id"], first.sandbox_id)
            self.assertEqual(evidence["observed_assembled_image_digest"], IMAGE_ID)
            self.assertEqual(evidence["artifact"]["path"], FIXTURE_NAME)
            self.assertEqual(
                evidence["artifact"]["sha256"],
                hashlib.sha256(FIXTURE_CONTENT).hexdigest(),
            )

        for spy in spies.values():
            spy.assert_not_called()
        self.assertEqual(
            self.host_file.read_text(encoding="utf-8"), "print('host baseline')\n",
        )
        self.assertFalse((self.workspace / FIXTURE_NAME).exists())
        self.assertEqual(
            sum(call[:2] == ("create", "--pull") for call in self.runner.calls), 1,
        )
        create = self.runner.create_args
        self.assertIsNotNone(create)
        assert create is not None
        self.assertEqual(
            create,
            (
                "create", "--pull", "never", "--name", SANDBOX,
                TEST_SBX_IMAGE_IDENTITY.create_image_reference,
            ),
        )
        self.assertNotIn("--kit", create)
        self.assertNotIn(str(self.workspace), create)
        self.assertFalse(any("-it" in call or "opencode" in call for call in self.runner.calls))
        self.assertFalse(any("login" in call for call in self.operator_calls))
        self.assertFalse(any(call[:3] == ("docker", "image", "inspect")
                             for call in self.operator_calls))
        self.assertFalse(any(call[:2] in (("docker", "image"), ("docker", "build"))
                             and any(token in {"pull", "build", "login"} for token in call)
                             for call in self.operator_calls))

    def test_auth_required_stops_before_create_without_host_docker_fallback(self) -> None:
        self.runner.template_result = (
            1, "", "error: not signed in to Docker\n",
        )

        status, output = self._invoke(resolve_identity=False)

        self.assertEqual(status, 1)
        self.assertIn("SBX_AUTH_REQUIRED", output)
        self.assertFalse(any(
            call[:1] == ("create",) and call != ("create", "--help")
            for call in self.runner.calls
        ))
        self.assertFalse(any(call[:3] == ("docker", "image", "inspect")
                             for call in self.operator_calls))

    def test_cli_without_pull_prevention_stops_before_create(self) -> None:
        self.runner.pull_supported = False

        status, output = self._invoke()

        self.assertEqual(status, 1)
        self.assertIn("pull", output.lower())
        self.assertFalse(any(call[:2] == ("create", "--pull") for call in self.runner.calls))

    def test_acceptance_rejects_apply_provider_and_credential_modes_before_side_effects(self) -> None:
        blocked = (
            ("--apply",),
            ("--allow-deletions",),
            ("--allow-paid-inference",),
            ("--use-cloudflare-ai-gateway",),
            ("--use-host-broker",),
            ("--host-broker-capability-fd", "3"),
            ("--sbx-user", "another-user"),
            ("--provision-artifacts",),
            ("--phase4-plugins",),
            ("--plugin-dir", str(self.root / "plugin")),
        )
        for options in blocked:
            with self.subTest(options=options):
                status, _ = self._invoke(*options)
                self.assertNotEqual(status, 0)
                self.assertEqual(self.runner.calls, [])
                self.assertEqual(self.operator_calls, [])

    def test_acceptance_rejects_slice_b_before_any_side_effects(self) -> None:
        status, output = self._invoke("--slice-b")

        self.assertEqual(status, 1)
        self.assertIn("SLICE_B_LIVE_NOT_ACCEPTED", output)
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(self.operator_calls, [])

    def test_existing_unreceipted_sandbox_is_never_recreated_or_reused(self) -> None:
        self.runner.created = True

        status, output = self._invoke()

        self.assertEqual(status, 1)
        self.assertIn("session", output.lower())
        self.assertFalse(any(call[:2] == ("create", "--pull") for call in self.runner.calls))

    def test_changed_sandbox_identity_is_rejected_without_fallback_create(self) -> None:
        manifest = oc2_workspace.snapshot(self.workspace)
        session = oc2_session.create(
            self.state_root,
            SANDBOX,
            oc2.ROOT + "/projects/" + "a" * 32,
            manifest,
            sandbox_id=SANDBOX_ID,
        )
        receipt_path = session.directory / "receipt.json"
        receipt = json.loads(receipt_path.read_bytes())
        receipt["image_reference"] = "docker.io/docker/sbx-kit-shell:1.0.0"
        receipt["image_identity"] = IMAGE_ID
        receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
        self.runner.created = True
        self.runner.sandbox_id = OTHER_SANDBOX_ID

        status, output = self._invoke()

        self.assertEqual(status, 1)
        self.assertIn("identity mismatch", output.lower())
        self.assertFalse(any(call[:2] == ("create", "--pull") for call in self.runner.calls))

    def test_changed_image_identity_is_rejected_without_fallback_create(self) -> None:
        session = oc2_session.create(
            self.state_root,
            SANDBOX,
            oc2.ROOT + "/projects/" + "a" * 32,
            oc2_workspace.snapshot(self.workspace),
            sandbox_id=SANDBOX_ID,
            image_reference="docker.io/docker/sbx-kit-shell:1.0.0",
            image_identity=IMAGE_ID,
        )
        receipt_path = session.directory / "receipt.json"
        receipt = json.loads(receipt_path.read_bytes())
        receipt["image_identity"] = "sha256:" + "d" * 64
        receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
        self.runner.created = True

        status, output = self._invoke()

        self.assertEqual(status, 1)
        self.assertIn("identity mismatch", output.lower())
        self.assertFalse(any(call[:2] == ("create", "--pull") for call in self.runner.calls))

    def test_acceptance_session_cannot_be_applied_through_standard_session_mode(self) -> None:
        session = oc2_session.create(
            self.state_root,
            SANDBOX,
            oc2.ROOT + "/projects/" + "a" * 32,
            oc2_workspace.snapshot(self.workspace),
            sandbox_id=SANDBOX_ID,
            image_reference=oc2.SHELL_WORKLOAD,
            image_identity=IMAGE_ID,
        )
        (session.directory / "collected").mkdir()
        oc2_session.update(session, collected=True)

        with patch.object(
            oc2_workspace,
            "apply_changes",
            side_effect=AssertionError("Host Apply must not run for acceptance Sessions"),
        ) as apply_changes:
            with self.assertRaises(oc2.Stop):
                oc2._session_action(
                    argparse.Namespace(sandbox=SANDBOX, allow_deletions=False),
                    self.workspace,
                    self.state_root,
                    collect=False,
                )
        apply_changes.assert_not_called()

    def test_legacy_acceptance_receipt_cannot_be_collected_without_sbx_image_proof(self) -> None:
        session = oc2_session.create(
            self.state_root,
            SANDBOX,
            oc2.ROOT + "/projects/" + "a" * 32,
            oc2_workspace.snapshot(self.workspace),
            sandbox_id=SANDBOX_ID,
            image_reference=oc2.SHELL_WORKLOAD,
            image_identity=IMAGE_ID,
        )

        with patch.object(oc2, "Runner") as runner:
            with self.assertRaisesRegex(oc2.Stop, "SBX_IDENTITY_MISSING"):
                oc2._session_action(
                    argparse.Namespace(
                        sandbox=SANDBOX,
                        sbx_user=getpass.getuser(),
                        allow_deletions=False,
                    ),
                    self.workspace,
                    self.state_root,
                    collect=True,
                    sandbox_acceptance_no_provider=True,
                )

        runner.assert_not_called()
        self.assertFalse((session.directory / "collected").exists())

    def test_non_temporary_or_dirty_workspace_is_rejected_before_image_inspection(self) -> None:
        self.host_file.write_text("uncommitted\n", encoding="utf-8")

        status, output = self._invoke()

        self.assertEqual(status, 1)
        self.assertIn("clean", output.lower())
        self.assertEqual(self.operator_calls, [])
        self.assertEqual(self.runner.calls, [])


if __name__ == "__main__":
    unittest.main()
