"""Persistent worker follow-ups and deletion use only fake Codex calls."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
import ctypes
import io
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import test_run_worker as fixtures

worker = fixtures.worker
THREAD = '11111111-1111-4111-8111-111111111111'
OTHER = '22222222-2222-4222-8222-222222222222'


def markers():
    return [json.loads(path.read_text())
            for path in (worker.thread_directory() / 'sol-threads').glob('*.json')]


def write_marker(thread_id, home, created_at):
    path = worker.thread_marker(thread_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'thread_id': thread_id, 'codex_home': home,
                                'created_at': created_at}))


class ResumeTest(unittest.TestCase):
    setUp = fixtures.WorkerTest.setUp
    fresh = fixtures.WorkerTest.invoke
    recorded = fixtures.WorkerTest.recorded
    attempts = fixtures.WorkerTest.attempts

    def invoke(self, *extra):
        argv = ['worker', '--output-dir', str(self.base / 'out'), *extra]
        stdout, self.stderr = io.StringIO(), io.StringIO()
        with patch.object(sys, 'argv', argv), redirect_stdout(stdout), redirect_stderr(self.stderr):
            code = worker.main()
        return code, json.loads(stdout.getvalue())

    def resume(self, previous, *extra):
        return self.invoke('--resume', previous['result_path'], '--brief', str(self.brief), *extra)

    def test_workers_persist_and_advisors_are_ephemeral(self):
        _, result = self.fresh()
        self.assertNotIn('--ephemeral', self.recorded()['argv'])
        self.assertEqual(result['thread_id'], THREAD)
        self.assertEqual(result['codex_home'], str(self.codex_home))
        self.assertEqual(result['codex_version'], 'codex-cli 0.161.0')
        self.assertEqual(result['attempts'], [{'thread_id': THREAD,
                                              'requested_service_tier': 'fast', 'returncode': 0}])
        self.assertFalse(result['read_only'])
        self.assertEqual(result['add_dirs'], [])
        self.assertIn('sandbox_workspace_write.network_access=false', self.recorded()['argv'])
        _, result = self.fresh('--advisor')
        self.assertIn('--ephemeral', self.recorded()['argv'])
        self.assertEqual(len(markers()), 1)
        self.assertEqual(markers()[0]['thread_id'], THREAD)
        code, failure = self.resume(result)
        self.assertEqual((code, failure['status']), (1, 'failed'))
        self.assertIn('advisors', failure['message'])

    def test_inheritance_options_before_resume_and_fresh_files(self):
        _, previous = self.fresh('--network', '--add-dir', '/extra')
        self.brief.write_text('Also fix the sibling path.')
        # Ambient settings must not replace the recorded tier or CODEX_HOME.
        os.environ.update(CODEX_SERVICE_TIER='default', CODEX_HOME=str(self.base))
        code, result = self.invoke('--resume', str(Path(previous['result_path']).parent),
                                   '--brief', str(self.brief), '--quiet', '--stall-minutes', '0')
        self.assertEqual((code, result['status']), (0, 'completed'))
        argv = self.recorded()['argv']
        self.assertEqual(argv[-3:], ['resume', THREAD, '-'])
        for option in ('--json', '--skip-git-repo-check', '-C', '-o', '-m', '-c', '-s', '--add-dir'):
            self.assertLess(argv.index(option), argv.index('resume'))
        self.assertIn('sandbox_workspace_write.network_access=true', argv)
        self.assertIn('service_tier="fast"', argv)
        self.assertNotIn('--ephemeral', argv)
        self.assertEqual(self.recorded()['codex_home'], previous['codex_home'])
        for key in ('cwd', 'read_only', 'network', 'add_dirs', 'model', 'reasoning_effort', 'codex_home'):
            self.assertEqual(result[key], previous[key])
        self.assertEqual(result['resumed_from'], previous['result_path'])
        for key in ('result_path', 'events_path', 'report_path'):
            self.assertNotEqual(result[key], previous[key])
            self.assertTrue(Path(previous[key]).exists())
        self.assertEqual(self.recorded()['stdin'], worker.RESUME_PREAMBLE + self.brief.read_text())

    def test_chrome_resume_preserves_terra_medium_without_chrome_flag(self):
        _, previous = self.fresh('--chrome', '--read-only')
        os.environ['CODEX_SERVICE_TIER'] = 'default'
        code, result = self.resume(previous)
        self.assertEqual((code, result['status']), (0, 'completed'))
        argv = self.recorded()['argv']
        self.assertEqual(argv[-3:], ['resume', THREAD, '-'])
        self.assertEqual(argv[argv.index('-m') + 1], 'gpt-6.1-terra')
        self.assertIn('model_reasoning_effort="medium"', argv)
        self.assertIn('service_tier="fast"', argv)
        self.assertEqual(argv[argv.index('-s') + 1], 'read-only')
        self.assertEqual((result['model'], result['reasoning_effort']),
                         ('gpt-6.1-terra', 'medium'))
        self.assertEqual(result['thread_id'], previous['thread_id'])

    def test_read_only_and_stored_model_effort_reapplied(self):
        _, previous = self.fresh('--read-only')
        previous.update(model='stored-model', reasoning_effort='stored-effort')
        Path(previous['result_path']).write_text(json.dumps(previous))
        code, result = self.resume(previous)
        self.assertEqual(code, 0)
        argv = self.recorded()['argv']
        self.assertEqual(argv[argv.index('-s') + 1], 'read-only')
        self.assertIn('sandbox_workspace_write.network_access=false', argv)
        self.assertEqual(argv[argv.index('-m') + 1], 'stored-model')
        self.assertIn('model_reasoning_effort="stored-effort"', argv)
        self.assertEqual(result['reasoning_effort'], 'stored-effort')

    def test_three_d_resume_preserves_astra_xhigh_without_flag(self):
        _, previous = self.fresh('--three-d', '--network', '--add-dir', '/renders')
        os.environ['CODEX_SERVICE_TIER'] = 'default'
        code, result = self.resume(previous)
        self.assertEqual((code, result['status']), (0, 'completed'))
        argv = self.recorded()['argv']
        self.assertEqual(argv[-3:], ['resume', THREAD, '-'])
        self.assertEqual(argv[argv.index('-m') + 1], 'gpt-6.3-astra')
        self.assertIn('model_reasoning_effort="xhigh"', argv)
        self.assertIn('service_tier="fast"', argv)
        self.assertIn('sandbox_workspace_write.network_access=true', argv)
        self.assertEqual(argv[argv.index('--add-dir') + 1], '/renders')
        self.assertEqual((result['model'], result['reasoning_effort']), ('gpt-6.3-astra', 'xhigh'))
        with patch.object(worker, 'acquire_slot') as acquire:
            code, failure = self.resume(previous, '--three-d')
        self.assertEqual((code, failure['status']), (1, 'failed'))
        self.assertIn('Resume inherits execution settings', failure['message'])
        acquire.assert_not_called()

    def test_validation_before_slot(self):
        _, previous = self.fresh()
        for changes in ({'thread_id': None}, {'thread_id': 'not-a-uuid'},
                        {'codex_home': None}, {'codex_home': 'relative'},
                        {'codex_home': str(self.base / 'missing')}, {'role': 'advisor'},
                        {'network': 'true'}, {'add_dirs': [None]}, {'cwd': None},
                        {'cwd': 'relative'}, {'cwd': str(self.base / 'missing')},
                        {'model': ''}, {'reasoning_effort': ''}, {'requested_service_tier': ''}):
            with self.subTest(changes=changes):
                Path(previous['result_path']).write_text(json.dumps({**previous, **changes}))
                with patch.object(worker, 'acquire_slot', side_effect=AssertionError('must validate first')):
                    code, result = self.resume(previous)
                self.assertEqual((code, result['status']), (1, 'failed'))
                self.assertTrue(result['message'])
        code, result = self.invoke('--resume', str(self.base / 'absent'), '--brief', str(self.brief))
        self.assertEqual((code, result['status']), (1, 'failed'))

    def test_refuse_execution_flags_even_if_same(self):
        _, previous = self.fresh()
        for extra in (('--cd', str(self.cwd)), ('--cd=' + str(self.cwd),), ('--read-only',),
                      ('--network',), ('--net',), ('--read-o',), ('--add-dir', '/extra'), ('--advisor',),
                      ('--chrome',), ('--complex',)):
            with self.subTest(extra=extra), patch.object(worker, 'acquire_slot') as acquire:
                code, result = self.resume(previous, *extra)
            acquire.assert_not_called()
            self.assertEqual((code, result['status']), (1, 'failed'))
            self.assertIn('inherits', result['message'])

    def test_thread_lock_before_slot_and_through_entire_run(self):
        _, previous = self.fresh()
        with worker.lock_thread(THREAD), patch.object(worker, 'acquire_slot') as acquire:
            code, result = self.resume(previous)
        acquire.assert_not_called()
        self.assertEqual((code, result['status']), (1, 'failed'))
        self.assertIn('already running', result['message'])
        real_run = worker.run_worker
        def run(*args):
            with self.assertRaisesRegex(ValueError, 'already running'):
                worker.lock_thread(THREAD)
            return real_run(*args)
        with patch.object(worker, 'run_worker', side_effect=run):
            self.assertEqual(self.resume(previous)[0], 0)
        with worker.lock_thread(THREAD):
            pass  # Released after report and result publication.

    def test_wrong_or_missing_thread_fails_without_retry(self):
        _, previous = self.fresh()
        for mode in ('wrong_thread', 'missing_thread'):
            with self.subTest(mode=mode):
                self.history.unlink()
                os.environ['FAKE_MODE'] = mode
                code, result = self.resume(previous)
                self.assertEqual((code, result['status']), (1, 'failed'))
                self.assertTrue(any('expected thread_id' in error for error in result['errors']))
                self.assertEqual(len(self.attempts()), 1)
                self.assertFalse(result['fast_fallback'])
                self.assertEqual(result['thread_id'], None if mode == 'wrong_thread' else THREAD)

    def test_resume_without_work_or_thread_is_unavailable(self):
        _, previous = self.fresh()
        with patch.dict(os.environ, {'PATH': '/nonexistent'}):
            code, result = self.resume(previous)
        self.assertEqual((code, result['status']), (5, 'sol_unavailable'))
        self.assertFalse(any('expected thread_id' in error for error in result['errors']))
        self.assertEqual(result['thread_id'], THREAD)
        worker.load_previous(result['result_path'])

        fake = self.base / 'bin' / 'codex'
        fake.write_text(fixtures.FAKE_CODEX.replace('mode != "missing_thread"',
                                                  'mode not in ("missing_thread", "unavailable")'))
        os.environ['FAKE_MODE'] = 'unavailable'
        code, result = self.resume(previous)
        self.assertEqual((code, result['status']), (5, 'sol_unavailable'))
        self.assertEqual([attempt['thread_id'] for attempt in result['attempts']], [None, None])
        self.assertFalse(any('expected thread_id' in error for error in result['errors']))
        self.assertEqual(result['thread_id'], THREAD)
        worker.load_previous(result['result_path'])

    def test_marker_registration_happens_during_event_processing(self):
        real_lines = worker.process_lines
        saw_thread = False

        def lines(*args, **kwargs):
            nonlocal saw_thread
            for line in real_lines(*args, **kwargs):
                yield line
                if json.loads(line).get('type') == 'thread.started':
                    saw_thread = True
                    self.assertEqual(markers(), [{'thread_id': THREAD,
                                                  'codex_home': str(self.codex_home),
                                                  'created_at': 1000.0}])
                    with self.assertRaisesRegex(ValueError, 'already running'):
                        worker.lock_thread(THREAD)

        with patch.object(worker, 'process_lines', side_effect=lines):
            code, result = self.fresh()
        self.assertTrue(saw_thread)
        self.assertEqual((code, result['status']), (0, 'completed'))
        self.assertFalse((worker.thread_directory() / 'sol-threads.lock').exists())
        self.assertFalse((worker.thread_directory() / 'sol-threads.json').exists())

    @unittest.skipUnless(sys.platform == "linux", "requires Linux prctl and pidfds")
    def test_marker_survives_launcher_sigkill_after_thread_started(self):
        libc = ctypes.CDLL(None, use_errno=True)
        original = ctypes.c_int()
        self.assertEqual(libc.prctl(37, ctypes.byref(original), 0, 0, 0), 0)
        self.assertEqual(libc.prctl(36, 1, 0, 0, 0), 0)
        self.addCleanup(lambda: libc.prctl(36, original.value, 0, 0, 0))
        child_path = self.base / 'worker.pid'
        os.environ['FAKE_MODE'] = 'hang_before_work'
        argv = ['worker', '--cd', str(self.cwd), '--brief', str(self.brief),
                '--output-dir', str(self.base / 'out'), '--quiet', '--stall-minutes', '0']
        code = ('import sys, tempfile\n'
                f'sys.path.insert(0, {str(Path(fixtures.__file__).parent)!r})\n'
                'import test_run_worker as fixtures\n'
                'from pathlib import Path\n'
                f'tempfile.tempdir = {str(self.base)!r}\n'
                'worker = fixtures.worker\n'
                'def start(scope, **kwargs):\n'
                '    process = fixtures.start_fake_codex(scope, **kwargs)\n'
                f'    Path({str(child_path)!r}).write_text(str(process.pid))\n'
                '    return process\n'
                'worker.MemoryScope.start = start\n'
                'worker.kill_scope = fixtures.fake_systemd.kill\n'
                'worker.available_gib = lambda: 20.0\n'
                f'sys.argv = {argv!r}\n'
                'raise SystemExit(worker.main())\n')
        launcher = subprocess.Popen([sys.executable, '-c', code],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        child_pid = pidfd = None
        try:
            marker = worker.thread_marker(THREAD)
            deadline = time.monotonic() + 5
            while (not marker.exists() or not child_path.exists()) and time.monotonic() < deadline:
                if launcher.poll() is not None:
                    break
                time.sleep(0.01)
            self.assertTrue(child_path.exists(), 'Worker child failed to start')
            child_pid = int(child_path.read_text())
            pidfd = os.pidfd_open(child_pid)
            self.assertTrue(marker.exists(), 'Ownership was not persisted during event draining')
            self.assertIsNone(launcher.poll())
            self.assertEqual(json.loads(marker.read_text())['codex_home'], str(self.codex_home))
            self.assertEqual(list((self.base / 'out').glob('*/result.json')), [])
            launcher.kill()
            self.assertEqual(launcher.wait(timeout=3), -signal.SIGKILL)
            self.assertEqual(json.loads(marker.read_text())['thread_id'], THREAD)
            with worker.lock_thread(THREAD):
                pass
        finally:
            if launcher.poll() is None:
                launcher.kill()
            launcher.wait(timeout=3)
            if child_pid is None and child_path.exists():
                child_pid = int(child_path.read_text())
                pidfd = os.pidfd_open(child_pid)
            if pidfd is not None:
                try:
                    signal.pidfd_send_signal(pidfd, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                try:
                    os.waitpid(child_pid, 0)
                except ChildProcessError:
                    pass
                os.close(pidfd)

    def test_failed_follow_up_result_can_resume_and_forget(self):
        _, previous = self.fresh('--network', '--add-dir', '/extra')
        fake = self.base / 'bin' / 'codex'
        fake.write_text(fixtures.FAKE_CODEX.replace('mode != "missing_thread"',
                                                  'mode not in ("missing_thread", "unavailable")'))
        for failure in ('launch', 'gateway'):
            with self.subTest(failure=failure):
                if failure == 'launch':
                    with patch.dict(os.environ, {'PATH': '/nonexistent'}):
                        code, failed = self.resume(previous)
                else:
                    os.environ['FAKE_MODE'] = 'unavailable'
                    code, failed = self.resume(previous)
                self.assertEqual((code, failed['status']), (5, 'sol_unavailable'))
                for key in ('thread_id', 'codex_home', 'cwd', 'read_only', 'network',
                            'add_dirs', 'model', 'reasoning_effort'):
                    self.assertEqual(failed[key], previous[key])
                os.environ['FAKE_MODE'] = 'completed'
                self.assertEqual(self.resume(failed)[0], 0)
                self.assertEqual(self.invoke('--forget', failed['result_path'])[0], 0)
                self.assertFalse(worker.thread_marker(THREAD).exists())

    def test_mismatched_thread_without_work_is_not_retained_or_retried(self):
        _, previous = self.fresh()
        fake = self.base / 'bin' / 'codex'
        fake.write_text(fixtures.FAKE_CODEX.replace('if mode == "wrong_thread":',
                                                  'if mode == "unavailable":'))
        os.environ['FAKE_MODE'] = 'unavailable'
        code, result = self.resume(previous)
        self.assertEqual((code, result['status']), (1, 'failed'))
        self.assertIsNone(result['thread_id'])
        self.assertEqual(len(result['attempts']), 1)
        self.assertEqual({record['thread_id'] for record in markers()}, {THREAD})

    def test_resume_fast_fallback_keeps_thread_and_slot(self):
        _, previous = self.fresh()
        self.history.unlink()
        os.environ['FAKE_MODE'] = 'reject_fast'
        with patch.object(worker, 'acquire_slot', wraps=worker.acquire_slot) as acquire:
            code, result = self.resume(previous)
        acquire.assert_called_once()
        self.assertEqual(code, 0)
        self.assertTrue(result['fast_fallback'])
        self.assertEqual(result['requested_service_tier'], 'default')
        self.assertEqual([attempt['thread_id'] for attempt in result['attempts']], [THREAD, THREAD])
        for attempt in self.attempts():
            self.assertEqual(attempt['argv'][-3:], ['resume', THREAD, '-'])
            self.assertTrue(attempt['slot_held'])

    def test_resume_fast_refusal_before_thread_event_can_fallback(self):
        _, previous = self.fresh()
        os.environ['FAKE_MODE'] = 'reject_fast_no_thread'
        code, result = self.resume(previous)
        self.assertEqual(code, 0)
        self.assertTrue(result['fast_fallback'])
        self.assertEqual([attempt['thread_id'] for attempt in result['attempts']], [None, THREAD])

    def test_resume_preserves_timeout_cleanup_and_releases_lock(self):
        _, previous = self.fresh()
        os.environ['FAKE_MODE'] = 'hang'
        code, result = self.resume(previous, '--timeout', '0.05', '--stall-minutes', '0')
        self.assertEqual((code, result['status']), (worker.TIMEOUT_RETURN_CODE, 'timed_out'))
        self.assertTrue(result['cleanup_guaranteed'])
        self.assertFalse(result['fast_fallback'])
        with worker.lock_thread(THREAD):
            pass

    def test_resume_keep_processes_uses_same_cleanup_path(self):
        _, previous = self.fresh()
        code, result = self.resume(previous, '--keep-processes', '--quiet')
        self.assertEqual(code, 0)
        self.assertTrue(result['keep_processes'])
        self.assertFalse(result['cleanup_guaranteed'])
        self.assertEqual(self.stderr.getvalue(), '')

    def test_fresh_fallback_records_each_thread_and_final_thread(self):
        os.environ['FAKE_MODE'] = 'reject_fast'
        code, result = self.fresh()
        self.assertEqual(code, 0)
        self.assertEqual(result['thread_id'], OTHER)
        self.assertEqual([attempt['thread_id'] for attempt in result['attempts']], [THREAD, OTHER])
        self.assertEqual({record['thread_id'] for record in markers()}, {THREAD, OTHER})

    def test_forget_uses_stored_home_and_clears_marker(self):
        _, previous = self.fresh()
        os.environ['CODEX_HOME'] = str(self.base)
        with patch.object(worker, 'acquire_slot') as acquire:
            code, result = self.invoke('--forget', previous['result_path'])
        acquire.assert_not_called()
        self.assertEqual((code, result['status']), (0, 'forgotten'))
        deletion = json.loads((self.base / 'deleted.json').read_text())
        self.assertEqual(deletion, {'argv': ['delete', '--force', THREAD],
                                    'codex_home': previous['codex_home']})
        self.assertEqual(markers(), [])

    def test_forget_removes_corrupt_marker(self):
        _, previous = self.fresh()
        worker.thread_marker(THREAD).write_text('invalid json')
        code, result = self.invoke('--forget', previous['result_path'])
        self.assertEqual((code, result['status']), (0, 'forgotten'))
        self.assertFalse(worker.thread_marker(THREAD).exists())

    def test_resume_stall_uses_existing_status_and_no_fallback(self):
        _, previous = self.fresh()
        outcome = {'returncode': -9, 'errors': [], 'worked': False, 'timed_out': False,
                   'thread_id': THREAD, 'stalled': True, 'stall_detection': True,
                   'stalled_after_seconds': 60, 'cleanup_guaranteed': True}
        with patch.object(worker, 'run_worker', return_value=outcome) as run:
            code, result = self.resume(previous)
        run.assert_called_once()
        self.assertEqual((code, result['status']), (worker.STALLED_RETURN_CODE, 'stalled'))
        self.assertTrue(result['cleanup_guaranteed'])
        self.assertFalse(result['fast_fallback'])

    def test_forget_failure_or_busy_thread_retains_marker(self):
        _, previous = self.fresh()
        os.environ['FAKE_DELETE_CODE'] = '1'
        self.assertEqual(self.invoke('--forget', previous['result_path'])[0], 1)
        with worker.lock_thread(THREAD):
            code, result = self.invoke('--forget', previous['result_path'])
            self.assertEqual(code, 1)
            self.assertIn('already running', result['message'])
        self.assertEqual(len(markers()), 1)

    def test_prune_failure_does_not_block_launch(self):
        write_marker(OTHER, str(self.codex_home), 1000 - 8 * 86400)
        os.environ['FAKE_DELETE_CODE'] = '1'
        code, result = self.fresh()
        self.assertEqual((code, result['status']), (0, 'completed'))
        self.assertIn('[threads] prune skipped', self.stderr.getvalue())


class MarkerTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {'AGENT_SLOTS_DIR': str(self.root)}))
        self.enterContext(patch.object(worker.time, 'time', return_value=1_000_000))
        self.home = str(self.root / 'home')
        self.deletion = self.enterContext(patch.object(worker, 'delete_thread',
            return_value=subprocess.CompletedProcess([], 0, stdout='', stderr='')))

    def test_pruning_only_old_markers_and_skips_busy_threads(self):
        old, new, active = THREAD, OTHER, '33333333-3333-4333-8333-333333333333'
        for thread, age in ((old, 8), (new, 7), (active, 10)):
            write_marker(thread, self.home, 1_000_000 - age * 86400)
        with worker.lock_thread(active), redirect_stderr(io.StringIO()):
            worker.prune_threads()
        self.deletion.assert_called_once_with(old, self.home)
        self.assertEqual({record['thread_id'] for record in markers()}, {new, active})

    def test_atomic_concurrent_marker_registration(self):
        threads = [f'{number:08d}-1111-4111-8111-111111111111' for number in range(12)]
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda thread: worker.register_thread(thread, self.home), threads))
        self.assertEqual(len(markers()), len(threads))
        self.assertEqual({record['thread_id'] for record in markers()}, set(threads))
        self.assertEqual(len(list((self.root / 'sol-threads').iterdir())), len(threads))
        self.assertFalse((self.root / 'sol-threads.lock').exists())

    def test_registration_preserves_creation_time(self):
        write_marker(THREAD, self.home, 0)
        worker.register_thread(THREAD, self.home)
        self.assertEqual(markers()[0]['created_at'], 0)

    def test_registration_failure_is_nonfatal_and_removes_temporary(self):
        with patch.object(worker.os, 'replace', side_effect=OSError('disk full')), \
                redirect_stderr(io.StringIO()) as errors:
            worker.register_thread(THREAD, self.home)
        self.assertIn('could not register worker', errors.getvalue())
        self.assertEqual(list((self.root / 'sol-threads').iterdir()), [])

    def test_pruning_holds_only_thread_lock_during_delete(self):
        write_marker(THREAD, self.home, 0)

        def delete(thread, home):
            with self.assertRaisesRegex(ValueError, 'already running'):
                worker.lock_thread(thread)
            worker.register_thread(OTHER, home)
            return subprocess.CompletedProcess([], 0, stdout='', stderr='')

        self.deletion.side_effect = delete
        worker.prune_threads()
        self.deletion.assert_called_once_with(THREAD, self.home)
        self.assertEqual([record['thread_id'] for record in markers()], [OTHER])

    def test_pruning_cli_exception_and_corrupt_marker_are_nonfatal(self):
        write_marker(THREAD, self.home, 0)
        self.deletion.side_effect = subprocess.TimeoutExpired('codex', 30)
        with redirect_stderr(io.StringIO()) as errors:
            worker.prune_threads()
        self.assertIn('prune failed', errors.getvalue())
        self.assertTrue(worker.thread_marker(THREAD).exists())
        worker.thread_marker(THREAD).write_text('invalid json')
        with redirect_stderr(io.StringIO()) as errors:
            worker.prune_threads()
        self.assertIn('prune skipped', errors.getvalue())

    def test_bad_marker_does_not_prevent_pruning_other_threads(self):
        write_marker(THREAD, self.home, 0)
        worker.thread_marker(THREAD).write_text('invalid json')
        write_marker(OTHER, self.home, 0)
        with redirect_stderr(io.StringIO()):
            worker.prune_threads()
        self.deletion.assert_called_once_with(OTHER, self.home)



class DeleteThreadTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        fake = self.root / 'codex'
        fake.write_text(f'#!{sys.executable}\nimport os, time\n'
                        'from pathlib import Path\n'
                        'Path(os.environ["DELETE_PID"]).write_text(str(os.getpid()))\n'
                        'time.sleep(60)\n')
        fake.chmod(0o700)
        self.pid_path = self.root / 'delete.pid'
        self.enterContext(patch.dict(os.environ, {
            'PATH': f'{self.root}{os.pathsep}{os.environ["PATH"]}',
            'DELETE_PID': str(self.pid_path), 'AGENT_SLOTS_DIR': str(self.root / 'slots'),
        }))

    def test_exception_kills_and_reaps_delete_before_unlock(self):
        real_popen = subprocess.Popen
        children = []

        def start(*args, **kwargs):
            child = real_popen(*args, **kwargs)
            children.append(child)
            child.communicate = lambda **kwargs: (_ for _ in ()).throw(RuntimeError('interrupted'))
            return child

        with worker.lock_thread(THREAD), patch.object(worker.subprocess, 'Popen', side_effect=start):
            with self.assertRaisesRegex(RuntimeError, 'interrupted'):
                worker.delete_thread(THREAD, str(self.root))
            self.assertEqual(children[0].returncode, -signal.SIGKILL)
            self.assertFalse(Path(f'/proc/{children[0].pid}').exists())
            self.assertTrue(children[0].stdout.closed)
            self.assertTrue(children[0].stderr.closed)

    @unittest.skipUnless(sys.platform == "linux", "requires Linux prctl and pidfds")
    def test_sigterm_and_sigkill_stop_forget_and_prune_children(self):
        # Adopt and reap the orphan on SIGKILL rather than relying on PID 1.
        libc = ctypes.CDLL(None, use_errno=True)
        original = ctypes.c_int()
        self.assertEqual(libc.prctl(37, ctypes.byref(original), 0, 0, 0), 0)
        self.assertEqual(libc.prctl(36, 1, 0, 0, 0), 0)
        self.addCleanup(lambda: libc.prctl(36, original.value, 0, 0, 0))
        previous_path = self.root / 'result.json'
        previous_path.write_text(json.dumps({'role': 'worker', 'thread_id': THREAD,
                                             'codex_home': str(self.root)}))
        for action in ('forget', 'prune'):
            for signum in (signal.SIGTERM, signal.SIGKILL):
                with self.subTest(action=action, signum=signum):
                    self.pid_path.unlink(missing_ok=True)
                    write_marker(THREAD, str(self.root), 0)
                    code = ('import importlib.util, sys\n'
                            f'spec = importlib.util.spec_from_file_location("worker", {worker.__file__!r})\n'
                            'worker = importlib.util.module_from_spec(spec)\n'
                            'spec.loader.exec_module(worker)\n')
                    if action == 'forget':
                        code += f'sys.argv = ["worker", "--forget", {str(previous_path)!r}]\nworker.main()\n'
                    else:
                        code += 'worker.prune_threads()\n'
                    launcher = subprocess.Popen([sys.executable, '-c', code],
                                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    child_pid = pidfd = None
                    try:
                        deadline = time.monotonic() + 3
                        while not self.pid_path.exists() and time.monotonic() < deadline:
                            time.sleep(0.01)
                        self.assertTrue(self.pid_path.exists(), 'Delete child failed to start')
                        child_pid = int(self.pid_path.read_text())
                        pidfd = os.pidfd_open(child_pid)
                        with self.assertRaisesRegex(ValueError, 'already running'):
                            worker.lock_thread(THREAD)
                        launcher.send_signal(signum)
                        self.assertEqual(launcher.wait(timeout=3),
                                         128 + signum if signum == signal.SIGTERM else -signum)
                        self.assertTrue(select.select([pidfd], [], [], 3)[0], 'Delete child survived')
                        if signum == signal.SIGKILL:
                            self.assertEqual(os.waitpid(child_pid, 0)[1], signal.SIGKILL)
                        self.assertFalse(Path(f'/proc/{child_pid}').exists(), 'Delete child was not reaped')
                        with worker.lock_thread(THREAD):
                            pass
                    finally:
                        if launcher.poll() is None:
                            launcher.kill()
                        launcher.wait(timeout=3)
                        if pidfd is not None:
                            try:
                                signal.pidfd_send_signal(pidfd, signal.SIGKILL)
                                os.waitpid(child_pid, 0)
                            except (ProcessLookupError, ChildProcessError):
                                pass
                            os.close(pidfd)
