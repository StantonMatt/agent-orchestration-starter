"""Priority admission regressions, using only temporary policy and slot state."""
import ast
import contextlib
import io
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

HOOK = Path(__file__).resolve().parents[1] / 'agent_slot.py'
PATHS = {
    'hook': HOOK,
    'worker': HOOK.parents[1] / 'skills/delegate-work/scripts/run_worker.py',
    'review': HOOK.parents[1] / 'skills/review-fix-loop/scripts/run_review_pass.py',
}
# Small slot holders, not Codex workers: the helper and fake probes live in this file.
ACTOR_SCRIPT = r"""
import importlib.util
import json
from pathlib import Path
import sys
import time

spec = importlib.util.spec_from_file_location('agent_slot', sys.argv[3])
slot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(slot)
from types import SimpleNamespace
clock = Path(sys.argv[4])
slot.time = SimpleNamespace(time=lambda: float(clock.read_text()), sleep=time.sleep)
base = Path(sys.argv[1])
project = sys.argv[2] or None
def wait(reason):
    with (base / 'waits').open('a') as output:
        output.write(reason + '\n')
def memory():
    return float((base / 'memory').read_text())
handle = slot.acquire_slot(poll_seconds=0.01, on_wait=wait, project=project, memory_probe=memory)
(base / 'acquired').write_text(json.dumps({'time': time.monotonic(), 'slot': handle.name}))
try:
    while not (base / 'release').exists():
        time.sleep(0.01)
finally:
    handle.close()
"""
HOLDER_SCRIPT = r"""
import importlib.util
from pathlib import Path
import sys
import time
from types import SimpleNamespace
spec = importlib.util.spec_from_file_location('agent_slot', sys.argv[1])
slot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(slot)
clock, marker = Path(sys.argv[2]), Path(sys.argv[3])
slot.available_gib = lambda: 20.0
slot.time = SimpleNamespace(time=lambda: float(clock.read_text()), monotonic=time.monotonic,
                            sleep=lambda seconds: time.sleep(min(seconds, 0.01)))
acquire_slot = slot.acquire_slot
def acquire(**kwargs):
    notify = kwargs['on_wait']
    def wait(reason):
        marker.write_text(reason)
        notify(reason)
    kwargs.update(on_wait=wait, poll_seconds=0.01)
    return acquire_slot(**kwargs)
slot.acquire_slot = acquire
sys.argv = [sys.argv[1], *sys.argv[4:]]
slot.main()
"""

def load(name):
    spec = importlib.util.spec_from_file_location(name, PATHS[name])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
slot = load('hook')

class PriorityTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='agent-priority-test-')
        self.base = Path(self.temp.name)
        self.state = self.base / 'state'
        self.config = self.base / 'projects.conf'
        self.priority = self.base / 'priority'
        self.priority.mkdir()
        self.normal = self.base / 'normal'
        self.normal.mkdir()
        self.write(self.config, f'# ignored\n\n{self.priority} # inline comment\n')
        self.env = patch.dict(os.environ, {
            'AGENT_SLOTS_DIR': str(self.state), 'AGENT_SLOTS_MAX': '10',
            'AGENT_PRIORITY_CONFIG': str(self.config), 'AGENT_MIN_FREE_GIB': '6',
            'AGENT_START_STAGGER_SECONDS': '0',
        })
        self.env.start()
        self.clock = self.base / 'clock'
        self.write(self.clock, '1000')
        self.wall_clock = patch.object(time, 'time', side_effect=lambda: float(self.clock.read_text()))
        self.wall_clock.start()
        self.actors = []
        self.holders = []
        self.handles = []
        self.addCleanup(self.cleanup)

    @staticmethod
    def write(path, value):
        temporary = path.with_name(path.name + '.tmp')
        temporary.write_text(value)
        temporary.replace(path)

    def cleanup(self):
        for process in self.holders:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=3)
        for process, base in self.actors:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=3)
            process.stderr.close()
        for handle in self.handles:
            handle.close()
        self.wall_clock.stop()
        self.env.stop()
        self.temp.cleanup()

    def actor(self, project=None, memory=20, **environment):
        base = self.base / f'actor-{len(self.actors)}'
        base.mkdir()
        (base / 'memory').write_text(str(memory))
        process = subprocess.Popen([sys.executable, '-c', ACTOR_SCRIPT, str(base),
                                    str(project) if project is not None else '',
                                    str(HOOK), str(self.clock)],
                                   env={**os.environ, **environment}, stderr=subprocess.PIPE)
        self.actors.append((process, base))
        return process, base

    def until(self, predicate, timeout=3):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            for process, base in self.actors:
                if process.poll() not in (None, 0, -signal.SIGKILL, -signal.SIGTERM):
                    self.fail(process.stderr.read().decode())
            time.sleep(0.01)
        self.fail('timed out waiting for condition')

    def wait_text(self, actor):
        path = actor[1] / 'waits'
        return path.read_text() if path.exists() else ''

    def acquired(self, actor):
        self.until(lambda: (actor[1] / 'acquired').exists())

    def blocked(self, actor, gate):
        self.until(lambda: gate in self.wait_text(actor))
        time.sleep(0.06)
        self.assertFalse((actor[1] / 'acquired').exists(), self.wait_text(actor))

    def release(self, actor):
        (actor[1] / 'release').touch()
        actor[0].wait(timeout=3)

    def acquire(self, project=None, **kwargs):
        handle = slot.acquire_slot(project=project, memory_probe=lambda: 20, **kwargs)
        self.handles.append(handle)
        return handle

    def test_7_normal_holders_block_8th_but_priority_starts(self):
        holders = [self.acquire(self.normal) for _ in range(7)]
        normal = self.actor(self.normal)
        self.blocked(normal, 'normal agent: normal cap gate')
        priority = self.actor(self.priority / 'subdir')
        self.acquired(priority)
        self.assertFalse((normal[1] / 'acquired').exists())
        holders[0].close()
        self.acquired(normal)

    def test_registered_priority_waiter_blocks_normal_from_freed_slot(self):
        holders = [self.acquire(self.priority) for _ in range(10)]
        priority = self.actor(self.priority, memory=0)
        self.blocked(priority, 'priority agent: RAM gate')
        normal = self.actor(self.normal)
        self.blocked(normal, 'normal agent: priority waiters gate')
        holders[0].close()
        time.sleep(0.1)
        self.assertFalse((normal[1] / 'acquired').exists())
        self.write(priority[1] / 'memory', '20')
        self.acquired(priority)
        self.blocked(normal, 'capacity gate')
        holders[1].close()
        self.acquired(normal)

    def test_10_priority_agents_fill_all_slots(self):
        actors = [self.actor(self.priority) for _ in range(10)]
        for actor in actors:
            self.acquired(actor)
        self.assertEqual(len({json.loads((a[1] / 'acquired').read_text())['slot'] for a in actors}), 10)
        eleventh = self.actor(self.priority)
        self.blocked(eleventh, 'priority agent: capacity gate')
        self.release(actors[0])
        self.acquired(eleventh)

    def test_concurrent_normal_admissions_never_exceed_7(self):
        normals = [self.actor(self.normal) for _ in range(12)]
        self.until(lambda: sum((a[1] / 'acquired').exists() for a in normals) == 7)
        priorities = [self.actor(self.priority) for _ in range(3)]
        for actor in priorities:
            self.acquired(actor)
        time.sleep(0.1)
        self.assertEqual(sum((a[1] / 'acquired').exists() for a in normals), 7)
        self.release(priorities[0])
        time.sleep(0.1)
        self.assertEqual(sum((a[1] / 'acquired').exists() for a in normals), 7)

    def test_final_ram_checks_are_serialized(self):
        entered, release, attempting = threading.Event(), threading.Event(), threading.Event()
        calls = []
        errors = []
        acquired = []
        def memory():
            calls.append(threading.get_ident())
            if len(calls) == 2:
                entered.set()
                if not release.wait(2):
                    raise RuntimeError('test release timed out')
            return 20
        def acquire():
            try:
                acquired.append(slot.acquire_slot(project=self.priority, memory_probe=memory))
            except BaseException as error:
                errors.append(error)
        first, second = threading.Thread(target=acquire), threading.Thread(target=acquire)
        flock = fcntl.flock
        def lock(handle, operation):
            if threading.current_thread() is second and handle.name == str(self.state / 'start.lock'):
                attempting.set()
            return flock(handle, operation)
        self.enterContext(patch.object(fcntl, 'flock', side_effect=lock))
        first.start()
        try:
            self.assertTrue(entered.wait(2))
            second.start()
            self.assertTrue(attempting.wait(2))
            self.assertEqual(len(calls), 2)
        finally:
            release.set()
            first.join(3)
            if second.ident is not None:
                second.join(3)
            self.handles.extend(acquired)
        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(calls), 4)

    def test_missing_config_preserves_ten_normal_slots(self):
        self.config.unlink()
        for _ in range(10):
            self.acquire(self.priority)
        normal = self.actor(self.priority)
        self.blocked(normal, 'normal agent: capacity gate')

    def test_empty_and_unreadable_config_preserve_old_cap(self):
        self.write(self.config, '# empty\n\n')
        for _ in range(10):
            self.acquire()
        for handle in self.handles:
            handle.close()
        read_text = Path.read_text
        def unreadable(path, *args, **kwargs):
            if path == self.config:
                raise PermissionError('test')
            return read_text(path, *args, **kwargs)
        with patch.object(Path, 'read_text', unreadable):
            for _ in range(10):
                self.acquire()

    def test_dead_priority_waiter_drops_out(self):
        priority = self.actor(self.priority, memory=0)
        self.blocked(priority, 'priority agent: RAM gate')
        normal = self.actor(self.normal)
        self.blocked(normal, 'priority waiters gate')
        priority[0].kill()
        priority[0].wait(timeout=3)
        self.acquired(normal)
        self.assertEqual(list((self.state / 'waiters').glob('*.wait')), [])

    def test_missing_project_is_normal(self):
        for _ in range(7):
            self.acquire()
        normal = self.actor()
        self.blocked(normal, 'normal agent: normal cap gate')

    def test_legacy_holders_without_metadata_count_as_normal(self):
        self.state.mkdir()
        for index in range(7):
            handle = (self.state / f'slot-{index}.lock').open('a')
            fcntl.flock(handle, fcntl.LOCK_EX)
            self.handles.append(handle)
        normal = self.actor(self.normal)
        self.blocked(normal, 'normal cap gate')
        self.acquired(self.actor(self.priority))

    def test_config_reread_changes_waiter_and_holder_class(self):
        for _ in range(7):
            self.acquire(self.normal)
        normal = self.actor(self.normal)
        self.blocked(normal, 'normal cap gate')
        self.write(self.config, str(self.normal) + '\n')
        self.acquired(normal)
        # Existing holders are reclassified too, making room for a new normal agent.
        self.acquire(self.priority)

    def test_config_deletion_removes_waiter_priority(self):
        priority = self.actor(self.priority, memory=0)
        self.blocked(priority, 'RAM gate')
        normal = self.actor(self.normal)
        self.blocked(normal, 'priority waiters gate')
        self.config.unlink()
        self.acquired(normal)

    def test_path_resolution_comments_tilde_and_prefix_boundary(self):
        alias = self.base / 'alias'
        alias.symlink_to(self.priority, target_is_directory=True)
        prefixes = slot.priority_prefixes()
        self.assertTrue(slot.is_priority(slot.resolved_project(alias / 'child'), prefixes))
        self.assertFalse(slot.is_priority(slot.resolved_project(str(self.priority) + '-other'), prefixes))
        self.write(self.config, '# comment\n\n~\n')
        self.assertTrue(slot.is_priority(slot.resolved_project(Path.home() / 'anywhere'), slot.priority_prefixes()))

    def test_ram_gate_applies_to_both_classes(self):
        for project, name in [(self.normal, 'normal'), (self.priority, 'priority')]:
            actor = self.actor(project, memory=5.9)
            self.blocked(actor, f'{name} agent: RAM gate')
            self.write(actor[1] / 'memory', '6')
            self.acquired(actor)
            self.release(actor)

    def test_final_ram_check_and_error_release_all_locks(self):
        readings = iter([20, 2, 20, 20])
        waits = []
        def wait(reason):
            waits.append(reason)
            for name in ['start.lock', 'slot-0.lock']:
                with (self.state / name).open('a') as handle:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertFalse((self.state / 'last-start').exists())
        handle = slot.acquire_slot(project=self.priority, memory_probe=lambda: next(readings),
                                   on_wait=wait, poll_seconds=0.01)
        self.handles.append(handle)
        self.assertEqual(waits, ['priority agent: RAM gate; only 2 GiB is free (agents need 6 GiB)'])
        handle.close()
        def memory_error():
            raise RuntimeError('probe failed')
        with self.assertRaisesRegex(RuntimeError, 'probe failed'):
            slot.acquire_slot(project=self.priority, memory_probe=memory_error)
        self.assertEqual(list((self.state / 'waiters').glob('*.wait')), [])

    def test_start_gap_still_applies_and_priority_can_overtake(self):
        os.environ['AGENT_START_STAGGER_SECONDS'] = '10'
        self.acquire(self.priority)
        first_start = float((self.state / 'last-start').read_text())
        normal = self.actor(self.normal)
        self.blocked(normal, 'normal agent: start gap gate')
        priority = self.actor(self.priority)
        self.blocked(priority, 'priority agent: start gap gate')
        self.write(self.clock, str(first_start + 10))
        self.acquired(priority)
        self.assertFalse((normal[1] / 'acquired').exists())
        priority_start = float((self.state / 'last-start').read_text())
        self.assertEqual(priority_start - first_start, 10)
        # Once the priority waiter enters, the normal waiter is governed by the gap again.
        self.until(lambda: self.wait_text(normal).count('start gap gate') >= 2)
        self.write(self.clock, str(priority_start + 10))
        self.acquired(normal)
        self.assertEqual(float((self.state / 'last-start').read_text()) - priority_start, 10)

    def test_default_gap_is_10_seconds(self):
        os.environ.pop('AGENT_START_STAGGER_SECONDS')
        (self.state).mkdir()
        (self.state / 'last-start').write_text('100')
        clock = [101.0]
        delays = []
        def sleep(delay):
            clock[0] += delay
            delays.append(delay)
        with patch.object(slot.time, 'time', side_effect=lambda: clock[0]), \
             patch.object(slot.time, 'sleep', side_effect=sleep):
            self.acquire(self.priority)
        self.assertEqual(sum(delays), 9)

    def test_bad_timestamps_never_delay(self):
        self.state.mkdir()
        os.environ['AGENT_START_STAGGER_SECONDS'] = '10'
        for value in ['0', '9999999999999', 'bad', 'nan', 'inf', '-inf', '']:
            (self.state / 'last-start').write_text(value)
            with patch.object(slot.time, 'sleep') as sleep:
                self.acquire(self.priority).close()
            sleep.assert_not_called()

    def test_callers_share_state_preserve_arguments_and_pass_project(self):
        worker, review = load('worker'), load('review')
        with patch.object(worker, 'available_gib', return_value=20), \
             patch.object(review, 'available_gib', return_value=20):
            for _ in range(3):
                self.handles.append(worker.acquire_slot(project=self.normal))
            for _ in range(4):
                self.handles.append(review.acquire_agent_slot(project=self.normal))
            normal = self.actor(self.normal)
            self.blocked(normal, 'normal cap gate')
            self.handles.append(worker.acquire_slot(project=self.priority))
            self.handles.append(review.acquire_agent_slot(project=self.priority))
            self.acquire(self.priority)
        other = self.base / 'explicit-state'
        with patch.object(worker, 'available_gib', return_value=20):
            handle = worker.acquire_slot(2, other, 0.01, project=self.priority)
        self.handles.append(handle)
        self.assertEqual(Path(handle.name).parent, other)
        for name, function, variable in [('worker', 'acquire_slot', 'cwd'),
                                         ('review', 'acquire_agent_slot', 'repo')]:
            tree = ast.parse(PATHS[name].read_text())
            calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                     and isinstance(node.func, ast.Name) and node.func.id == function]
            self.assertTrue(any(any(key.arg == 'project' and isinstance(key.value, ast.Name)
                                    and key.value.id == variable for key in call.keywords) for call in calls))

    def test_hook_start_uses_tool_cwd_relays_wait_and_returns_with_holder_running(self):
        for _ in range(7):
            self.acquire(self.normal)
        os.environ['AGENT_START_STAGGER_SECONDS'] = '10'
        holder_id = 'test-hook'
        payload = {'agent_id': holder_id, 'cwd': str(self.normal),
                   'tool_input': {'cwd': str(self.priority)}}
        marker = self.base / 'hook-wait'
        popen = subprocess.Popen
        def launch(command, **kwargs):
            process = popen([sys.executable, '-c', HOLDER_SCRIPT, str(HOOK),
                             str(self.clock), str(marker), *command[2:]], **kwargs)
            self.holders.append(process)
            return process
        deadline = time.monotonic() + 3
        def poll(seconds):
            if time.monotonic() >= deadline:
                raise AssertionError('hook did not report its holder ready')
            if marker.exists():
                self.write(self.clock, '1010')
            time.sleep(0.01)
        timer = SimpleNamespace(**vars(time))
        timer.sleep = poll
        stderr = io.StringIO()
        try:
            with patch.object(slot.subprocess, 'Popen', side_effect=launch), \
                 patch.object(slot, 'claude_pid', return_value=0), \
                 patch.object(slot, 'time', timer), contextlib.redirect_stderr(stderr):
                slot.start(payload)
            self.assertIn('priority agent: start gap gate', stderr.getvalue())
            self.assertTrue((self.state / 'holders' / f'{holder_id}.ready').exists())
            pid = int((self.state / 'holders' / f'{holder_id}.pid').read_text())
            self.assertEqual(pid, self.holders[-1].pid)
            self.assertIsNone(self.holders[-1].poll())
        finally:
            slot.stop({'agent_id': holder_id})
            for process in self.holders:
                process.wait(timeout=3)
        self.assertFalse((self.state / 'holders' / f'{holder_id}.ready').exists())

    def test_hook_session_cwd_and_no_project_hold_remain_compatible(self):
        class FakePipe(io.BytesIO):
            def fileno(self):
                return 0
        class FakeHolder:
            pid = 42
            stderr = FakePipe()
            def poll(self):
                return 0
        with patch.object(slot.subprocess, 'Popen', return_value=FakeHolder()) as popen, \
             patch.object(slot.os, 'set_blocking'), patch.object(slot, 'claude_pid', return_value=0):
            slot.start({'agent_id': 'stub', 'cwd': str(self.priority)})
            self.assertEqual(popen.call_args.args[0][-1], str(self.priority))
        # The existing internal hold arguments still omit the optional project.
        with patch.object(slot, 'hold') as hold, patch.object(sys, 'argv', ['agent_slot.py', 'hold', 'id', '0']), \
             patch.object(slot.signal, 'signal'):
            self.assertEqual(slot.main(), 0)
            hold.assert_called_once_with('id', 0, None)

if __name__ == '__main__':
    unittest.main(verbosity=2)
