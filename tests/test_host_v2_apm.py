"""Offline contract tests; no real Microsoft APM and no network access."""
from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import yaml

SCRIPT = Path(__file__).resolve().parents[1] / 'host/opencode2/sync_apm.py'
sys.path.insert(0, str(SCRIPT.parent))
APM_PIN = yaml.safe_load(
    SCRIPT.parents[2].joinpath('apm.yml').read_text(encoding='utf-8')
)['x-versions']['apm']


def _package_pin(package_name: str) -> str:
    manifest_path = SCRIPT.parents[2] / 'apm.yml'
    manifest = yaml.safe_load(manifest_path.read_text(encoding='utf-8'))
    definition = manifest['x-opencode']['plugins'].get(package_name)
    if not isinstance(definition, dict) or not isinstance(definition.get('version'), str):
        raise AssertionError(f'expected one {package_name} pin in {manifest_path}')
    return f'{package_name}@{definition["version"]}'


def _project_host_plugins(source: dict, **kwargs):
    namespace = runpy.run_path(str(SCRIPT))
    project = namespace['project_host_plugins']
    if 'plugin' not in source:
        return project(source, **kwargs)
    migrated = dict(source)
    migrated.pop('plugin')
    extension = dict(migrated.get('x-opencode', {}))
    plugin_config = dict(extension.get('plugins', {}))
    plugin_config.setdefault('packages', source['plugin'])
    extension['plugins'] = plugin_config
    migrated['x-opencode'] = extension
    return project(migrated, **kwargs)


def _freedom_v3_policy() -> dict:
    """Build the complete approved v3 policy: Nexus allow rules per agent."""
    tools = (
        'semantic_search',
        'grep_search',
        'hybrid_search',
        'get_context',
        'get_file_outline',
        'get_symbol_source',
        'get_symbol_context',
        'index_status',
    )
    agents = ('kira', 'andrew', 'meyrin', 'athrun', 'mu')
    return {
        'version': 3,
        'observe': False,
        'profiles': {},
        'agents': {
            f'freedom/{agent}': {
                'mcp': [
                    {'server': 'nexus', 'tool': tool, 'effect': 'allow'}
                    for tool in tools
                ],
            }
            for agent in agents
        },
    }


def _freedom_v3_dependencies(*, nexus_pin: str | None = None) -> dict:
    """Build APM dependencies with the direct-tool Nexus declaration."""
    if nexus_pin is None:
        manifest = yaml.safe_load(
            SCRIPT.parents[2].joinpath('apm.yml').read_text(encoding='utf-8')
        )
        nexus = next(
            item for item in manifest['dependencies']['mcp']
            if item.get('name') == 'nexus'
        )
        nexus_pin = nexus['args'][1]
    return {
        'mcp': [{
            'name': 'nexus',
            'command': 'npx',
            'args': ['-y', nexus_pin, 'http-bridge'],
            'codemode': False,
        }],
    }


def _host_git_worktree_manifest() -> tuple[dict, dict]:
    """Build the current SSOT projection with the observed Git Plugin fixture."""
    manifest = yaml.safe_load(
        SCRIPT.parents[2].joinpath('apm.yml').read_text(encoding='utf-8')
    )
    policy = _freedom_v3_policy()
    plugin_versions = manifest['x-opencode']['plugins']
    worktree = {
        'projects': [{
            'root': '/srv/approved-project',
            'directory': '.native-worktrees',
        }],
        'plugins': [
            {
                'type': 'package',
                'target': (
                    'superpowers@'
                    + plugin_versions['superpowers']['version']
                ),
                'version': '22f0b463e7a5e579904dd6211a520321035526f7',
            },
            *[
                {
                    'type': 'package',
                    'target': f'{package}@{plugin_versions[package]["version"]}',
                    'version': plugin_versions[package]['version'],
                }
                for package in (
                    '@yohi/justice',
                    '@slkiser/opencode-quota',
                    '@yohi/freedom',
                    '@yohi/akane',
                )
            ],
        ],
    }
    policy['agents']['freedom/murrue'] = {'worktree': worktree}
    manifest['x-freedom-permission-v3']['policy'] = policy
    return manifest, worktree


def _expected_projected_plugins() -> list[object]:
    expected: list[object] = [
        _package_pin('superpowers'),
        {'package': _package_pin('@yohi/justice'),
         'options': {'presets': {'enabled': True, 'disabled': []},
                     'delegation': {'enabled': True, 'roles': {
                         'implementer': ['implementer', 'mechanical', 'complex-implementer'],
                         'task-reviewer': 'reviewer', 'final-reviewer': 'final-reviewer',
                     }},
                     'followSessionMove': {'enabled': True},
                     'diagnostics': {'enabled': True},
                     'sessionState': {'enabled': True}}},
        _package_pin('@slkiser/opencode-quota'),
        _package_pin('@yohi/freedom'),
        _package_pin('@yohi/akane'),
    ]
    manifest = yaml.safe_load((SCRIPT.parents[2] / 'apm.yml').read_text(encoding='utf-8'))
    if 'aegis' in manifest['x-host-v2-plugins']['allowlist']:
        expected.append({
            'package': _package_pin('@yohi/aegis'),
            'options': {'config': {'audit': {
                'enabled': True,
                'path': '{env:HOME}/.local/state/opencode-v2/aegis-audit.jsonl',
            }}},
        })
    return expected


MOCK_APM = '''#!/usr/bin/env python3
import json, os, pathlib, sys
args = sys.argv[1:]
if args == ['--version']:
    print(os.environ['FAKE_APM_VERSION'])
    sys.exit()
if os.environ.get('FAKE_APM_HOME_LOG') and args[0] in {'install', 'compile'}:
    with open(os.environ['FAKE_APM_HOME_LOG'], 'a', encoding='utf-8') as stream:
        stream.write(json.dumps({'command': args[0], 'apm_home': os.environ.get('APM_HOME')}) + '\\n')
if os.environ.get('FAKE_APM_FAIL') == args[0]:
    sys.exit(25)
root = pathlib.Path(args[args.index('--root')+1])
# --root does not control manifest discovery; cwd must be a private stage.
if root != pathlib.Path.cwd() or not (root / 'apm.yml').is_file():
    sys.exit(42)
manifest = (root / 'apm.yml').read_text()
if 'x-variants:' in manifest or '&gpt_variants' in manifest or 'provider:' in manifest:
    sys.exit(43)
if 'dependencies:' not in manifest or 'targets:' not in manifest:
    sys.exit(44)
for required in ['greptileai/skills//check-pr', 'greptileai/skills//greploop']:
    if required not in manifest:
        sys.exit(46)
for forbidden in ['greptileai/skills/skills/check-pr', 'greptileai/skills/skills/greploop',
                  'anthropics/claude-code//plugins/code-review']:
    if forbidden in manifest:
        sys.exit(47)
if not (root / '.apm/instructions').is_dir():
    sys.exit(45)
if args[0] == 'install':
    (root / '.agents/skills/test-skill').mkdir(parents=True)
    (root / '.agents/skills/test-skill/SKILL.md').write_text('skill')
    (root / '.opencode/commands').mkdir(parents=True, exist_ok=True)
    (root / '.opencode/commands/test.md').write_text('command')
    (root / 'opencode.json').write_text(json.dumps({'mcp':{'servers':{
        'example':{'type':'remote', 'url':'https://example.invalid/mcp', 'codemode':False},
        'codegraph':{'type':'local', 'command':['codegraph','serve','--mcp'],
                     'disabled':True},
        'skillport':{'type':'local', 'command':['uvx','skillport-mcp'],
                     'disabled':False}}}}))
if args[0] == 'compile':
    (root / 'AGENTS.md').write_text('instructions')
'''


class APMHostV2Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / 'home'
        self.home.mkdir()
        self.global_v1 = self.home / '.config/opencode/opencode.json'
        self.global_v1.parent.mkdir(parents=True)
        self.global_v1.write_text('sentinel-v1')
        self.config = self.home / '.config/opencode-v2/opencode/opencode.json'
        self.config.parent.mkdir(parents=True)
        self.config.write_text(json.dumps({'update':'disable','plugins':[], 'mcp':{'servers':{}}}))
        self.mock = Path(self.tmp.name) / 'fake-apm'
        self.mock.write_text(MOCK_APM)
        self.mock.chmod(0o755)
        self.env = {
            **os.environ, 'HOME':str(self.home), 'HOST_V2_APM_BIN':str(self.mock),
            'FAKE_APM_VERSION': f'Agent Package Manager (APM) CLI version {APM_PIN}',
        }

    def run_cli(self, *args, env=None):
        return subprocess.run([sys.executable,str(SCRIPT),*args], env=env or self.env, text=True, capture_output=True)

    def test_check_is_no_write(self):
        before = self.config.read_bytes()
        result = self.run_cli('--check')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.config.read_bytes(), before)
        self.assertFalse((self.home / '.local').exists())

    def test_check_and_apply_reject_apm_version_different_from_manifest(self):
        for action in ('--check', '--apply'):
            with self.subTest(action=action):
                result = self.run_cli(
                    action,
                    env={**self.env, 'FAKE_APM_VERSION': 'apm 0.37.0'},
                )
                self.assertNotEqual(result.returncode, 0, result.stdout)
                if action == '--check':
                    self.assertFalse((self.home / '.local').exists())
                else:
                    self.assertFalse(
                        (self.home / '.local/share/opencode-v2/'
                         'apm-host-snapshots').exists())

    def test_apply_rejects_prerelease_runtime_against_stable_manifest_pin(self):
        before = self.config.read_bytes()
        result = self.run_cli(
            '--apply',
            env={**self.env, 'FAKE_APM_VERSION': f'APM CLI version {APM_PIN}-rc.1'},
        )

        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(f'{APM_PIN}-rc.1', result.stderr)
        self.assertEqual(self.config.read_bytes(), before)
        self.assertFalse(
            (self.home / '.local/share/opencode-v2/apm-host-snapshots').exists())

    def test_managed_writer_uses_bounded_runner(self):
        contract = runpy.run_path(str(SCRIPT))
        calls = []
        lock = Path(self.tmp.name) / 'apply.lock'
        descriptor = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
        self.addCleanup(os.close, descriptor)

        def bounded(command, **kwargs):
            calls.append((command, kwargs))
            return subprocess.CompletedProcess(command, 0, '', '')

        stage = Path(self.tmp.name) / 'stage'
        stage.mkdir()
        with mock.patch.object(
            contract['subprocess'],
            'run',
            lambda command, **kwargs: subprocess.CompletedProcess(command, 0, '', ''),
        ), mock.patch.dict(os.environ, {'DOTFILES_V3_LOCK_FD': str(descriptor)}), \
                mock.patch.dict(contract['_run_managed_writer'].__globals__, {'run_bounded': bounded}):
            contract['_run_managed_writer'](stage, self.home, APM_PIN, 'personal')

        self.assertEqual(len(calls), 1)
        command, kwargs = calls[0]
        self.assertEqual(command[1:4], ['-B', str(SCRIPT.parents[2] / '_scripts/generate-config.py'),
                                        '--target'])
        self.assertEqual(kwargs['stdin'], subprocess.DEVNULL)
        self.assertEqual(kwargs['timeout'], 5 * 60)
        self.assertEqual(kwargs['pass_fds'], (descriptor,))

    def test_managed_writer_failure_is_classified_without_raw_output(self):
        contract = runpy.run_path(str(SCRIPT))
        raw = "generate-config: apm.lock.yaml drift; private-writer-token"

        def bounded(command, **kwargs):
            return subprocess.CompletedProcess(command, 1, '', raw)

        stage = Path(self.tmp.name) / 'stage'
        stage.mkdir()
        with mock.patch.dict(contract['_run_managed_writer'].__globals__,
                             {'run_bounded': bounded}):
            with self.assertRaises(RuntimeError) as captured:
                contract['_run_managed_writer'](stage, self.home, APM_PIN, 'personal')

        message = str(captured.exception)
        self.assertIn('exit=1', message)
        self.assertIn('WRITER_CONTRACT_FAILURE', message)
        self.assertNotIn('private-writer-token', message)

    def test_stage_progress_reports_pass_and_fail(self):
        import profile_clients

        contract = runpy.run_path(str(SCRIPT))
        events: list[tuple[str, str]] = []

        def observed(label: str, status: str) -> None:
            events.append((label, status))

        with mock.patch.object(profile_clients, 'progress', observed):
            contract['_progress_stage']('opencode: host-writer', lambda: None)

            def boom():
                raise RuntimeError('raw-child-output-token')

            with self.assertRaises(RuntimeError):
                contract['_progress_stage']('opencode: runtime-skills', boom)

        self.assertEqual(events, [
            ('opencode: host-writer', 'START'),
            ('opencode: host-writer', 'PASS'),
            ('opencode: runtime-skills', 'START'),
            ('opencode: runtime-skills', 'FAIL'),
        ])

    def test_initial_apply_uses_apm_mcp_and_preserves_v1(self):
        result = self.run_cli('--apply')
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(self.global_v1.read_text(),'sentinel-v1')
        obj = json.loads(self.config.read_text())
        self.assertNotIn('disabled', obj['mcp']['servers']['example'])
        self.assertEqual(obj['update'], 'disable')
        self.assertEqual(
            obj['mcp']['servers']['skillport']['environment']['SKILLPORT_SKILLS_DIR'],
            '{env:HOME}/.config/opencode-v2/opencode/skills',
        )
        for name in ['AGENTS.md','skills','commands']:
            self.assertTrue((self.config.parent / name).is_symlink())
        self.assertEqual((self.config.parent/'AGENTS.md').read_text(), 'instructions')

    def test_staged_replay_uses_temporary_apm_home(self) -> None:
        """Verify install and compile share a temporary APM home."""
        user_apm_home = self.home / '.apm'
        user_apm_home.mkdir()
        sentinel = user_apm_home / 'config.json'
        sentinel.write_text('{"user-state":"preserve"}', encoding='utf-8')
        log = Path(self.tmp.name) / 'apm-home-log.jsonl'

        result = self.run_cli(
            '--apply',
            env={
                **self.env,
                'APM_HOME': str(user_apm_home),
                'FAKE_APM_HOME_LOG': str(log),
            },
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]
        self.assertEqual([call['command'] for call in calls], ['install', 'compile'])
        apm_homes = {call['apm_home'] for call in calls}
        self.assertEqual(len(apm_homes), 1)
        temporary_home = Path(apm_homes.pop())
        self.assertNotEqual(temporary_home, user_apm_home)
        self.assertFalse(temporary_home.exists())
        self.assertEqual(sentinel.read_text(encoding='utf-8'), '{"user-state":"preserve"}')

    def test_initial_apply_projects_only_x_host_v2_plugins(self):
        result = self.run_cli('--apply')
        self.assertEqual(result.returncode, 0, result.stderr)
        obj = json.loads(self.config.read_text())
        self.assertEqual(obj['plugins'], _expected_projected_plugins())
        state = json.loads((self.config.parent / 'apm-host-sync-state.json').read_text())
        self.assertNotIn('plugins_sha256', state)
        self.assertNotIn('mcp_sha256', state)

    def test_projected_host_v2_plugins_follow_allowlist_and_apm_specs(self):
        project_plugins = _project_host_plugins
        result = project_plugins({
            'x-host-v2-plugins': {
                'enabled': True,
                'allowlist': ['superpowers', 'justice'],
            },
            'plugin': [
                _package_pin('@yohi/justice'),
                _package_pin('superpowers'),
                _package_pin('@yohi/akane'),
                '@nick-vi/opencode-type-inject@latest',
            ],
        })
        self.assertEqual(result, [
            _package_pin('superpowers'),
            _package_pin('@yohi/justice'),
        ])

    def test_projected_host_v2_plugins_read_namespaced_plugin_declarations(self):
        project_plugins = _project_host_plugins
        result = project_plugins({
            'x-host-v2-plugins': {
                'enabled': True,
                'allowlist': ['superpowers'],
            },
            'x-opencode': {
                'plugins': {'packages': [_package_pin('superpowers')]},
            },
        })
        self.assertEqual(result, [_package_pin('superpowers')])

    def test_freedom_v3_policy_projects_only_for_personal_profile(self) -> None:
        """Project the enabled v3 policy for Personal but not Work."""
        project_plugins = _project_host_plugins
        freedom = _package_pin('@yohi/freedom')
        manifest = {
            'x-host-v2-plugins': {'enabled': True, 'allowlist': ['freedom']},
            'x-freedom-permission-v3': {
                'enabled': True,
                'policy': _freedom_v3_policy(),
            },
            'dependencies': _freedom_v3_dependencies(),
            'plugin': [freedom],
        }

        personal = project_plugins(manifest, runtime_profile='personal')
        work = project_plugins(manifest, runtime_profile='work')

        self.assertEqual(personal, [{
            'package': freedom,
            'options': {'policy': _freedom_v3_policy()},
        }])
        self.assertEqual(work, [freedom])

    def test_freedom_v3_accepts_empty_murrue_override_for_personal_only(self) -> None:
        """Allow Murrue registration without granting it Nexus tools."""
        project_plugins = _project_host_plugins
        freedom = _package_pin('@yohi/freedom')
        policy = _freedom_v3_policy()
        policy['agents']['freedom/murrue'] = {}
        manifest = {
            'x-host-v2-plugins': {'enabled': True, 'allowlist': ['freedom']},
            'x-freedom-permission-v3': {'enabled': True, 'policy': policy},
            'dependencies': _freedom_v3_dependencies(),
            'plugin': [freedom],
        }

        personal = project_plugins(manifest, runtime_profile='personal')
        work = project_plugins(manifest, runtime_profile='work')

        self.assertEqual(personal, [{
            'package': freedom,
            'options': {'policy': policy},
        }])
        self.assertEqual(work, [freedom])
        self.assertEqual(personal[0]['options']['policy']['agents']['freedom/murrue'], {})
        self.assertEqual(
            personal[0]['options']['policy']['agents']['freedom/kira'],
            policy['agents']['freedom/kira'],
        )

    def test_freedom_v3_rejects_nonempty_murrue_override(self) -> None:
        """Do not permit Murrue MCP additions through Permission v3."""
        project_plugins = _project_host_plugins
        policy = _freedom_v3_policy()
        policy['agents']['freedom/murrue'] = {
            'mcp': [{'server': 'nexus', 'tool': 'semantic_search', 'effect': 'allow'}],
        }
        manifest = {
            'x-host-v2-plugins': {'enabled': True, 'allowlist': ['freedom']},
            'x-freedom-permission-v3': {'enabled': True, 'policy': policy},
            'dependencies': _freedom_v3_dependencies(),
            'plugin': [_package_pin('@yohi/freedom')],
        }

        with self.assertRaisesRegex(RuntimeError, 'x-freedom-permission-v3.policy'):
            project_plugins(manifest, runtime_profile='personal')

    def test_freedom_v3_accepts_only_the_native_murrue_worktree_contract(self) -> None:
        """Validate Murrue's upstream v0.9 worktree opt-in without widening tools."""
        namespace = runpy.run_path(str(SCRIPT))
        self.assertEqual(
            namespace['FREEDOM_WORKTREE_TOOLS'],
            {'opencode_worktree_list', 'opencode_worktree_create', 'opencode_session_move'},
        )
        self.assertEqual(namespace['FREEDOM_PERMISSION_V3_PACKAGE'], _package_pin('@yohi/freedom'))
        policy = _freedom_v3_policy()
        policy['agents']['freedom/murrue'] = {
            'worktree': {
                'projects': [{
                    'root': '/srv/approved-project',
                    'directory': '.native-worktrees',
                }],
                'plugins': [{
                    'type': 'package',
                    'target': _package_pin('@yohi/freedom'),
                    'version': yaml.safe_load(
                        SCRIPT.parents[2].joinpath('apm.yml').read_text(encoding='utf-8')
                    )['x-opencode']['plugins']['@yohi/freedom']['version'],
                }],
            },
        }

        self.assertTrue(namespace['_valid_freedom_policy'](policy))
        local_worktree = deepcopy(
            policy['agents']['freedom/murrue']['worktree']
        )
        local_worktree['plugins'].append({
            'type': 'local',
            'path': '/srv/approved/plugin.js',
        })
        self.assertTrue(namespace['_valid_murrue_worktree'](local_worktree))

        for invalid in (
            {'projects': [], 'plugins': policy['agents']['freedom/murrue']['worktree']['plugins']},
            {'projects': policy['agents']['freedom/murrue']['worktree']['projects'], 'plugins': []},
            {
                **policy['agents']['freedom/murrue']['worktree'],
                'projects': [{'root': '/srv/approved-project', 'directory': '.native-worktrees',
                              'extra': True}],
            },
            {
                **policy['agents']['freedom/murrue']['worktree'],
                'projects': [{'root': [], 'directory': '.native-worktrees'}],
            },
            {
                **policy['agents']['freedom/murrue']['worktree'],
                'plugins': [{'type': 'package', 'target': '@yohi/freedom@0.8.0',
                             'version': '0.8.0'}],
            },
        ):
            candidate = dict(policy)
            candidate['agents'] = dict(policy['agents'])
            candidate['agents']['freedom/murrue'] = {'worktree': invalid}
            self.assertFalse(namespace['_valid_freedom_policy'](candidate))

    def test_freedom_v3_projects_host_git_plugin_identity_from_ssot_lock(self) -> None:
        """Keep a Git Plugin's exact Host target and locked commit in Personal."""
        manifest, worktree = _host_git_worktree_manifest()
        freedom_pin = _package_pin('@yohi/freedom')
        superpowers = worktree['plugins'][0]

        personal = _project_host_plugins(manifest, runtime_profile='personal')
        work = _project_host_plugins(manifest, runtime_profile='work')
        personal_freedom = next(
            plugin for plugin in personal
            if isinstance(plugin, dict) and plugin.get('package') == freedom_pin
        )

        self.assertEqual(
            personal_freedom['options']['policy']['agents']['freedom/murrue']
            ['worktree']['plugins'][0],
            superpowers,
        )
        self.assertIn(freedom_pin, work)

    def test_freedom_v3_rejects_unbound_git_plugin_identities(self) -> None:
        """Reject Git targets, refs, SHAs, shapes, and duplicates outside SSOT."""
        manifest, worktree = _host_git_worktree_manifest()
        git_plugin = worktree['plugins'][0]
        freedom_index = next(
            index for index, plugin in enumerate(worktree['plugins'])
            if plugin['target'] == _package_pin('@yohi/freedom')
        )

        mutations = (
            ('unapproved target', lambda candidate, plugins: plugins[0].update(
                target='superpowers@git+https://github.com/obra/superpowers.git#other'
            )),
            ('source ref drift', lambda candidate, plugins: candidate[
                'x-opencode'
            ]['plugins']['superpowers'].update(
                version='git+https://github.com/obra/superpowers.git#v7.0.3'
            )),
            ('short sha', lambda candidate, plugins: plugins[0].update(
                version=git_plugin['version'][:-1]
            )),
            ('empty sha', lambda candidate, plugins: plugins[0].update(version='')),
            ('malformed sha', lambda candidate, plugins: plugins[0].update(
                version='z' + git_plugin['version'][1:]
            )),
            ('non-string sha', lambda candidate, plugins: plugins[0].update(
                version=None
            )),
            ('extra field', lambda candidate, plugins: plugins[0].update(
                extra='not-approved'
            )),
            ('duplicate identity', lambda candidate, plugins: plugins.append(
                deepcopy(git_plugin)
            )),
            ('Freedom pin drift', lambda candidate, plugins: plugins[freedom_index].update(
                target='@yohi/freedom@0.8.0', version='0.8.0'
            )),
        )

        for label, mutate in mutations:
            with self.subTest(identity_case=label):
                candidate = deepcopy(manifest)
                plugins = (
                    candidate['x-freedom-permission-v3']['policy']
                    ['agents']['freedom/murrue']['worktree']['plugins']
                )
                mutate(candidate, plugins)
                with self.assertRaisesRegex(
                    RuntimeError, 'x-freedom-permission-v3.policy'
                ):
                    _project_host_plugins(candidate, runtime_profile='personal')

    def test_freedom_v3_accepts_scoped_athrun_and_lacus_documents(self) -> None:
        """Accept document writes only for both designated specialists and project."""
        manifest, worktree = _host_git_worktree_manifest()
        work_before_documents = _project_host_plugins(
            deepcopy(manifest), runtime_profile='work'
        )
        policy = manifest['x-freedom-permission-v3']['policy']
        documents = {
            'projects': [worktree['projects'][0]['root']],
            'plugins': deepcopy(worktree['plugins']),
        }
        policy['agents']['freedom/athrun']['documents'] = deepcopy(documents)
        policy['agents']['freedom/lacus'] = {'documents': deepcopy(documents)}

        personal = _project_host_plugins(manifest, runtime_profile='personal')
        work = _project_host_plugins(manifest, runtime_profile='work')
        freedom = next(
            plugin for plugin in personal
            if isinstance(plugin, dict)
            and plugin.get('package') == _package_pin('@yohi/freedom')
        )

        self.assertEqual(
            freedom['options']['policy']['agents']['freedom/athrun']['documents'],
            documents,
        )
        self.assertEqual(
            freedom['options']['policy']['agents']['freedom/lacus']['documents'],
            documents,
        )
        self.assertEqual(work, work_before_documents)

    def test_freedom_v3_rejects_opt_ins_when_host_plugin_identities_are_unresolved(self) -> None:
        """Do not skip the Host identity binding when its expected set is unknown."""
        manifest, _ = _host_git_worktree_manifest()
        namespace = runpy.run_path(str(SCRIPT))
        validation_globals = namespace['_freedom_permission_v3'].__globals__

        with mock.patch.dict(
            validation_globals,
            {'plugin_definitions': mock.Mock(side_effect=RuntimeError('unresolved'))},
        ):
            with self.assertRaisesRegex(
                RuntimeError, 'x-freedom-permission-v3.policy'
            ):
                namespace['_freedom_permission_v3'](manifest)

    def test_freedom_v3_documents_opt_in_does_not_require_worktree_opt_in(self) -> None:
        """Keep specialist document projects independent from Murrue worktrees."""
        manifest, worktree = _host_git_worktree_manifest()
        policy = manifest['x-freedom-permission-v3']['policy']
        project = '/srv/approved-documents-project'
        documents = {
            'projects': [project],
            'plugins': deepcopy(worktree['plugins']),
        }
        policy['agents']['freedom/murrue'] = {}
        policy['agents']['freedom/athrun']['documents'] = deepcopy(documents)
        policy['agents']['freedom/lacus'] = {'documents': deepcopy(documents)}

        personal = _project_host_plugins(manifest, runtime_profile='personal')
        freedom = next(
            plugin for plugin in personal
            if isinstance(plugin, dict)
            and plugin.get('package') == _package_pin('@yohi/freedom')
        )

        self.assertEqual(
            freedom['options']['policy']['agents']['freedom/athrun']['documents'],
            documents,
        )
        self.assertEqual(
            freedom['options']['policy']['agents']['freedom/lacus']['documents'],
            documents,
        )

    def test_freedom_v3_rejects_unscoped_or_malformed_documents(self) -> None:
        """Fail closed on other agents, malformed paths, plugin drift, and unknown keys."""
        manifest, worktree = _host_git_worktree_manifest()
        valid_documents = {
            'projects': [worktree['projects'][0]['root']],
            'plugins': deepcopy(worktree['plugins']),
        }
        invalid_cases = (
            ('other agent', 'freedom/kira', valid_documents),
            ('relative project', 'freedom/athrun', {
                **valid_documents, 'projects': ['relative/project'],
            }),
            ('parent traversal', 'freedom/athrun', {
                **valid_documents, 'projects': ['/srv/project/../other-project'],
            }),
            ('unknown key', 'freedom/athrun', {
                **valid_documents, 'unexpected': True,
            }),
            ('missing plugins', 'freedom/athrun', {
                'projects': valid_documents['projects'],
            }),
            ('empty plugins', 'freedom/athrun', {
                **valid_documents, 'plugins': [],
            }),
            ('plugin drift', 'freedom/athrun', {
                **valid_documents,
                'plugins': [
                    *valid_documents['plugins'][:-1],
                    {
                        **valid_documents['plugins'][-1],
                        'version': '3.0.0',
                    },
                ],
            }),
            ('duplicate plugin identity', 'freedom/lacus', {
                **valid_documents,
                'plugins': [
                    *valid_documents['plugins'],
                    deepcopy(valid_documents['plugins'][0]),
                ],
            }),
        )
        for label, agent, documents in invalid_cases:
            with self.subTest(case=label):
                candidate = deepcopy(manifest)
                candidate_policy = candidate['x-freedom-permission-v3']['policy']
                candidate_policy['agents'].setdefault(agent, {})
                candidate_policy['agents'][agent]['documents'] = deepcopy(documents)
                with self.assertRaisesRegex(
                    RuntimeError, 'x-freedom-permission-v3.policy'
                ):
                    _project_host_plugins(candidate, runtime_profile='personal')

    def test_freedom_v3_disabled_preserves_legacy_plugin_string(self) -> None:
        """Keep the legacy Freedom plugin string when v3 is disabled."""
        project_plugins = _project_host_plugins
        freedom = _package_pin('@yohi/freedom')
        manifest = {
            'x-host-v2-plugins': {'enabled': True, 'allowlist': ['freedom']},
            'x-freedom-permission-v3': {
                'enabled': False,
                'policy': _freedom_v3_policy(),
            },
            'dependencies': _freedom_v3_dependencies(),
            'plugin': [freedom],
        }

        self.assertEqual(
            project_plugins(manifest, runtime_profile='personal'), [freedom])

    def test_freedom_v3_policy_rejects_unapproved_shapes(self) -> None:
        """Reject policies with unapproved fields, agents, servers, or tools."""
        project_plugins = _project_host_plugins
        invalid_policies = []

        policy = _freedom_v3_policy()
        policy['version'] = True
        invalid_policies.append(policy)

        policy = _freedom_v3_policy()
        policy['rules'] = [{'action': '*', 'resource': '*', 'effect': 'allow'}]
        invalid_policies.append(policy)

        policy = _freedom_v3_policy()
        policy['agents']['freedom/cagalli'] = {'mcp': []}
        invalid_policies.append(policy)

        for field, value in (
            ('server', 'other-server'),
            ('tool', 'reindex'),
            ('effect', 'ask'),
        ):
            policy = _freedom_v3_policy()
            policy['agents']['freedom/kira']['mcp'][0][field] = value
            invalid_policies.append(policy)

        for tool in (
            'get_definition',
            'get_references',
            'get_implementations',
            'unknown_nexus_tool',
        ):
            policy = _freedom_v3_policy()
            policy['agents']['freedom/kira']['mcp'][0]['tool'] = tool
            invalid_policies.append(policy)

        for policy in invalid_policies:
            manifest = {
                'x-host-v2-plugins': {'enabled': True, 'allowlist': ['freedom']},
                'x-freedom-permission-v3': {'enabled': True, 'policy': policy},
                'dependencies': _freedom_v3_dependencies(),
                'plugin': [_package_pin('@yohi/freedom')],
            }
            with self.subTest(policy=policy), self.assertRaisesRegex(
                    RuntimeError, 'x-freedom-permission-v3'):
                project_plugins(manifest, runtime_profile='personal')

    def test_freedom_v3_rejects_null_policy_even_when_disabled(self) -> None:
        """Reject an explicitly null policy even when selection is disabled."""
        project_plugins = _project_host_plugins
        manifest = {
            'x-host-v2-plugins': {'enabled': True, 'allowlist': ['freedom']},
            'x-freedom-permission-v3': {'enabled': False, 'policy': None},
            'dependencies': _freedom_v3_dependencies(),
            'plugin': [_package_pin('@yohi/freedom')],
        }
        with self.assertRaisesRegex(RuntimeError, 'x-freedom-permission-v3.policy'):
            project_plugins(manifest, runtime_profile='personal')

    def test_freedom_v3_rejects_nexus_pin_mismatch(self) -> None:
        """Require the approved Nexus package pin when v3 is enabled."""
        project_plugins = _project_host_plugins
        manifest = {
            'x-host-v2-plugins': {'enabled': True, 'allowlist': ['freedom']},
            'x-freedom-permission-v3': {
                'enabled': True,
                'policy': _freedom_v3_policy(),
            },
            'dependencies': _freedom_v3_dependencies(
                nexus_pin='@yohi/nexus@2.6.0'),
            'plugin': [_package_pin('@yohi/freedom')],
        }
        with self.assertRaisesRegex(RuntimeError, 'Nexus 3.0.1'):
            project_plugins(manifest, runtime_profile='personal')

    def test_freedom_v3_enabled_requires_direct_nexus_tools(self) -> None:
        """Require direct Nexus tools so enabled policy rules can take effect."""
        # The built-in Freedom profiles deny `execute`, so Code Mode MCP
        # tools would be unreachable no matter what the policy allows.
        project_plugins = _project_host_plugins
        for codemode in (None, True, 0):
            dependencies = _freedom_v3_dependencies()
            if codemode is None:
                del dependencies['mcp'][0]['codemode']
            else:
                dependencies['mcp'][0]['codemode'] = codemode
            manifest = {
                'x-host-v2-plugins': {'enabled': True, 'allowlist': ['freedom']},
                'x-freedom-permission-v3': {
                    'enabled': True,
                    'policy': _freedom_v3_policy(),
                },
                'dependencies': dependencies,
                'plugin': [_package_pin('@yohi/freedom')],
            }
            with self.subTest(codemode=codemode), self.assertRaisesRegex(
                    RuntimeError, 'codemode: false'):
                project_plugins(manifest, runtime_profile='personal')

    def test_freedom_v3_disabled_does_not_bind_the_nexus_declaration(self) -> None:
        """Leave the Nexus package binding unchecked while v3 is disabled."""
        project_plugins = _project_host_plugins
        freedom = _package_pin('@yohi/freedom')
        for enabled in (True, False):
            manifest = {
                'x-host-v2-plugins': {'enabled': True, 'allowlist': ['freedom']},
                'x-freedom-permission-v3': {
                    'enabled': enabled,
                    'policy': _freedom_v3_policy(),
                },
                'dependencies': _freedom_v3_dependencies(
                    nexus_pin='@yohi/nexus@2.6.0'),
                'plugin': [freedom],
            }

            with self.subTest(enabled=enabled):
                if enabled:
                    with self.assertRaisesRegex(RuntimeError, 'Nexus 3.0.1'):
                        project_plugins(manifest, runtime_profile='personal')
                else:
                    self.assertEqual(
                        project_plugins(manifest, runtime_profile='personal'),
                        [freedom],
                    )

    def test_freedom_v3_previously_deployed_entry_survives_upgrades(self) -> None:
        """Accept older deployed entries while rejecting malformed new entries."""
        # Preflight validates the live config before replacing it, so an entry
        # written by an earlier pin or tool list must not block the next sync.
        validate = runpy.run_path(str(SCRIPT))['valid_host_plugin_list']
        policy = _freedom_v3_policy()
        del policy['agents']['freedom/mu']

        self.assertTrue(validate([{
            'package': '@yohi/freedom@0.6.9',
            'options': {'policy': policy},
        }]))
        for package, options in (
            ('@yohi/freedom@latest', {'policy': policy}),
            ('@yohi/freedom', {'policy': policy}),
            (_package_pin('@yohi/freedom'), {'policy': None}),
            (_package_pin('@yohi/freedom'), {'policy': {}}),
            (_package_pin('@yohi/freedom'), {'permissions': {}}),
        ):
            with self.subTest(package=package, options=options):
                self.assertFalse(validate([{
                    'package': package, 'options': options,
                }]))

    def test_freedom_v3_rejects_colliding_nexus_server_declarations(self) -> None:
        """Reject duplicate Nexus namespace declarations in APM dependencies."""
        project_plugins = _project_host_plugins
        dependencies = _freedom_v3_dependencies()
        dependencies['mcp'].append({
            'name': 'nexus',
            'command': 'npx',
            'args': ['-y', '@yohi/nexus@3.0.0', 'http-bridge'],
        })
        manifest = {
            'x-host-v2-plugins': {'enabled': True, 'allowlist': ['freedom']},
            'x-freedom-permission-v3': {
                'enabled': True,
                'policy': _freedom_v3_policy(),
            },
            'dependencies': dependencies,
            'plugin': [_package_pin('@yohi/freedom')],
        }
        with self.assertRaisesRegex(RuntimeError, 'namespace is missing or colliding'):
            project_plugins(manifest, runtime_profile='personal')

    def test_freedom_v3_host_plugin_validation_is_specific(self) -> None:
        """Validate the Freedom package and policy options precisely."""
        validate = runpy.run_path(str(SCRIPT))['valid_host_plugin_list']
        freedom = _package_pin('@yohi/freedom')
        valid = {
            'package': freedom,
            'options': {'policy': _freedom_v3_policy()},
        }
        self.assertTrue(validate([valid]))
        self.assertFalse(validate([{
            'package': freedom,
            'options': {'policy': _freedom_v3_policy(), 'extra': True},
        }]))
        self.assertFalse(validate([{
            'package': '@yohi/freedom-evil@0.7.0',
            'options': {'policy': _freedom_v3_policy()},
        }]))

    def test_justice_preset_projection_is_host_only_and_opt_in(self):
        project = _project_host_plugins
        selection = {'enabled': True, 'allowlist': ['justice']}
        manifest = {'x-host-v2-plugins': selection, 'plugin': [_package_pin('@yohi/justice')]}
        self.assertEqual(project(manifest), [_package_pin('@yohi/justice')])
        selection['justice_presets'] = {'enabled': True, 'disabled': ['gpt-6']}
        self.assertEqual(project(manifest), [
            {'package': _package_pin('@yohi/justice'),
             'options': {'presets': {'enabled': True, 'disabled': ['gpt-6']}}},
        ])
        selection['justice_presets'] = {'enabled': False}
        self.assertEqual(project(manifest), [
            {'package': _package_pin('@yohi/justice'),
             'options': {'presets': {'enabled': False}}},
        ])
        selection['enabled'] = False
        self.assertEqual(project(manifest), [])
        selection['enabled'] = True
        selection['allowlist'] = ['superpowers']
        manifest['plugin'] = [_package_pin('@yohi/justice'), 'superpowers']
        self.assertEqual(project(manifest), ['superpowers'])

    def test_invalid_justice_preset_options_are_rejected(self):
        project = _project_host_plugins
        for value in (None, {}, {'enabled': 'true'}, {'enabled': True, 'extra': 1},
                      {'enabled': True, 'disabled': 'gpt-6'},
                      {'enabled': True, 'disabled': ['bad id']},
                      {'enabled': True, 'disabled': ['gpt-6'] * 65}):
            with self.subTest(value=value), self.assertRaisesRegex(RuntimeError, 'justice_presets'):
                project({
                    'x-host-v2-plugins': {
                        'enabled': True, 'allowlist': ['justice'], 'justice_presets': value,
                    },
                    'plugin': [_package_pin('@yohi/justice')],
                })

    def test_justice_delegation_projection_is_host_only_and_independent(self):
        project = _project_host_plugins
        namespace = runpy.run_path(str(SCRIPT))
        validate = namespace['valid_host_plugin_list']
        selection = {'enabled': True, 'allowlist': ['justice']}
        plugins = [_package_pin('@yohi/justice')]
        manifest = {'x-host-v2-plugins': selection, 'plugin': plugins}
        implementer = ['implementer', 'mechanical']
        option = {'enabled': True, 'roles': {'implementer': implementer,
                                            'task-reviewer': 'reviewer'}}
        selection['justice_delegation'] = option
        expected = {'package': _package_pin('@yohi/justice'), 'options': {'delegation': option}}
        self.assertEqual(project(manifest), [expected])
        self.assertTrue(validate([expected]))
        selection['justice_presets'] = {'enabled': True, 'disabled': []}
        result = project(manifest)
        self.assertEqual(result[0]['options'],
                         {'delegation': option, 'presets': selection['justice_presets']})
        self.assertTrue(validate(result))
        result[0]['options']['delegation']['roles']['implementer'].append('another')
        self.assertEqual(implementer, ['implementer', 'mechanical'])
        selection['justice_delegation'] = {'enabled': False}
        self.assertEqual(project(manifest)[0]['options']['delegation'], {'enabled': False})
        del selection['justice_delegation']
        self.assertEqual(project(manifest)[0]['options'], {'presets': selection['justice_presets']})
        del selection['justice_presets']
        self.assertEqual(project(manifest), [_package_pin('@yohi/justice')])
        selection['justice_delegation'] = option
        selection['enabled'] = False
        self.assertEqual(project(manifest), [])
        selection['enabled'] = True
        selection['allowlist'] = ['superpowers']
        plugins.append('superpowers')
        self.assertEqual(project(manifest), ['superpowers'])

    def test_invalid_justice_delegation_options_are_rejected(self):
        namespace = runpy.run_path(str(SCRIPT))
        project = namespace['project_host_plugins']
        validate = namespace['valid_host_plugin_list']
        invalid: tuple[object, ...] = (
            None, {}, {'enabled': 1}, {'enabled': True, 'extra': True},
            {'enabled': True, 'roles': None},
            {'enabled': True, 'roles': {'planner': 'planner'}},
            {'enabled': True, 'roles': {'implementer': []}},
            {'enabled': True, 'roles': {'implementer': ['implementer'] * 5}},
            {'enabled': True, 'roles': {'implementer': 'bad id'}},
            {'enabled': True, 'roles': {'implementer': 'x' * 257}},
            {'enabled': True, 'roles': {'implementer': [1]}},
            {'enabled': False, 'roles': {'implementer': 1}},
        )
        for option in invalid:
            with self.subTest(option=option):
                with self.assertRaisesRegex(RuntimeError, 'justice_delegation'):
                    project({
                        'x-host-v2-plugins': {
                            'enabled': True, 'allowlist': ['justice'],
                            'justice_delegation': option,
                        },
                        'plugin': [_package_pin('@yohi/justice')],
                    })
                self.assertFalse(validate([{'package': _package_pin('@yohi/justice'),
                                            'options': {'delegation': option}}]))

    def test_justice_session_state_projection_is_host_only_and_independent(self):
        project = _project_host_plugins
        namespace = runpy.run_path(str(SCRIPT))
        validate = namespace['valid_host_plugin_list']
        selection = {'enabled': True, 'allowlist': ['justice']}
        plugins = [_package_pin('@yohi/justice')]
        manifest = {'x-host-v2-plugins': selection, 'plugin': plugins}
        session_state = {'enabled': True}
        selection['justice_session_state'] = session_state
        expected = {'package': _package_pin('@yohi/justice'),
                    'options': {'sessionState': session_state}}
        self.assertEqual(project(manifest), [expected])
        self.assertTrue(validate([expected]))
        selection['justice_presets'] = {'enabled': True, 'disabled': []}
        selection['justice_delegation'] = {'enabled': False}
        result = project(manifest)
        self.assertEqual(result[0]['options'], {
            'sessionState': session_state,
            'presets': selection['justice_presets'],
            'delegation': selection['justice_delegation'],
        })
        self.assertTrue(validate(result))
        result[0]['options']['sessionState']['enabled'] = False
        self.assertEqual(session_state, {'enabled': True})
        selection['justice_session_state'] = {'enabled': False}
        self.assertEqual(project(manifest)[0]['options']['sessionState'], {'enabled': False})
        del selection['justice_session_state']
        self.assertEqual(set(project(manifest)[0]['options']), {'presets', 'delegation'})
        del selection['justice_presets']
        del selection['justice_delegation']
        self.assertEqual(project(manifest), [_package_pin('@yohi/justice')])
        selection['justice_session_state'] = session_state
        selection['enabled'] = False
        self.assertEqual(project(manifest), [])
        selection['enabled'] = True
        selection['allowlist'] = ['superpowers']
        plugins.append('superpowers')
        self.assertEqual(project(manifest), ['superpowers'])

    def test_invalid_justice_session_state_options_are_rejected(self):
        namespace = runpy.run_path(str(SCRIPT))
        project = namespace['project_host_plugins']
        validate = namespace['valid_host_plugin_list']
        invalid: tuple[object, ...] = (
            None, {}, {'enabled': 1}, {'enabled': 'true'},
            {'enabled': True, 'extra': True}, True, [],
        )
        for option in invalid:
            with self.subTest(option=option):
                with self.assertRaisesRegex(RuntimeError, 'justice_session_state'):
                    project({
                        'x-host-v2-plugins': {
                            'enabled': True, 'allowlist': ['justice'],
                            'justice_session_state': option,
                        },
                        'plugin': [_package_pin('@yohi/justice')],
                    })
                self.assertFalse(validate([{'package': _package_pin('@yohi/justice'),
                                            'options': {'sessionState': option}}]))

    def test_native_justice_entry_validation_keeps_other_objects_out(self):
        validate = runpy.run_path(str(SCRIPT))['valid_host_plugin_list']
        entry = {'package': _package_pin('@yohi/justice'),
                 'options': {'presets': {'enabled': True, 'disabled': []}}}
        self.assertTrue(validate(['superpowers', entry]))
        self.assertFalse(validate([{**entry, 'package': '@yohi/justice-extra@6.7.0'}]))
        self.assertFalse(validate([{**entry, 'options': {'other': True}}]))
        self.assertFalse(validate([{**entry, 'options': {'presets': {'enabled': 1}}}]))

    def test_quota_requires_explicit_host_selection(self):
        project_plugins = _project_host_plugins
        selection = {'enabled': True, 'allowlist': ['justice', 'opencode-quota']}
        declarations = [
            _package_pin('@slkiser/opencode-quota'),
            _package_pin('@yohi/justice'),
            '@slkiser/opencode-quota-extra@1.0.0',
        ]
        manifest = {'x-host-v2-plugins': selection, 'plugin': declarations}
        self.assertEqual(project_plugins(manifest), [
            _package_pin('@yohi/justice'), _package_pin('@slkiser/opencode-quota'),
        ])
        selection['allowlist'] = ['justice']
        self.assertEqual(project_plugins(manifest), [_package_pin('@yohi/justice')])
        selection['allowlist'] = ['opencode-quota']
        declarations.remove(_package_pin('@slkiser/opencode-quota'))
        with self.assertRaisesRegex(RuntimeError, 'exactly one'):
            project_plugins(manifest)

    def test_freedom_requires_explicit_host_selection(self):
        project = _project_host_plugins
        selection = {'enabled': True, 'allowlist': ['justice', 'freedom']}
        declarations = [_package_pin('@yohi/freedom'), _package_pin('@yohi/justice')]
        manifest = {'x-host-v2-plugins': selection, 'plugin': declarations}
        self.assertEqual(project(manifest), [_package_pin('@yohi/justice'), _package_pin('@yohi/freedom')])
        selection['allowlist'] = ['justice']
        self.assertEqual(project(manifest), [_package_pin('@yohi/justice')])
        selection['allowlist'] = ['freedom']
        declarations.remove(_package_pin('@yohi/freedom'))
        with self.assertRaisesRegex(RuntimeError, 'exactly one'):
            project(manifest)

    def test_akane_requires_explicit_host_selection(self):
        project = _project_host_plugins
        pin = _package_pin('@yohi/akane')
        selection = {'enabled': True, 'allowlist': ['akane']}
        declarations = [pin, '@yohi/sibyl']
        manifest = {'x-host-v2-plugins': selection, 'plugin': declarations}
        self.assertEqual(project(manifest), [pin])
        selection['enabled'] = False
        self.assertEqual(project(manifest), [])
        selection['enabled'] = True
        declarations.remove(pin)
        with self.assertRaisesRegex(RuntimeError, 'exactly one'):
            project(manifest)

    def test_aegis_requires_explicit_host_selection(self):
        project = _project_host_plugins
        aegis = _package_pin('@yohi/aegis')
        declarations = [aegis, _package_pin('@yohi/justice')]
        audit = {
            'enabled': True,
            'path': '{env:HOME}/.local/state/opencode-v2/aegis-audit.jsonl',
        }
        selection: dict[str, object] = {
            'enabled': True, 'allowlist': ['aegis'], 'aegis_audit': audit,
        }
        manifest = {
            'x-host-v2-plugins': selection,
            'plugin': declarations,
        }
        self.assertEqual(project(manifest), [{
            'package': aegis,
            'options': {'config': {'audit': audit}},
        }])
        selection['allowlist'] = ['justice']
        selection.pop('aegis_audit')
        self.assertEqual(project(manifest), [_package_pin('@yohi/justice')])

    def test_aegis_requires_exactly_one_apm_declaration(self):
        project = _project_host_plugins
        selection = {'x-host-v2-plugins': {
            'enabled': True,
            'allowlist': ['aegis'],
            'aegis_audit': {
                'enabled': True,
                'path': '{env:HOME}/.local/state/opencode-v2/aegis-audit.jsonl',
            },
        }}
        aegis = _package_pin('@yohi/aegis')
        for declarations in ([], [aegis, aegis]):
            with self.subTest(declarations=declarations):
                with self.assertRaisesRegex(RuntimeError, 'exactly one APM plugin declaration'):
                    project({**selection, 'plugin': declarations})

    def test_aegis_host_selection_requires_and_projects_audit_config(self):
        project = _project_host_plugins
        package = '@yohi/aegis'
        audit = {
            'enabled': True,
            'path': '{env:HOME}/.local/state/opencode-v2/aegis-audit.jsonl',
        }
        selection: dict[str, object] = {
            'enabled': True,
            'allowlist': ['aegis'],
            'aegis_audit': audit,
        }
        manifest = {'x-host-v2-plugins': selection, 'plugin': [package]}

        self.assertEqual(project(manifest), [{
            'package': package,
            'options': {'config': {'audit': audit}},
        }])
        selection.pop('aegis_audit')
        with self.assertRaisesRegex(RuntimeError, 'aegis_audit'):
            project(manifest)

    def test_aegis_projects_canonical_plugin_options_without_host_legacy_fields(self):
        project = _project_host_plugins
        package = '@yohi/aegis@0.11.0'
        audit = {
            'enabled': True,
            'path': '{env:HOME}/.local/state/opencode-v2/aegis-audit.jsonl',
        }
        manifest = {
            'x-host-v2-plugins': {'enabled': True, 'allowlist': ['aegis']},
            'x-opencode': {
                'plugins': {
                    '@yohi/aegis': {
                        'version': '0.11.0',
                        'options': {'config': {'audit': audit}},
                    },
                },
            },
        }

        self.assertEqual(project(manifest), [{
            'package': package,
            'options': {'config': {'audit': audit}},
        }])

    def test_aegis_rejects_conflicting_new_and_legacy_audit_options(self):
        project = _project_host_plugins
        canonical = {
            'enabled': True,
            'path': '{env:HOME}/.local/state/opencode-v2/aegis-audit.jsonl',
        }
        legacy = {**canonical, 'path': '{env:HOME}/other-audit.jsonl'}
        manifest = {
            'x-host-v2-plugins': {
                'enabled': True, 'allowlist': ['aegis'], 'aegis_audit': legacy,
            },
            'x-opencode': {
                'plugins': {
                    '@yohi/aegis': {
                        'version': '0.11.0',
                        'options': {'config': {'audit': canonical}},
                    },
                },
            },
        }

        with self.assertRaisesRegex(RuntimeError, 'conflict'):
            project(manifest)

    def test_common_freedom_policy_options_are_rejected_for_every_profile(self):
        project = _project_host_plugins
        policy = _freedom_v3_policy()
        manifest = {
            'x-host-v2-plugins': {'enabled': True, 'allowlist': ['freedom']},
            'x-opencode': {
                'plugins': {
                    '@yohi/freedom': {
                        'version': '0.8.0',
                        'options': {'policy': policy},
                    },
                },
            },
        }

        for profile in ('personal', 'work'):
            with self.subTest(profile=profile):
                with self.assertRaisesRegex(RuntimeError, 'shared x-opencode'):
                    project(manifest, runtime_profile=profile)

    def test_missing_host_v2_plugin_selection_projects_none(self):
        project_plugins = _project_host_plugins
        self.assertEqual(project_plugins({
            'x-oc2-plugins': {'enabled': True, 'allowlist': ['superpowers']},
            'plugin': [
                _package_pin('superpowers'),
                _package_pin('@yohi/justice'),
                '@nick-vi/opencode-type-inject@latest',
            ],
        }), [])

    def test_disabled_host_v2_plugin_selection_projects_none(self):
        project_plugins = _project_host_plugins
        self.assertEqual(project_plugins({
            'x-host-v2-plugins': {
                'enabled': False,
                'allowlist': ['superpowers', 'justice'],
            },
            'plugin': [
                _package_pin('superpowers'),
                _package_pin('@yohi/justice'),
                '@nick-vi/opencode-type-inject@latest',
            ],
        }), [])

    def test_disabled_empty_host_v2_plugin_allowlist_projects_none(self):
        project_plugins = _project_host_plugins
        self.assertEqual(project_plugins({
            'x-host-v2-plugins': {'enabled': False, 'allowlist': []},
        }), [])

    def test_enabled_empty_host_v2_plugin_allowlist_is_rejected(self):
        project_plugins = _project_host_plugins
        with self.assertRaisesRegex(RuntimeError, 'at least one plugin'):
            project_plugins({
                'x-host-v2-plugins': {'enabled': True, 'allowlist': []},
                'plugin': [],
            })

    def test_unknown_host_v2_plugin_id_is_rejected(self):
        project_plugins = _project_host_plugins
        with self.assertRaisesRegex(RuntimeError, 'unsupported Host V2 plugin'):
            project_plugins({
                'x-host-v2-plugins': {
                    'enabled': True,
                    'allowlist': ['justice-extra'],
                },
                'plugin': ['@yohi/justice-extra@6.0.0-rc1'],
            })

    def test_duplicate_host_v2_plugin_id_is_rejected(self):
        project_plugins = _project_host_plugins
        with self.assertRaisesRegex(RuntimeError, 'unique list'):
            project_plugins({
                'x-host-v2-plugins': {
                    'enabled': True,
                    'allowlist': ['justice', 'justice'],
                },
                'plugin': [_package_pin('@yohi/justice')],
            })

    def test_malformed_host_v2_plugin_selection_is_rejected(self):
        project_plugins = _project_host_plugins
        invalid_selections = (
            None,
            {'enabled': True, 'allowlist': ['justice'], 'extra': False},
            {'enabled': 'true', 'allowlist': ['justice']},
            {'enabled': True, 'allowlist': 'justice'},
        )
        for selection in invalid_selections:
            with self.subTest(selection=selection), self.assertRaises(RuntimeError):
                project_plugins({'x-host-v2-plugins': selection})

    def test_malformed_host_v2_plugin_allowlist_entries_are_rejected(self):
        project_plugins = _project_host_plugins
        for allowlist in ([None], [1], ['']):
            with self.subTest(allowlist=allowlist), self.assertRaisesRegex(
                RuntimeError, 'unique list of nonempty strings'
            ):
                project_plugins({
                    'x-host-v2-plugins': {
                        'enabled': True,
                        'allowlist': allowlist,
                    },
                })

    def test_missing_host_v2_plugin_declaration_is_rejected(self):
        project_plugins = _project_host_plugins
        with self.assertRaisesRegex(RuntimeError, 'exactly one APM plugin declaration'):
            project_plugins({
                'x-host-v2-plugins': {'enabled': True, 'allowlist': ['justice']},
                'plugin': [_package_pin('superpowers')],
            })

    def test_duplicate_host_v2_plugin_declaration_is_rejected(self):
        project_plugins = _project_host_plugins
        with self.assertRaisesRegex(RuntimeError, 'exactly one APM plugin declaration'):
            project_plugins({
                'x-host-v2-plugins': {'enabled': True, 'allowlist': ['justice']},
                'plugin': [
                    _package_pin('@yohi/justice'),
                    _package_pin('@yohi/justice'),
                ],
            })

    def test_justice_package_prefix_collision_is_rejected(self):
        project_plugins = _project_host_plugins
        with self.assertRaisesRegex(RuntimeError, 'exactly one APM plugin declaration'):
            project_plugins({
                'x-host-v2-plugins': {'enabled': True, 'allowlist': ['justice']},
                'plugin': ['@yohi/justice-extra@6.0.0-rc1'],
            })

    def test_unmanaged_plugins_are_rejected(self):
        obj = json.loads(self.config.read_text())
        obj['plugins'] = ['manual-plugin']
        self.config.write_text(json.dumps(obj))
        before = self.config.read_bytes()
        result = self.run_cli('--apply')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('unmanaged', result.stderr)
        self.assertEqual(self.config.read_bytes(), before)

    def test_modified_apm_plugins_are_replaced_from_ssot(self):
        self.assertEqual(self.run_cli('--apply').returncode, 0)
        obj = json.loads(self.config.read_text())
        expected = list(obj['plugins'])
        obj['plugins'].append('manual-plugin')
        self.config.write_text(json.dumps(obj))
        result = self.run_cli('--apply')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(self.config.read_text())['plugins'], expected)

    def test_legacy_receipt_with_empty_plugins_can_be_upgraded(self):
        self.assertEqual(self.run_cli('--apply').returncode, 0)
        obj = json.loads(self.config.read_text())
        obj['plugins'] = []
        self.config.write_text(json.dumps(obj))
        state_file = self.config.parent / 'apm-host-sync-state.json'
        state = json.loads(state_file.read_text())
        state['mcp_sha256'] = '0' * 64
        state['plugins_sha256'] = '1' * 64
        state_file.write_text(json.dumps(state))
        result = self.run_cli('--apply')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(self.config.read_text())['plugins'],
            _expected_projected_plugins(),
        )

    def test_apm_manifest_normalized_and_source_unchanged(self):
        original = (SCRIPT.parents[2] / 'apm.yml').read_bytes()
        result = self.run_cli('--apply')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((SCRIPT.parents[2] / 'apm.yml').read_bytes(), original)
        snapshots = self.home / '.local/share/opencode-v2/apm-host-snapshots'
        stages = list(snapshots.glob('snapshot-*'))
        self.assertEqual(len(stages), 1)
        reduced = (stages[0] / 'apm.yml').read_text()
        self.assertIn('dependencies:', reduced)
        self.assertIn('opencode', reduced)
        self.assertNotIn('&gpt_variants', reduced)
        self.assertNotIn('x-variants:', reduced)
        self.assertNotIn('provider:', reduced)
        original_deps = yaml.safe_load(original)['dependencies']['apm']
        staged_deps = yaml.safe_load(reduced)['dependencies']['apm']
        self.assertEqual(
            yaml.safe_load(reduced)['targets'],
            yaml.safe_load(original)['targets'],
        )
        self.assertEqual(
            yaml.safe_load(reduced)['executables'],
            yaml.safe_load(original)['executables'],
        )
        excluded = 'anthropics/claude-code//plugins/code-review'
        self.assertEqual(
            staged_deps,
            [dep for dep in original_deps if dep != excluded],
        )
        self.assertEqual(len(staged_deps), len(original_deps) - 1)
        self.assertEqual(
            yaml.safe_load(reduced)['dependencies']['mcp'],
            yaml.safe_load(original)['dependencies']['mcp'],
        )

    def test_check_logs_only_explicit_host_dependency_changes(self):
        result = self.run_cli('--check')
        self.assertEqual(result.returncode, 0, result.stderr)
        # Derive the expected inventory from the SSOT, independently of the
        # production Host projection. Only the explicit code-review exclusion
        # may reduce the package count; MCP inventory must remain unchanged.
        manifest = yaml.safe_load((SCRIPT.parents[2] / 'apm.yml').read_text())
        packages = manifest['dependencies']['apm']
        excluded = 'anthropics/claude-code//plugins/code-review'
        self.assertEqual(packages.count(excluded), 1)
        expected_count = len(packages) - 1
        mcp_count = len(manifest['dependencies']['mcp'])
        self.assertIn(f'{expected_count} packages, {mcp_count} MCP entries', result.stdout)
        self.assertEqual(result.stderr.count('APM_HOST_V2_REWRITE:'), 0)
        self.assertEqual(result.stderr.count('APM_HOST_V2_EXCLUDE:'), 1)
        self.assertNotIn('greptileai/skills/skills/check-pr', result.stderr)
        self.assertNotIn('greptileai/skills/skills/greploop', result.stderr)
        self.assertIn('anthropics/claude-code//plugins/code-review', result.stderr)
        self.assertFalse((self.home / '.local').exists())

    def test_check_parses_real_apm_yaml_without_deployment(self):
        result = self.run_cli('--check')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('APM-only manifest valid', result.stdout)
        self.assertFalse((self.home / '.local').exists())

    def test_repeat_apply_safe(self):
        self.assertEqual(self.run_cli('--apply').returncode,0)
        result = self.run_cli('--apply')
        self.assertEqual(result.returncode,0,result.stderr)

    def test_resync_restores_apm_enablement(self):
        self.assertEqual(self.run_cli('--apply').returncode, 0)
        obj = json.loads(self.config.read_text())
        obj['mcp']['servers']['example']['disabled'] = True
        obj['mcp']['servers']['codegraph']['disabled'] = False
        self.config.write_text(json.dumps(obj))
        result = self.run_cli('--apply')
        self.assertEqual(result.returncode, 0, result.stderr)
        updated = json.loads(self.config.read_text())
        self.assertNotIn('disabled', updated['mcp']['servers']['example'])
        self.assertTrue(updated['mcp']['servers']['codegraph']['disabled'])
        self.assertEqual(self.global_v1.read_text(), 'sentinel-v1')

    def test_modified_managed_mcp_is_regenerated(self):
        self.assertEqual(self.run_cli('--apply').returncode, 0)
        obj = json.loads(self.config.read_text())
        expected = obj['mcp']['servers']['example']['url']
        obj['mcp']['servers']['example']['url'] = 'https://modified.invalid/mcp'
        obj['mcp']['servers']['example']['disabled'] = False
        self.config.write_text(json.dumps(obj))
        result = self.run_cli('--apply')
        self.assertEqual(result.returncode, 0, result.stderr)
        entry = json.loads(self.config.read_text())['mcp']['servers']['example']
        self.assertEqual(entry['url'], expected)
        self.assertNotIn('disabled', entry)
        self.assertFalse(entry['codemode'])
        self.assertEqual(self.global_v1.read_text(), 'sentinel-v1')

    def test_unmanaged_adapter_is_rejected(self):
        dest=self.config.parent/'skills'
        dest.mkdir()
        result=self.run_cli('--apply')
        self.assertNotEqual(result.returncode,0)
        self.assertIn('unmanaged',result.stderr)

    def test_codegraph_ssot_is_official_direct_cli(self):
        source = yaml.safe_load((SCRIPT.parents[2] / 'apm.yml').read_text())
        servers = [x for x in source['dependencies']['mcp']
                   if isinstance(x, dict) and x.get('name') == 'codegraph']
        self.assertEqual(len(servers), 1)
        self.assertEqual(servers[0]['command'], 'codegraph')
        self.assertEqual(servers[0]['args'], ['serve', '--mcp'])
        self.assertNotIn('cwd', servers[0])

    def test_resync_replaces_legacy_codegraph_command_from_apm(self):
        self.assertEqual(self.run_cli('--apply').returncode, 0)
        obj = json.loads(self.config.read_text())
        obj['mcp']['servers']['codegraph']['command'] = [
            '_scripts/codegraph-bootstrap.sh', 'serve', '--mcp']
        obj['mcp']['servers']['codegraph']['cwd'] = '.'
        self.config.write_text(json.dumps(obj))
        result = self.run_cli('--apply')
        self.assertEqual(result.returncode, 0, result.stderr)
        entry = json.loads(self.config.read_text())['mcp']['servers']['codegraph']
        self.assertEqual(entry['command'], ['codegraph', 'serve', '--mcp'])
        self.assertNotIn('cwd', entry)

    def test_unparseable_apm_version_is_rejected_before_writing(self):
        before = self.config.read_bytes()
        result = self.run_cli(
            '--apply',
            env={**self.env, 'FAKE_APM_VERSION': 'APM version unavailable'},
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('cannot parse apm --version', result.stderr)
        self.assertEqual(self.config.read_bytes(), before)
        self.assertFalse(
            (self.home / '.local/share/opencode-v2/apm-host-snapshots').exists())

    def test_old_apm_is_rejected(self):
        result = self.run_cli('--apply',env={**self.env,'FAKE_APM_VERSION':'apm 0.31.0'})
        self.assertNotEqual(result.returncode,0)
        self.assertFalse(
            (self.home / '.local/share/opencode-v2/apm-host-snapshots').exists())

    def test_apm_failure_does_not_touch_v2(self):
        before=self.config.read_bytes()
        result=self.run_cli('--apply',env={**self.env,'FAKE_APM_FAIL':'install'})
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(before,self.config.read_bytes())
        self.assertFalse((self.config.parent/'skills').exists())

    def test_unmanaged_mcp_stops(self):
        obj=json.loads(self.config.read_text())
        obj['mcp']['servers']['mine']={}
        self.config.write_text(json.dumps(obj))
        result=self.run_cli('--apply')
        self.assertNotEqual(result.returncode,0)
        self.assertIn('unmanaged',result.stderr)

    def test_check_rejects_unmanaged_mcp_without_writing(self):
        obj=json.loads(self.config.read_text())
        obj['mcp']['servers']['mine']={'type':'remote','url':'https://example.invalid'}
        self.config.write_text(json.dumps(obj))
        before=self.config.read_bytes()
        result=self.run_cli('--check')
        self.assertNotEqual(result.returncode,0)
        self.assertIn('unmanaged',result.stderr)
        self.assertEqual(self.config.read_bytes(),before)
        self.assertFalse((self.home/'.local').exists())

    def test_check_rejects_unmanaged_plugin_without_writing(self):
        obj=json.loads(self.config.read_text())
        obj['plugins']=['manual-plugin']
        self.config.write_text(json.dumps(obj))
        before=self.config.read_bytes()
        result=self.run_cli('--check')
        self.assertNotEqual(result.returncode,0)
        self.assertIn('unmanaged',result.stderr)
        self.assertEqual(self.config.read_bytes(),before)

    def test_legacy_hashes_are_ignored_and_removed_on_apply(self):
        self.assertEqual(self.run_cli('--apply').returncode, 0)
        state_file = self.config.parent / 'apm-host-sync-state.json'
        state = json.loads(state_file.read_text())
        state['mcp_sha256'] = '0' * 64
        state['plugins_sha256'] = '1' * 64
        state_file.write_text(json.dumps(state))
        before = self.config.read_bytes()
        before_state = state_file.read_bytes()
        result = self.run_cli('--check')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.config.read_bytes(), before)
        self.assertEqual(state_file.read_bytes(), before_state)
        result = self.run_cli('--apply')
        self.assertEqual(result.returncode, 0, result.stderr)
        migrated = json.loads(state_file.read_text())
        self.assertNotIn('mcp_sha256', migrated)
        self.assertNotIn('plugins_sha256', migrated)

    def test_check_rejects_unmanaged_adapter_without_writing(self):
        destination=self.config.parent/'skills'
        destination.mkdir()
        sentinel=destination/'sentinel'
        sentinel.write_text('preserve')
        result=self.run_cli('--check')
        self.assertNotEqual(result.returncode,0)
        self.assertIn('unmanaged',result.stderr)
        self.assertEqual(sentinel.read_text(),'preserve')

    def test_check_rejects_malformed_receipt_without_writing(self):
        state_file=self.config.parent/'apm-host-sync-state.json'
        state_file.write_text(json.dumps({'source':'apm.yml','mcp_sha256':'bad'}))
        before=self.config.read_bytes()
        result=self.run_cli('--check')
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(self.config.read_bytes(),before)
        self.assertFalse((self.home/'.local').exists())

    def test_check_rejects_missing_or_invalid_config_without_writing(self):
        self.config.unlink()
        result=self.run_cli('--check')
        self.assertNotEqual(result.returncode,0)
        self.assertFalse((self.home/'.local').exists())

    def test_check_still_requires_installed_area(self):
        self.config.unlink()
        self.config.parent.rmdir()
        (self.home/'.config/opencode-v2').rmdir()
        result=self.run_cli('--check')
        self.assertNotEqual(result.returncode,0)
        self.assertFalse((self.home/'.config/opencode-v2').exists(),
                         'the read-only check must not create the private area')

    def test_apply_deploys_first_managed_config_on_validated_fresh_area(self):
        # The --apply writer owns first deployment: after the read-only path
        # validation passes, a missing private area and live config are
        # created atomically (0600) instead of being pre-seeded unvalidated.
        self.config.unlink()
        self.config.parent.rmdir()
        (self.home/'.config/opencode-v2').rmdir()
        result=self.run_cli('--apply')
        self.assertEqual(result.returncode,0,result.stderr)
        obj = json.loads(self.config.read_text())
        self.assertNotIn('disabled', obj['mcp']['servers']['example'])
        self.assertTrue(obj['mcp']['servers']['codegraph']['disabled'])
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        self.assertTrue(
            (self.config.parent/'apm-host-sync-state.json').is_file())
        # The managed writer deploys the model slice on a fresh machine too.
        self.assertTrue(obj['model'])
        self.assertTrue(
            (self.config.parent/'model-host-sync-state.json').is_file())
        for name in ['AGENTS.md', 'skills', 'commands']:
            self.assertTrue((self.config.parent/name).is_symlink())
        self.assertEqual(self.global_v1.read_text(), 'sentinel-v1')
        # The bootstrapped area keeps the normal repeat-apply contract.
        self.assertEqual(self.run_cli('--apply').returncode, 0)

    def test_apply_deploys_dual_receipts_and_managed_model_slice(self):
        # F-002: the single managed writer deploys the rendered model slice
        # and BOTH ownership receipts; sync_apm only builds the APM stage.
        result = self.run_cli('--apply')
        self.assertEqual(result.returncode, 0, result.stderr)
        obj = json.loads(self.config.read_text())
        self.assertTrue(obj['model'])
        self.assertIsInstance(obj['providers'], dict)
        self.assertIsInstance(obj['policies'], list)
        model_state = json.loads(
            (self.config.parent / 'model-host-sync-state.json').read_text())
        self.assertEqual(
            model_state,
            {'source': 'apm.yml:opencode_v2'},
        )
        # A repeat apply keeps both receipts valid and stays idempotent.
        self.assertEqual(self.run_cli('--apply').returncode, 0)

    def test_apply_rejects_symlinked_private_area_without_writes(self):
        # The retired Make-layer seed wrote through redirected private roots
        # before validation; the integrated writer must refuse instead.
        self.config.unlink()
        self.config.parent.rmdir()
        private_root = self.home/'.config/opencode-v2'
        private_root.rmdir()
        outside = Path(self.tmp.name) / 'outside-config'
        outside.mkdir()
        private_root.symlink_to(outside, target_is_directory=True)
        result=self.run_cli('--apply')
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertFalse((outside/'opencode').exists())

    def test_check_rejects_host_v2_config_root_redirect_to_v1(self):
        self.config.unlink()
        private_root=self.home/'.config/opencode-v2'
        (self.home/'.config/opencode-v2/opencode').rmdir()
        private_root.rmdir()
        private_root.symlink_to(self.home/'.config/opencode',target_is_directory=True)
        result=self.run_cli('--check')
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(self.global_v1.read_text(),'sentinel-v1')

    def test_check_rejects_redirected_snapshot_root(self):
        snapshot_root=self.home/'.local/share/opencode-v2/apm-host-snapshots'
        snapshot_root.parent.mkdir(parents=True)
        snapshot_root.symlink_to(self.home/'.config/opencode',target_is_directory=True)
        result=self.run_cli('--check')
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(self.global_v1.read_text(),'sentinel-v1')
        self.assertEqual(self.config.read_text(),
                         json.dumps({'update':'disable','plugins':[], 'mcp':{'servers':{}}}))

    def test_check_rejects_redirected_data_directory_before_writing(self):
        data_directory = self.home / '.local/share/opencode-v2/opencode'
        data_directory.parent.mkdir(parents=True)
        data_directory.symlink_to(
            self.home / '.local/share/opencode',
            target_is_directory=True,
        )
        result = self.run_cli('--check')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.global_v1.read_text(), 'sentinel-v1')
        self.assertEqual(
            self.config.read_text(),
            json.dumps({'update': 'disable', 'plugins': [], 'mcp': {'servers': {}}}),
        )

    def test_read_object_rejects_symlinked_parent_and_out_of_root_path(self):
        reader = runpy.run_path(str(SCRIPT))['read_object']
        root = self.home / '.local/share/opencode-v2/apm-host-snapshots'
        root.mkdir(parents=True)
        outside = self.home / 'outside'
        outside.mkdir()
        (outside / 'opencode.json').write_text('{"secret":"outside"}')
        redirected = root / 'redirected'
        redirected.symlink_to(outside, target_is_directory=True)

        with self.assertRaises(RuntimeError):
            reader(redirected / 'opencode.json', root=root)
        with self.assertRaises(RuntimeError):
            reader(outside / 'opencode.json', root=root)

        invalid = root / 'invalid.json'
        invalid.write_text('{"credential":"DO_NOT_ECHO')
        with self.assertRaises(RuntimeError) as raised:
            reader(invalid, root=root)
        self.assertNotIn('DO_NOT_ECHO', str(raised.exception))


if __name__ == '__main__':
    unittest.main()
