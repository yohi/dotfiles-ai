"""Offline contract tests for the explicit host-wide APM sync orchestrator."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import contextlib
import io

SCRIPT = Path(__file__).resolve().parents[1] / '_scripts/sync_apm_all.py'
spec = importlib.util.spec_from_file_location('sync_apm_all', SCRIPT)
assert spec is not None
assert spec.loader is not None
mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = mod
spec.loader.exec_module(mod)


class SyncAPMAllTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name) / 'repo'
        self.repo.mkdir()
        self.home = Path(self.tmp.name) / 'home'
        self.home.mkdir()
        self.original_repo = getattr(mod, 'REPO')
        setattr(mod, 'REPO', self.repo)
        self.addCleanup(setattr, mod, 'REPO', self.original_repo)
        (self.repo / 'Makefile').write_text('all:\n\t@true\n')
        self.write_manifest(['opencode','codex'])

    def write_manifest(self, targets):
        (self.repo / 'apm.yml').write_text(
            'name: dotfiles-ai\ntargets:\n' + ''.join('  - '+x+'\n' for x in targets)
            + 'dependencies:\n  apm: [example]\n  mcp: [example]\n'
        )

    def test_standard_plan_is_non_destructive_and_explicit(self):
        (self.home/'.config/opencode-v2/opencode').mkdir(parents=True)
        (self.home/'.codex').mkdir()
        targets=mod.source_targets()
        steps, skipped=mod.build_steps(targets,self.home)
        commands=[x.command for x in steps]
        self.assertEqual(commands.count(('apm','install')),1)
        self.assertEqual(commands.count(('apm','compile')),1)
        self.assertIn(('make','--no-print-directory','setup-opencode'),commands)
        self.assertIn(('make','--no-print-directory','sync-codex'),commands)
        self.assertNotIn(('make','--no-print-directory','sync-agents-core'),commands)
        self.assertNotIn(('make','--no-print-directory','setup'),commands)
        self.assertNotIn(('make','--no-print-directory','sync-mcp'),commands)
        self.assertIn('Claude Code',skipped)
        self.assertIn('Gemini CLI',skipped)
        self.assertIn('Antigravity',skipped)

    def test_codex_only_plan_does_not_deploy_to_other_agent_profiles(self):
        self.write_manifest(['codex'])
        (self.home/'.codex').mkdir()
        skillport=self.home/'.skillport'
        skillport.mkdir()
        (skillport/'sentinel').write_text('preserve')
        steps, skipped=mod.build_steps(mod.source_targets(),self.home)
        commands=[x.command for x in steps]
        self.assertNotIn(('make','--no-print-directory','setup-skill-adapters'),commands)
        self.assertFalse(any('setup-opencode' in command for command in commands))
        command_steps=[command for command in commands if 'link-agent-commands' in command]
        self.assertEqual(len(command_steps),1)
        self.assertEqual(command_steps[0][-1],'AGENT_TARGETS=codex')
        self.assertIn('OpenCode V2', skipped)
        adapters=[command for command in commands if 'setup-skill-adapters' in command]
        self.assertEqual(adapters,[])
        self.assertIn('SkillPort',skipped)
        self.assertEqual((skillport/'sentinel').read_text(),'preserve')

    def test_unconfigured_codex_is_skipped_without_codex_home_steps(self):
        self.write_manifest(['codex'])
        steps, skipped = mod.build_steps(mod.source_targets(), self.home)
        commands = [step.command for step in steps]
        self.assertIn('Codex', skipped)
        self.assertNotIn(('make', '--no-print-directory', 'sync-codex-apm-seed'), commands)
        self.assertFalse(any(
            command[0] == 'make' and (
                'sync-codex-mcp' in command or 'sync-codex' in command
                or 'inject-meta-prompt-codex' in command
            )
            for command in commands
        ))
        command_steps = [command for command in commands if 'link-agent-commands' in command]
        self.assertEqual(command_steps, [])

    def test_apply_leaves_unconfigured_codex_home_absent(self):
        self.write_manifest(['codex'])
        executed = []

        def fake_run(command, **kwargs):
            executed.append(tuple(command))

            class Result:
                returncode = 0

            return Result()

        with mock.patch.object(mod, 'protect_tracked_generated'), \
             mock.patch.object(mod.shutil, 'which', return_value='/usr/bin/mock'), \
             mock.patch.object(mod.subprocess, 'run', side_effect=fake_run), \
             mock.patch.dict(mod.os.environ, {'HOME': str(self.home)}), \
             contextlib.redirect_stdout(io.StringIO()) as out:
            result = mod.main(['--apply'])

        self.assertEqual(result, 0)
        self.assertIn('SKIPPED [Codex]', out.getvalue())
        self.assertFalse((self.home / '.codex').exists())
        self.assertFalse(any(
            command[0] == 'make' and any(
                name in command for name in (
                    'sync-codex-apm-seed', 'sync-codex-mcp', 'sync-codex',
                    'inject-meta-prompt-codex',
                )
            )
            for command in executed
        ))

    def test_codex_profile_activates_codex_seed_links_and_meta_prompt(self):
        self.write_manifest(['codex'])
        (self.home / '.codex').mkdir()
        steps, skipped = mod.build_steps(mod.source_targets(), self.home)
        commands = [step.command for step in steps]
        self.assertNotIn('Codex', skipped)
        self.assertIn(('make', '--no-print-directory', 'sync-codex-apm-seed'), commands)
        self.assertIn(('make', '--no-print-directory', 'sync-codex-mcp'), commands)
        self.assertIn(('make', '--no-print-directory', 'sync-codex'), commands)
        self.assertIn(('make', '--no-print-directory', 'inject-meta-prompt-codex'), commands)
        command_steps = [command for command in commands if 'link-agent-commands' in command]
        self.assertEqual(len(command_steps), 1)
        self.assertEqual(command_steps[0][-1], 'AGENT_TARGETS=codex')

    def test_skill_adapter_target_selection_preserves_unselected_home_paths(self):
        adapter_makefile=Path(__file__).resolve().parents[1]/'_mk/skills-adapters.mk'
        runtime=self.repo/'.agents/skills'
        runtime.mkdir(parents=True)
        home=self.home
        for relative in ('.opencode/skills','.claude/skills','.skillport/skills'):
            path=home/relative
            path.parent.mkdir(parents=True,exist_ok=True)
            path.mkdir()
            (path/'sentinel').write_text(relative)
        result=mod.subprocess.run([
            'make','--no-print-directory','-f',str(adapter_makefile),
            'setup-skill-adapters',f'HOME_DIR={home}',
            f'RUNTIME_SKILLS_DIR={runtime}', 'SKILL_ADAPTERS=opencode',
        ],text=True,capture_output=True,check=False)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertTrue((home/'.opencode/skills').is_symlink())
        self.assertEqual((home/'.claude/skills/sentinel').read_text(),'.claude/skills')
        self.assertEqual((home/'.skillport/skills/sentinel').read_text(),'.skillport/skills')

    def test_command_link_target_selection_does_not_create_skipped_profiles(self):
        makefile=Path(__file__).resolve().parents[1]/'_mk/sync-agents.mk'
        (self.repo/'agent-commands').mkdir()
        (self.repo/'agent-commands/example.md').write_text('---\ndescription: test\n---\nbody\n')
        result=mod.subprocess.run([
            'make','--no-print-directory','-f',str(makefile),'link-agent-commands',
            f'REPO_ROOT={self.repo}','AGENT_TARGETS=codex',
        ],text=True,capture_output=True,check=False)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertTrue((self.repo/'codex/skills/example.md').is_file())
        for relative in ('opencode/commands','claude/commands','gemini/commands',
                         'ide/cursor/commands/agent','.cursor/rules'):
            self.assertFalse((self.repo/relative).exists(),relative)

    def test_unconfigured_claude_does_not_create_skill_adapter(self):
        adapter_makefile=Path(__file__).resolve().parents[1]/'_mk/skills-adapters.mk'
        runtime=self.repo/'.agents/skills'
        runtime.mkdir(parents=True)
        result=mod.subprocess.run([
            'make','--no-print-directory','-f',str(adapter_makefile),
            'setup-skill-adapters',f'HOME_DIR={self.home}',
            f'RUNTIME_SKILLS_DIR={runtime}', 'SKILL_ADAPTERS=opencode',
        ],text=True,capture_output=True,check=False)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertFalse((self.home/'.claude').exists())
        self.assertFalse((self.home/'.skillport').exists())

    def test_host_v2_plan_includes_models_and_apm(self):
        conf=self.home/'.config/opencode-v2/opencode/opencode.json'
        conf.parent.mkdir(parents=True)
        conf.write_text('{}')
        steps,_=mod.build_steps(mod.source_targets(),self.home)
        names=[x.name for x in steps]
        self.assertIn('Host V2: sync model and providers',names)
        self.assertIn('Host V2: sync APM/MCP/skills',names)

    def test_non_activated_targets_are_not_installed(self):
        (self.home/'.claude').mkdir()
        (self.home/'.gemini').mkdir()
        (self.home/'.gemini/antigravity-cli').mkdir()
        steps, skipped=mod.build_steps(mod.source_targets(),self.home)
        names=[x.name for x in steps]
        self.assertTrue(any('Claude' in name for name in names))
        self.assertTrue(any('Antigravity' in name for name in names))
        self.assertFalse(any('Gemini' in name for name in names))
        self.assertIn('Gemini CLI', skipped)

    def test_explicit_target_addition_activates_only_existing(self):
        self.write_manifest(['opencode','codex','claude','gemini','antigravity'])
        (self.home/'.claude').mkdir()
        (self.home/'.gemini/antigravity-cli').mkdir(parents=True)
        steps, skipped=mod.build_steps(mod.source_targets(),self.home)
        names=[x.name for x in steps]
        self.assertTrue(any('Claude Code' in x for x in names))
        self.assertTrue(any('Gemini CLI' in x for x in names))
        self.assertTrue(any('Antigravity' in x for x in names))
        self.assertNotIn('Claude Code',skipped)

    def test_rejects_unexpected_new_target(self):
        self.write_manifest(['opencode','made-up-provider'])
        with self.assertRaisesRegex(mod.SyncStopped,'unsupported target'):
            mod.source_targets()

    def test_rejects_duplicate_targets(self):
        self.write_manifest(['opencode','opencode'])
        with self.assertRaisesRegex(mod.SyncStopped,'unique'):
            mod.source_targets()

    def test_rejects_symlinked_manifest(self):
        original=self.repo/'apm.yml'
        moved=self.repo/'elsewhere.yml'
        original.rename(moved)
        original.symlink_to(moved)
        with self.assertRaisesRegex(mod.SyncStopped,'unsafe'):
            mod.source_targets()

    def test_lock_pass_fds_preserves_empty_or_single_descriptor_contract(self):
        with mock.patch.dict(mod.os.environ, {}, clear=True):
            self.assertEqual(mod._lock_pass_fds(), ())

        descriptor = mod.os.open(self.repo / 'Makefile', mod.os.O_RDONLY)
        self.addCleanup(mod.os.close, descriptor)
        with mock.patch.dict(
                mod.os.environ, {'DOTFILES_V3_LOCK_FD': str(descriptor)},
                clear=True):
            self.assertEqual(mod._lock_pass_fds(), (descriptor,))

    def test_lock_pass_fds_rejects_invalid_descriptor(self):
        with mock.patch.dict(
                mod.os.environ, {'DOTFILES_V3_LOCK_FD': '999999'},
                clear=True):
            with self.assertRaisesRegex(
                    mod.SyncStopped, 'invalid inherited apply-lock descriptor'):
                mod._lock_pass_fds()

    def test_check_no_commands_execute(self):
        env={'HOME':str(self.home)}
        with mock.patch.object(mod,'protect_tracked_generated') as guard, \
             mock.patch.object(mod.shutil,'which',return_value='/usr/bin/mock'), \
             mock.patch.object(mod.subprocess,'run') as run, \
             mock.patch.dict(mod.os.environ,env),contextlib.redirect_stdout(io.StringIO()) as out:
            result=mod.main(['--check'])
        self.assertEqual(result,0)
        run.assert_not_called()
        guard.assert_called_once()
        self.assertIn('CHECK_PASS:',out.getvalue())

    def test_apply_stops_at_first_failure_and_reports_partial(self):
        env={'HOME':str(self.home)}
        executed=[]
        def runner(command,**kw):
            executed.append(tuple(command))
            class Result:
                returncode=12 if len(executed)==3 else 0
            return Result()
        with mock.patch.object(mod,'protect_tracked_generated'), \
             mock.patch.object(mod.shutil,'which',return_value='/usr/bin/mock'), \
             mock.patch.object(mod.subprocess,'run',side_effect=runner), \
             mock.patch.dict(mod.os.environ,env), \
             contextlib.redirect_stderr(io.StringIO()) as err,contextlib.redirect_stdout(io.StringIO()):
            result=mod.main(['--apply'])
        self.assertEqual(result,1)
        self.assertEqual(len(executed),3)
        self.assertIn('PARTIAL: 2 completed',err.getvalue())

    def test_apply_does_not_fetch_git_or_upgrade_binaries(self):
        steps,_=mod.build_steps(mod.source_targets(),self.home)
        for s in steps:
            self.assertNotIn(s.command[0],('git','curl','npm','docker','sudo'))
            self.assertNotIn('upgrade',' '.join(s.command))
            self.assertNotIn('uninstall',' '.join(s.command))

    def test_sandbox_is_never_modified(self):
        self.write_manifest(['opencode','codex'])
        steps,skipped=mod.build_steps(mod.source_targets(),self.home)
        self.assertIn('OC2 Sandbox live runtime',skipped)
        self.assertFalse(any('sandbox/' in ' '.join(x.command) or 'sbx' in ' '.join(x.command) for x in steps))

    def test_model_and_mcp_scripts_checked_before_host_writes(self):
        conf=self.home/'.config/opencode-v2/opencode/opencode.json'
        conf.parent.mkdir(parents=True)
        conf.write_text('{}')
        for name in ('sync_models.py','sync_apm.py'):
            path=self.repo/'host/opencode2'/name
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text('')
        executed=[]
        def fake_run(command,**kwargs):
            executed.append(tuple(command))
            class Result:
                returncode=0
                stderr=''
                stdout=''
            return Result()
        with mock.patch.object(mod,'protect_tracked_generated'), \
             mock.patch.object(mod.shutil,'which',return_value='/usr/bin/mock'), \
             mock.patch.object(mod.subprocess,'run',side_effect=fake_run):
            mod.preflight(mod.source_targets(),mod.build_steps(mod.source_targets(),self.home)[0],self.home,'apm')
        self.assertEqual(len(executed),2)
        self.assertTrue(all(x[-1]=='--check' for x in executed))

    def test_host_v2_preflight_failure_stops_before_any_environment_apply(self):
        conf=self.home/'.config/opencode-v2/opencode/opencode.json'
        conf.parent.mkdir(parents=True)
        conf.write_text('{}')
        host_dir=self.repo/'host/opencode2'
        host_dir.mkdir(parents=True)
        for name in ('sync_models.py','sync_apm.py'):
            (host_dir/name).write_text('')
        executed=[]
        def reject_host_check(command, **kwargs):
            executed.append(tuple(command))
            class Result:
                returncode=1
                stderr='unmanaged Host V2 state'
                stdout=''
            return Result()
        with mock.patch.object(mod,'protect_tracked_generated'), \
             mock.patch.object(mod.shutil,'which',return_value='/usr/bin/mock'), \
             mock.patch.object(mod.subprocess,'run',side_effect=reject_host_check), \
             mock.patch.dict(mod.os.environ,{'HOME':str(self.home)}), \
             contextlib.redirect_stderr(io.StringIO()), \
             contextlib.redirect_stdout(io.StringIO()):
            result=mod.main(['--apply'])
        self.assertEqual(result,1)
        self.assertEqual(len(executed),1)
        self.assertEqual(executed[0][-1],'--check')

if __name__=='__main__':
    unittest.main()
