import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import tomllib
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import fake_systemd

spec = importlib.util.spec_from_file_location('integrity_helper', Path(__file__).resolve().parents[1] / 'scripts/run_review_pass.py')
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)
h.OPENAI_PAUSED = Path('/nonexistent')  # Not this machine's own switch.


FAKE_CODEX = textwrap.dedent('''\
    #!/usr/bin/env python3
    import fcntl, json, os, sys
    from pathlib import Path
    with open(os.path.join(os.environ["AGENT_SLOTS_DIR"], "slot-0.lock"), "a") as slot:
        try:
            fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
            slot_held = False
        except BlockingIOError:
            slot_held = True
    with open(os.environ["FAKE_HISTORY"], "a") as history:
        history.write(json.dumps({"argv": sys.argv[1:], "slot_held": slot_held,
                                  "home": os.environ["CODEX_HOME"]}) + "\\n")
    mode = os.environ["FAKE_MODE"]
    report = Path(sys.argv[sys.argv.index("--output-last-message") + 1])
    def emit(event): print(json.dumps(event), flush=True)
    emit({"type": "thread.started", "thread_id": "t"})
    if mode.startswith("reject_fast") and 'service_tier="fast"' in sys.argv:
        report.write_text(" ")
        emit({"type": "error", "message": "fast tier refused"})
        sys.exit(1)
    if mode == "non_object_event":
        emit(json.loads(os.environ["FAKE_EVENT"]))
        sys.exit(1)
    if mode == "unavailable":
        sys.exit(1)
    if mode == "timeout":
        sys.exit(124)
    if mode == "failed_with_report":
        report.write_text("CLEAN_REVIEW: incomplete attempt")
        sys.exit(1)
    if mode == "failed_after_work":
        emit({"type": "item.started", "item": {"type": os.environ["FAKE_ITEM_TYPE"]}})
        sys.exit(1)
    if mode == "reject_fast_mutate":
        Path("context.py").write_text("enabled = True\\n")
    emit({"type": "item.completed", "item": {"type": "agent_message", "text": "done"}})
    if mode != "reject_fast_missing_report":
        report.write_text("CLEAN_REVIEW: no findings")
''')


def start_fake_codex(scope, **kwargs):
    return fake_systemd.start(scope, **kwargs)


class PassIntegrityTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        scope_start = patch.object(h.MemoryScope, 'start', start_fake_codex)
        scope_start.start()
        self.addCleanup(scope_start.stop)
        self.enterContext(patch.object(h, 'kill_scope', side_effect=fake_systemd.kill))
        self.base = Path(directory.name)
        self.repo = self.base/'repo'
        self.repo.mkdir()
        self.home = self.base/'home'
        self.home.mkdir()
        bin_dir = self.base/'bin'
        bin_dir.mkdir()
        fake = bin_dir/'codex'
        fake.write_text(FAKE_CODEX)
        fake.chmod(0o755)
        self.history = self.base/'history.jsonl'
        config = self.base / 'projects.conf'
        config.write_text('# no priority projects\n')
        self.enterContext(patch.object(h, 'available_gib', return_value=20.0))
        self.enterContext(patch.object(time, 'time', return_value=1000.0))
        environment = patch.dict(os.environ, {'CODEX_HOME':str(self.home),
            'PATH':str(bin_dir)+os.pathsep+os.environ['PATH'], 'FAKE_HISTORY':str(self.history),
            'FAKE_MODE':'completed', 'AGENT_SLOTS_DIR':str(self.base/'slots'),
            'AGENT_PRIORITY_CONFIG': str(config), 'AGENT_SLOTS_MAX': '10',
            'AGENT_MIN_FREE_GIB':'6', 'AGENT_START_STAGGER_SECONDS':'0'})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop('CODEX_THREAD_ID', None)
        os.environ['CODEX_SERVICE_TIER'] = 'fast'
        self.git('init','-q')
        self.git('config','user.name','Test')
        self.git('config','user.email','test@example.invalid')
        (self.repo/'component').mkdir()
        (self.repo/'component'/'app.py').write_text('value = 1\n')
        (self.repo/'context.py').write_text('enabled = False\n')
        self.git('add','.')
        self.git('commit','-qm','baseline')
        (self.repo/'component'/'app.py').write_text('value = 2\n')

    def git(self,*args):
        return subprocess.run(['git',*args],cwd=self.repo,check=True,capture_output=True,text=True)

    def invoke(self, runner=None, extra=(), retry=False):
        argv=['helper','--codex-only','--repo',str(self.repo),'--output-dir',str(self.base/'outputs')]
        if not retry:
            argv.append('--no-temp-codex-home-retry')
        argv.extend(extra)
        stdout,stderr=io.StringIO(),io.StringIO()
        def run(*args):
            completed = runner(*args) if runner else None
            if completed is not None and not hasattr(completed, 'scope_cleanup'):
                completed.scope_cleanup = {'cleanup_guaranteed': True}
            return completed
        with patch.object(sys,'argv',argv), patch.object(h,'run_review',side_effect=run) as run_mock, contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code=h.main()
        return code,json.loads(stdout.getvalue()) if stdout.getvalue() else None,stderr.getvalue(),run_mock

    @staticmethod
    def clean_runner(command,*args):
        Path(command[command.index('--output-last-message')+1]).write_text('CLEAN_REVIEW: no findings')
        return subprocess.CompletedProcess(command,0,stderr='')

    def test_keep_processes_is_forwarded_and_reported(self):
        def runner(command, *args):
            self.assertIs(args[-2], True)
            self.assertEqual(args[-1], 20)
            completed = self.clean_runner(command)
            completed.scope_cleanup = {
                'leftover_processes': [{'pid': 100, 'command': 'tsc', 'unit': 'codex-reviewer-own.scope'}],
                'leftover_processes_remaining': [{'pid': 100, 'command': 'tsc', 'unit': 'codex-reviewer-own.scope'}]}
            return completed
        code, result, _, _ = self.invoke(runner, extra=['--keep-processes'])
        self.assertEqual(code, 0)
        self.assertTrue(result['keep_processes'])
        self.assertEqual(result['leftover_processes_remaining'], result['leftover_processes'])

    def test_non_object_events_produce_result_and_suppress_fallback(self):
        for event in ('[]', 'null', '42', '"text"'):
            for stream in ((), ('--stream',)):
                with self.subTest(event=event, stream=stream), patch.dict(os.environ, {'FAKE_MODE': 'non_object_event', 'FAKE_EVENT': event}):
                    code, result, _, run = self.invoke(h.run_review, extra=stream)
                    self.assertEqual(code, 1)
                    self.assertIsNotNone(result)
                    self.assertFalse(result['fast_fallback'])
                    run.assert_called_once()
                    self.assertIsNone(h.render_event_progress(event))
                    self.assertTrue(h.review_attempt_has_output(Path(result['review_path']), Path(result['events_path'])))





    def test_unverified_cleanup_prevents_both_retry_types(self):
        for stderr in ('fast tier refused', '.codex: permission denied'):
            with self.subTest(stderr=stderr):
                def runner(command, *args):
                    completed = subprocess.CompletedProcess(command, 1, stderr=stderr)
                    completed.scope_cleanup = {'cleanup_guaranteed': False}
                    return completed
                with patch.object(h, 'codex_home_can_create_sessions', return_value=True):
                    code, result, _, run = self.invoke(runner, retry=True)
                self.assertEqual(code, 1)
                run.assert_called_once()
                self.assertFalse(result['fast_fallback'])
                self.assertFalse(result['retried_with_temp_codex_home'])

    def test_temp_home_construction_failure_is_cleaned_up_before_launch_and_on_retry(self):
        (self.home / 'auth.json').write_text('credentials')
        (self.home / 'config.toml').write_text('required')
        original_copy = h.shutil.copy2
        iterdir = Path.iterdir
        def children(path):
            if path == self.home:
                return iter([path / 'auth.json', path / 'config.toml'])
            return iterdir(path)
        def copy(source, target):
            if source.name == 'config.toml':
                Path(target).write_text('partial')
                raise PermissionError('cannot copy required config')
            return original_copy(source, target)
        for can_create in (False, True):
            for persist in (False, True):
                with self.subTest(can_create=can_create, persist=persist), \
                        patch.object(h, 'codex_home_can_create_sessions', return_value=can_create), \
                        patch.object(Path, 'iterdir', children), \
                        patch.object(h.shutil, 'copy2', side_effect=copy):
                    runner = lambda command, *args: subprocess.CompletedProcess(
                        command, 1, stderr='.codex: permission denied')
                    code, _, _, launch = self.invoke(runner, retry=True,
                        extra=['--persist-session'] if persist else [])
                self.assertEqual(code, 2)
                self.assertEqual(launch.call_count, int(can_create))
                self.assertEqual(list((self.base / 'outputs').glob('*/codex-home-*')), [])
                self.assertEqual((self.home / 'auth.json').read_text(), 'credentials')

    def test_subdirectory_inspection_covers_root_untracked_files(self):
        untracked=self.repo/'outside-component.py'
        untracked.write_text('one\n')
        subdir=self.repo/'component'
        before=h.worktree_fingerprint(subdir)
        self.assertEqual(before,h.worktree_fingerprint(self.repo))
        untracked.write_text('two\nthree\n')
        self.assertNotEqual(before,h.worktree_fingerprint(subdir))
        self.assertEqual(h.collect_change_stats(subdir),h.collect_change_stats(self.repo))
        self.assertEqual(h.collect_change_stats(subdir)['untracked'],2)

    def test_committed_context_change_invalidates_unchanged_diff(self):
        before=h.worktree_fingerprint(self.repo)
        original_diff=self.git('diff').stdout
        (self.repo/'context.py').write_text('enabled = True\n')
        self.git('add','context.py')
        self.git('commit','-qm','context changed')
        self.assertEqual(original_diff,self.git('diff').stdout)
        self.assertNotEqual(before,h.worktree_fingerprint(self.repo))

    def test_fingerprint_accepts_complete_autocrlf_diff_and_tracks_changes(self):
        self.git('config', 'core.autocrlf', 'true')
        completed = self.git('diff', '--no-ext-diff', '--no-textconv', '--binary', '--no-color')
        self.assertIn('will be replaced by CRLF', completed.stderr)
        first = h.worktree_fingerprint(self.repo)
        (self.repo / 'component' / 'app.py').write_text('value = 3\n')
        self.assertNotEqual(first, h.worktree_fingerprint(self.repo))

    def test_git_warning_policy_accepts_conversion_but_rejects_read_failures(self):
        harmless = "warning: in the working copy of 'file.py', LF will be replaced by CRLF the next time Git touches it"
        self.assertFalse(h.git_input_incomplete(harmless))
        self.assertFalse(h.git_input_incomplete("warning: CRLF will be replaced by LF in file.py."))
        for warning in ('could not open directory', 'Permission denied', 'unable to read input',
                        'could not read input', 'input unreadable', 'error: read failed', 'fatal: bad input'):
            with self.subTest(warning=warning):
                self.assertTrue(h.git_input_incomplete(harmless + '\nwarning: ' + warning))

    def test_fingerprint_supports_unborn_repository(self):
        unborn=self.base/'unborn'
        unborn.mkdir()
        subprocess.run(['git','init','-q',str(unborn)],check=True)
        self.assertEqual(len(h.worktree_fingerprint(unborn)),64)

    def test_reused_parent_cannot_supply_old_review_output(self):
        first=self.invoke(self.clean_runner)
        self.assertEqual(first[0],0)
        self.assertTrue(first[1]['clean'])
        second=self.invoke(lambda command,*args:subprocess.CompletedProcess(command,0,stderr=''))
        self.assertEqual(second[0],4)
        self.assertFalse(second[1]['clean'])
        self.assertEqual(second[1]['verdict_reason'],'missing_current_review_output')
        self.assertNotEqual(first[1]['review_path'],second[1]['review_path'])
        self.assertTrue(Path(first[1]['review_path']).is_file())

    def test_retry_cannot_reuse_failed_attempt_final_message(self):
        attempts=[]
        def runner(command,*args):
            attempts.append(command)
            if len(attempts)==1:
                self.clean_runner(command)
                return subprocess.CompletedProcess(command,1,stderr='.codex: permission denied')
            return subprocess.CompletedProcess(command,0,stderr='')
        with patch.object(h,'codex_home_can_create_sessions',return_value=True):
            result=self.invoke(runner,retry=True)
        self.assertEqual(len(attempts),2)
        self.assertEqual(result[0],4)
        self.assertFalse(result[1]['clean'])
        self.assertTrue(result[1]['retried_with_temp_codex_home'])

    def test_temp_codex_home_and_copied_credentials_are_removed(self):
        (self.home/'auth.json').write_text('{"secret": true}')
        homes=[]
        def runner(command,repo,events_path,env,stream,keep_processes=False,stall_minutes=20):
            homes.append(Path(env['CODEX_HOME']))
            self.assertTrue((homes[-1]/'auth.json').is_file())
            return self.clean_runner(command)
        with patch.object(h,'codex_home_can_create_sessions',return_value=False):
            result=self.invoke(runner,retry=True)
        self.assertEqual(result[0],0)
        self.assertTrue(result[1]['temp_codex_home_removed'])
        self.assertNotEqual(homes[0],self.home)
        self.assertFalse(homes[0].exists())
        self.assertTrue((self.home/'auth.json').is_file())

    def test_persisted_session_keeps_temp_home_but_drops_credentials(self):
        (self.home/'auth.json').write_text('{"secret": true}')
        homes=[]
        def runner(command,repo,events_path,env,stream,keep_processes=False,stall_minutes=20):
            homes.append(Path(env['CODEX_HOME']))
            return self.clean_runner(command)
        with patch.object(h,'codex_home_can_create_sessions',return_value=False):
            result=self.invoke(runner,extra=['--persist-session'],retry=True)
        self.assertEqual(result[0],0)
        self.assertTrue(homes[0].is_dir())
        self.assertFalse((homes[0]/'auth.json').exists())

    def test_temp_codex_home_is_removed_when_reviewer_launch_fails(self):
        (self.home/'auth.json').write_text('{"secret": true}')
        homes=[]
        def runner(command,repo,events_path,env,stream,keep_processes=False,stall_minutes=20):
            homes.append(Path(env['CODEX_HOME']))
            raise FileNotFoundError('codex unavailable')
        with patch.object(h,'codex_home_can_create_sessions',return_value=False):
            result=self.invoke(runner,retry=True)
        self.assertEqual(result[0],2)
        self.assertFalse(homes[0].exists())

    def test_review_waits_for_an_agent_slot_before_its_snapshot(self):
        with patch.dict(os.environ, {'AGENT_SLOTS_MAX': '1'}):
            acquire_slot = h.acquire_agent_slot
            held = acquire_slot()
            self.addCleanup(held.close)
            clock = [100.0]
            fingerprint = h.worktree_fingerprint
            def acquire(**kwargs):
                notify = kwargs['on_wait']
                def wait(reason):
                    notify(reason)
                    # Queue-time changes must be included in the eventual snapshot.
                    (self.repo / 'context.py').write_text('enabled = True\n')
                    clock[0] += 2
                    held.close()
                return acquire_slot(project=kwargs['project'], on_wait=wait, poll_seconds=0)
            timer = SimpleNamespace(**vars(time))
            timer.monotonic = lambda: clock[0]
            with patch.object(h, 'acquire_agent_slot', side_effect=acquire) as queued, \
                    patch.object(h, 'time', timer), \
                    patch.object(h, 'worktree_fingerprint', wraps=fingerprint) as snapshot:
                result = self.invoke(self.clean_runner)
            queued.assert_called_once()
            self.assertEqual(queued.call_args.kwargs['project'], self.repo.resolve())
            self.assertEqual(snapshot.call_count, 2)
        self.assertEqual(result[0], 0)
        self.assertEqual(result[1]['queued_seconds'], 2)
        self.assertFalse(result[1]['snapshot_changed'])
        self.assertIn('normal agent: capacity gate', result[2])
        self.assertIn('waiting for a free slot', result[2])

    def test_mutation_during_review_invalidates_clean_output(self):
        def runner(command,*args):
            (self.repo/'context.py').write_text('enabled = True\n')
            return self.clean_runner(command)
        result=self.invoke(runner)
        self.assertEqual(result[0],3)
        self.assertFalse(result[1]['clean'])
        self.assertTrue(result[1]['snapshot_changed'])

    def test_output_inside_repository_is_rejected_before_creation(self):
        result=self.invoke(self.clean_runner,extra=['--output-dir',str(self.repo/'reviews')])
        self.assertEqual(result[0],2)
        self.assertIn('outside the repository',result[2])
        result[3].assert_not_called()
        self.assertFalse((self.repo/'reviews').exists())

    def test_inspection_needs_no_runtime_or_task_metadata(self):
        os.environ['CODEX_THREAD_ID']='unreadable-task'
        for flag in ('--estimate-only','--snapshot-only'):
            with self.subTest(flag=flag), patch.object(h,'build_review_command',side_effect=AssertionError('reviewer prepared')):
                result=self.invoke(extra=[flag])
                self.assertEqual(result[0],0)
                self.assertEqual(result[1]['repo'],str(self.repo))
                result[3].assert_not_called()

    def test_configuration_and_rules_are_preserved_without_grants(self):
        original=('sandbox_mode = "workspace-write"\napproval_policy = "never"\n'
                  'model_provider = "custom"\n[sandbox_workspace_write]\nnetwork_access = false\n'
                  '[model_providers.custom]\nbase_url = "https://example.invalid"\n'
                  '[projects."'+str(self.repo)+'"]\ntrust_level = "untrusted"\n')
        (self.home/'config.toml').write_text(original)
        (self.home/'requirements.toml').write_text('allowed_approval_policies = ["never"]\n')
        (self.home/'rules').mkdir()
        (self.home/'rules'/'restricted.rules').write_text('restriction\n')
        target=h.copy_codex_home_for_retry(self.base)
        self.assertEqual((target/'config.toml').read_text(),original)
        config=tomllib.loads((target/'config.toml').read_text())
        self.assertFalse(config['sandbox_workspace_write']['network_access'])
        self.assertEqual(config['projects'][str(self.repo)]['trust_level'],'untrusted')
        self.assertEqual(config['model_providers']['custom']['base_url'],'https://example.invalid')
        self.assertEqual((target/'requirements.toml').read_text(),(self.home/'requirements.toml').read_text())
        self.assertEqual((target/'rules'/'restricted.rules').read_text(),'restriction\n')

    def test_unreadable_required_configuration_stops_fallback(self):
        (self.home/'config.toml').write_text('sandbox_mode = "read-only"\n')
        with patch.object(h.shutil,'copy2',side_effect=PermissionError('cannot read config')):
            with self.assertRaises(PermissionError):
                h.copy_codex_home_for_retry(self.base)

    def test_relative_rule_symlinks_keep_their_contents_after_relocation(self):
        (self.home/'rules').mkdir()
        (self.home/'rule-content').write_text('restriction\n')
        (self.home/'rules'/'linked.rules').symlink_to('../rule-content')
        target=h.copy_codex_home_for_retry(self.base)
        self.assertEqual((target/'rules'/'linked.rules').read_text(),'restriction\n')

    def test_launch_failure_returns_diagnostics_and_cannot_be_clean(self):
        result=self.invoke(lambda *args: (_ for _ in ()).throw(FileNotFoundError('codex unavailable')))
        self.assertEqual(result[0],2)
        self.assertFalse(result[1]['clean'])
        self.assertEqual(result[1]['verdict_reason'],'reviewer_failed')
        self.assertIn('codex unavailable',result[1]['stderr'])
        self.assertIn('events_path',result[1])

    def test_formatted_findings_override_clean_phrase(self):
        for finding in ('- [P1] Enforce authorization', '1. **[P1]** Enforce authorization',
                        '### [P2] Fix the retry', 'The endpoint deletes another tenant\'s data.\n::code-comment{title="Bug"}'):
            with self.subTest(finding=finding):
                clean,reason=h.classify_review_text('No actionable issues in the UI.\n'+finding)
                self.assertFalse(clean)
                self.assertTrue(reason.startswith('finding_signal_'))

    def attempts(self):
        return [json.loads(line) for line in self.history.read_text().splitlines()]

    def test_fake_reviewer_honors_explicit_fast(self):
        result = self.invoke(h.run_review)
        self.assertEqual(result[0], 0)
        self.assertIn('service_tier="fast"', self.attempts()[0]['argv'])
        self.assertEqual((result[1]['requested_service_tier'], result[1]['fast_fallback']), ('fast', False))

    def test_default_tier_override_skips_fast_refusal(self):
        os.environ['CODEX_SERVICE_TIER'] = 'default'
        os.environ['FAKE_MODE'] = 'reject_fast'
        result = self.invoke(h.run_review)
        self.assertEqual(result[0], 0)
        self.assertEqual(len(self.attempts()), 1)
        self.assertIn('service_tier="default"', self.attempts()[0]['argv'])
        self.assertFalse(result[1]['fast_fallback'])

    def test_fast_refusal_retries_with_one_slot_and_fresh_output(self):
        os.environ['FAKE_MODE'] = 'reject_fast'
        with patch.object(h, 'acquire_agent_slot', wraps=h.acquire_agent_slot) as acquire, \
                patch.object(h, 'worktree_fingerprint', wraps=h.worktree_fingerprint) as fingerprint:
            result = self.invoke(h.run_review, extra=['--stream'])
        self.assertEqual(result[0], 0)
        acquire.assert_called_once()
        self.assertEqual(fingerprint.call_count, 2)
        attempts = self.attempts()
        self.assertEqual(len(attempts), 2)
        self.assertTrue(all(attempt['slot_held'] for attempt in attempts))
        self.assertIn('service_tier="fast"', attempts[0]['argv'])
        self.assertIn('service_tier="default"', attempts[1]['argv'])
        for attempt in attempts:
            overrides = [attempt['argv'][i+1] for i, arg in enumerate(attempt['argv'])
                         if arg == '-c' and attempt['argv'][i+1].startswith('developer_instructions=')]
            self.assertEqual(overrides, [
                'developer_instructions=' + h.toml_basic_string(h.REVIEW_DEVELOPER_INSTRUCTIONS + h.ASTRA_GRADING)])
        self.assertEqual((result[1]['requested_service_tier'], result[1]['fast_fallback']), ('default', True))
        self.assertNotIn('stderr', result[1])
        self.assertNotIn('fast tier refused', Path(result[1]['events_path']).read_text())
        self.assertIn('[tier] requested fast tier refused; retrying with requested normal tier', result[2])

    def test_fast_fallback_cannot_reuse_failed_attempt_final_message(self):
        os.environ['FAKE_MODE'] = 'reject_fast_missing_report'
        result = self.invoke(h.run_review)
        self.assertEqual(result[0], h.MISSING_REVIEW_RETURN_CODE)
        self.assertFalse(result[1]['clean'])
        self.assertFalse(Path(result[1]['review_path']).exists())
        self.assertTrue(result[1]['fast_fallback'])

    def test_failure_after_work_or_final_output_does_not_retry(self):
        for mode, item_type in [('failed_after_work', item) for item in
                ('agent_message', 'command_execution', 'file_change', 'reasoning', 'mcp_tool_call')
                ] + [('failed_with_report', '')]:
            with self.subTest(mode=mode, item_type=item_type):
                self.history.unlink(missing_ok=True)
                os.environ['FAKE_MODE'] = mode
                os.environ['FAKE_ITEM_TYPE'] = item_type
                result = self.invoke(h.run_review)
                self.assertEqual(result[0], 1)
                self.assertEqual(len(self.attempts()), 1)
                self.assertEqual((result[1]['requested_service_tier'], result[1]['fast_fallback']), ('fast', False))

    def test_timeout_does_not_retry(self):
        os.environ['FAKE_MODE'] = 'timeout'
        result = self.invoke(h.run_review)
        self.assertEqual(result[0], 124)
        self.assertEqual(len(self.attempts()), 1)
        self.assertFalse(result[1]['fast_fallback'])

    def test_default_tier_failure_is_not_retried_again(self):
        os.environ['FAKE_MODE'] = 'unavailable'
        result = self.invoke(h.run_review)
        self.assertEqual(result[0], 1)
        self.assertEqual(len(self.attempts()), 2)
        self.assertEqual((result[1]['requested_service_tier'], result[1]['fast_fallback']), ('default', True))

    def test_fingerprint_covers_fallback_verdict(self):
        os.environ['FAKE_MODE'] = 'reject_fast_mutate'
        result = self.invoke(h.run_review)
        self.assertEqual(result[0], h.WORKTREE_CHANGED_RETURN_CODE)
        self.assertTrue(result[1]['snapshot_changed'])
        self.assertTrue(result[1]['fast_fallback'])
        self.assertFalse(result[1]['clean'])

    def test_fast_fallback_composes_with_temp_home_retry(self):
        permission = '.codex: permission denied'
        for failures in ((permission, 'fast tier refused'), ('fast tier refused', permission)):
            with self.subTest(failures=failures):
                attempts = []
                def runner(command, repo, events_path, env, stream, keep_processes=False, stall_minutes=20):
                    attempts.append((command, env['CODEX_HOME']))
                    if len(attempts) <= len(failures):
                        return subprocess.CompletedProcess(command, 1, stderr=failures[len(attempts)-1])
                    return self.clean_runner(command)
                with patch.object(h, 'codex_home_can_create_sessions', return_value=True):
                    result = self.invoke(runner, retry=True)
                self.assertEqual(result[0], 0)
                self.assertEqual(len(attempts), 3)
                for command, _ in attempts:
                    overrides = [command[i+1] for i, arg in enumerate(command)
                                 if arg == '-c' and command[i+1].startswith('developer_instructions=')]
                    self.assertEqual(overrides, [
                        'developer_instructions=' + h.toml_basic_string(h.REVIEW_DEVELOPER_INSTRUCTIONS + h.ASTRA_GRADING)])
                self.assertTrue(result[1]['retried_with_temp_codex_home'])
                self.assertTrue(result[1]['fast_fallback'])
                self.assertEqual(result[1]['requested_service_tier'], 'default')
                self.assertIn('service_tier="fast"', attempts[0][0])
                self.assertIn('service_tier="default"', attempts[2][0])
                if failures[0] == permission:
                    self.assertEqual(attempts[1][1], attempts[2][1])
                    self.assertNotEqual(attempts[0][1], attempts[1][1])
                else:
                    self.assertEqual(attempts[0][1], attempts[1][1])
                    self.assertNotEqual(attempts[1][1], attempts[2][1])
                self.assertFalse(Path(attempts[2][1]).exists())

    def test_temp_home_retry_does_not_forget_prior_work(self):
        attempts = []
        def runner(command, repo, events_path, env, stream, keep_processes=False, stall_minutes=20):
            attempts.append(command)
            if len(attempts) == 1:
                events_path.write_text(json.dumps({'type':'item.started',
                    'item':{'type':'command_execution'}}) + '\n')
                return subprocess.CompletedProcess(command, 1, stderr='.codex: permission denied')
            return subprocess.CompletedProcess(command, 1, stderr='fast tier refused')
        with patch.object(h, 'codex_home_can_create_sessions', return_value=True):
            result = self.invoke(runner, retry=True)
        self.assertEqual(result[0], 1)
        self.assertEqual(len(attempts), 2)
        self.assertFalse(result[1]['fast_fallback'])


if __name__=='__main__':
    unittest.main()
