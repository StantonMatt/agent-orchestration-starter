"""Portable admission probes, holder identity, and launcher fallback contracts."""
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import time
import fcntl
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]


def load(name, relative):
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / relative))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


slot = load('portable_slot', 'hooks/agent_slot.py')
heavy = load('portable_heavy', 'bin/heavy')
mode = load('portable_mode', 'hooks/orchestration_mode.py')
mode.PAUSE_FILE = Path('/nonexistent')
worker = load('portable_worker', 'skills/delegate-work/scripts/run_worker.py')
review = load('portable_review', 'skills/review-fix-loop/scripts/run_review_pass.py')
chrome = load('portable_chrome', 'skills/claude-chrome/scripts/run_chrome.py')


class PortabilityTest(unittest.TestCase):
    def test_mac_memory_uses_reclaimable_percentage_and_total_ram(self):
        for module, probe, unit in ((slot, slot.available_gib, 1024**3),
                                    (heavy, heavy.available_memory, 1),
                                    (worker, worker.available_gib, 1024**3),
                                    (review, review.available_gib, 1024**3)):
            with self.subTest(module=module.__name__), patch.object(sys, 'platform', 'darwin'), \
                    patch.object(subprocess, 'check_output', side_effect=[
                        'System-wide memory free percentage: 75%\n', '17179869184\n']):
                self.assertEqual(probe() * unit, 12 * 1024**3)

    def test_mac_pressure_warning_and_critical_block(self):
        with patch.object(sys, 'platform', 'darwin'):
            for level in ('1', '2', '4'):
                with patch.object(subprocess, 'check_output', return_value=level):
                    self.assertEqual(heavy.memory_pressure(), (0., 0.) if level == '1' else (100., 100.))

    def test_mac_bad_memory_probe_preserves_unavailable_contract(self):
        for module, probe, expected in ((slot, slot.available_gib, float('inf')),
                                        (heavy, heavy.available_memory, None)):
            with self.subTest(module=module.__name__), patch.object(sys, 'platform', 'darwin'), \
                    patch.object(subprocess, 'check_output', return_value='not a reading'):
                self.assertEqual(probe(), expected)

    def test_mac_claude_ancestor_walk(self):
        with patch.object(sys, 'platform', 'darwin'), patch.object(os, 'getppid', return_value=30), \
                patch.object(subprocess, 'check_output', side_effect=['20 /bin/zsh\n', '10 claude --session\n']):
            self.assertEqual(slot.claude_pid(), 20)

    def test_mac_ancestor_walk_skips_hook_shells(self):
        with patch.object(sys, 'platform', 'darwin'), patch.object(os, 'getppid', return_value=30), \
                patch.object(subprocess, 'check_output', side_effect=[
                    '20 /bin/zsh -c python3 ~/.claude/hooks/agent_slot.py start\n',
                    '10 /opt/homebrew/bin/claude --session\n']):
            self.assertEqual(slot.claude_pid(), 20)

    def test_mac_group_eperm_is_empty_only_after_ps_proves_no_live_members(self):
        for module in (worker, review, chrome):
            for listing in ('123 Z\n456 S\n', '456 S\n'):
                with self.subTest(module=module.__name__, listing=listing), \
                        patch.object(sys, 'platform', 'darwin'), \
                        patch.object(os, 'killpg', side_effect=PermissionError), \
                        patch.object(subprocess, 'check_output', return_value=listing):
                    with self.assertRaises(ProcessLookupError):
                        module.signal_group(123, 15)
            for reading in ('123 S\n', 'bad data', OSError('ps unavailable')):
                with self.subTest(reading=reading), patch.object(sys, 'platform', 'darwin'), \
                        patch.object(os, 'killpg', side_effect=PermissionError), \
                        patch.object(subprocess, 'check_output', **(
                            {'side_effect': reading} if isinstance(reading, Exception) else {'return_value': reading})):
                    with self.assertRaises(PermissionError):
                        module.signal_group(123, 15)

    def test_mac_identity_includes_start_time_and_command(self):
        with patch.object(sys, 'platform', 'darwin'), patch.object(os, 'kill'), \
                patch.object(subprocess, 'check_output', return_value='S Wed Oct 21 12:34:56 2026 /opt/homebrew/bin/claude\n'):
            identity = slot.process_identity(123)
            self.assertIn('12:34:56', identity)
            self.assertIn('claude', identity)
        with patch.object(os, 'kill', side_effect=ProcessLookupError):
            self.assertIsNone(slot.process_identity(123))

    def test_mac_identity_survives_process_state_changes(self):
        with patch.object(sys, 'platform', 'darwin'), patch.object(os, 'kill'), \
                patch.object(subprocess, 'check_output', side_effect=[
                    'S Wed Oct 21 12:34:56 2026 /opt/homebrew/bin/claude\n',
                    'R Wed Oct 21 12:34:56 2026 /opt/homebrew/bin/claude\n']):
            self.assertEqual(slot.process_identity(123), slot.process_identity(123))

    def test_holder_releases_slot_when_identity_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, AGENT_SLOTS_DIR=directory), \
                    patch.object(slot, 'acquire_slot', return_value=io.StringIO()) as acquire, \
                    patch.object(slot, 'process_identity', side_effect=['original', 'reused']), \
                    patch.object(slot.time, 'sleep') as sleep:
                paths = slot.holder_paths('test')
                paths[0].parent.mkdir(parents=True)
                slot.hold('test', 123)
                self.assertTrue(acquire.return_value.closed)
                self.assertFalse(paths[1].exists())
                sleep.assert_not_called()

    def test_heavy_provisions_locks_on_first_use_without_replacing_inodes(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(heavy, 'SLOTS_DIR', Path(directory) / 'locks'):
            heavy.provision_locks()
            first = {p.name: p.stat().st_ino for p in heavy.SLOTS_DIR.iterdir()}
            heavy.provision_locks()
            self.assertEqual(first, {p.name: p.stat().st_ino for p in heavy.SLOTS_DIR.iterdir()})
            self.assertEqual(len(first), 41)

    def test_mac_scope_is_explicitly_unwrapped_and_cleanup_not_guaranteed(self):
        for module in (worker, review):
            with self.subTest(module=module.__name__), patch.object(sys, 'platform', 'darwin'), \
                    patch.object(module.subprocess, 'Popen', wraps=subprocess.Popen) as popen, \
                    redirect_stderr(io.StringIO()) as stderr:
                scope = module.MemoryScope([sys.executable, '-c', 'pass'], 'portable')
                try:
                    scope.start(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    self.assertEqual(scope.wait(), 0)
                finally:
                    scope.close()
                self.assertEqual(popen.call_count, 1)
                self.assertFalse(scope.cleanup_result()['cleanup_guaranteed'])
                self.assertIn('running unwrapped', stderr.getvalue())

    def test_holder_releases_kernel_lock_after_watched_process_exits(self):
        with tempfile.TemporaryDirectory() as directory:
            environment = dict(os.environ, AGENT_SLOTS_DIR=directory, AGENT_SLOTS_MAX='1',
                               AGENT_MIN_FREE_GIB='0', AGENT_START_STAGGER_SECONDS='0')
            holders = Path(directory) / 'holders'
            holders.mkdir()
            watch = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
            holder = subprocess.Popen([sys.executable, str(ROOT / 'hooks/agent_slot.py'),
                                       'hold', 'owned-test', str(watch.pid)], env=environment,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                deadline = time.monotonic() + 5
                while not (holders / 'owned-test.ready').exists() and time.monotonic() < deadline:
                    self.assertIsNone(holder.poll())
                    time.sleep(.02)
                self.assertTrue((holders / 'owned-test.ready').exists())
                with open(Path(directory) / 'slot-0.lock', 'a') as lock:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    watch.terminate()
                    watch.wait(timeout=3)
                    self.assertEqual(holder.wait(timeout=5), 0)
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                for process in (holder, watch):
                    if process.poll() is None:
                        process.kill()
                    process.wait(timeout=3)

    def test_mac_unwrapped_cleanup_stops_owned_descendant_group(self):
        for module in (worker, review):
            script = ("import subprocess, sys; "
                      "child=subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
                      "print(child.pid, flush=True); child.wait()")
            with self.subTest(module=module.__name__), patch.object(sys, 'platform', 'darwin'), \
                    redirect_stderr(io.StringIO()):
                scope = module.MemoryScope([sys.executable, '-c', script], 'owned-test')
                process = scope.start(stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
                try:
                    child_pid = int(process.stdout.readline())
                finally:
                    scope.close()
                    process.stdout.close()
                deadline = time.monotonic() + 3
                while slot.process_identity(child_pid) is not None and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertIsNone(slot.process_identity(child_pid))
                self.assertFalse(scope.cleanup_result()['cleanup_guaranteed'])

    def test_unreachable_mac_hook_is_actionable_and_keeps_json_shape(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {'HOME': home}), \
                patch.object(sys, 'platform', 'darwin'), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(mode.main([], fetch=Mock(side_effect=mode.DashboardError(
                'router dashboard unreachable: timed out'))), 0)
        context = json.loads(output.getvalue())['hookSpecificOutput']['additionalContext']
        self.assertTrue(context.startswith(mode.UNKNOWN))
        self.assertIn('codex_direct', context)
        self.assertIn('claudeAgent_direct', context)
        self.assertLessEqual(len(context), mode.MAX_LINE_LENGTH)


if __name__ == '__main__':
    unittest.main()
