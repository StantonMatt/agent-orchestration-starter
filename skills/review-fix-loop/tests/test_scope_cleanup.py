"""Lifecycle contract using fake systemd-run and cgroup files, never real Codex."""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import errno
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import fake_systemd

ROOT = Path(__file__).absolute().parents[1]  # not resolve(): delegate-work links here
SCRIPT = ROOT / 'scripts/run_worker.py'
if not SCRIPT.exists():
    SCRIPT = ROOT / 'scripts/run_review_pass.py'
spec = importlib.util.spec_from_file_location('scope_launcher', SCRIPT)
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)
h.OPENAI_PAUSED = Path('/nonexistent')  # Not this machine's own switch.
WORKER = SCRIPT.name == 'run_worker.py'
if WORKER:
    # These lifecycle checks never call the real CLI or shared thread registry.
    h.codex_version = lambda: 'fake-codex'
    h.prune_threads = lambda: None


class ScopeCleanupTest(unittest.TestCase):
    def setUp(self):
        # Exercise Linux cgroup semantics with the fake systemd on either host.
        self.enterContext(patch.object(h, 'memory_scope_supported', return_value=True))
        if not WORKER:
            # Lifecycle fakes use non-repositories; real tree capture is tested separately.
            self.enterContext(patch.object(h, 'prepare_round', return_value=(
                {'context_path': 'lifecycle-test-context'}, h.REVIEW_DEVELOPER_INSTRUCTIONS)))
        self.directory = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.directory)
        self.scopes = []

    @contextmanager
    def fake_systemd_run(self, code='pass', collected=False, oom=False):
        """Replace only systemd-run; the wrapper is an owned real Popen child."""
        def popen(argv, **kwargs):
            self.assertEqual(argv[0], 'systemd-run')
            entry = argv.index(h._SCOPE_ENTRY)
            marker = Path(argv[entry + 1])
            scope = SimpleNamespace(command=[sys.executable, '-c', code],
                                    directory=SimpleNamespace(name=str(marker.parent)), marker=marker)
            process = fake_systemd.start(scope, **kwargs)
            self.scopes.append(scope)
            if oom:
                (marker.parent / 'cgroup' / 'memory.events').write_text('max 1\noom_kill 1\n')
            return process

        def kill(cgroup, unit):
            fake_systemd.kill(cgroup)
            if collected:
                shutil.rmtree(cgroup)

        with patch.object(h.subprocess, 'Popen', side_effect=popen), \
                patch.object(h, 'kill_scope', side_effect=kill) as kills:
            try:
                yield kills
            finally:
                for scope in self.scopes:
                    if scope.process.poll() is None:
                        scope.process.kill()
                    scope.process.wait()
                fake_systemd.PROCESSES.clear()

    def attempt(self, keep=False, timeout=None):
        events = self.root / 'events.jsonl'
        if WORKER:
            return h.run_worker(['fake-codex'], '', events, timeout, False, keep_processes=keep)
        completed = h.run_review(['fake-codex'], self.root, events, os.environ.copy(), True, keep)
        return {'returncode': completed.returncode, 'errors': completed.stderr, **completed.scope_cleanup}

    def test_normal_and_failed_exit_kill_leftovers_and_verify_empty(self):
        for code in ('pass', 'raise SystemExit(1)'):
            with self.subTest(code=code), self.fake_systemd_run(code) as kills:
                result = self.attempt()
                self.assertTrue(result['cleanup_guaranteed'])
                self.assertEqual(result['leftover_processes_remaining'], [])
                self.assertEqual(result['leftover_processes'], [{'pid': 99999999, 'command': '<unknown>'}])
                kills.assert_called_once()
                self.scopes.clear()

    def test_collected_directory_counts_as_empty(self):
        with self.fake_systemd_run(collected=True):
            self.assertTrue(self.attempt()['cleanup_guaranteed'])

    def test_keep_mode_preserves_leftovers_and_reports_false(self):
        with self.fake_systemd_run() as kills:
            result = self.attempt(keep=True)
            self.assertFalse(result['cleanup_guaranteed'])
            self.assertEqual(result['leftover_processes_remaining'], result['leftover_processes'])
            kills.assert_not_called()

    def test_worker_timeout_with_and_without_keep(self):
        if not WORKER:
            self.skipTest('Review launcher has no execution timeout option')
        for keep in (False, True):
            with self.subTest(keep=keep), self.fake_systemd_run('import time; time.sleep(60)') as kills:
                result = self.attempt(keep=keep, timeout=0.1)
                self.assertTrue(result['timed_out'])
                self.assertEqual(result['cleanup_guaranteed'], not keep)
                self.assertEqual(bool(result['leftover_processes_remaining']), keep)
                self.assertEqual(kills.call_count, 0 if keep else 2)
                self.scopes.clear()

    @unittest.skipUnless(sys.platform == "linux", "requires real Linux pidfds and /proc")
    def test_timeout_stops_child_when_both_scope_kill_mechanisms_fail(self):
        scope = h.MemoryScope(['unused'], 'test')
        cgroup = self.root / 'denied-scope'
        cgroup.mkdir()
        (cgroup / 'cgroup.procs').write_text('')
        (cgroup / 'cgroup.events').write_text('populated 1\n')
        (cgroup / 'memory.events').write_text('max 0\noom_kill 0\n')
        # Run the real supervisor against fake cgroup files and a Python child.
        entry = h._SCOPE_ENTRY.replace('cgroup = Path("/sys/fs/cgroup" + relative)',
                                      f'cgroup = Path({str(cgroup)!r})')
        prefix = """
from pathlib import Path
from unittest.mock import patch
import subprocess
write = Path.write_text
def denied(path, *args, **kwargs):
    if path.name == 'cgroup.kill':
        raise PermissionError('cgroup.kill denied')
    return write(path, *args, **kwargs)
patch.object(Path, 'write_text', denied).start()
patch.object(subprocess, 'run', side_effect=PermissionError('systemctl denied')).start()
"""
        wrapper = scope.process = fake_systemd.REAL_POPEN(
            [sys.executable, '-c', prefix + entry, str(scope.marker), str(os.getpid()),
             '0', scope.unit, sys.executable, '-c', 'import time; time.sleep(60)'],
            start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        pidfd = None
        try:
            deadline = h.time.monotonic() + 3
            while not scope.record.get('child_pid'):
                scope.sample()
                if h.time.monotonic() >= deadline:
                    self.fail('supervisor did not publish child startup')
                h.time.sleep(0.01)
            pidfd = os.pidfd_open(scope.record['child_pid'])
            (cgroup / 'cgroup.procs').write_text(f"{wrapper.pid} {scope.record['child_pid']}")
            self.assertEqual(os.getsid(scope.record['child_pid']), scope.record['child_pid'])
            read, write = Path.read_text, Path.write_text
            deadline = h.time.monotonic() + 3

            def events(path, *args, **kwargs):
                if path == cgroup / 'cgroup.events':
                    if wrapper.poll() is not None and h.select.select([pidfd], [], [], 0)[0]:
                        return 'populated 0\n'
                    if h.time.monotonic() >= deadline:
                        self.fail('close() hung with a live child after scope kills failed')
                    return 'populated 1\n'
                return read(path, *args, **kwargs)

            def denied(path, *args, **kwargs):
                if path == cgroup / 'cgroup.kill':
                    raise PermissionError('cgroup.kill denied')
                return write(path, *args, **kwargs)

            with patch.object(Path, 'read_text', events), patch.object(Path, 'write_text', denied), \
                    patch.object(h.subprocess, 'run', side_effect=PermissionError('systemctl denied')) as kills, \
                    patch.object(wrapper, 'send_signal', wraps=wrapper.send_signal) as send, \
                    patch.object(wrapper, 'kill', wraps=wrapper.kill) as kill, \
                    patch.object(h, 'TERMINATE_GRACE', 1), redirect_stderr(io.StringIO()):
                scope.terminate()  # The shared timeout path, also used by startup cancellation.
                scope.close()
            send.assert_called_once_with(signal.SIGTERM)
            kill.assert_not_called()
            kills.assert_not_called()  # The child exited and the scope is already empty.
            self.assertTrue(h.select.select([pidfd], [], [], 0)[0], 'Codex stand-in survived')
            self.assertEqual(scope.record['child_returncode'], -signal.SIGKILL)
            self.assertTrue(scope.cleanup_result()['cleanup_guaranteed'])
        finally:
            if pidfd is not None:
                try:
                    signal.pidfd_send_signal(pidfd, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                os.close(pidfd)
            if wrapper.poll() is None:
                wrapper.kill()
            wrapper.wait(timeout=3)
            (cgroup / 'cgroup.events').write_text('populated 0\n')
            scope.close()

    def test_kill_paths_snapshot_members_before_killing_and_merge_supervisor_report(self):
        for path in ('timeout', 'interrupt', 'startup cancellation'):
            with self.subTest(path=path):
                scope = h.MemoryScope(['fake'], 'test', keep_processes=path == 'startup cancellation')
                cgroup = self.root / path
                cgroup.mkdir()
                (cgroup / 'cgroup.procs').write_text('99999991 99999992')
                (cgroup / 'cgroup.events').write_text('populated 1\n')
                record = {'cgroup': str(cgroup), 'before': {}}
                scope.marker.write_text(json.dumps(record))
                wrapper = Mock(pid=101)
                wrapper.poll.return_value = None
                wrapper.kill.side_effect = lambda: setattr(wrapper.poll, 'return_value', -9)
                wrapper.wait.return_value = -9
                scope.process = wrapper

                def kill(cgroup, unit):
                    # The live membership disappears as soon as cleanup begins.
                    (Path(cgroup) / 'cgroup.procs').write_text('')
                    (Path(cgroup) / 'cgroup.events').write_text('populated 0\n')
                    record['leftover_processes'] = [
                        {'pid': 99999991, 'command': '<unknown>'},
                        {'pid': 99999993, 'command': 'supervisor-only'}]
                    scope.marker.write_text(json.dumps(record))

                with patch.object(h, 'kill_scope', side_effect=kill), \
                        patch.object(h.subprocess, 'Popen', return_value=wrapper), \
                        patch.object(h, 'SCOPE_START_TIMEOUT', 0):
                    try:
                        if path == 'startup cancellation':
                            scope.start()
                            self.assertTrue(scope.startup_timed_out)
                        elif path == 'timeout':
                            scope.terminate()
                        else:
                            with self.assertRaises(SystemExit):
                                scope._interrupted(signal.SIGTERM, None)
                        scope.close()
                    finally:
                        scope.close()
                self.assertEqual(scope.cleanup_result()['leftover_processes'], [
                    {'pid': 99999991, 'command': '<unknown>'},
                    {'pid': 99999992, 'command': '<unknown>'},
                    {'pid': 99999993, 'command': 'supervisor-only'}])
                self.assertTrue(scope.cleanup_result()['cleanup_guaranteed'])

    def test_termination_with_keep_signals_only_owned_wrapper(self):
        with self.fake_systemd_run('import time; time.sleep(60)') as kills:
            scope = h.MemoryScope(['fake-codex'], 'test', True)
            try:
                process = scope.start()
                with patch.object(process, 'send_signal', wraps=process.send_signal) as send:
                    scope.terminate()
                    scope.wait()
                    scope.close()
                send.assert_called_once_with(signal.SIGTERM)
                self.assertFalse(scope.cleanup_result()['cleanup_guaranteed'])
                kills.assert_not_called()
            finally:
                scope.close()

    def test_oom_counters_report_memory_limit(self):
        with self.fake_systemd_run(oom=True):
            result = self.attempt()
            self.assertIn('exceeded 16G memory limit', str(result['errors']))
            self.assertTrue(result['cleanup_guaranteed'])

    def test_final_oom_counters_override_success_before_next_watchdog_tick(self):
        close = h.MemoryScope.close
        def final_counters(scope):
            if scope.result is not None:
                return close(scope)
            # Codex has already returned zero; the next watchdog tick never ran.
            self.assertEqual(scope.process.returncode, 0)
            (Path(scope.record['cgroup']) / 'memory.events').write_text('max 1\noom_kill 1\n')
            close(scope)
        with self.fake_systemd_run(), patch.object(h.MemoryScope, 'close', final_counters):
            result = self.attempt()
        self.assertNotEqual(result['returncode'], 0)
        self.assertTrue(result['oom_killed'])
        self.assertIn('exceeded 16G memory limit', str(result['errors']))

    def test_supervisor_failure_in_keep_mode_fails_without_launcher_fallback(self):
        repo = self.root / 'repo'
        repo.mkdir()
        brief = self.root / 'brief'
        brief.write_text('test')
        argv = ['launcher', '--cd' if WORKER else '--repo', str(repo),
                '--output-dir', str(self.root / 'out'), '--keep-processes']
        argv += ['--brief', str(brief)] if WORKER else ['--codex-only', '--no-temp-codex-home-retry']
        outcome = {'returncode': 125, 'errors': ['supervisor failed'], 'worked': False,
                   'timed_out': False, 'supervisor_failed': True, 'cleanup_guaranteed': False}
        completed = subprocess.CompletedProcess([], 125, stderr='supervisor failed')
        completed.scope_cleanup = outcome
        with patch.object(sys, 'argv', argv), patch.dict(os.environ, {'CODEX_SERVICE_TIER': 'fast'}), \
                patch.object(h, 'acquire_slot' if WORKER else 'acquire_agent_slot', return_value=Mock()), \
                patch.object(h, 'run_worker' if WORKER else 'run_review',
                             return_value=outcome if WORKER else completed) as run, \
                redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()):
            patches = [] if WORKER else [
                patch.object(h, 'repository_root', return_value=repo),
                patch.object(h, 'worktree_fingerprint', return_value='stable'),
                patch.object(h, 'collect_change_stats', return_value={'total': 0}),
                patch.object(h, 'build_scope_warnings', return_value=[])]
            for p in patches:
                p.start()
            try:
                self.assertNotEqual(h.main(), 0)
            finally:
                for p in reversed(patches):
                    p.stop()
        run.assert_called_once()
        result = json.loads(output.getvalue())
        self.assertFalse(result['fast_fallback'])
        if WORKER:
            self.assertEqual(result['status'], 'failed')
        else:
            self.assertFalse(result['clean'])

    def test_normal_unscoped_exit_terminates_owned_process_group(self):
        ready, exit_file, background_ready = (self.root / name for name in ('ready', 'exit', 'bg'))
        scope = h.MemoryScope(['unused'], 'test')
        scope.scoped = False
        child = scope.process = fake_systemd.REAL_POPEN([sys.executable, '-c',
            'import pathlib,sys,time; pathlib.Path(sys.argv[1]).touch(); '
            '\nwhile not pathlib.Path(sys.argv[2]).exists(): time.sleep(0.01)',
            str(ready), str(exit_file)], process_group=0)
        background = None
        def finish():
            for process in (child, background):
                if process is not None:
                    if process.poll() is None:
                        process.kill()
                    process.wait()
            scope.close()
        self.addCleanup(finish)
        deadline = h.time.monotonic() + 3
        while not ready.exists():
            if h.time.monotonic() >= deadline:
                self.fail('child did not become ready')
            h.time.sleep(0.01)
        background = fake_systemd.REAL_POPEN([sys.executable, '-c',
            'import pathlib,signal,sys,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); '
            'pathlib.Path(sys.argv[1]).touch(); time.sleep(60)', str(background_ready)],
            process_group=child.pid)
        while not background_ready.exists():
            if h.time.monotonic() >= deadline:
                self.fail('background did not become ready')
            h.time.sleep(0.01)
        exit_file.touch()
        self.assertEqual(child.wait(timeout=3), 0)
        with patch.object(h.os, 'killpg', wraps=os.killpg) as killpg:
            scope.close()
        self.assertEqual(background.wait(timeout=3), -signal.SIGKILL)
        self.assertEqual([call.args for call in killpg.call_args_list],
                         [(child.pid, signal.SIGTERM), (child.pid, signal.SIGKILL)])
        self.assertFalse(scope.cleanup_result()['cleanup_guaranteed'])

    def test_final_supervisor_counters_survive_collection(self):
        scope = h.MemoryScope(['unused'], 'test')
        self.addCleanup(scope.close)
        scope.marker.write_text(json.dumps({'cgroup': str(self.root / 'gone'), 'child_pid': 101,
            'before': {'max': 0, 'oom_kill': 0}, 'after': {'max': 1, 'oom_kill': 1}}))
        with patch.object(h, 'kill_scope'):
            scope.close()
        self.assertTrue(scope.oom_killed)
        self.assertTrue(scope.cleanup_result()['cleanup_guaranteed'])

    def test_unscoped_reports_false_and_cannot_retry(self):
        real_popen = fake_systemd.REAL_POPEN
        def popen(argv, **kwargs):
            if argv[0] == 'systemd-run':
                raise FileNotFoundError('systemd-run unavailable')
            return real_popen([sys.executable, '-c', 'pass'], **kwargs)
        with patch.object(h.subprocess, 'Popen', side_effect=popen) as starts, \
                redirect_stderr(io.StringIO()):
            result = self.attempt()
        self.assertFalse(result['cleanup_guaranteed'])
        self.assertEqual(starts.call_count, 2)

    def test_alive_startup_without_marker_is_killed_reaped_and_never_falls_back(self):
        wrapper = Mock(pid=101, stdout=Mock())
        wrapper.poll.return_value = None
        wrapper.kill.side_effect = lambda: setattr(wrapper.poll, "return_value", -9)
        wrapper.wait.return_value = -9
        with patch.object(h.subprocess, 'Popen', return_value=wrapper) as starts, \
                patch.object(h, 'SCOPE_START_TIMEOUT', 0), \
                patch.object(h, 'kill_scope'), \
                patch.object(h, 'process_lines', return_value=iter(())):
            result = self.attempt()
        starts.assert_called_once()
        wrapper.kill.assert_called_once()
        self.assertTrue(result['startup_timed_out'])
        self.assertFalse(result['cleanup_guaranteed'])
        self.assertEqual(wrapper.wait.call_args.kwargs, {})

    def test_keyboard_interrupt_cleans_before_propagating(self):
        with self.fake_systemd_run('import time; time.sleep(60)') as kills, \
                patch.object(h, 'process_lines', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.attempt()
            self.assertGreaterEqual(kills.call_count, 1)
            self.assertTrue(all(s.process.poll() is not None for s in self.scopes))

    def test_main_holds_slot_through_interrupt_cleanup_and_then_releases(self):
        repo = self.root / 'repo'
        repo.mkdir()
        slot = Mock(closed=False)
        slot.close.side_effect = lambda: setattr(slot, 'closed', True)
        brief = self.root / 'brief'
        brief.write_text('test')
        argv = ['launcher', '--cd' if WORKER else '--repo', str(repo), '--output-dir', str(self.root / 'out')]
        if WORKER:
            argv += ['--brief', str(brief)]
        else:
            argv += ['--codex-only', '--no-temp-codex-home-retry', '--stream']
        acquire = 'acquire_slot' if WORKER else 'acquire_agent_slot'
        with self.fake_systemd_run('import time; time.sleep(60)'), \
                patch.object(sys, 'argv', argv), patch.object(h, acquire, return_value=slot), \
                patch.object(h, 'process_lines', side_effect=KeyboardInterrupt), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            patches = []
            if not WORKER:
                patches = [patch.object(h, 'repository_root', return_value=repo),
                           patch.object(h, 'worktree_fingerprint', return_value='stable'),
                           patch.object(h, 'collect_change_stats', return_value={'total': 0}),
                           patch.object(h, 'build_scope_warnings', return_value=[])]
            for p in patches:
                p.start()
            original = h.kill_scope
            def kill(cgroup, unit):
                self.assertFalse(slot.closed)
                original(cgroup, unit)
            try:
                with patch.object(h, 'kill_scope', side_effect=kill):
                    with self.assertRaises(KeyboardInterrupt):
                        h.main()
            finally:
                for p in reversed(patches):
                    p.stop()
        self.assertTrue(slot.closed)
        slot.close.assert_called_once()

    def test_cleanup_waits_and_rekills_until_events_verify_empty(self):
        scope = h.MemoryScope(['unused'], 'test')
        cgroup = self.root / 'delayed'
        cgroup.mkdir()
        (cgroup / 'cgroup.procs').write_text('99999999')
        (cgroup / 'cgroup.events').write_text('populated 1\n')
        scope.record = {'cgroup': str(cgroup), 'child_pid': 101}
        calls = []
        def kill(path, unit):
            calls.append(path)
            if len(calls) == 3:
                (cgroup / 'cgroup.events').write_text('populated 0\n')
        clock = iter([0, 0, 10, 20])
        stderr = io.StringIO()
        with patch.object(h, 'kill_scope', side_effect=kill), \
                patch.object(h.time, 'monotonic', side_effect=lambda: next(clock)), \
                patch.object(h.time, 'sleep'), redirect_stderr(stderr):
            scope.close()
        self.assertTrue(scope.cleanup_result()['cleanup_guaranteed'])
        self.assertEqual(len(calls), 3)
        self.assertIn('scope still has 1 processes: 99999999(<unknown>)', stderr.getvalue())

    def test_reporting_errors_do_not_prevent_events_verification(self):
        with self.fake_systemd_run(), patch.object(h, 'scope_processes', return_value=[]):
            self.assertTrue(self.attempt()['cleanup_guaranteed'])

    def test_timeout_still_applies_when_stdout_closed_before_exit(self):
        if not WORKER:
            self.skipTest('Review launcher has no execution timeout option')
        with self.fake_systemd_run('import os,time; os.close(1); time.sleep(60)'):
            result = self.attempt(timeout=0.1)
        self.assertTrue(result['timed_out'])
        self.assertTrue(result['cleanup_guaranteed'])

    def test_event_read_failure_keeps_waiting_for_verified_empty(self):
        scope = h.MemoryScope(['unused'], 'test')
        cgroup = self.root / 'unreadable'
        cgroup.mkdir()
        events = cgroup / 'cgroup.events'
        events.write_text('populated 0\n')
        (cgroup / 'cgroup.procs').write_text('')
        scope.record = {'cgroup': str(cgroup), 'child_pid': 101}
        read = Path.read_text
        failures = [True]
        def read_events(path, *args, **kwargs):
            if path == events and failures:
                failures.pop()
                raise PermissionError('temporarily unreadable')
            return read(path, *args, **kwargs)
        with patch.object(h, 'kill_scope'), patch.object(Path, 'read_text', read_events), \
                patch.object(h.time, 'sleep') as sleep:
            scope.close()
        sleep.assert_called_once_with(0.1)
        self.assertTrue(scope.cleanup_result()['cleanup_guaranteed'])

    def test_interrupt_during_cleanup_propagates_without_restarting_wait(self):
        scope = h.MemoryScope(['unused'], 'test')
        cgroup = self.root / 'stuck'
        cgroup.mkdir()
        (cgroup / 'cgroup.procs').write_text('99999999')
        (cgroup / 'cgroup.events').write_text('populated 1\n')
        scope.record = {'cgroup': str(cgroup), 'child_pid': 101}
        with patch.object(h, 'kill_scope') as kill, \
                patch.object(h.time, 'sleep', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                scope.close()
            scope.close()  # Simulate the launcher's outer finally.
        kill.assert_called_once()
        self.assertFalse(scope.cleanup_result()['cleanup_guaranteed'])


    def test_exited_wrapper_without_child_confirmation_never_falls_back(self):
        for code in (0, 1):
            for marker in (False, True):
                with self.subTest(code=code, marker=marker):
                    scope = h.MemoryScope(['fake-codex'], 'test')
                    wrapper = Mock(stdout=None)
                    wrapper.poll.return_value = wrapper.wait.return_value = code
                    if marker:
                        cgroup = self.root / 'pre-spawn'
                        cgroup.mkdir(exist_ok=True)
                        (cgroup / 'cgroup.events').write_text('populated 0\n')
                        scope.marker.write_text(json.dumps({'cgroup': str(cgroup), 'before': {}}))
                    with patch.object(h.subprocess, 'Popen', return_value=wrapper) as starts, \
                            patch.object(h, 'kill_scope'):
                        try:
                            self.assertIs(scope.start(), wrapper)
                            self.assertNotEqual(scope.wait(), 0)
                            self.assertIn('without confirming child startup', scope.error())
                        finally:
                            scope.close()
                    starts.assert_called_once()
                    self.assertTrue(scope.scoped)
                    self.assertTrue(scope.cleanup_result()['startup_failed'])

    def test_keep_startup_cancellation_kills_scope_and_owned_unscoped_group(self):
        for scoped in (True, False):
            with self.subTest(scoped=scoped):
                scope = h.MemoryScope(['fake'], 'test', keep_processes=True)
                child = fake_systemd.REAL_POPEN([sys.executable, '-c',
                                               'import time; time.sleep(60)'], start_new_session=True)
                wrapper = Mock(pid=101)
                wrapper.poll.return_value = None
                wrapper.kill.side_effect = lambda: setattr(wrapper.poll, 'return_value', -9)
                wrapper.wait.return_value = -9
                try:
                    if scoped:
                        cgroup = self.root / 'startup'
                        cgroup.mkdir()
                        (cgroup / 'cgroup.events').write_text('populated 1\n')
                        (cgroup / 'cgroup.procs').write_text(str(child.pid))
                        scope.marker.write_text(json.dumps({'cgroup': str(cgroup), 'before': {}}))
                        fake_systemd.PROCESSES[str(cgroup)] = child
                        with patch.object(h.subprocess, 'Popen', return_value=wrapper), \
                                patch.object(h, 'SCOPE_START_TIMEOUT', 0), \
                                patch.object(h, 'kill_scope', side_effect=fake_systemd.kill) as kill:
                            scope.start()
                            scope.close()
                        self.assertEqual(kill.call_count, 2)
                        self.assertTrue(scope.cleanup_result()['cleanup_guaranteed'])
                        self.assertEqual((cgroup / 'cgroup.events').read_text(), 'populated 0\n')
                        self.assertTrue(scope.startup_timed_out)
                        wrapper.kill.assert_called_once()
                    else:
                        scope.scoped = False
                        scope.process = child
                        scope.startup_timed_out = True
                        with patch.object(h.os, 'killpg', wraps=os.killpg) as killpg:
                            scope.terminate()
                            scope.close()
                        self.assertIn(unittest.mock.call(child.pid, signal.SIGKILL), killpg.call_args_list)
                    self.assertEqual(child.wait(timeout=3), -signal.SIGKILL)
                finally:
                    if child.poll() is None:
                        child.kill()
                    child.wait()
                    scope.close()
                    fake_systemd.PROCESSES.clear()

    def test_exit_between_sample_and_poll_reloads_startup_confirmation(self):
        scope = h.MemoryScope(['fake'], 'test')
        cgroup = self.root / 'quick-exit'
        cgroup.mkdir()
        (cgroup / 'cgroup.events').write_text('populated 0\n')
        wrapper = Mock()
        wrapper.wait.return_value = 0
        def poll():
            scope.marker.write_text(json.dumps({'cgroup': str(cgroup), 'child_pid': 101,
                                                'child_returncode': 0}))
            return 0
        wrapper.poll.side_effect = poll
        with patch.object(h.subprocess, 'Popen', return_value=wrapper), patch.object(h, 'kill_scope'):
            try:
                scope.start()
                self.assertEqual(scope.wait(), 0)
                self.assertFalse(scope.startup_failed)
                self.assertIsNone(scope.error())
            finally:
                scope.close()

    def test_failed_cgroup_and_systemctl_kills_still_verify_and_rekill(self):
        for error in (errno.EROFS, errno.EACCES, errno.EIO):
            with self.subTest(errno=error):
                scope = h.MemoryScope(['unused'], 'test')
                cgroup = self.root / str(error)
                cgroup.mkdir()
                (cgroup / 'cgroup.procs').write_text('99999999')
                events = cgroup / 'cgroup.events'
                events.write_text('populated 1\n')
                scope.record = {'cgroup': str(cgroup), 'before': {}}
                wrapper = scope.process = Mock(stdout=None)
                wrapper.poll.return_value = None
                wrapper.kill.side_effect = lambda: setattr(wrapper.poll, 'return_value', -9)
                def wait(timeout=None):
                    if timeout is not None:
                        raise subprocess.TimeoutExpired('supervisor', timeout)
                    self.assertEqual(events.read_text(), 'populated 0\n')
                wrapper.wait.side_effect = wait
                write = Path.write_text
                def denied(path, *args, **kwargs):
                    if path == cgroup / 'cgroup.kill':
                        raise OSError(error, 'kill unavailable')
                    return write(path, *args, **kwargs)
                calls = []
                def systemctl(argv, **kwargs):
                    self.assertEqual(argv, ['systemctl', '--user', 'kill', '--signal=SIGKILL', scope.unit])
                    self.assertEqual(kwargs['timeout'], 5)
                    self.assertTrue(scope.marker.parent.exists())
                    self.assertFalse(scope.cleanup_result()['cleanup_guaranteed'])
                    calls.append(argv)
                    if len(calls) == 1:
                        raise subprocess.TimeoutExpired(argv, 5)
                    if len(calls) == 2:
                        raise PermissionError('systemctl unavailable')
                    if len(calls) == 4:
                        events.write_text('populated 0\n')
                    return subprocess.CompletedProcess(argv, 0)
                clock = iter([0, 0, 10, 20])
                stderr = io.StringIO()
                with patch.object(Path, 'write_text', denied), \
                        patch.object(h.subprocess, 'run', side_effect=systemctl), \
                        patch.object(h.time, 'monotonic', side_effect=lambda: next(clock)), \
                        patch.object(h.time, 'sleep'), redirect_stderr(stderr):
                    scope.close()
                self.assertEqual(len(calls), 4)
                wrapper.kill.assert_called_once()
                self.assertEqual(wrapper.wait.call_args_list, [
                    unittest.mock.call(timeout=h.TERMINATE_GRACE), unittest.mock.call()])
                self.assertTrue(scope.cleanup_result()['cleanup_guaranteed'])
                self.assertIn('scope still has 1 processes', stderr.getvalue())

    def test_unscoped_keep_escalates_owned_child_and_preserves_background(self):
        ready = self.root / 'ready'
        background_ready = self.root / 'background-ready'
        background = fake_systemd.REAL_POPEN([sys.executable, '-c',
            'import pathlib,sys,time; pathlib.Path(sys.argv[1]).touch(); time.sleep(60)',
            str(background_ready)])
        child = None
        def finish():
            for process in (child, background):
                if process is not None:
                    if process.poll() is None:
                        process.kill()
                    process.wait()
        self.addCleanup(finish)
        command = [sys.executable, '-c',
            'import pathlib,signal,sys,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); '
            'pathlib.Path(sys.argv[1]).touch(); time.sleep(60)', str(ready)]
        scope = h.MemoryScope(command, 'test', keep_processes=True)
        def popen(argv, **kwargs):
            if argv[0] == 'systemd-run':
                raise FileNotFoundError('no systemd-run')
            return fake_systemd.REAL_POPEN(argv, **kwargs)
        with patch.object(h.subprocess, 'Popen', side_effect=popen), redirect_stderr(io.StringIO()):
            child = scope.start()
        self.addCleanup(scope.close)
        deadline = h.time.monotonic() + 3
        while not (ready.exists() and background_ready.exists()):
            if h.time.monotonic() >= deadline:
                self.fail('fake processes did not become ready')
            h.time.sleep(0.01)
        with patch.object(h, 'TERMINATE_GRACE', 0.05), \
                patch.object(child, 'send_signal', wraps=child.send_signal) as send, \
                patch.object(child, 'kill', wraps=child.kill) as kill, \
                patch.object(h.os, 'killpg') as killpg:
            scope.terminate()
            scope.wait()
            scope.close()
        self.assertEqual(child.returncode, -signal.SIGKILL)
        self.assertEqual(send.call_args_list[0].args, (signal.SIGTERM,))
        kill.assert_called_once()
        killpg.assert_not_called()
        self.assertIsNone(background.poll())
        self.assertFalse(scope.cleanup_result()['cleanup_guaranteed'])

    def test_no_memory_counter_reads_before_cgroup_marker(self):
        scope = h.MemoryScope(['unused'], 'test')
        self.addCleanup(scope.close)
        read = Path.read_text
        def read_text(path, *args, **kwargs):
            self.assertNotEqual(path, Path('memory.events'))
            return read(path, *args, **kwargs)
        with patch.object(Path, 'read_text', read_text), \
                patch.object(h, 'memory_events', wraps=h.memory_events) as counters:
            self.assertEqual(h.memory_events(''), {})
            counters.reset_mock()
            scope.sample()
            counters.assert_not_called()
            self.assertFalse(scope.oom_killed)
            cgroup = self.root / 'counter-scope'
            cgroup.mkdir()
            (cgroup / 'memory.events').write_text('max 1\noom_kill 1\n')
            scope.marker.write_text(json.dumps({'cgroup': str(cgroup), 'before': {}}))
            scope.sample()
            counters.assert_called_once_with(str(cgroup))
            self.assertTrue(scope.oom_killed)
            # A persisted final snapshot must not trigger an unnecessary live read.
            scope.marker.write_text(json.dumps({'cgroup': str(cgroup), 'before': {},
                                                'after': {'max': 1, 'oom_kill': 1}}))
            counters.reset_mock()
            scope.sample()
            counters.assert_not_called()
        (cgroup / 'cgroup.events').write_text('populated 0\n')
        (cgroup / 'cgroup.kill').write_text('')

class SupervisorTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(h, 'memory_scope_supported', return_value=True))
        if not WORKER:
            # Lifecycle fakes use non-repositories; real tree capture is tested separately.
            self.enterContext(patch.object(h, 'prepare_round', return_value=(
                {'context_path': 'lifecycle-test-context'}, h.REVIEW_DEVELOPER_INSTRUCTIONS)))

    @contextmanager
    def supervisor(self, keep=False, fail_save=None, spawn_error=None, before_kill=None, child_code=7):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / 'marker'
            counters = root / 'memory.events'
            counters.write_text('max 0\noom_kill 0\n')
            child = Mock(pid=101, returncode=None)
            def wait():
                child.returncode = child_code
                return child_code
            child.wait.side_effect = wait
            original_read, original_write = Path.read_text, Path.write_text
            saves = 0
            def read(path, *args, **kwargs):
                if str(path) == '/proc/self/cgroup':
                    return '0::/fake.scope\n'
                if str(path) == '/sys/fs/cgroup/fake.scope/memory.events':
                    return original_read(counters, *args, **kwargs)
                return original_read(path, *args, **kwargs)
            def write(path, *args, **kwargs):
                nonlocal saves
                if path == marker.with_suffix('.tmp'):
                    saves += 1
                    if saves == fail_save or isinstance(fail_save, tuple) and saves in fail_save:
                        raise OSError(errno.ENOSPC, 'disk full')
                if str(path) == '/sys/fs/cgroup/fake.scope/cgroup.kill':
                    if before_kill is not None:
                        before_kill(marker)
                    path = root / 'cgroup.kill'
                return original_write(path, *args, **kwargs)
            namespace = {}
            def spawn(argv, **kwargs):
                entry = json.loads(marker.read_text())
                self.assertEqual(entry, {'cgroup': '/sys/fs/cgroup/fake.scope',
                                          'before': {'max': 0, 'oom_kill': 0}})
                self.assertEqual(argv, ['fake'])
                self.assertTrue(kwargs['start_new_session'])
                if spawn_error is not None:
                    raise spawn_error
                return child
            with patch.object(sys, 'argv', ['entry', str(marker), '123', '1' if keep else '0', 'fake.scope', 'fake']), \
                    patch.object(Path, 'read_text', read), patch.object(Path, 'write_text', write), \
                    patch.object(h.subprocess, 'Popen', side_effect=spawn), \
                    patch.object(os, 'pidfd_open', return_value=202, create=True), patch.object(os, 'close'), \
                    patch.object(signal, 'pidfd_send_signal', create=True), \
                    patch.object(h.threading.Thread, 'start'), patch.object(signal, 'signal') as handler:
                with self.assertRaises(SystemExit) as exit:
                    exec(h._SCOPE_ENTRY, namespace)
                self.assertEqual(exit.exception.code, 127 if spawn_error else 125 if fail_save else child_code)
                namespace['stop'].clear()  # Simulate watchdog ticks before the child is reaped.
                child.returncode = None
                yield namespace, root, child, handler

    def test_completed_supervisor_saves_leftovers_then_kills_scope_without_launcher(self):
        snapshot = [{'pid': 101, 'command': 'background'}]
        original_read = Path.read_text
        def read(path, *args, **kwargs):
            if path.name == 'cgroup.procs':
                return f'{os.getpid()} 101\n'
            if str(path) == '/proc/101/comm':
                return 'background\n'
            return original_read(path, *args, **kwargs)
        for denied in (False, True):
            with self.subTest(denied=denied):
                def before_kill(marker):
                    record = json.loads(marker.read_text())
                    self.assertEqual(record['leftover_processes'], snapshot)
                    self.assertEqual(record['child_returncode'], 0)
                    self.assertEqual(record['after'], record['before'])
                    if denied:
                        raise PermissionError('cgroup.kill denied')
                with patch.object(Path, 'read_text', read), \
                        patch.object(os, 'walk', return_value=[('/sys/fs/cgroup/fake.scope', [], [])]), \
                        patch.object(h.subprocess, 'run') as systemctl, \
                        self.supervisor(before_kill=before_kill, child_code=0) as (_, root, child, _):
                    if denied:
                        systemctl.assert_called_once()
                        self.assertEqual(systemctl.call_args.args[0],
                                         ['systemctl', '--user', 'kill', '--signal=SIGKILL', 'fake.scope'])
                    else:
                        self.assertEqual((root / 'cgroup.kill').read_text(), '1')
                        systemctl.assert_not_called()
                    scope = h.MemoryScope(['fake'], 'test')
                    scope.marker.write_bytes((root / 'marker').read_bytes())
                    scope.process = Mock()
                    scope.process.poll.return_value = scope.process.wait.return_value = -signal.SIGKILL
                    with patch.object(h, 'kill_scope'), patch.object(h, 'scope_processes') as live_snapshot:
                        self.assertEqual(scope.wait(), 0)
                        scope.close()
                    live_snapshot.assert_called_once_with('/sys/fs/cgroup/fake.scope', missing_is_empty=True)
                    self.assertEqual(scope.cleanup_result()['leftover_processes'], snapshot)
                    self.assertTrue(scope.cleanup_result()['cleanup_guaranteed'])
                    child.kill.assert_not_called()

    def test_supervisor_spawn_errors_use_unavailable_and_normal_fallback_rules(self):
        for error in (FileNotFoundError('codex missing'), PermissionError('codex not executable')):
            with self.subTest(error=error), self.supervisor(spawn_error=error) as (_, root, child, _):
                record = json.loads((root / 'marker').read_text())
                self.assertEqual(record['spawn_failed'], str(error))
                self.assertNotIn('child_pid', record)
                child.wait.assert_not_called()
                cgroup = root / 'empty'
                cgroup.mkdir()
                (cgroup / 'cgroup.events').write_text('populated 0\n')
                record['cgroup'] = str(cgroup)
                repo = root / 'repo'
                repo.mkdir()
                brief = root / 'brief'
                brief.write_text('test')
                for advisor in (False, True) if WORKER else (False,):
                    output_dir = root / ('advisor' if advisor else 'worker')
                    argv = ['launcher', '--cd' if WORKER else '--repo', str(repo),
                            '--output-dir', str(output_dir)]
                    argv += ['--brief', str(brief)] if WORKER else ['--codex-only', '--no-temp-codex-home-retry']
                    if advisor:
                        argv.append('--advisor')
                    def wrapper(argv, **kwargs):
                        entry = argv.index(h._SCOPE_ENTRY)
                        Path(argv[entry + 1]).write_text(json.dumps(record))
                        process = Mock(stdout=Mock() if kwargs.get('stdout') == subprocess.PIPE else None)
                        process.poll.return_value = process.wait.return_value = 127
                        return process
                    patches = [patch.object(h, 'git_status', return_value=[])] if WORKER else [
                        patch.object(h, 'repository_root', return_value=repo),
                        patch.object(h, 'worktree_fingerprint', return_value='stable'),
                        patch.object(h, 'collect_change_stats', return_value={'total': 0}),
                        patch.object(h, 'build_scope_warnings', return_value=[])]
                    with patch.object(sys, 'argv', argv), patch.dict(os.environ, {'CODEX_SERVICE_TIER': 'fast'}), \
                            patch.object(h, 'acquire_slot' if WORKER else 'acquire_agent_slot', return_value=Mock()), \
                            patch.object(h.subprocess, 'Popen', side_effect=wrapper) as starts, \
                            patch.object(h, 'process_lines', return_value=iter(())), \
                            patch.object(h, 'kill_scope'), redirect_stdout(io.StringIO()) as output, \
                            redirect_stderr(io.StringIO()):
                        for p in patches:
                            p.start()
                        try:
                            self.assertEqual(h.main(), 5 if WORKER else 2)
                        finally:
                            for p in reversed(patches):
                                p.stop()
                    result = json.loads(output.getvalue())
                    self.assertEqual(result['fast_fallback'], not advisor)
                    self.assertEqual(starts.call_count, 1 if advisor else 2)
                    self.assertFalse(result['startup_timed_out'])
                    self.assertTrue(result['cleanup_guaranteed'])
                    if WORKER:
                        self.assertEqual(result['status'], 'advisor_unavailable' if advisor else 'sol_unavailable')
                    else:
                        self.assertFalse(result['clean'])
                        self.assertEqual(result['verdict_reason'], 'reviewer_failed')
                    self.assertIn(str(error), str(result))

    def test_records_marker_and_after_counters_and_owns_sigterm_target(self):
        with self.supervisor() as (namespace, root, child, handler):
            record = json.loads((root / 'marker').read_text())
            self.assertEqual(record['child_pid'], 101)
            self.assertEqual(record['before'], {'max': 0, 'oom_kill': 0})
            self.assertEqual(record['after'], record['before'])
            self.assertEqual(record['child_returncode'], 7)
            handler.call_args.args[1](signal.SIGTERM, None)
            child.kill.assert_called_once_with()
            child.wait.assert_called_once_with()

    def test_launcher_death_and_oom_kill_tree_or_owned_child_in_keep_mode(self):
        for keep in (False, True):
            for cause in ('dead launcher', 'oom'):
                with self.subTest(keep=keep, cause=cause), self.supervisor(keep) as (namespace, root, child, _):
                    if cause == 'oom':
                        (root / 'memory.events').write_text('max 1\noom_kill 1\n')
                    with patch.object(os, 'kill', side_effect=ProcessLookupError if cause == 'dead launcher' else None) as check:
                        namespace['watch']()
                    check.assert_called_once_with(123, 0)
                    if keep:
                        child.kill.assert_called_once_with()
                        self.assertFalse((root / 'cgroup.kill').exists())
                    else:
                        child.kill.assert_not_called()
                        self.assertEqual((root / 'cgroup.kill').read_text(), '1')
                    if cause == 'oom':
                        record = json.loads((root / 'marker').read_text())
                        self.assertEqual(record['after'], {'max': 1, 'oom_kill': 1})


    def test_marker_publish_failure_never_spawns_child(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / 'marker'
            read = Path.read_text
            def read_text(path, *args, **kwargs):
                if str(path) == '/proc/self/cgroup':
                    return '0::/fake.scope\n'
                return read(path, *args, **kwargs)
            with patch.object(sys, 'argv', ['entry', str(marker), '123', '0', 'fake.scope', 'fake']), \
                    patch.object(Path, 'read_text', read_text), \
                    patch.object(Path, 'write_text', side_effect=OSError(errno.ENOSPC, 'disk full')), \
                    patch.object(h.subprocess, 'Popen') as spawn:
                with self.assertRaises(OSError):
                    exec(h._SCOPE_ENTRY, {})
            spawn.assert_not_called()
            self.assertFalse(marker.exists())

    def test_any_post_spawn_publish_failure_kills_and_reaps_owned_child(self):
        for save in (2, 3):
            with self.subTest(save=save), redirect_stderr(io.StringIO()), \
                    self.supervisor(keep=True, fail_save=save) as (_, root, child, _):
                child.kill.assert_called_once_with()
                self.assertEqual(child.wait.call_count, 1 if save == 2 else 2)
                self.assertNotIn('child_returncode', json.loads((root / 'marker').read_text()))
                scope = h.MemoryScope(['fake'], 'test', keep_processes=True)
                scope.marker.write_bytes((root / 'marker').read_bytes())
                wrapper = Mock()
                wrapper.poll.return_value = wrapper.wait.return_value = 125
                try:
                    with patch.object(h.subprocess, 'Popen', return_value=wrapper) as spawn:
                        scope.start()
                        self.assertEqual(scope.wait(), 125)
                    spawn.assert_called_once()
                    self.assertTrue(scope.supervisor_failed)
                    self.assertIn('failed', scope.error())
                finally:
                    scope.close()

    def test_missing_final_record_after_scope_self_kill_fails_without_retry(self):
        for fail_save in (3, (3, 4)):
            with self.subTest(fail_save=fail_save), redirect_stderr(io.StringIO()), \
                    self.supervisor(fail_save=fail_save) as (_, root, _, _):
                record = json.loads((root / 'marker').read_text())
                self.assertEqual(record['child_pid'], 101)
                self.assertNotIn('child_returncode', record)
                self.assertEqual('supervisor_failed' in record, fail_save == 3)
                cgroup = root / 'empty'
                cgroup.mkdir()
                (cgroup / 'cgroup.events').write_text('populated 0\n')
                record['cgroup'] = str(cgroup)
                repo = root / 'repo'
                repo.mkdir()
                brief = root / 'brief'
                brief.write_text('test')
                argv = ['launcher', '--cd' if WORKER else '--repo', str(repo),
                        '--output-dir', str(root / 'out')]
                argv += ['--brief', str(brief)] if WORKER else ['--codex-only', '--no-temp-codex-home-retry']
                def wrapper(argv, **kwargs):
                    entry = argv.index(h._SCOPE_ENTRY)
                    Path(argv[entry + 1]).write_text(json.dumps(record))
                    process = Mock(stdout=Mock() if kwargs.get('stdout') == subprocess.PIPE else None)
                    process.poll.return_value = process.wait.return_value = -signal.SIGKILL
                    return process
                patches = [patch.object(h, 'git_status', return_value=[])] if WORKER else [
                    patch.object(h, 'repository_root', return_value=repo),
                    patch.object(h, 'worktree_fingerprint', return_value='stable'),
                    patch.object(h, 'collect_change_stats', return_value={'total': 0}),
                    patch.object(h, 'build_scope_warnings', return_value=[])]
                with patch.object(sys, 'argv', argv), patch.dict(os.environ, {'CODEX_SERVICE_TIER': 'fast'}), \
                        patch.object(h, 'acquire_slot' if WORKER else 'acquire_agent_slot', return_value=Mock()), \
                        patch.object(h.subprocess, 'Popen', side_effect=wrapper) as starts, \
                        patch.object(h, 'process_lines', return_value=iter(())), \
                        patch.object(h, 'kill_scope'), redirect_stdout(io.StringIO()) as output:
                    for p in patches:
                        p.start()
                    try:
                        self.assertEqual(h.main(), 1 if WORKER else 125)
                    finally:
                        for p in reversed(patches):
                            p.stop()
                result = json.loads(output.getvalue())
                starts.assert_called_once()
                self.assertFalse(result['fast_fallback'])
                self.assertEqual(result['codex_returncode' if WORKER else 'reviewer_returncode'], 125)
                self.assertIn('child supervisor failed', str(result))
                self.assertTrue(result['cleanup_guaranteed'])
                if WORKER:
                    self.assertEqual(result['status'], 'failed')
                else:
                    self.assertFalse(result['clean'])
                    self.assertEqual(result['verdict_reason'], 'reviewer_failed')

    def test_failed_scope_kills_after_reaping_never_signal_child_group(self):
        def denied(marker):
            self.assertIn('child_returncode', json.loads(marker.read_text()))
            raise PermissionError('cgroup.kill denied')
        with patch.object(h.subprocess, 'run', side_effect=PermissionError('systemctl denied')) as systemctl, \
                patch.object(os, 'killpg') as killpg, patch.object(h.time, 'sleep'), \
                redirect_stderr(io.StringIO()) as errors, \
                self.supervisor(before_kill=denied) as (_, root, child, _):
            self.assertEqual(systemctl.call_count, 3)
            killpg.assert_not_called()
            child.kill.assert_not_called()
            child.wait.assert_called_once_with()
            record = json.loads((root / 'marker').read_text())
            self.assertEqual(record['child_returncode'], 7)
            self.assertIn('scope_kill_failed', record)
            self.assertIn('scope kill failed', errors.getvalue())

    def test_nonzero_systemctl_exit_signals_pidfd_and_retries_scope(self):
        with self.supervisor() as (namespace, _, child, _):
            write = Path.write_text
            def denied(path, *args, **kwargs):
                if path.name == 'cgroup.kill':
                    raise PermissionError('unwritable cgroup.kill')
                return write(path, *args, **kwargs)
            def no_bus(argv, **kwargs):
                self.assertTrue(kwargs['check'])
                raise subprocess.CalledProcessError(1, argv, stderr='no user bus')
            with patch.object(os, 'kill', side_effect=ProcessLookupError), \
                    patch.object(Path, 'write_text', denied), \
                    patch.object(h.subprocess, 'run', side_effect=no_bus) as systemctl, \
                    patch.object(os, 'killpg') as killpg, patch.object(h.time, 'sleep'):
                namespace['watch']()
            self.assertEqual(systemctl.call_count, 3)
            child.kill.assert_not_called()
            signal.pidfd_send_signal.assert_called_once_with(202, signal.SIGKILL)
            killpg.assert_not_called()

    def test_watchdog_pidfd_fallback_kills_child_while_main_wait_holds_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / 'marker'
            waiting, killed = h.threading.Event(), h.threading.Event()
            child = Mock(pid=101, returncode=None, _waitpid_lock=h.threading.Lock())

            def wait():
                # Model the lock Popen holds throughout its blocking waitpid.
                with child._waitpid_lock:
                    waiting.set()
                    if not killed.wait(2):
                        raise AssertionError('watchdog blocked behind child.wait()')
                    child.returncode = -signal.SIGKILL
                    return child.returncode

            child.wait.side_effect = wait
            child.kill.side_effect = killed.set
            original_read, original_write = Path.read_text, Path.write_text

            def read(path, *args, **kwargs):
                if str(path) == '/proc/self/cgroup':
                    return '0::/fake.scope\n'
                if path.name == 'memory.events':
                    return 'max 0\noom_kill 0\n'
                if path.name == 'cgroup.procs':
                    return '99999999\n'
                return original_read(path, *args, **kwargs)

            def write(path, *args, **kwargs):
                if path.name == 'cgroup.kill':
                    raise PermissionError('cgroup kill unavailable')
                return original_write(path, *args, **kwargs)

            def launcher_status(pid, signum):
                if waiting.is_set():
                    raise ProcessLookupError('launcher gone')

            with patch.object(sys, 'argv', ['entry', str(marker), '123', '0', 'fake.scope', 'fake']), \
                    patch.object(Path, 'read_text', read), patch.object(Path, 'write_text', write), \
                    patch.object(os, 'walk', return_value=[('/sys/fs/cgroup/fake.scope', [], [])]), \
                    patch.object(h.subprocess, 'Popen', return_value=child), \
                    patch.object(h.subprocess, 'run', side_effect=PermissionError('systemctl unavailable')), \
                    patch.object(os, 'kill', side_effect=launcher_status), \
                    patch.object(os, 'pidfd_open', return_value=202, create=True) as opened, \
                    patch.object(os, 'close') as closed, patch.object(os, 'killpg') as killpg, \
                    patch.object(signal, 'signal'), \
                    patch.object(signal, 'pidfd_send_signal', side_effect=lambda *_: killed.set(), create=True) as sent, \
                    redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as exit:
                    exec(h._SCOPE_ENTRY, {})
            self.assertEqual(exit.exception.code, -signal.SIGKILL)
            opened.assert_called_once_with(child.pid)
            self.assertTrue(sent.called)
            self.assertTrue(all(call.args == (202, signal.SIGKILL) for call in sent.call_args_list))
            closed.assert_called_once_with(202)
            child.kill.assert_not_called()
            killpg.assert_not_called()
            record = json.loads(marker.read_text())
            self.assertIn('background processes may survive', record['scope_kill_failed'])
            self.assertEqual(record['leftover_processes'], [{'pid': 99999999, 'command': '<unknown>'}])

    def test_supervisor_uses_systemctl_when_cgroup_kill_is_denied(self):
        for failure in (None, PermissionError('systemctl denied'),
                        subprocess.TimeoutExpired('systemctl', 5)):
            with self.subTest(failure=failure), self.supervisor() as (namespace, root, child, _):
                write = Path.write_text
                def denied(path, *args, **kwargs):
                    if path.name == 'cgroup.kill':
                        raise OSError(errno.EROFS, 'read-only cgroup')
                    return write(path, *args, **kwargs)
                with patch.object(os, 'kill', side_effect=ProcessLookupError), \
                        patch.object(Path, 'write_text', denied), \
                        patch.object(os, 'killpg'), patch.object(h.time, 'sleep'), \
                        patch.object(h.subprocess, 'run', side_effect=failure) as systemctl:
                    namespace['watch']()
                self.assertEqual(systemctl.call_args.args[0],
                                 ['systemctl', '--user', 'kill', '--signal=SIGKILL', 'fake.scope'])
                self.assertEqual(systemctl.call_args.kwargs['timeout'], 5)
                if failure is not None:
                    signal.pidfd_send_signal.assert_called_once_with(202, signal.SIGKILL)
                    child.kill.assert_not_called()

class KillScopeTest(unittest.TestCase):
    def test_collected_scope_is_not_an_error(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(h.subprocess, 'run') as run, \
                redirect_stderr(io.StringIO()) as stderr:
            h.kill_scope(str(Path(directory, 'gone.scope')), 'gone.scope')
        run.assert_not_called()
        self.assertEqual(stderr.getvalue(), '')

    def test_scope_empty_after_kill_write_is_quiet(self):
        for write_fails in (False, True):
            with self.subTest(write_fails=write_fails), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / 'cgroup.events').write_text('populated 1\n')
                original_write = Path.write_text
                def kill_write(path, *args, **kwargs):
                    result = original_write(path, *args, **kwargs)
                    if path.name == 'cgroup.kill':
                        original_write(root / 'cgroup.events', 'populated 0\n')
                        if write_fails:
                            raise PermissionError('scope emptied during kill')
                    return result
                with patch.object(Path, 'write_text', kill_write), \
                        patch.object(h.subprocess, 'run') as run, \
                        redirect_stderr(io.StringIO()) as stderr:
                    h.kill_scope(directory, 'unit.scope')
                run.assert_not_called()
                self.assertEqual((root / 'cgroup.kill').read_text(), '1')
                self.assertEqual(stderr.getvalue(), '')

    def test_failed_systemctl_is_quiet_if_scope_emptied_or_collected(self):
        for collected in (False, True):
            with self.subTest(collected=collected), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / 'scope'
                root.mkdir()
                (root / 'cgroup.events').write_text('populated 1\n')
                original_write = Path.write_text
                def denied(path, *args, **kwargs):
                    if path.name == 'cgroup.kill':
                        raise PermissionError('denied')
                    return original_write(path, *args, **kwargs)
                def systemctl(*args, **kwargs):
                    if collected:
                        shutil.rmtree(root)
                    else:
                        original_write(root / 'cgroup.events', 'populated 0\n')
                    raise subprocess.CalledProcessError(1, args[0])
                with patch.object(Path, 'write_text', denied), \
                        patch.object(h.subprocess, 'run', side_effect=systemctl) as run, \
                        redirect_stderr(io.StringIO()) as stderr:
                    h.kill_scope(str(root), 'unit.scope')
                run.assert_called_once()
                self.assertIs(run.call_args.kwargs['stderr'], subprocess.DEVNULL)
                self.assertEqual(stderr.getvalue(), '')

    def test_failed_kill_still_reports_when_scope_has_members(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'cgroup.events').write_text('populated 1\n')
            (root / 'cgroup.procs').write_text('101\n')
            with patch.object(Path, 'write_text', side_effect=PermissionError('denied')), \
                    patch.object(h.subprocess, 'run', side_effect=PermissionError('systemctl denied')), \
                    redirect_stderr(io.StringIO()) as stderr:
                h.kill_scope(directory, 'unit.scope')
            self.assertIn('[cleanup] scope kill failed:', stderr.getvalue())
            self.assertIn('systemctl denied', stderr.getvalue())

    def test_unwritable_kill_file_falls_back_to_systemctl(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(Path, 'write_text', side_effect=PermissionError(errno.EACCES, 'denied')), \
                patch.object(h.subprocess, 'run') as run:
            h.kill_scope(directory, 'unit.scope')
        run.assert_called_once()


if __name__ == '__main__':
    unittest.main()
