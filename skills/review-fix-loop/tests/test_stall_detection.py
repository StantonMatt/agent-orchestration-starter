"""Shared stall contract, with synthetic cgroups and owned fake Codex children."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import fake_systemd

ROOT = Path(__file__).absolute().parents[1]  # not resolve(): delegate-work links here
SCRIPT = ROOT / 'scripts/run_worker.py'
if not SCRIPT.exists():
    SCRIPT = ROOT / 'scripts/run_review_pass.py'
spec = importlib.util.spec_from_file_location('stall_launcher', SCRIPT)
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)
h.OPENAI_PAUSED = Path('/nonexistent')  # Not this machine's own switch.
WORKER = SCRIPT.name == 'run_worker.py'
if WORKER:
    # These lifecycle checks never call the real CLI or shared thread registry.
    h.codex_version = lambda: 'fake-codex'
    h.prune_threads = lambda: None


class StallDetectionTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cgroup = self.root / 'cgroup'
        self.cgroup.mkdir()
        self.cpu(0)
        (self.cgroup / 'cgroup.procs').write_text('101\n')
        self.now = 0
        self.enterContext(patch.object(h, 'time', SimpleNamespace(
            **{**vars(h.time), 'monotonic': lambda: self.now})))
        read = Path.read_text
        self.names = {101: 'python3'}

        def read_text(path, *args, **kwargs):
            if str(path).startswith('/proc/') and path.name == 'comm':
                return self.names[int(path.parent.name)] + '\n'
            return read(path, *args, **kwargs)

        self.enterContext(patch.object(Path, 'read_text', read_text))

    def cpu(self, usage):
        (self.cgroup / 'cpu.stat').write_text(f'usage_usec {usage}\nuser_usec 0\n')

    def detector(self, minutes=1, scoped=True, cgroup=None):
        scope = SimpleNamespace(scoped=scoped, record={
            'cgroup': str(self.cgroup) if cgroup is None else cgroup}, sample=Mock())
        detector = h.StallDetector(scope, minutes)
        scope.sample.assert_called_once()
        return detector

    def check_at(self, detector, now, usage=None):
        self.now = now
        if usage is not None:
            self.cpu(usage)
        return detector.check()

    def test_fires_only_after_a_full_idle_window(self):
        detector = self.detector()
        self.assertFalse(detector.check())
        self.assertFalse(self.check_at(detector, 30))
        self.assertTrue(self.check_at(detector, 60))
        self.assertEqual(detector.result(), {'stall_detection': True, 'stalled': True,
            'stalled_after_seconds': 60, 'last_event': None})

    def test_buffered_event_at_window_expiry_resets_window(self):
        for stream in (True,) if WORKER else (False, True):
            with self.subTest(stream=stream), ExitStack() as stack:
                self.now = 0
                detector = self.detector()
                self.assertFalse(detector.check())
                self.assertFalse(self.check_at(detector, 30))
                self.now = 60
                event = {'type': 'item.updated', 'item': {'type': 'reasoning', 'text': 'working'}}
                line = json.dumps(event) + '\n'
                process = Mock(stdout=None)
                process.poll.return_value = None
                scope = Mock(startup_timed_out=False, record={})
                scope.wait.return_value = 0
                scope.error.return_value = None
                scope.cleanup_result.return_value = {}

                def start(**kwargs):
                    if kwargs['stdout'] == subprocess.PIPE:
                        read_fd, write_fd = os.pipe()
                        process.stdout = stack.enter_context(os.fdopen(read_fd, 'rb'))
                        writer = stack.enter_context(os.fdopen(write_fd, 'wb'))
                        writer.write(line.encode())
                        writer.flush()
                    else:
                        kwargs['stdout'].write(line)
                        kwargs['stdout'].flush()
                    return process

                def observe(value):
                    original_event(value)
                    process.poll.return_value = 0

                scope.start.side_effect = start
                original_event = detector.event
                stack.enter_context(patch.object(detector, 'event', side_effect=observe))
                stack.enter_context(patch.object(h, 'MemoryScope', return_value=scope))
                stack.enter_context(patch.object(h, 'StallDetector', return_value=detector))
                events_path = self.root / 'events.jsonl'
                if WORKER:
                    result = h.run_worker(['fake'], '', events_path, None, False)
                else:
                    result = h.run_review(['fake'], self.root, events_path, {}, stream).scope_cleanup
                scope.terminate.assert_not_called()
                self.assertFalse(result['stalled'])
                self.assertEqual(detector.quiet_since, 60)
                self.assertEqual(detector.last_event['type'], event['type'])
                self.assertFalse(detector.check())
                self.assertFalse(self.check_at(detector, 90))
                self.assertTrue(self.check_at(detector, 120))

    def test_one_percent_cpu_prevents_stall(self):
        for rate in (10_000, 10_100):
            with self.subTest(rate=rate):
                self.now = 0
                self.cpu(0)
                detector = self.detector()
                self.assertFalse(detector.check())
                self.assertFalse(self.check_at(detector, 30, rate * 30))
                self.assertFalse(self.check_at(detector, 60, rate * 60))
                self.assertFalse(self.check_at(detector, 90, rate * 90))

    def test_heavy_resets_window_in_root_and_nested_cgroups(self):
        for nested in (False, True):
            with self.subTest(nested=nested):
                self.now = 0
                detector = self.detector()
                self.assertFalse(detector.check())
                directory = self.cgroup / 'nested' if nested else self.cgroup
                directory.mkdir(exist_ok=True)
                membership = directory / 'cgroup.procs'
                membership.write_text('102\n')
                self.names[102] = 'heavy'
                self.assertFalse(self.check_at(detector, 60))
                self.assertFalse(self.check_at(detector, 120))
                self.assertEqual(detector.quiet_since, 120)
                self.assertEqual(list(detector.samples), [])
                membership.write_text('101\n' if not nested else '')
                self.assertFalse(self.check_at(detector, 150))
                self.assertFalse(self.check_at(detector, 180))
                self.assertTrue(self.check_at(detector, 210))

    def test_shell_and_python_names_are_not_heavy_queue_waiters(self):
        for name in ('sh', 'python3'):
            with self.subTest(name=name):
                self.now = 0
                self.names[101] = name
                detector = self.detector()
                self.assertFalse(detector.check())
                self.assertTrue(self.check_at(detector, 60))

    def test_any_json_event_resets_window_and_bounds_last_event(self):
        for event in ({'type': 'item.completed', 'item': {'type': 'agent_message',
                      'text': 'long\n' * 100}}, [], None, 42, 'text'):
            with self.subTest(event=event):
                self.now = 0
                detector = self.detector()
                self.assertFalse(detector.check())
                self.now = 45
                detector.event(event)
                self.assertEqual(list(detector.samples), [])
                self.assertEqual(detector.quiet_since, 45)
                last = detector.result()['last_event']
                self.assertEqual(set(last), {'type', 'item_type', 'excerpt'})
                self.assertLessEqual(len(last['excerpt']), 200)
                self.assertNotIn('\n', last['excerpt'])
                if isinstance(event, dict):
                    self.assertEqual(last['type'], 'item.completed')
                    self.assertEqual(last['item_type'], 'agent_message')
                    self.assertEqual(len(last['excerpt']), 200)
                self.assertFalse(self.check_at(detector, 60))
                self.assertFalse(self.check_at(detector, 90))
                self.assertTrue(self.check_at(detector, 120))

    def test_disabled_for_zero_unscoped_and_empty_cgroup_path(self):
        for kwargs in ({'minutes': 0}, {'scoped': False}, {'cgroup': ''}):
            with self.subTest(kwargs=kwargs):
                detector = self.detector(**kwargs)
                with patch.object(Path, 'read_text', side_effect=AssertionError('disabled read')):
                    self.assertFalse(detector.check())
                    self.assertFalse(self.check_at(detector, 1200))
                self.assertFalse(detector.result()['stall_detection'])

    def test_checks_are_throttled_to_thirty_seconds(self):
        detector = self.detector()
        self.assertFalse(detector.check())
        with patch.object(Path, 'read_text', side_effect=AssertionError('early read')):
            self.assertFalse(self.check_at(detector, 29.9))
        self.assertFalse(self.check_at(detector, 30))
        self.assertEqual(len(detector.samples), 2)
        self.assertEqual(detector.next_check, 60)

    def test_unreadable_or_malformed_cpu_resets_window(self):
        for failure in (PermissionError('denied'), 'bad', 'usage_usec invalid\n'):
            with self.subTest(failure=failure):
                self.now = 0
                detector = self.detector()
                self.assertFalse(detector.check())
                self.now = 60
                kwargs = {'side_effect': failure} if isinstance(failure, Exception) else {'return_value': failure}
                with patch.object(Path, 'read_text', **kwargs):
                    self.assertFalse(detector.check())
                self.assertEqual(detector.quiet_since, 60)
                self.assertEqual(list(detector.samples), [])
                self.assertFalse(self.check_at(detector, 90))
                self.assertFalse(self.check_at(detector, 120))
                self.assertTrue(self.check_at(detector, 150))

    def test_unreadable_membership_or_comm_resets_window(self):
        for target in ('cgroup.procs', 'comm'):
            with self.subTest(target=target):
                self.now = 0
                detector = self.detector()
                self.assertFalse(detector.check())
                read = Path.read_text
                def unreadable(path, *args, **kwargs):
                    if path.name == target:
                        raise PermissionError('denied')
                    return read(path, *args, **kwargs)
                self.now = 60
                with patch.object(Path, 'read_text', unreadable):
                    self.assertFalse(detector.check())
                self.assertEqual(list(detector.samples), [])
                self.assertEqual(detector.quiet_since, 60)


class LauncherStallTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.brief = self.root / 'brief.md'
        self.brief.write_text('Test the stall lifecycle.')
        self.scopes = []
        self.addCleanup(self.reap)
        self.enterContext(patch.object(h.MemoryScope, 'start', lambda scope, **kwargs: self.start(scope, **kwargs)))
        self.enterContext(patch.object(h, 'kill_scope', side_effect=fake_systemd.kill))
        self.enterContext(patch.object(h, 'acquire_slot' if WORKER else 'acquire_agent_slot', return_value=Mock()))
        self.enterContext(patch.dict(os.environ, {'CODEX_SERVICE_TIER': 'fast'}))
        if WORKER:
            self.enterContext(patch.object(h, 'git_status', return_value=''))
        else:
            # Keep lifecycle tests independent of real Git; round tests cover capture.
            self.enterContext(patch.object(h, 'prepare_round', return_value=(
                {'context_path': 'lifecycle-test-context'}, h.REVIEW_DEVELOPER_INSTRUCTIONS)))
            self.enterContext(patch.object(h, 'repository_root', return_value=self.repo))
            self.enterContext(patch.object(h, 'worktree_fingerprint', return_value='stable'))
            self.enterContext(patch.object(h, 'collect_change_stats', return_value={'total': 0}))
            self.enterContext(patch.object(h, 'build_scope_warnings', return_value=[]))
            self.enterContext(patch.object(h, 'codex_home_can_create_sessions', return_value=True))
        self.clock = 0
        self.enterContext(patch.object(h, 'time', SimpleNamespace(
            **{**vars(h.time), 'monotonic': self.tick})))

    def tick(self):
        self.clock += 31
        return self.clock

    def start(self, scope, **kwargs):
        process = fake_systemd.start(scope, **kwargs)
        self.scopes.append(scope)
        (Path(scope.directory.name) / 'cgroup' / 'cpu.stat').write_text('usage_usec 0\n')
        return process

    def reap(self):
        for scope in self.scopes:
            if scope.process.poll() is None:
                scope.process.kill()
            scope.process.wait(timeout=3)
            fake_systemd.PROCESSES.pop(scope.record.get('cgroup', ''), None)

    def invoke(self, stream=False, timeout=None, stall='1', command=None):
        argv = ['launcher', '--cd' if WORKER else '--repo', str(self.repo),
                '--output-dir', str(self.root / 'out'), '--stall-minutes', stall]
        if WORKER:
            argv += ['--brief', str(self.brief), '--quiet']
            if timeout is not None:
                argv += ['--timeout', str(timeout)]
        elif stream:
            argv += ['--stream']
        if not WORKER:
            argv.append('--codex-only')
        builder = 'build_worker_command' if WORKER else 'build_review_command'
        command = command or [sys.executable, '-c', 'import time; time.sleep(60)']
        with patch.object(sys, 'argv', argv), patch.object(h, builder, return_value=command), \
                redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()):
            code = h.main()
        return code, json.loads(output.getvalue())

    def test_stall_end_to_end_status_code_fields_and_no_retry(self):
        for stream in (False, True):
            with self.subTest(stream=stream):
                before = len(self.scopes)
                code, result = self.invoke(stream=stream)
                self.assertEqual(code, 6 if WORKER else 5)
                self.assertEqual(result['status'], 'stalled')
                self.assertTrue(result['stall_detection'])
                self.assertGreaterEqual(result['stalled_after_seconds'], 60)
                self.assertIn('last_event', result)
                self.assertFalse(result['fast_fallback'])
                self.assertFalse(result.get('retried_with_temp_codex_home', False))
                self.assertEqual(len(self.scopes) - before, 1)
                self.assertTrue(result['cleanup_guaranteed'])
                self.assertFalse(result['timed_out'])
                if not WORKER:
                    self.assertFalse(result['clean'])
                    self.assertEqual(result['verdict_reason'], 'stalled')
                    self.assertEqual(result['reviewer_returncode'], 5)

    def test_stalled_partial_output_cannot_succeed_or_trigger_home_retry(self):
        outcome = {'returncode': -9, 'errors': [], 'worked': False, 'timed_out': False,
                   'stalled': True, 'stall_detection': True, 'stalled_after_seconds': 60,
                   'cleanup_guaranteed': True, 'last_event': None}
        def attempt(command, *args):
            # A final file written before termination cannot turn a stalled run into success.
            final_path = Path(args[1]).parent / ('report.md' if WORKER else 'review.md')
            final_path.write_text('No actionable findings.')
            if not WORKER:
                completed = subprocess.CompletedProcess(command, 5, stderr='.codex: permission denied')
                completed.scope_cleanup = outcome
                return completed
            return outcome
        with patch.object(h, 'run_worker' if WORKER else 'run_review', side_effect=attempt) as run:
            code, result = self.invoke()
        run.assert_called_once()
        self.assertEqual(code, 6 if WORKER else 5)
        self.assertEqual(result['status'], 'stalled')
        self.assertFalse(result['fast_fallback'])
        if not WORKER:
            self.assertFalse(result['retried_with_temp_codex_home'])
            self.assertFalse(result['clean'])
            self.assertEqual(result['verdict_reason'], 'stalled')

    def test_json_events_are_forwarded_with_and_without_streaming(self):
        for stream in (False, True):
            with self.subTest(stream=stream), ExitStack() as stack:
                event = {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'hello'}}
                output = json.dumps(event) + '\nnull\ninvalid json\n'
                command = [sys.executable, '-c', f'import sys; sys.stdout.write({output!r})']
                # Observe real detector calls for both the pipe and file-backed paths.
                events = stack.enter_context(patch.object(h.StallDetector, 'event', autospec=True))
                self.invoke(stream=stream, stall='0', command=command)
                self.assertEqual([call.args[1] for call in events.call_args_list], [event, None])

    def test_nonstream_kept_stdout_writer_survives_reviewer_exit(self):
        if WORKER:
            self.skipTest('Only the review launcher has file-backed stdout')
        release = self.root / 'release-writer'
        written = self.root / 'writer-finished'
        children = []

        def reap_children():
            for child in children:
                if child.poll() is None:
                    child.kill()
                child.wait(timeout=3)

        self.addCleanup(reap_children)
        event = {'type': 'item.updated', 'item': {'type': 'reasoning', 'text': 'reviewing'}}
        writer_code = f"""
from pathlib import Path
import time
while not Path({str(release)!r}).exists():
    time.sleep(0.01)
for _ in range(3):
    print({json.dumps(event)!r}, flush=True)
    time.sleep(0.01)
Path({str(written)!r}).touch()
time.sleep(60)
"""

        def start(scope, **kwargs):
            # Give both owned children the reviewer's inherited stdout destination.
            # Emulate Popen's pipe too, so the old unconditional-pipe path gets EPIPE.
            reader = writer = None
            if kwargs['stdout'] == subprocess.PIPE:
                read_fd, write_fd = os.pipe()
                reader = os.fdopen(read_fd, 'rb')
                writer = os.fdopen(write_fd, 'wb')
                kwargs['stdout'] = writer
            try:
                process = self.start(scope, **kwargs)
                if reader is not None:
                    process.stdout = reader
                child = fake_systemd.REAL_POPEN([sys.executable, '-c', writer_code],
                    stdout=kwargs['stdout'], stderr=subprocess.DEVNULL)
                children.append(child)
                return process
            finally:
                if writer is not None:
                    writer.close()

        command = [sys.executable, '-c', f'print({json.dumps(event)!r}, flush=True)']
        events_path = self.root / 'kept-events.jsonl'
        # Real time keeps this integration check independent of the accelerated stall clock.
        with patch.object(h, 'time', time), patch.object(h.MemoryScope, 'start', start):
            completed = h.run_review(command, self.repo, events_path, os.environ.copy(),
                                    False, keep_processes=True, stall_minutes=1)
        self.assertEqual(completed.returncode, 0)
        self.assertTrue(completed.scope_cleanup['keep_processes'])
        self.assertTrue(completed.scope_cleanup['stall_detection'])
        self.assertEqual(completed.scope_cleanup['last_event']['type'], event['type'])
        release.touch()  # Write only after the launcher has closed its stdout handles.
        deadline = time.monotonic() + 3
        while not written.exists() and children[0].poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(written.exists(), 'kept stdout writer died or could not finish its writes')
        self.assertIsNone(children[0].poll())
        self.assertEqual(len(events_path.read_text().splitlines()), 4)

    def test_timeout_wins_before_stall_check(self):
        if not WORKER:
            self.skipTest('Review launcher has no execution timeout option')
        with patch.object(h.StallDetector, 'check', side_effect=AssertionError('timeout must win')):
            code, result = self.invoke(timeout=0.01)
        self.assertEqual(code, h.TIMEOUT_RETURN_CODE)
        self.assertEqual(result['status'], 'timed_out')
        self.assertIsNone(result['stalled_after_seconds'])

    def test_timeout_wins_when_outcome_has_both_flags(self):
        if not WORKER:
            self.skipTest('Review launcher has no execution timeout option')
        outcome = {'returncode': -9, 'errors': [], 'worked': False, 'timed_out': True,
                   'stalled': True, 'stall_detection': True, 'stalled_after_seconds': 60,
                   'cleanup_guaranteed': True, 'last_event': None}
        with patch.object(h, 'run_worker', return_value=outcome) as run:
            code, result = self.invoke()
        run.assert_called_once()
        self.assertEqual(code, h.TIMEOUT_RETURN_CODE)
        self.assertEqual(result['status'], 'timed_out')

    def test_cli_defaults_disable_and_invalid_windows(self):
        base = ['launcher', '--cd', str(self.repo), '--brief', str(self.brief)] if WORKER else ['launcher']
        with patch.object(sys, 'argv', base):
            self.assertEqual(h.parse_args().stall_minutes, 20)
        with patch.object(sys, 'argv', base + ['--stall-minutes', '0']):
            self.assertEqual(h.parse_args().stall_minutes, 0)
        for value in ('-1', 'nan', 'inf'):
            with self.subTest(value=value), patch.object(sys, 'argv', base + ['--stall-minutes', value]), \
                    redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                h.parse_args()
            self.assertEqual(error.exception.code, 2)


if __name__ == '__main__':
    unittest.main()
