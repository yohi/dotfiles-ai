from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import oc2  # noqa: E402


KIT_DIGEST = (
    "sha256:a72c2ead8a2ab26ac552e4578ea0e23b5e777e81e8a90108e676be09cffa69a4"
)
ASSEMBLED_DIGEST = (
    "sha256:da58dea6d49cbac15aab85d567c97d1b7b3b3d46bfe986f29f86b6fcec1e576d"
)
SANDBOX_ID = "08e0c638-0c56-4284-9299-58b40435e39e"
ASSEMBLED_TAG = "768d7bc1d116dfc1"
KIT_REFERENCE = "docker.io/docker/sbx-kit-shell:1.0.0"


def template_record(
    repository: str,
    tag: str,
    digest: str,
    *,
    template_id: str | None = None,
    size: int = 509311707,
) -> dict[str, object]:
    return {
        "id": template_id or digest,
        "repository": repository,
        "tag": tag,
        "digest": digest,
        "flavor": "shell",
        "created_at": "2026-10-29T20:45:17Z",
        "size": size,
    }


def template_listing(*, kit_tag: str = "1.0.0") -> str:
    return json.dumps([
        template_record(
            "docker.io/docker/sbx-kit-shell", kit_tag, KIT_DIGEST,
        ),
        template_record(
            "docker.io/library/sandbox-kit-assembled",
            ASSEMBLED_TAG,
            ASSEMBLED_DIGEST,
            size=630450244,
        ),
    ])


def inspect_output(
    *,
    sandbox_id: str = SANDBOX_ID,
    image: str = f"sandbox-kit-assembled:{ASSEMBLED_TAG}",
    image_digest: str = ASSEMBLED_DIGEST,
    kits: list[str] | None = None,
) -> str:
    return json.dumps({
        "id": sandbox_id,
        "image": image,
        "image_digest": image_digest,
        "kits": kits or [
            KIT_REFERENCE,
            "/tmp/oc2-kits-dbysdxvx/oc2-credentials",
            "/tmp/oc2-kits-dbysdxvx/oc2-opencode-cli",
        ],
    })


class FakeSbxResultRunner:
    def __init__(self, returncode: int, stdout: str, stderr: str = "") -> None:
        self.result = (returncode, stdout, stderr)
        self.template_result = self.result
        self.inspect_result = self.result
        self.calls: list[tuple[str, ...]] = []

    def sbx_detailed_result(self, *args: str) -> tuple[int, str, str]:
        self.calls.append(args)
        if "template" in args:
            return self.template_result
        if "inspect" in args:
            return self.inspect_result
        return self.result


class SbxImageIdentityTests(unittest.TestCase):
    def _resolved_identity(self) -> oc2.SbxNativeImageIdentity:
        runner = FakeSbxResultRunner(0, template_listing())
        return oc2.resolve_sbx_native_workload_image_identity(runner)

    def test_template_query_auth_failure_is_distinct_and_uses_measured_flags(self) -> None:
        runner = FakeSbxResultRunner(
            1, "", "error: not signed in to Docker\n  try: sbx login\n",
        )

        with self.assertRaisesRegex(oc2.Stop, "SBX_AUTH_REQUIRED"):
            oc2.resolve_sbx_native_workload_image_identity(runner)

        self.assertEqual(
            runner.calls,
            [(
                "--no-input", "template", "ls", "--all", "--digests", "--no-trunc",
                "--json",
            )],
        )

    def test_template_query_invalid_json_is_rejected(self) -> None:
        runner = FakeSbxResultRunner(0, "{not-json")

        with self.assertRaisesRegex(oc2.Stop, "SBX_OUTPUT_INVALID"):
            oc2.resolve_sbx_native_workload_image_identity(runner)

    def test_template_duplicate_json_keys_are_rejected(self) -> None:
        record = template_record(
            "docker.io/docker/sbx-kit-shell", "1.0.0", KIT_DIGEST,
        )
        duplicate_repository = json.dumps(record)[:-1] + (
            ',"repository":"docker.io/other/sbx-kit-shell"}'
        )
        runner = FakeSbxResultRunner(0, "[" + duplicate_repository + "]")

        with self.assertRaisesRegex(oc2.Stop, "SBX_OUTPUT_INVALID"):
            oc2.resolve_sbx_native_workload_image_identity(runner)

    def test_measured_template_records_resolve_exact_tag_without_platform(self) -> None:
        runner = FakeSbxResultRunner(0, template_listing())

        identity = oc2.resolve_sbx_native_workload_image_identity(runner)

        self.assertEqual(identity.requested_kit_reference, KIT_REFERENCE)
        self.assertEqual(identity.resolved_kit_digest, KIT_DIGEST)
        self.assertEqual(
            identity.create_image_reference,
            "docker.io/docker/sbx-kit-shell@" + KIT_DIGEST,
        )
        self.assertEqual(identity.template_id, KIT_DIGEST)
        self.assertNotIn("platform", json.loads(template_listing())[0])
        self.assertIn("--json", runner.calls[0])

    def test_untagged_kit_is_not_a_fallback_for_requested_tag(self) -> None:
        runner = FakeSbxResultRunner(0, template_listing(kit_tag=""))

        with self.assertRaisesRegex(oc2.Stop, "SBX_IMAGE_NOT_FOUND"):
            oc2.resolve_sbx_native_workload_image_identity(runner)

    def test_template_not_found_is_distinct_from_authentication(self) -> None:
        runner = FakeSbxResultRunner(1, "", "template image not found")

        with self.assertRaisesRegex(oc2.Stop, "SBX_IMAGE_NOT_FOUND"):
            oc2.resolve_sbx_native_workload_image_identity(runner)

    def test_unknown_template_flags_are_classified_as_unsupported_cli(self) -> None:
        runner = FakeSbxResultRunner(2, "", "unknown flag: --digests")

        with self.assertRaisesRegex(oc2.Stop, "SBX_CLI_UNSUPPORTED"):
            oc2.resolve_sbx_native_workload_image_identity(runner)

    def test_post_create_inspect_json_is_not_treated_as_image_identity(self) -> None:
        runner = FakeSbxResultRunner(0, "")
        runner.inspect_result = (0, inspect_output(), "")
        runner.template_result = (0, template_listing(), "")

        evidence = oc2.verify_sbx_native_sandbox_image_identity(
            runner, "oc2-test", self._resolved_identity(), SANDBOX_ID,
        )

        self.assertEqual(
            runner.calls,
            [
                ("--no-input", "inspect", "oc2-test", "--json"),
                (
                    "--no-input", "template", "ls", "--all", "--digests",
                    "--no-trunc", "--json",
                ),
            ],
        )
        self.assertEqual(evidence.sandbox_id, SANDBOX_ID)
        self.assertEqual(
            evidence.assembled_image_reference,
            f"sandbox-kit-assembled:{ASSEMBLED_TAG}",
        )
        self.assertEqual(evidence.observed_assembled_image_digest, ASSEMBLED_DIGEST)
        self.assertIn(KIT_REFERENCE, evidence.observed_kit_references)
        self.assertNotEqual(evidence.observed_assembled_image_digest, KIT_DIGEST)

    def test_mountless_create_uses_the_verified_digest_and_never_the_tag(self) -> None:
        identity = self._resolved_identity()

        args = oc2.mountless_create_args(
            "oc2-test",
            Path("/tmp/credentials"),
            Path("/tmp/opencode-cli"),
            image_identity=identity,
        )

        self.assertEqual(args[:4], ["create", "--pull", "never", "--name"])
        self.assertEqual(args[-1], identity.create_image_reference)
        self.assertNotIn(identity.requested_kit_reference, args)

    def test_acceptance_create_uses_the_verified_digest_and_never_the_tag(self) -> None:
        identity = self._resolved_identity()

        args = oc2._sandbox_acceptance_create_args("oc2-test", identity)

        self.assertEqual(args, [
            "create", "--pull", "never", "--name", "oc2-test",
            identity.create_image_reference,
        ])
        self.assertNotIn(identity.requested_kit_reference, args)

    def test_mismatched_kit_repository_is_not_a_verified_identity(self) -> None:
        runner = FakeSbxResultRunner(0, json.dumps([
            template_record("docker.io/other/sbx-kit-shell", "1.0.0", KIT_DIGEST),
            template_record(
                "docker.io/library/sandbox-kit-assembled",
                ASSEMBLED_TAG,
                ASSEMBLED_DIGEST,
            ),
        ]))

        with self.assertRaisesRegex(oc2.Stop, "SBX_IMAGE_NOT_FOUND"):
            oc2.resolve_sbx_native_workload_image_identity(runner)

    def test_inspect_sandbox_id_must_match_expected_id(self) -> None:
        runner = FakeSbxResultRunner(0, "")
        runner.inspect_result = (0, inspect_output(sandbox_id="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"), "")
        runner.template_result = (0, template_listing(), "")

        with self.assertRaisesRegex(oc2.Stop, "SBX_IDENTITY_MISMATCH"):
            oc2.verify_sbx_native_sandbox_image_identity(
                runner, "oc2-test", self._resolved_identity(), SANDBOX_ID,
            )

    def test_assembled_digest_must_match_catalog_not_kit_digest(self) -> None:
        runner = FakeSbxResultRunner(0, "")
        runner.inspect_result = (
            0, inspect_output(image_digest="sha256:" + "e" * 64), "",
        )
        runner.template_result = (0, template_listing(), "")

        with self.assertRaisesRegex(oc2.Stop, "SBX_IDENTITY_MISMATCH"):
            oc2.verify_sbx_native_sandbox_image_identity(
                runner, "oc2-test", self._resolved_identity(), SANDBOX_ID,
            )

    def test_kit_template_cannot_also_certify_the_assembled_image(self) -> None:
        runner = FakeSbxResultRunner(0, "")
        runner.inspect_result = (
            0,
            inspect_output(image=KIT_REFERENCE, image_digest=KIT_DIGEST),
            "",
        )
        runner.template_result = (
            0,
            json.dumps([template_record(
                "docker.io/docker/sbx-kit-shell", "1.0.0", KIT_DIGEST,
            )]),
            "",
        )

        with self.assertRaisesRegex(oc2.Stop, "SBX_IDENTITY_MISMATCH"):
            oc2.verify_sbx_native_sandbox_image_identity(
                runner, "oc2-test", self._resolved_identity(), SANDBOX_ID,
            )

    def test_assembled_image_missing_from_template_catalog_is_not_verified(self) -> None:
        runner = FakeSbxResultRunner(0, "")
        runner.inspect_result = (0, inspect_output(), "")
        runner.template_result = (
            0,
            json.dumps([template_record(
                "docker.io/docker/sbx-kit-shell", "1.0.0", KIT_DIGEST,
            )]),
            "",
        )

        with self.assertRaisesRegex(oc2.Stop, "SBX_IMAGE_NOT_FOUND"):
            oc2.verify_sbx_native_sandbox_image_identity(
                runner, "oc2-test", self._resolved_identity(), SANDBOX_ID,
            )

    def test_inspect_kit_reference_contradiction_is_not_verified(self) -> None:
        runner = FakeSbxResultRunner(0, "")
        runner.inspect_result = (
            0, inspect_output(kits=["docker.io/docker/sbx-kit-shell:2.0.0"]), "",
        )
        runner.template_result = (0, template_listing(), "")

        with self.assertRaisesRegex(oc2.Stop, "SBX_IDENTITY_MISMATCH"):
            oc2.verify_sbx_native_sandbox_image_identity(
                runner, "oc2-test", self._resolved_identity(), SANDBOX_ID,
            )

    def test_post_create_template_must_still_bind_requested_kit_digest(self) -> None:
        runner = FakeSbxResultRunner(0, "")
        runner.inspect_result = (0, inspect_output(), "")
        runner.template_result = (0, json.dumps([
            template_record(
                "docker.io/docker/sbx-kit-shell",
                "1.0.0",
                "sha256:" + "b" * 64,
            ),
            template_record(
                "docker.io/library/sandbox-kit-assembled",
                ASSEMBLED_TAG,
                ASSEMBLED_DIGEST,
                size=630450244,
            ),
        ]), "")

        with self.assertRaisesRegex(oc2.Stop, "SBX_IDENTITY_MISMATCH"):
            oc2.verify_sbx_native_sandbox_image_identity(
                runner, "oc2-test", self._resolved_identity(), SANDBOX_ID,
            )

    def test_template_json_missing_required_field_is_not_verified(self) -> None:
        record = template_record(
            "docker.io/docker/sbx-kit-shell", "1.0.0", KIT_DIGEST,
        )
        del record["created_at"]
        runner = FakeSbxResultRunner(0, json.dumps([record]))

        with self.assertRaisesRegex(oc2.Stop, "SBX_IDENTITY_MISSING"):
            oc2.resolve_sbx_native_workload_image_identity(runner)

    def test_template_digest_format_is_validated(self) -> None:
        runner = FakeSbxResultRunner(0, json.dumps([
            template_record(
                "docker.io/docker/sbx-kit-shell", "1.0.0", "sha256:bad",
            ),
        ]))

        with self.assertRaisesRegex(oc2.Stop, "SBX_IDENTITY_MISSING"):
            oc2.resolve_sbx_native_workload_image_identity(runner)

    def test_duplicate_exact_template_candidates_are_ambiguous(self) -> None:
        kit = template_record(
            "docker.io/docker/sbx-kit-shell", "1.0.0", KIT_DIGEST,
        )
        runner = FakeSbxResultRunner(0, json.dumps([kit, dict(kit)]))

        with self.assertRaisesRegex(oc2.Stop, "SBX_IDENTITY_AMBIGUOUS"):
            oc2.resolve_sbx_native_workload_image_identity(runner)


if __name__ == "__main__":
    unittest.main()
