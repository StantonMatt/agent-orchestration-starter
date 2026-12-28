"""Every review uses the skill's fixed model and effort, whichever host starts it."""
from contextlib import redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('model_helper', Path(__file__).resolve().parents[1] / 'scripts/run_review_pass.py')
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)
helper.OPENAI_PAUSED = Path('/nonexistent')  # Not this machine's own switch.


def config_overrides(command):
    return [command[i+1] for i, arg in enumerate(command) if arg == '-c']


class ReviewModelTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        config = self.home / 'projects.conf'
        config.write_text('# no priority projects\n')
        self.enterContext(patch.object(helper, 'available_gib', return_value=20.0))
        self.enterContext(patch.object(time, 'time', return_value=1000.0))
        environment = patch.dict(os.environ, {
            'CODEX_HOME': str(self.home), 'CODEX_THREAD_ID': 'selected-task',
            'AGENT_SLOTS_DIR': str(self.home / 'slots'),
            'AGENT_PRIORITY_CONFIG': str(config),
            'AGENT_SLOTS_MAX': '10',
            'AGENT_MIN_FREE_GIB': '6',
            'AGENT_START_STAGGER_SECONDS': '0',
        })
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop('SOL_SERVICE_TIER', None)
        os.environ.pop('CODEX_SERVICE_TIER', None)

    def test_opus_default_has_only_read_tools_and_requires_a_current_result(self):
        command = helper.opus_command(self.home)
        for option, value in (('--tools', 'Read,Glob,Grep'), ('--model', 'claude-opus-5-6'),
                              ('--effort', 'high'), ('--permission-mode', 'dontAsk')):
            self.assertEqual(command[command.index(option)+1], value)
        self.assertIn('--strict-mcp-config', command)
        self.assertIn('--no-session-persistence', command)
        events = self.home / 'events.jsonl'
        result = dict(type='result', subtype='success', is_error=False,
                      result='VERDICT: APPROVE', modelUsage={'claude-opus-5-6': {}})
        for override in ({'is_error': True}, {'modelUsage': {'other': {}}}, {'type': 'assistant'}, {}):
            with self.subTest(override=override):
                events.write_text(json.dumps({**result, **override}) + '\n')
                self.assertEqual(helper.opus_result(events), '' if override else result['result'])

    def test_command_pins_model_effort_and_read_only_sandbox(self):
        command = helper.build_review_command(self.home/'review.md')
        self.assertEqual(command[command.index('--model')+1], 'gpt-6.3-astra')
        self.assertEqual(config_overrides(command), [
            'sandbox_mode="read-only"', 'review_model="gpt-6.3-astra"', 'model_reasoning_effort="high"',
            'developer_instructions=' + helper.toml_basic_string(helper.REVIEW_DEVELOPER_INSTRUCTIONS),
            'service_tier="default"'])
        self.assertIn('--ephemeral', command)
        self.assertIn('--uncommitted', command)
        self.assertIn('model_reasoning_effort="xhigh"',
                      config_overrides(helper.build_review_command(self.home/'review.md', effort='xhigh')))
        opus = helper.opus_command(self.home, effort='xhigh')
        self.assertEqual(opus[opus.index('--effort')+1], 'xhigh')

    def test_command_delivers_round_policy_with_valid_toml(self):
        instructions = helper.REVIEW_DEVELOPER_INSTRUCTIONS
        for required in ('smallest change', 'blocker =', 'should =', 'nit =',
                         'Security or data-loss', 'VERDICT: APPROVE', 'VERDICT: CHANGES',
                         'S<n> [blocker|should|nit]', 'no implementation history'):
            self.assertIn(required, instructions)
        context = instructions + '\nRead /scratch/review/context.md before reviewing.\nQuoted: "scope"'
        command = helper.build_review_command(self.home/'review.md', developer_instructions=context)
        overrides = [value for value in config_overrides(command)
                     if value.startswith('developer_instructions=')]
        self.assertEqual(len(overrides), 1)
        self.assertEqual(tomllib.loads(overrides[0])['developer_instructions'], context)
        self.assertIn('--uncommitted', command)
        self.assertEqual(command[-2:], ['-c', 'service_tier="default"'])

    def run_pass(self, *extra):
        repo = self.home/'repo'
        repo.mkdir()
        subprocess.run(['git','init','-q',str(repo)], check=True)
        (repo/'sample.py').write_text('value = 1\n')
        launches = []
        def reviewer(command, repo, events_path, env, stream, keep_processes=False, stall_minutes=20):
            launches.append((command, env))
            Path(command[command.index('--output-last-message')+1]).write_text('No actionable findings.')
            return subprocess.CompletedProcess(command, 0, stderr='')
        argv = ['helper','--codex-only','--repo',str(repo),'--output-dir',str(self.home/'output'),
                '--no-temp-codex-home-retry', *extra]
        stdout = io.StringIO()
        with patch.object(sys,'argv',argv), patch.object(helper,'run_review',side_effect=reviewer), redirect_stdout(stdout):
            self.assertEqual(helper.main(), 0)
        return json.loads(stdout.getvalue()), launches[0]

    def test_codex_task_pass_uses_fixed_settings_not_task_settings(self):
        # A Codex task running another model still gets the fixed reviewer.
        (self.home/'config.toml').write_text('model = "task-model"\nmodel_reasoning_effort = "max"\n')
        result, (command, env) = self.run_pass()
        self.assertEqual((result['model'], result['reasoning_effort']), ('gpt-6.3-astra', 'high'))
        self.assertEqual(command[command.index('--model')+1], 'gpt-6.3-astra')
        self.assertIn('model_reasoning_effort="high"', command)
        self.assertIn('service_tier="default"', command)
        self.assertEqual((result['requested_service_tier'], result['fast_fallback']), ('default', False))
        self.assertNotIn('service_tier', result)
        self.assertEqual(env['CODEX_THREAD_ID'], 'selected-task')

    def test_paused_openai_refuses_astra_before_the_review_starts(self):
        stderr = io.StringIO()
        with patch.object(helper, 'OPENAI_PAUSED', self.home), patch.object(helper, 'run_review') as review, \
                patch.object(helper, 'collect_change_stats', return_value=dict(total=1)), \
                patch.object(helper, 'build_scope_warnings', return_value=[]), \
                patch.object(helper, 'repository_root', return_value=self.home), \
                patch.object(sys, 'argv', ['helper', '--astra']), patch('sys.stderr', stderr):
            self.assertEqual(helper.main(), 2)
        review.assert_not_called()
        self.assertIn('without --astra', stderr.getvalue())

    def test_cross_host_pass_uses_fixed_settings_and_drops_parent_task_id(self):
        config = 'model = "configured-model"\nreview_model = "configured-reviewer"\n'
        (self.home/'config.toml').write_text(config)
        result, (command, env) = self.run_pass('--use-cli-config')
        self.assertEqual((result['model'], result['reasoning_effort']), ('gpt-6.3-astra', 'high'))
        self.assertIn('review_model="gpt-6.3-astra"', command)
        self.assertNotIn('CODEX_THREAD_ID', env)
        self.assertEqual(env['CODEX_HOME'], str(self.home))
        self.assertEqual(os.environ['CODEX_THREAD_ID'], 'selected-task')
        self.assertEqual((self.home/'config.toml').read_text(), config)

    def test_explicit_fast_tier_override(self):
        os.environ['CODEX_SERVICE_TIER'] = 'fast'
        result, (command, _) = self.run_pass()
        self.assertIn('service_tier="fast"', command)
        self.assertEqual((result['requested_service_tier'], result['fast_fallback']), ('fast', False))


if __name__=='__main__':
    unittest.main()
