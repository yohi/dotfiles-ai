from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Mapping
from unittest.mock import patch

import yaml

SCRIPTS = pathlib.Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import oc2  # noqa: E402
import oc2_session  # noqa: E402
import oc2_assets  # noqa: E402
import oc2_identity  # noqa: E402
from sandbox.scripts import oc2_artifacts  # noqa: E402

TEST_SBX_IMAGE_IDENTITY = oc2.SbxNativeImageIdentity(
    requested_kit_reference=oc2.SHELL_WORKLOAD,
    resolved_kit_digest='sha256:' + 'a' * 64,
    create_image_reference=(
        'docker.io/docker/sbx-kit-shell@sha256:' + 'a' * 64
    ),
    template_id='sha256:' + 'a' * 64,
    evidence_source='sbx template ls --all --digests --no-trunc --json',
    verification_status='VERIFIED',
)
TEST_SBX_ASSEMBLED_IMAGE_IDENTITY = oc2.SbxAssembledImageIdentity(
    sandbox_id='aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',
    assembled_image_reference='sandbox-kit-assembled:768d7bc1d116dfc1',
    observed_assembled_image_digest='sha256:' + 'd' * 64,
    observed_kit_references=(
        oc2.SHELL_WORKLOAD,
        '/tmp/oc2-kits-test/oc2-credentials',
        '/tmp/oc2-kits-test/oc2-opencode-cli',
    ),
    evidence_source=(
        'sbx inspect --json; '
        'sbx template ls --all --digests --no-trunc --json'
    ),
    verification_status='VERIFIED',
)


def _oc2_extensions(*, include_agents: bool = True) -> str:
    """Build the APM OC2 extension fixture with optional fixed Agents."""
    agents = (
        'x-oc2-agents:\n'
        '  hephaestus:\n'
        '    mode: primary\n'
        '    model: openai/gpt-6-luna\n'
        '  oracle:\n'
        '    mode: subagent\n'
        '    model: openai/gpt-6-luna\n'
        if include_agents else 'x-oc2-agents: {}\n'
    )
    return (
        'x-oc2-assets:\n' + ''.join(
            f'  - {source}\n' for source in oc2_assets.SOURCE_TO_TARGET
        ) +
        agents +
        'x-oc2-plugins: {enabled: false, allowlist: [superpowers]}\n' +
        'x-oc2-mcp:\n'
        '  enabled: false\n'
        '  servers: []\n'
    )


class FakeSbx:
    def __init__(self) -> None:
        self.created = False
        self.installed = False
        self.kit_supported = True
        self.copied_config: str | None = None
        self.copied_files: dict[str, str] = {}
        self.workspace_files: dict[str, bytes] = {}
        self.workspace_destination: str | None = None
        self.remote_files: dict[str, bytes] = {}
        self.created_mixin_spec: str | None = None
        self.created_mixin_path: pathlib.Path | None = None
        self.created_runtime_mixin_spec: str | None = None
        self.created_cli_binary: bytes | None = None
        self.mixin_exists_at_launch: bool | None = None
        self.session_receipt_parent: pathlib.Path | None = None
        self.session_ready_at_launch: bool | None = None
        self.sandbox_id = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
        self.sandbox_cloudflare_secret = True
        self.global_cloudflare_secret = False
        self.secret_set_fails = False
        self.secret_set_stores = True
        self.secret_set_tty: bool | None = None
        self.secret_calls: list[tuple[str, ...]] = []
        self.calls: list[tuple[str, ...]] = []
        self.user = oc2.getpass.getuser()

    @staticmethod
    def _secret_listing(scope: str | None) -> str:
        secrets = []
        if scope is not None:
            secrets.append({
                'name': 'cloudflare-ai-gateway',
                'scope': scope,
                'secret': '(stored)',
                'type': 'service',
            })
        return json.dumps({'secrets': secrets})

    def destination_status(self, name: str, destination: str) -> int:
        self.calls.append(('destination_status', name, destination))
        return 10 if destination == self.workspace_destination or destination in self.remote_files else 0

    def directory_status(self, name: str, destination: str) -> int:
        self.calls.append(('directory_status', name, destination))
        return 10 if destination == self.workspace_destination else 0

    def sbx(self, *args: str, capture: bool = False, tty: bool = False) -> str:
        """Simulate Sandbox commands and record their arguments and side effects."""
        self.calls.append(args)
        if args == (
            'secret', 'ls', '--sandbox', 'oc2-test', '--service',
            'cloudflare-ai-gateway', '--json',
        ):
            self.secret_calls.append(args)
            scope = 'oc2-test' if self.sandbox_cloudflare_secret else None
            return self._secret_listing(scope)
        if args == (
            'secret', 'ls', '--global', '--service', 'cloudflare-ai-gateway', '--json',
        ):
            self.secret_calls.append(args)
            scope = '(global)' if self.global_cloudflare_secret else None
            return self._secret_listing(scope)
        if args == ('secret', 'set', 'cloudflare-ai-gateway', '--sandbox', 'oc2-test'):
            self.secret_calls.append(args)
            self.secret_set_tty = tty
            if self.secret_set_fails:
                raise oc2.Stop('sbx command failed (exit 1)')
            if self.secret_set_stores:
                self.sandbox_cloudflare_secret = True
            return ''
        if args == ('version',):
            return 'sbx version v0.49.2 test\n'
        if args == ('create', '--help'):
            return (
                '  --kit  compose a Mixin\n  --pull  image pull policy\n'
                if self.kit_supported else ''
            )
        if args == ('ls', '-q'):
            return 'oc2-test\n' if self.created else ''
        if args == ('ls', '--format', 'json'):
            return json.dumps([{
                'name': 'oc2-test',
                'agent': 'shell',
                'id': self.sandbox_id,
            }] if self.created else [])
        if args == ('inspect', 'oc2-test', '--json'):
            return json.dumps({'name': 'oc2-test', 'runtime_mounts': []})
        if args[:1] == ('create',):
            kit_paths = [
                pathlib.Path(args[index + 1])
                for index, value in enumerate(args[:-1])
                if value == '--kit'
            ]
            if kit_paths:
                self.created_mixin_path = kit_paths[0]
                self.created_mixin_spec = (kit_paths[0] / 'spec.yaml').read_text()
            if len(kit_paths) > 1:
                self.created_runtime_mixin_spec = (
                    kit_paths[1] / 'spec.yaml'
                ).read_text()
                binary = kit_paths[1] / 'opencode'
                if binary.is_file() and not binary.is_symlink():
                    self.created_cli_binary = binary.read_bytes()
                self.installed = (
                    'opencode-cli@2.2.5' in self.created_runtime_mixin_spec
                    and self.created_cli_binary is not None
                )
            self.created = True
            return ''
        if args[:1] == ('cp',):
            source = pathlib.Path(args[1])
            destination = args[2]
            remote_destination = destination.split(':', 1)[1]
            if source.is_dir():
                self.workspace_destination = remote_destination
                for path in source.rglob('*'):
                    if path.is_file() and not path.is_symlink():
                        relative = path.relative_to(source).as_posix()
                        data = path.read_bytes()
                        self.workspace_files[relative] = data
                        self.remote_files[remote_destination + '/' + relative] = data
                return ''
            contents = source.read_text()
            self.copied_files[destination] = contents
            self.remote_files[remote_destination] = source.read_bytes()
            if destination.endswith('/config/opencode/opencode.jsonc'):
                self.copied_config = contents
            return ''
        if args[:2] == ('exec', 'oc2-test'):
            command = args[2:]
            if command[:2] == ('bash', '-c'):
                return 'missing\n'
            if command[:1] == ('sha256sum',):
                remote_data = self.remote_files.get(command[1])
                return (hashlib.sha256(remote_data).hexdigest() + '  ' + command[1] + '\n'
                        if remote_data is not None else '')
            if (command[:2] == ('sh', '-c')
                    and command[4] == oc2.PINNED[0]):
                return 'opencode v2.2.5\n' if self.installed else ''
            if command == ('pwd',):
                return '/home/agent/workspace/synthetic\n'
            if (command[:2] == ('git', '-C')
                    and command[3:] == ('rev-parse', '--show-toplevel')):
                return command[2] + '\n'
            if command[:2] == ('npm', 'install'):
                self.installed = True
                return ''
            return ''
        if args[:2] == ('exec', '-it'):
            self.session_ready_at_launch = (
                self.session_receipt_parent is not None
                and any(self.session_receipt_parent.glob('*/receipt.json'))
            )
            self.mixin_exists_at_launch = (
                self.created_mixin_path is not None
                and self.created_mixin_path.exists()
            )
            return ''
        return ''


class LauncherFlowTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = pathlib.Path(self.temporary.name)
        self.repo = self.root / 'dotfiles-ai'
        self.repo.mkdir()
        self._copy_native_asset_sources()
        self._write_cloudflare_apm()
        self.project = self.root / 'synthetic'
        self.project.mkdir()
        (self.project / 'main.py').write_text('print("safe")\n')
        self.cli_artifact = self.root / 'verified-opencode'
        self.cli_artifact.write_bytes(b'offline fake CLI artifact; never executed')
        self.cli_artifact.chmod(0o600)
        self.download_patch = patch.object(
            oc2, 'download_verified_cli', return_value=self.cli_artifact,
        )
        self.download_patch.start()
        self.addCleanup(self.download_patch.stop)
        subprocess.run(['git', 'init', '-q', str(self.project)], check=True)
        subprocess.run(
            ['git', '-C', str(self.project), 'config', 'user.email', 'test@example.invalid'],
            check=True,
        )
        subprocess.run(
            ['git', '-C', str(self.project), 'config', 'user.name', 'Test Fixture'],
            check=True,
        )
        subprocess.run(['git', '-C', str(self.project), 'add', 'main.py'], check=True)
        subprocess.run(
            ['git', '-C', str(self.project), 'commit', '-qm', 'fixture'], check=True,
        )
        self.fake = FakeSbx()
        self.image_resolver_patch = patch.object(
            oc2, 'resolve_sbx_native_workload_image_identity',
            return_value=TEST_SBX_IMAGE_IDENTITY,
        )
        self.image_resolver_patch.start()
        self.addCleanup(self.image_resolver_patch.stop)
        self.post_create_identity_patch = patch.object(
            oc2, 'verify_sbx_native_sandbox_image_identity',
            return_value=TEST_SBX_ASSEMBLED_IMAGE_IDENTITY,
        )
        self.post_create_identity_patch.start()
        self.addCleanup(self.post_create_identity_patch.stop)
        self.state_root = self.root / 'oc2-state'
        self.fake.session_receipt_parent = (
            self.state_root
            / hashlib.sha256(os.fsencode(self.project.resolve())).hexdigest()[:32]
            / 'generations'
        )

    def _run(
        self,
        *extra_args: str,
        host_env: Mapping[str, str] | None = None,
        stdin_tty: bool | None = None,
    ) -> tuple[int, str]:
        output = io.StringIO()
        args = [
            '--repo-root', str(self.repo), '--workspace', str(self.project),
            '--sandbox', 'oc2-test', '--state-root', str(self.state_root),
            *extra_args,
        ]
        env = host_env or {'OC_CF_ACCOUNT_ID': 'a' * 32, 'OC_CF_GATEWAY_ID': 'gateway-1'}
        tty_context = (
            contextlib.nullcontext()
            if stdin_tty is None
            else patch.object(oc2.sys, 'stdin', FakeInput(stdin_tty))
        )
        with patch.dict(oc2.os.environ), tty_context:
            for name in ('OC_CF_ACCOUNT_ID', 'OC_CF_GATEWAY_ID', 'OC_CF_API_TOKEN'):
                oc2.os.environ.pop(name, None)
            oc2.os.environ.update(env)
            with patch.object(oc2, 'Runner', return_value=self.fake), \
                    patch.object(oc2.shutil, 'which', return_value='/fake/sbx'), \
                    contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                try:
                    status = oc2.main(args)
                except SystemExit as exc:
                    status = 0 if exc.code is None else int(exc.code)
                return status, output.getvalue()

    def _write_cloudflare_apm(self) -> None:
        (self.repo / 'apm.yml').write_text(
            _oc2_extensions() +
            'provider:\n'
            '  openai:\n'
            '    whitelist: [gpt-6-luna]\n'
            '  cloudflare-ai-gateway-custom:\n'
            "    npm: '@ai-sdk/openai-compatible'\n"
            '    name: Cloudflare AI Gateway Custom\n'
            '    options:\n'
            "      baseURL: 'https://gateway.ai.cloudflare.com/v1/${env:OC_CF_ACCOUNT_ID}/${env:OC_CF_GATEWAY_ID}/compat'\n"
            "      apiKey: ''\n"
            '      headers:\n'
            '        Authorization: ""\n'
            "        cf-aig-authorization: 'Bearer ${env:OC_CF_API_TOKEN}'\n"
            '    models:\n'
            '      custom-ollama-cloud/kimi-k2.7-code:\n'
            '        name: Kimi K2.7 Code\n'
            'opencode_v2:\n'
            '  default_model: openai/gpt-6-luna\n'
            '  deny_provider_fallback: true\n'
            '  deny_guest_auth: true\n'
            '  providers:\n'
            '    openai:\n'
            '      enabled: true\n'
            '      auth_method: docker_openai_oauth\n'
            '    cloudflare-ai-gateway-custom:\n'
            '      enabled: true\n'
            '      auth_method: docker_custom_secret\n',
        )

    def _copy_native_asset_sources(self) -> None:
        """Copy the fixed Native asset and theme sources into the test repository."""
        source_root = pathlib.Path(oc2.__file__).resolve().parents[2]
        for source in (
            *oc2_assets.SOURCE_TO_TARGET,
            oc2_assets.THEME_SOURCE,
            oc2_assets.MCP_SERVER_SOURCE,
        ):
            destination = self.repo / source
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes((source_root / source).read_bytes())

    def test_normal_launcher_projects_apm_selection_to_unified_runtime(self):
        source_root = pathlib.Path(oc2.__file__).resolve().parents[2]
        apm = (source_root / 'apm.yml').read_bytes()
        apm = apm.replace(
            b'default_model: openai/gpt-6-luna',
            b'default_model: openai/gpt-6.1-sol',
        ).replace(
            b'    - openai/gpt-6-luna\n    - cloudflare-ai-gateway-custom/',
            b'    - openai/gpt-6.1-sol\n    - cloudflare-ai-gateway-custom/',
        ).replace(
            b'model: openai/gpt-6-luna',
            b'model: openai/gpt-6.1-sol',
        ).replace(b'theme: tokyonight', b'theme: nord')
        (self.repo / 'apm.yml').write_bytes(apm)
        (self.repo / 'apm.lock.yaml').write_bytes((source_root / 'apm.lock.yaml').read_bytes())
        plugin_files = {
            'index.js': b'export default {}\n',
            'package.json': b'{"name":"superpowers","version":"6.4.2"}\n',
            '.opencode/plugins/superpowers.js': b'export default {}\n',
            'skills/demo/SKILL.md': b'---\nname: demo\n---\n',
        }
        artifact = oc2_assets.PluginArtifact(
            source_commit=oc2_assets.SUPERPOWERS_COMMIT,
            files=tuple(
                oc2_assets.PluginFile(name, content, hashlib.sha256(content).hexdigest())
                for name, content in sorted(plugin_files.items())
            ),
            tree_files=tuple(
                (name, hashlib.sha256(content).hexdigest())
                for name, content in sorted(plugin_files.items())
            ),
        )
        artifact_root = self.root / 'pinned-artifacts'
        artifact_root.mkdir()
        superpowers = artifact_root / 'superpowers'
        superpowers.mkdir()
        akane = artifact_root / 'akane.tgz'
        sibyl = artifact_root / 'sibyl.tgz'
        akane.write_bytes(b'pinned-akane-test-input')
        sibyl.write_bytes(b'pinned-sibyl-test-input')
        paths = oc2_artifacts.ArtifactPaths(artifact_root, superpowers, akane, sibyl)
        captured: dict[str, str] = {}

        def capture_launch(_runner, request) -> None:
            bundle = pathlib.Path(request.bundle)
            manifest = json.loads((bundle / 'export-manifest.json').read_text())
            config = json.loads((bundle / 'opencode.jsonc').read_text())
            asset_payload = json.loads(pathlib.Path(request.assets_file).read_text())
            native = json.loads(asset_payload['files'][oc2_assets.NATIVE_TARGET])
            captured.update({
                'format': manifest['config_format'],
                'model': config['model'],
                'agent_set': ','.join(sorted(config['agents'])),
                'provider_set': ','.join(sorted(config['providers'])),
                'agent_model': config['agents']['hephaestus']['model'],
                'theme': json.loads(asset_payload['files']['theme.json'])['name'],
                'plugin_enabled': str(native['plugins']['enabled']),
                'mcp_enabled': str(native['mcp']['enabled']),
                'phase4_hash': str(request.phase4_plugins_sha),
                'runtime_sha': request.digest,
                'manifest_sha': str(request.manifest_sha),
                'asset_sha': str(request.assets_sha),
                'superpowers_source_staged': str(
                    (pathlib.Path(request.superpowers_source) / 'index.js').read_text()
                ),
            })

        def export_tree(_repo, _source, destination) -> None:
            destination.mkdir()
            (destination / 'index.js').write_text('fixture\n')

        with (
            patch.object(oc2_assets, 'resolve_superpowers_plugin', return_value=artifact),
            patch.object(oc2_assets, 'export_superpowers_tree', side_effect=export_tree),
            patch.object(oc2_assets, 'build_phase4_plugins', return_value=(b'pinned-phase4', 'd' * 64)),
            patch.object(oc2_artifacts, 'artifact_paths', return_value=paths),
            patch.object(oc2, 'launch', side_effect=capture_launch),
        ):
            status, output = self._run('--allow-paid-inference')

        self.assertEqual(status, 0, output)
        self.assertEqual(captured['format'], 'opencode-v2-unified')
        self.assertEqual(captured['model'], 'openai/gpt-6.1-sol')
        self.assertEqual(captured['agent_model'], 'openai/gpt-6.1-sol')
        self.assertEqual(captured['theme'], 'nord')
        self.assertEqual(captured['agent_set'], 'hephaestus,oracle')
        self.assertEqual(captured['provider_set'], 'openai')
        self.assertEqual(captured['plugin_enabled'], 'True')
        self.assertEqual(captured['mcp_enabled'], 'True')
        self.assertEqual(captured['superpowers_source_staged'], 'fixture\n')
        expected = oc2_identity.unified_runtime_identity_sha256(
            oc2_identity.Phase4RuntimeIdentity(
                captured['manifest_sha'], captured['asset_sha'],
                captured['phase4_hash'], oc2_identity.phase4_generator_fingerprint((
                    oc2.HERE / 'oc2_guest.py',
                    oc2.HERE / 'oc2_agent_native.py',
                    oc2.HERE / 'oc2_identity.py',
                    oc2.HERE / 'oc2_phase4_policy.py',
                )),
            ),
        )
        self.assertEqual(captured['runtime_sha'], expected)

    def test_artifact_provisioning_dry_run_does_not_write_or_contact_sandbox(self):
        cache_root = self.root / 'artifact-cache'
        paths = oc2_artifacts.artifact_paths(cache_root)

        with patch.object(oc2_artifacts, 'artifact_paths', return_value=paths):
            status, output = self._run(
                '--provision-artifacts',
                '--superpowers-checkout', str(self.root / 'source'),
                '--akane-artifact', str(self.root / 'akane.tgz'),
                '--sibyl-artifact', str(self.root / 'sibyl.tgz'),
                '--dry-run',
            )

        self.assertEqual(status, 0, output)
        self.assertTrue(paths.root.is_relative_to(cache_root))
        self.assertFalse(paths.root.exists())
        self.assertFalse(cache_root.exists())
        self.assertEqual(self.fake.calls, [])

    def test_unified_runtime_dry_run_reports_apm_selection_without_sandbox_calls(self):
        source_root = pathlib.Path(oc2.__file__).resolve().parents[2]
        (self.repo / 'apm.yml').write_bytes((source_root / 'apm.yml').read_bytes())

        status, output = self._run('--dry-run')

        self.assertEqual(status, 0, output)
        self.assertIn('APM Unified Provider, Native Agents, selected assets, Plugins, and MCP', output)
        self.assertEqual(self.fake.calls, [])

    def test_unified_launch_without_provisioned_artifacts_stops_before_sandbox(self):
        source_root = pathlib.Path(oc2.__file__).resolve().parents[2]
        (self.repo / 'apm.yml').write_bytes((source_root / 'apm.yml').read_bytes())
        (self.repo / 'apm.lock.yaml').write_bytes((source_root / 'apm.lock.yaml').read_bytes())

        with patch.object(
            oc2_artifacts, 'artifact_paths',
            return_value=oc2_artifacts.ArtifactPaths(
                self.root / 'missing-artifacts',
                self.root / 'missing-artifacts/superpowers',
                self.root / 'missing-artifacts/akane.tgz',
                self.root / 'missing-artifacts/sibyl.tgz',
            ),
        ):
            status, output = self._run('--allow-paid-inference')

        self.assertEqual(status, 1)
        self.assertIn('pinned OC2 artifacts are not provisioned', output)
        self.assertEqual(self.fake.calls, [])

    def test_cloudflare_sandbox_secret_is_checked_before_workspace_and_tui(self) -> None:
        status, output = self._run(
            '--allow-paid-inference', '--use-cloudflare-ai-gateway',
        )

        self.assertEqual(status, 0, output)
        sandbox_check = (
            'secret', 'ls', '--sandbox', 'oc2-test', '--service',
            'cloudflare-ai-gateway', '--json',
        )
        self.assertIn(sandbox_check, self.fake.secret_calls)
        self.assertFalse(any(call[:2] == ('secret', 'set') for call in self.fake.secret_calls))
        check_index = self.fake.calls.index(sandbox_check)
        create_index = next(
            index for index, call in enumerate(self.fake.calls)
            if call[:3] == ('create', '--pull', 'never')
        )
        workspace_copy_index = next(
            index for index, call in enumerate(self.fake.calls)
            if call[:1] == ('cp',) and ':/' in call[2]
        )
        launch_index = next(
            index for index, call in enumerate(self.fake.calls)
            if call[:2] == ('exec', '-it')
        )
        self.assertLess(create_index, check_index)
        self.assertLess(check_index, workspace_copy_index)
        self.assertLess(check_index, launch_index)

    def test_missing_cloudflare_secret_without_terminal_stops_before_transfer(self) -> None:
        self.fake.sandbox_cloudflare_secret = False
        status, output = self._run(
            '--allow-paid-inference', '--use-cloudflare-ai-gateway', stdin_tty=False,
        )

        self.assertNotEqual(status, 0)
        self.assertIn('interactive terminal', output)
        self.assertFalse(any(call[:2] == ('secret', 'set') for call in self.fake.secret_calls))
        self.assertIsNone(self.fake.workspace_destination)
        self.assertFalse(any(call[:2] == ('exec', '-it') for call in self.fake.calls))

    def test_cloudflare_default_model_requires_secret_without_mode_flag(self) -> None:
        apm = self.repo / 'apm.yml'
        apm.write_text(apm.read_text().replace(
            'default_model: openai/gpt-6-luna',
            'default_model: cloudflare-ai-gateway-custom/custom-ollama-cloud/kimi-k2.7-code',
        ))
        self.fake.sandbox_cloudflare_secret = False

        status, output = self._run('--allow-paid-inference', stdin_tty=False)

        self.assertNotEqual(status, 0)
        self.assertIn('interactive terminal', output)
        self.assertIn(
            ('secret', 'ls', '--sandbox', 'oc2-test', '--service',
             'cloudflare-ai-gateway', '--json'),
            self.fake.secret_calls,
        )
        self.assertIsNone(self.fake.workspace_destination)
        self.assertFalse(any(call[:2] == ('exec', '-it') for call in self.fake.calls))

    def test_missing_cloudflare_secret_is_set_in_sandbox_scope_and_verified(self) -> None:
        self.fake.sandbox_cloudflare_secret = False
        status, output = self._run(
            '--allow-paid-inference', '--use-cloudflare-ai-gateway', stdin_tty=True,
        )

        self.assertEqual(status, 0, output)
        self.assertIn(
            ('secret', 'set', 'cloudflare-ai-gateway', '--sandbox', 'oc2-test'),
            self.fake.secret_calls,
        )
        self.assertTrue(self.fake.secret_set_tty)
        self.assertEqual(
            self.fake.secret_calls[-1],
            ('secret', 'ls', '--sandbox', 'oc2-test', '--service',
             'cloudflare-ai-gateway', '--json'),
        )
        self.assertTrue(any(call[:2] == ('exec', '-it') for call in self.fake.calls))

    def test_existing_global_cloudflare_secret_is_read_only(self) -> None:
        self.fake.sandbox_cloudflare_secret = False
        self.fake.global_cloudflare_secret = True
        status, output = self._run(
            '--allow-paid-inference', '--use-cloudflare-ai-gateway', stdin_tty=False,
        )

        self.assertEqual(status, 0, output)
        self.assertIn(
            ('secret', 'ls', '--global', '--service', 'cloudflare-ai-gateway', '--json'),
            self.fake.secret_calls,
        )
        self.assertFalse(any(call[:2] == ('secret', 'set') for call in self.fake.secret_calls))

    def test_cloudflare_secret_set_failure_stops_before_workspace_transfer(self) -> None:
        self.fake.sandbox_cloudflare_secret = False
        self.fake.secret_set_fails = True
        status, output = self._run(
            '--allow-paid-inference', '--use-cloudflare-ai-gateway', stdin_tty=True,
        )

        self.assertNotEqual(status, 0)
        self.assertIsNone(self.fake.workspace_destination)
        self.assertFalse(any(call[:2] == ('exec', '-it') for call in self.fake.calls))

    def test_configuration_without_gateway_provider_skips_cloudflare_secret(self) -> None:
        (self.repo / 'apm.yml').write_text(
            _oc2_extensions(include_agents=False) +
            'shell: bash\n'
            'snapshot: true\n',
        )

        status, output = self._run()

        self.assertEqual(status, 0, output)
        self.assertFalse(self.fake.secret_calls)
        self.assertTrue(any(call[:2] == ('exec', '-it') for call in self.fake.calls))

    def test_mountless_snapshot_installs_and_launches_only_pinned_v2(self) -> None:
        status, output = self._run('--allow-paid-inference')
        self.assertEqual(status, 0, output)
        create = next(call for call in self.fake.calls if call[0] == 'create' and '--name' in call)
        self.assertEqual(create[:4], ('create', '--pull', 'never', '--name'))
        self.assertEqual(create[4], 'oc2-test')
        self.assertIn('--kit', create)
        self.assertNotIn('--clone', create)
        self.assertNotIn(str(self.project), create)
        self.assertIsNotNone(self.fake.created_mixin_spec)
        self.assertEqual(create[-1], TEST_SBX_IMAGE_IDENTITY.create_image_reference)
        self.assertEqual(create.count('--kit'), 2)
        self.assertIsNotNone(self.fake.created_runtime_mixin_spec)
        if self.fake.created_runtime_mixin_spec is None:
            self.fail('Pinned OpenCode CLI Mixin was not included')
        self.assertIn('opencode-cli@2.2.5', self.fake.created_runtime_mixin_spec)
        self.assertIn('COPY --chmod=0755 opencode', self.fake.created_runtime_mixin_spec)
        self.assertEqual(self.fake.created_cli_binary, self.cli_artifact.read_bytes())
        self.assertFalse(any(call[:3] == ('exec', 'oc2-test', 'npm')
                             for call in self.fake.calls))
        if self.fake.copied_config is None:
            self.fail('V2 config was not copied into the Sandbox')
        assert self.fake.copied_config is not None
        copied_config = json.loads(self.fake.copied_config)
        self.assertEqual(copied_config['model'], 'openai/gpt-6-luna')
        self.assertNotIn('cloudflare-ai-gateway-custom', copied_config['providers'])
        self.assertIn('policies', copied_config)
        self.assertEqual(len(copied_config['instructions']), 7)
        self.assertNotIn('plugin', copied_config)
        self.assertNotIn('mcp', copied_config)
        self.assertTrue(any('/assets/' in name and name.endswith('.json')
                            for name in self.fake.copied_files))
        self.assertTrue(any('--install-assets-runtime' in call for call in self.fake.calls))
        launch = next(call for call in self.fake.calls if call[:2] == ('exec', '-it'))
        self.assertEqual(launch[3], self.fake.workspace_destination)
        self.assertIn(oc2.GUEST_EXEC_WRAPPER, launch)
        self.assertNotIn('-i', launch)
        self.assertIn('OPENCODE_CONFIG_PROJECT_DISABLE=1', launch)
        self.assertEqual(launch[-2:], (oc2.PINNED[0], '--standalone'))
        self.assertIn('opencode=v2.2.5', output)
        self.assertFalse(any('--collect' in call or '--apply' in call for call in self.fake.calls))

    def test_first_launcher_run_persists_receipt_before_tui(self) -> None:
        status, output = self._run('--allow-paid-inference')

        self.assertEqual(status, 0, output)
        self.assertTrue(self.fake.session_ready_at_launch)
        receipt_path = next(self.fake.session_receipt_parent.glob('*/receipt.json'))
        receipt = json.loads(receipt_path.read_bytes())
        self.assertEqual(receipt['schema'], 'dotfiles-ai/oc2-session/v3')
        self.assertEqual(receipt['sandbox_id'], 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa')
        self.assertEqual(
            receipt['resolved_kit_digest'],
            TEST_SBX_IMAGE_IDENTITY.resolved_kit_digest,
        )
        self.assertEqual(
            receipt['create_image_reference'],
            TEST_SBX_IMAGE_IDENTITY.create_image_reference,
        )
        self.assertEqual(
            receipt['observed_assembled_image_digest'],
            TEST_SBX_ASSEMBLED_IMAGE_IDENTITY.observed_assembled_image_digest,
        )
        self.assertNotEqual(
            receipt['resolved_kit_digest'],
            receipt['observed_assembled_image_digest'],
        )
        self.assertEqual(receipt['image_verification_status'], 'VERIFIED')

    def test_offline_acceptance_launch_resume_collect_is_provider_disconnected(self) -> None:
        with (
            patch.object(
                oc2, 'requires_external_inference',
                side_effect=AssertionError('provider configuration was inspected'),
            ) as inference_guard,
            patch.object(
                oc2, 'configure_cloudflare_provider',
                side_effect=AssertionError('provider configuration was changed'),
            ) as provider_config,
            patch.object(
                oc2, 'export_v2_config',
                side_effect=AssertionError('provider config was exported'),
            ) as config_export,
        ):
            launch_status, launch_output = self._run('--offline-acceptance-fixture')
            self.assertEqual(launch_status, 0, launch_output)
            self.assertIn('OC2_OFFLINE_ACCEPTANCE_LAUNCHED', launch_output)

            first = oc2_session.load(self.state_root, self.project)
            guest = first.directory / 'offline-acceptance-guest'
            self.assertEqual((guest / 'main.py').read_text(), 'print("safe")\n')
            self.assertEqual(
                (guest / 'oc2-offline-acceptance.txt').read_text(),
                'offline acceptance fixture change\n',
            )

            resume_status, resume_output = self._run('--offline-acceptance-fixture')
            self.assertEqual(resume_status, 0, resume_output)
            self.assertIn('OC2_OFFLINE_ACCEPTANCE_RESUMED', resume_output)
            resumed = oc2_session.load(self.state_root, self.project)
            self.assertEqual(resumed.session_id, first.session_id)
            self.assertEqual(resumed.generation, 1)

            collect_status, collect_output = self._run(
                '--offline-acceptance-fixture', '--collect',
            )
            self.assertEqual(collect_status, 0, collect_output)
            self.assertIn('ADDED: oc2-offline-acceptance.txt', collect_output)
            self.assertIn('COLLECTED_FOR_REVIEW', collect_output)
            collected = oc2_session.load(self.state_root, self.project)
            self.assertTrue(collected.collected)
            self.assertFalse(collected.applied)
            self.assertEqual(
                (collected.directory / 'collected' / 'oc2-offline-acceptance.txt').read_text(),
                'offline acceptance fixture change\n',
            )

        inference_guard.assert_not_called()
        provider_config.assert_not_called()
        config_export.assert_not_called()
        self.assertEqual((self.project / 'main.py').read_text(), 'print("safe")\n')
        self.assertFalse((self.project / 'oc2-offline-acceptance.txt').exists())
        self.assertEqual(self.fake.calls, [])

    def test_offline_acceptance_refuses_apply_deletion_and_provider_options(self) -> None:
        for extra in (
            ('--apply',),
            ('--allow-deletions',),
            ('--allow-paid-inference',),
            ('--use-cloudflare-ai-gateway',),
        ):
            with self.subTest(extra=extra):
                status, output = self._run('--offline-acceptance-fixture', *extra)

                self.assertEqual(status, 1)
                self.assertIn('offline acceptance', output.lower())
                self.assertEqual(self.fake.calls, [])

    def test_missing_local_workload_image_stops_before_sandbox_commands(self) -> None:
        with patch.object(
            oc2, 'resolve_sbx_native_workload_image_identity',
            side_effect=oc2.Stop('SBX_AUTH_REQUIRED: sign in to Docker Sandboxes'),
        ) as image_guard:
            status, output = self._run('--allow-paid-inference')

        self.assertEqual(status, 1)
        self.assertIn('SBX_AUTH_REQUIRED', output)
        image_guard.assert_called_once_with(self.fake)
        self.assertFalse(any(
            call[0] == 'create' and call != ('create', '--help')
            for call in self.fake.calls
        ))

    def test_post_create_identity_failure_precedes_guest_and_credential_operations(self) -> None:
        with patch.object(
            oc2, 'verify_sbx_native_sandbox_image_identity',
            side_effect=oc2.Stop('SBX_IDENTITY_MISSING: runtime image NOT_VERIFIED'),
        ):
            status, output = self._run(
                '--allow-paid-inference', '--use-cloudflare-ai-gateway',
            )

        self.assertEqual(status, 1)
        self.assertIn('runtime image NOT_VERIFIED', output)
        self.assertTrue(any(
            call[:3] == ('create', '--pull', 'never')
            for call in self.fake.calls
        ))
        self.assertEqual(self.fake.secret_calls, [])
        self.assertFalse(any(call[:1] in (('exec',), ('cp',)) for call in self.fake.calls))
        session_root = self.fake.session_receipt_parent.parent
        self.assertFalse((session_root / 'active.json').exists())
        self.assertFalse(list(self.fake.session_receipt_parent.glob('*/receipt.json')))

    def test_same_workspace_launcher_run_resumes_without_workspace_retransfer(self) -> None:
        first_status, first_output = self._run('--allow-paid-inference')
        self.assertEqual(first_status, 0, first_output)
        first_destination = self.fake.workspace_destination
        first_workspace_copies = sum(
            call[0] == 'cp' and len(call) > 2 and call[2].startswith('oc2-test:')
            and pathlib.Path(call[1]).is_dir()
            for call in self.fake.calls
        )

        second_status, second_output = self._run('--allow-paid-inference')

        self.assertEqual(second_status, 0, second_output)
        self.assertEqual(self.fake.workspace_destination, first_destination)
        self.assertEqual(
            sum(call[:3] == ('create', '--pull', 'never') for call in self.fake.calls), 1,
        )
        second_workspace_copies = sum(
            call[0] == 'cp' and len(call) > 2 and call[2].startswith('oc2-test:')
            and pathlib.Path(call[1]).is_dir()
            for call in self.fake.calls
        )
        self.assertEqual(second_workspace_copies, first_workspace_copies)

    def test_resume_fails_closed_when_sandbox_identity_changes(self) -> None:
        first_status, first_output = self._run('--allow-paid-inference')
        self.assertEqual(first_status, 0, first_output)
        self.fake.sandbox_id = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'

        second_status, second_output = self._run('--allow-paid-inference')

        self.assertEqual(second_status, 1)
        self.assertIn('identity mismatch', second_output.lower())

    def test_applied_session_starts_new_generation_without_deleting_old_receipt(self) -> None:
        first_status, first_output = self._run('--allow-paid-inference')
        self.assertEqual(first_status, 0, first_output)
        first_session = oc2_session.load(self.state_root, self.project)
        (first_session.directory / 'collected').mkdir(mode=0o700)
        oc2_session.update(first_session, collected=True, applied=True)

        second_status, second_output = self._run('--allow-paid-inference')

        self.assertEqual(second_status, 0, second_output)
        second_session = oc2_session.load(self.state_root, self.project)
        self.assertEqual(second_session.generation, 2)
        self.assertTrue((first_session.directory / 'receipt.json').is_file())
        self.assertNotEqual(first_session.remote, second_session.remote)

    def test_openai_mode_hides_cloudflare_without_secret_or_terminal(self) -> None:
        self.fake.sandbox_cloudflare_secret = False
        status, output = self._run('--allow-paid-inference', stdin_tty=False)

        self.assertEqual(status, 0, output)
        assert self.fake.copied_config is not None
        copied_config = json.loads(self.fake.copied_config)
        self.assertEqual(copied_config['model'], 'openai/gpt-6-luna')
        self.assertNotIn('cloudflare-ai-gateway-custom', copied_config['providers'])
        self.assertFalse(self.fake.secret_calls)

    def test_mountless_snapshot_excludes_env_file_before_transfer(self) -> None:
        (self.project / '.env').write_text('TOKEN=fixture-only')
        status, output = self._run('--allow-paid-inference')
        self.assertEqual(status, 0, output)
        self.assertTrue(self.fake.created)
        self.assertNotIn('.env', self.fake.workspace_files)

    def test_mountless_workspace_excludes_project_opencode_configuration(self) -> None:
        (self.project / 'opencode.json').write_text('{"mcp":{}}\n')
        (self.project / '.opencode').mkdir()
        (self.project / '.opencode' / 'opencode.jsonc').write_text('{"provider":"unsafe"}\n')
        status, output = self._run('--allow-paid-inference')

        self.assertEqual(status, 0, output)
        create = next(call for call in self.fake.calls if call[0] == 'create' and '--name' in call)
        self.assertEqual(create[:4], ('create', '--pull', 'never', '--name'))
        self.assertEqual(create[4], 'oc2-test')
        self.assertEqual(create[-1], TEST_SBX_IMAGE_IDENTITY.create_image_reference)
        self.assertNotIn('--clone', create)
        self.assertNotIn(str(self.project), create)
        self.assertEqual(set(self.fake.workspace_files), {'main.py'})
        self.assertFalse(any(path.startswith('.opencode/') or path in {
            'opencode.json', 'opencode.jsonc', 'cli.json', '.git/config',
        } for path in self.fake.workspace_files))

    def test_dotfiles_ai_profile_excludes_workspace_apm_but_exports_host_apm(self) -> None:
        subprocess.run(
            ['git', '-C', str(self.project), 'remote', 'add', 'origin',
             'git@github.com:yohi/dotfiles-ai.git'],
            check=True,
        )
        (self.project / 'apm.yml').write_text('apiKey: ' + 'C' * 32 + '\n')

        status, output = self._run('--allow-paid-inference')

        self.assertEqual(status, 0, output)
        self.assertNotIn('apm.yml', self.fake.workspace_files)
        self.assertIsNotNone(self.fake.copied_config)
        if self.fake.copied_config is None:
            self.fail('Host APM export was not copied into the Sandbox')
        copied_config = json.loads(self.fake.copied_config)
        self.assertEqual(copied_config['model'], 'openai/gpt-6-luna')

    def test_existing_sandbox_is_not_reused_or_rebuilt(self) -> None:
        self.fake.created = True
        status, output = self._run('--allow-paid-inference')
        self.assertEqual(status, 1)
        self.assertIn('refusing to reuse or rebuild', output)
        self.assertFalse(any(call[0] == 'create' and '--name' in call for call in self.fake.calls))

    def test_external_provider_requires_explicit_authorization_before_sandbox_commands(self) -> None:
        status, output = self._run()

        self.assertEqual(status, 1)
        self.assertIn('--allow-paid-inference', output)
        self.assertEqual(self.fake.calls, [])

    def test_prepare_only_skips_inference_authorization_and_sandbox_commands(self) -> None:
        status, output = self._run('--prepare-only')

        self.assertEqual(status, 0, output)
        self.assertIn('OC2_PREPARED_ONLY', output)
        self.assertEqual(self.fake.calls, [])

    def test_cloudflare_end_to_end_uses_proxy_placeholder_only(self) -> None:
        self._write_cloudflare_apm()
        status, output = self._run(
            '--allow-paid-inference', '--use-cloudflare-ai-gateway',
            host_env={
                'OC_CF_ACCOUNT_ID': 'a' * 32,
                'OC_CF_GATEWAY_ID': 'gateway-1',
                'OC_CF_API_TOKEN': 'sensitive-poison-value',
            },
        )

        self.assertEqual(status, 0, output)
        launch = next(call for call in self.fake.calls if call[:2] == ('exec', '-it'))
        self.assertIn('OC_CF_ACCOUNT_ID=' + 'a' * 32, launch)
        self.assertIn('OC_CF_GATEWAY_ID=gateway-1', launch)
        self.assertIn('OC_CF_API_TOKEN=proxy-managed', launch)
        self.assertNotIn('OC_CF_REST_API_TOKEN=proxy-managed', launch)
        self.assertNotIn('sensitive-poison-value', repr(self.fake.calls))

    def test_cloudflare_missing_identifiers_stop_before_sandbox_commands(self) -> None:
        self._write_cloudflare_apm()
        status, output = self._run(
            '--allow-paid-inference', '--use-cloudflare-ai-gateway',
            host_env={'OC_CF_ACCOUNT_ID': '', 'OC_CF_GATEWAY_ID': 'gateway-1'},
        )

        self.assertEqual(status, 1)
        self.assertIn('Cloudflare runtime identifiers', output)
        self.assertEqual(self.fake.calls, [])

    def test_launch_attaches_temporary_mixin_without_host_credentials(self) -> None:
        self._write_cloudflare_apm()
        poison = {
            'OPENAI_API_KEY': 'host-api-key-poison',
            'OPENAI_ACCESS_TOKEN': 'host-access-token-poison',
            'OPENAI_REFRESH_TOKEN': 'host-refresh-token-poison',
        }
        status, output = self._run(
            '--allow-paid-inference',
            host_env={
                'OC_CF_ACCOUNT_ID': 'a' * 32,
                'OC_CF_GATEWAY_ID': 'gateway-1',
                **poison,
            },
        )

        self.assertEqual(status, 0, output)
        create = next(
            call for call in self.fake.calls
            if call[:1] == ('create',) and '--kit' in call
        )
        self.assertNotIn('--clone', create)
        self.assertNotIn(str(self.project), create)
        self.assertIn('--kit', create)
        mixin_path = pathlib.Path(create[create.index('--kit') + 1])
        self.assertFalse(mixin_path.exists())
        self.assertIsNotNone(self.fake.created_mixin_spec)
        self.assertFalse(self.fake.mixin_exists_at_launch)
        assert self.fake.created_mixin_spec is not None
        mixin_spec = yaml.safe_load(self.fake.created_mixin_spec)
        self.assertFalse(any(
            value in self.fake.created_mixin_spec for value in poison.values()
        ))
        self.assertEqual(mixin_spec['kind'], 'mixin')
        self.assertEqual(mixin_spec['schemaVersion'], '3')
        launch = next(call for call in self.fake.calls if call[:2] == ('exec', '-it'))
        home = next(value.split('=', 1)[1] for value in launch if value.startswith('HOME='))
        xdg_data_home = next(
            value.split('=', 1)[1] for value in launch
            if value.startswith('XDG_DATA_HOME=')
        )
        credential_path = next(
            item['config']['oauth']['credentialFile']['path']
            for item in mixin_spec['capabilities']
            if item['type'] == 'com.docker.sandbox/credential@1' and 'oauth' in item['config']
        )
        self.assertEqual(credential_path, '~/.local/share/opencode/auth.json')
        self.assertEqual(xdg_data_home, f'{home}/.local/share')
        self.assertEqual(f'{xdg_data_home}/opencode/auth.json', f'{home}{credential_path[1:]}')
        self.assertNotIn('OPENAI_API_KEY', launch)
        self.assertFalse(any(value in repr(self.fake.calls) for value in poison.values()))
        self.assertNotIn('auth.json', self.fake.copied_files)

    def test_launcher_stops_when_sbx_lacks_kit_support(self) -> None:
        self.fake.kit_supported = False
        status, output = self._run('--allow-paid-inference')

        self.assertEqual(status, 1)
        self.assertIn('Mixin', output)
        self.assertFalse(any(call[:1] == ('create',) and '--name' in call
                             for call in self.fake.calls))


class FakeInput:
    def __init__(self, is_tty: bool) -> None:
        self._is_tty = is_tty

    def isatty(self) -> bool:
        return self._is_tty


if __name__ == '__main__':
    unittest.main()
