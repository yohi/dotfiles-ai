from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import oc2_session  # noqa: E402
import oc2_workspace  # noqa: E402
import oc2  # noqa: E402


class SessionLifecycleTests(unittest.TestCase):
    def _create(self, state_root: Path, root: Path, *, sandbox: str) -> oc2_session.Session:
        manifest = oc2_workspace.snapshot(root)
        return oc2_session.create(
            state_root,
            sandbox,
            "/home/agent/workspace/oc2/projects/" + ("a" if sandbox == "oc2-dev" else "b") * 32,
            manifest,
            sandbox_id=(
                "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
                if sandbox == "oc2-dev"
                else "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
            ),
        )

    def test_create_records_session_identity_and_first_generation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "workspace"
            root.mkdir()
            (root / "main.py").write_text("hello\n", encoding="utf-8")
            manifest = oc2_workspace.snapshot(root)
            state_root = Path(temporary) / "state"
            session = oc2_session.create(
                state_root,
                "oc2-dev",
                "/home/agent/workspace/oc2/projects/" + "a" * 32,
                manifest,
                sandbox_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            )

            receipt = json.loads((session.directory / "receipt.json").read_bytes())
            expected_workspace_id = oc2_session.workspace_identity(root)

        self.assertEqual(session.generation, 1)
        self.assertEqual(str(uuid.UUID(session.session_id)), session.session_id)
        self.assertEqual(receipt["schema"], "dotfiles-ai/oc2-session/v3")
        self.assertEqual(receipt["generation"], 1)
        self.assertEqual(receipt["session_id"], session.session_id)
        self.assertEqual(receipt["workspace_id"], expected_workspace_id)
        self.assertEqual(receipt["state"], "ACTIVE")
        self.assertFalse(session.has_verified_sbx_image_identity)

    def test_v3_keeps_legacy_image_fields_readable_but_not_verified(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "workspace"
            root.mkdir()
            state_root = Path(temporary) / "state"
            kit_reference = "docker.io/docker/sbx-kit-shell@sha256:" + "a" * 64
            runtime_image_id = "sha256:" + "b" * 64
            session = oc2_session.create(
                state_root,
                "oc2-dev",
                "/home/agent/workspace/oc2/projects/" + "a" * 32,
                oc2_workspace.snapshot(root),
                sandbox_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                image_reference=kit_reference,
                image_identity=runtime_image_id,
                requested_image_tag="docker.io/docker/sbx-kit-shell:1.0.0",
                expected_kit_digest=kit_reference,
                observed_runtime_image_identity=runtime_image_id,
                image_platform="linux/amd64",
                image_evidence_source=(
                    "sbx template ls --format json; sbx inspect --format json"
                ),
                image_verification_status="VERIFIED",
            )

            loaded = oc2_session.load(state_root, root)
            receipt = json.loads((session.directory / "receipt.json").read_bytes())

        self.assertEqual(receipt["schema"], "dotfiles-ai/oc2-session/v3")
        self.assertEqual(receipt["expected_kit_digest"], kit_reference)
        self.assertEqual(receipt["observed_runtime_image_identity"], runtime_image_id)
        self.assertEqual(receipt["image_platform"], "linux/amd64")
        self.assertEqual(receipt["image_verification_status"], "VERIFIED")
        self.assertFalse(loaded.has_verified_sbx_image_identity)

    def test_v3_records_separate_kit_and_assembled_image_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "workspace"
            root.mkdir()
            state_root = Path(temporary) / "state"
            sandbox_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
            requested_kit_reference = "docker.io/docker/sbx-kit-shell:1.0.0"
            resolved_kit_digest = "sha256:" + "a" * 64
            create_image_reference = (
                "docker.io/docker/sbx-kit-shell@" + resolved_kit_digest
            )
            assembled_image_reference = "sandbox-kit-assembled:768d7bc1d116dfc1"
            assembled_digest = "sha256:" + "d" * 64
            kit_references = (
                requested_kit_reference,
                "/tmp/oc2-kits-test/oc2-credentials",
                "/tmp/oc2-kits-test/oc2-opencode-cli",
            )
            session = oc2_session.create(
                state_root,
                "oc2-dev",
                "/home/agent/workspace/oc2/projects/" + "a" * 32,
                oc2_workspace.snapshot(root),
                sandbox_id=sandbox_id,
                create_image_reference=create_image_reference,
                requested_kit_reference=requested_kit_reference,
                resolved_kit_digest=resolved_kit_digest,
                observed_sandbox_id=sandbox_id,
                assembled_image_reference=assembled_image_reference,
                observed_assembled_image_digest=assembled_digest,
                observed_kit_references=kit_references,
                image_evidence_source=(
                    "sbx template ls --all --digests --no-trunc --json; "
                    "sbx inspect --json"
                ),
                image_verification_status="VERIFIED",
            )

            loaded = oc2_session.load(state_root, root)
            receipt = json.loads((session.directory / "receipt.json").read_bytes())

        self.assertEqual(receipt["schema"], "dotfiles-ai/oc2-session/v3")
        self.assertEqual(receipt["requested_kit_reference"], requested_kit_reference)
        self.assertEqual(receipt["resolved_kit_digest"], resolved_kit_digest)
        self.assertEqual(receipt["create_image_reference"], create_image_reference)
        self.assertEqual(receipt["observed_sandbox_id"], sandbox_id)
        self.assertEqual(receipt["assembled_image_reference"], assembled_image_reference)
        self.assertEqual(receipt["observed_assembled_image_digest"], assembled_digest)
        self.assertNotEqual(receipt["resolved_kit_digest"], assembled_digest)
        self.assertEqual(receipt["observed_kit_references"], list(kit_references))
        self.assertTrue(loaded.has_verified_sbx_image_identity)

    def test_v3_rejects_kit_and_create_reference_disagreement(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "workspace"
            root.mkdir()

            with self.assertRaisesRegex(
                oc2_workspace.WorkspaceError, "image verification evidence is invalid",
            ):
                oc2_session.create(
                    Path(temporary) / "state",
                    "oc2-dev",
                    "/home/agent/workspace/oc2/projects/" + "a" * 32,
                    oc2_workspace.snapshot(root),
                    sandbox_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                    create_image_reference=(
                        "docker.io/other/sbx-kit-shell@sha256:" + "a" * 64
                    ),
                    requested_kit_reference="docker.io/docker/sbx-kit-shell:1.0.0",
                    resolved_kit_digest="sha256:" + "a" * 64,
                    observed_sandbox_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                    assembled_image_reference=(
                        "sandbox-kit-assembled:768d7bc1d116dfc1"
                    ),
                    observed_assembled_image_digest="sha256:" + "d" * 64,
                    observed_kit_references=(
                        "docker.io/docker/sbx-kit-shell:1.0.0",
                    ),
                    image_evidence_source="sbx inspect --json",
                    image_verification_status="VERIFIED",
                )

    def test_v3_rejects_assembled_image_aliasing_the_requested_kit(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "workspace"
            root.mkdir()
            requested_kit_reference = "docker.io/docker/sbx-kit-shell:1.0.0"
            resolved_kit_digest = "sha256:" + "a" * 64

            with self.assertRaisesRegex(
                oc2_workspace.WorkspaceError, "image verification evidence is invalid",
            ):
                oc2_session.create(
                    Path(temporary) / "state",
                    "oc2-dev",
                    "/home/agent/workspace/oc2/projects/" + "a" * 32,
                    oc2_workspace.snapshot(root),
                    sandbox_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                    create_image_reference=(
                        "docker.io/docker/sbx-kit-shell@" + resolved_kit_digest
                    ),
                    requested_kit_reference=requested_kit_reference,
                    resolved_kit_digest=resolved_kit_digest,
                    observed_sandbox_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                    assembled_image_reference=requested_kit_reference,
                    observed_assembled_image_digest=resolved_kit_digest,
                    observed_kit_references=(requested_kit_reference,),
                    image_evidence_source="sbx inspect --json",
                    image_verification_status="VERIFIED",
                )

    def test_v3_rejects_mixing_legacy_and_sbx_native_image_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "workspace"
            root.mkdir()
            requested_kit_reference = "docker.io/docker/sbx-kit-shell:1.0.0"
            resolved_kit_digest = "sha256:" + "a" * 64
            create_image_reference = (
                "docker.io/docker/sbx-kit-shell@" + resolved_kit_digest
            )
            sandbox_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"

            with self.assertRaisesRegex(
                oc2_workspace.WorkspaceError, "cannot mix legacy and SBX image evidence",
            ):
                oc2_session.create(
                    Path(temporary) / "state",
                    "oc2-dev",
                    "/home/agent/workspace/oc2/projects/" + "a" * 32,
                    oc2_workspace.snapshot(root),
                    sandbox_id=sandbox_id,
                    image_reference=create_image_reference,
                    image_identity="sha256:" + "b" * 64,
                    create_image_reference=create_image_reference,
                    requested_kit_reference=requested_kit_reference,
                    resolved_kit_digest=resolved_kit_digest,
                    observed_sandbox_id=sandbox_id,
                    assembled_image_reference="sandbox-kit-assembled:768d7bc1d116dfc1",
                    observed_assembled_image_digest="sha256:" + "d" * 64,
                    observed_kit_references=(requested_kit_reference,),
                    image_evidence_source="sbx inspect --json",
                    image_verification_status="VERIFIED",
                )

    def test_collect_rejects_legacy_v3_before_sandbox_access(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "workspace"
            root.mkdir()
            state_root = Path(temporary) / "state"
            self._create(state_root, root, sandbox="oc2-dev")

            with patch.object(oc2, "Runner") as runner:
                with self.assertRaisesRegex(oc2.Stop, "SBX_IDENTITY_MISSING"):
                    oc2._session_action(
                        argparse.Namespace(
                            sandbox="oc2-dev",
                            sbx_user="test-user",
                            allow_deletions=False,
                        ),
                        root,
                        state_root,
                        collect=True,
                    )

        runner.assert_not_called()

    def test_new_generation_requires_applied_prior_and_preserves_its_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "workspace"
            root.mkdir()
            (root / "main.py").write_text("hello\n", encoding="utf-8")
            state_root = Path(temporary) / "state"
            first = self._create(state_root, root, sandbox="oc2-dev")

            with self.assertRaises(oc2_workspace.WorkspaceError):
                self._create(state_root, root, sandbox="oc2-next")

            (first.directory / "collected").mkdir(mode=0o700)
            oc2_session.update(first, collected=True, applied=True)
            second = self._create(state_root, root, sandbox="oc2-next")
            loaded = oc2_session.load(state_root, root)

            self.assertEqual(second.generation, 2)
            self.assertEqual(loaded.session_id, second.session_id)
            self.assertTrue((first.directory / "receipt.json").is_file())
            old_receipt = json.loads((first.directory / "receipt.json").read_bytes())
            self.assertEqual(old_receipt["state"], "APPLIED")

    def test_load_rejects_corrupt_receipt_and_generation_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "workspace"
            root.mkdir()
            state_root = Path(temporary) / "state"
            session = self._create(state_root, root, sandbox="oc2-dev")
            receipt_path = session.directory / "receipt.json"
            original = receipt_path.read_bytes()
            try:
                receipt = json.loads(original)
                receipt["generation"] = 2
                receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
                with self.assertRaises(oc2_workspace.WorkspaceError):
                    oc2_session.load(state_root, root)
                receipt_path.write_text("{broken", encoding="utf-8")
                with self.assertRaises(oc2_workspace.WorkspaceError):
                    oc2_session.load(state_root, root)
            finally:
                receipt_path.write_bytes(original)

    def test_orphan_generation_store_is_not_treated_as_empty_state(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "workspace"
            root.mkdir()
            state_root = Path(temporary) / "state"
            base = oc2_session.session_directory(state_root, root)
            base.mkdir(mode=0o700)
            (base / "generations").mkdir(mode=0o700)

            with self.assertRaises(oc2_workspace.WorkspaceError):
                oc2_session.load_if_exists(state_root, root)

    def test_cli_collect_then_apply_uses_saved_receipt_and_explicit_apply(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "workspace"
            root.mkdir()
            (root / "main.py").write_text("baseline\n", encoding="utf-8")
            baseline = oc2_workspace.snapshot(root)
            state_root = Path(temporary) / "state"
            requested_kit_reference = "docker.io/docker/sbx-kit-shell:1.0.0"
            resolved_kit_digest = "sha256:" + "a" * 64
            sandbox_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
            assembled_image_reference = "sandbox-kit-assembled:768d7bc1d116dfc1"
            assembled_digest = "sha256:" + "d" * 64
            assembled_evidence = oc2.SbxAssembledImageIdentity(
                sandbox_id=sandbox_id,
                assembled_image_reference=assembled_image_reference,
                observed_assembled_image_digest=assembled_digest,
                observed_kit_references=(
                    requested_kit_reference,
                    "/tmp/oc2-kits-test/oc2-credentials",
                    "/tmp/oc2-kits-test/oc2-opencode-cli",
                ),
                evidence_source=(
                    "sbx inspect --json; "
                    "sbx template ls --all --digests --no-trunc --json"
                ),
                verification_status="VERIFIED",
            )
            session = oc2_session.create(
                state_root,
                "oc2-dev",
                "/home/agent/workspace/oc2/projects/" + "a" * 32,
                baseline,
                sandbox_id=sandbox_id,
                create_image_reference=(
                    "docker.io/docker/sbx-kit-shell@" + resolved_kit_digest
                ),
                requested_kit_reference=requested_kit_reference,
                resolved_kit_digest=resolved_kit_digest,
                observed_sandbox_id=sandbox_id,
                assembled_image_reference=assembled_image_reference,
                observed_assembled_image_digest=assembled_digest,
                observed_kit_references=assembled_evidence.observed_kit_references,
                image_evidence_source=(
                    "sbx template ls --all --digests --no-trunc --json; "
                    + assembled_evidence.evidence_source
                ),
                image_verification_status="VERIFIED",
            )
            guest = Path(temporary) / "guest"
            guest.mkdir()
            (guest / "main.py").write_text("guest change\n", encoding="utf-8")

            class CollectionRunner:
                def sbx(self, *args: str, **kwargs: object) -> str:
                    self.args = args
                    shutil.copytree(guest, Path(args[-1]))
                    return ""

            runner = CollectionRunner()
            with (
                patch.object(oc2, "Runner", return_value=runner),
                patch.object(oc2, "is_compatible_sandbox", return_value=True),
                patch.object(oc2, "grant_collection_directory_access"),
                patch.object(oc2, "grant_collected_workspace_access"),
                patch.object(oc2, "run_operator"),
                patch.object(
                    oc2,
                    "verify_sbx_native_sandbox_image_identity",
                    return_value=assembled_evidence,
                ),
            ):
                collect_result = oc2.main([
                    "--collect", "--sandbox", "oc2-dev",
                    "--workspace", str(root), "--state-root", str(state_root),
                ])

            self.assertEqual(collect_result, 0)
            self.assertEqual((root / "main.py").read_text(encoding="utf-8"), "baseline\n")
            self.assertEqual(
                (session.directory / "collected" / "main.py").read_text(encoding="utf-8"),
                "guest change\n",
            )

            apply_result = oc2.main([
                "--apply", "--sandbox", "oc2-dev",
                "--workspace", str(root), "--state-root", str(state_root),
            ])

            self.assertEqual(apply_result, 0)
            self.assertEqual((root / "main.py").read_text(encoding="utf-8"), "guest change\n")
            self.assertTrue(oc2_session.load(state_root, root).applied)
