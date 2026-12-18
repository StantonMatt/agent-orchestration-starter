"""Machine-wide count slots and serialized, memory-aware starts for Claude subagents."""
import fcntl
import importlib.util
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('agent_slot', Path(__file__).resolve().parents[1] / 'agent_slot.py')
agent_slot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent_slot)


class StartGateTest(unittest.TestCase):
    module = agent_slot

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        config = self.directory / 'projects.conf'
        config.write_text('# no priority projects in these gate tests\n')
        environment = patch.dict(os.environ, {
            'AGENT_SLOTS_DIR': str(self.directory),
            'AGENT_PRIORITY_CONFIG': str(config),
            'AGENT_SLOTS_MAX': '2',
            'AGENT_MIN_FREE_GIB': '10',
            'AGENT_START_STAGGER_SECONDS': '0',
        })
        environment.start()
        self.addCleanup(environment.stop)
        memory = patch.object(self.module, 'available_gib', return_value=20.0)
        self.memory = memory.start()
        self.addCleanup(memory.stop)
        self.now = 1000.0
        self.delays = []
        clock = patch.object(time, 'time', side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        sleeper = patch.object(time, 'sleep', side_effect=self.advance)
        self.sleep = sleeper.start()
        self.addCleanup(sleeper.stop)

    def advance(self, seconds):
        self.delays.append(seconds)
        if len(self.delays) > 100:
            raise AssertionError('limiter did not make progress with the fake clock')
        self.now += seconds

    def acquire(self, **kwargs):
        slot = self.module.acquire_slot(**kwargs)
        self.addCleanup(slot.close)
        return slot

    def test_consecutive_starts_are_spaced(self):
        os.environ['AGENT_START_STAGGER_SECONDS'] = '1'
        first = self.acquire()
        started = self.now
        second = self.acquire()
        self.assertEqual(self.now - started, 1)
        self.assertEqual(self.delays, [1])
        self.assertNotEqual(first.name, second.name)

    def test_zero_stagger_disables_delay(self):
        self.acquire()
        self.acquire()
        self.sleep.assert_not_called()
        self.assertEqual(self.memory.call_count, 4)  # initial and gated checks for each start

    def test_memory_drop_after_delay_releases_both_locks_and_retries(self):
        os.environ['AGENT_SLOTS_MAX'] = '1'
        os.environ['AGENT_START_STAGGER_SECONDS'] = '1'
        self.acquire().close()
        last_start = (self.directory / 'last-start').read_text()
        readings = iter([20.0, 20.0, 2.0, 3.0, 20.0, 20.0])
        reading_times = []
        def memory():
            reading_times.append(self.now)
            return next(readings)
        self.memory.side_effect = memory
        waits, poll_checks = [], []
        def sleep(seconds):
            # Every wait, including the failed final RAM check, releases all gates.
            for name in ('slot-0.lock', 'start.lock'):
                with (self.directory / name).open('a') as probe:
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual((self.directory / 'last-start').read_text(), last_start)
            poll_checks.append(seconds)
            self.advance(seconds)
        self.sleep.side_effect = sleep
        self.acquire(poll_seconds=1, on_wait=waits.append)
        self.assertEqual(reading_times, [1000, 1001, 1001, 1002, 1003, 1003])
        self.assertEqual(poll_checks, [1, 1, 1])
        self.assertEqual(waits, [
            'normal agent: start gap gate; spacing agent starts (next start in 1.0s)',
            'normal agent: RAM gate; only 2 GiB is free (agents need 10 GiB)',
        ])

    def test_wait_message_is_emitted_only_when_the_gate_changes(self):
        os.environ['AGENT_START_STAGGER_SECONDS'] = '2'
        (self.directory / 'last-start').write_text(str(self.now))
        self.memory.side_effect = [20.0, 2.0, 3.0, 20.0, 20.0, 20.0]
        waits = []
        self.acquire(poll_seconds=0.5, on_wait=waits.append)
        self.assertEqual(waits, [
            'normal agent: start gap gate; spacing agent starts (next start in 2.0s)',
            'normal agent: RAM gate; only 2 GiB is free (agents need 10 GiB)',
            'normal agent: start gap gate; spacing agent starts (next start in 0.5s)',
        ])
        self.assertEqual(self.delays, [0.5] * 4)

    def test_default_stagger_is_10_seconds(self):
        os.environ.pop('AGENT_START_STAGGER_SECONDS')
        self.now = 101.0
        (self.directory / 'last-start').write_text('100')
        waits = []
        self.acquire(on_wait=waits.append)
        self.assertEqual(self.delays, [2, 2, 2, 2, 1])
        self.assertEqual(self.now, 110)
        self.assertEqual(waits, [
            'normal agent: start gap gate; spacing agent starts (next start in 9.0s)',
        ])

    def test_stale_and_invalid_timestamps_never_delay(self):
        os.environ['AGENT_START_STAGGER_SECONDS'] = '1'
        for value in ('0', '9999999999999', 'not a timestamp', 'nan', 'inf', '-inf', ''):
            with self.subTest(value=value):
                (self.directory / 'last-start').write_text(value)
                self.acquire().close()
                self.sleep.assert_not_called()
        (self.directory / 'last-start').write_bytes(b'\xff')
        self.acquire()
        self.sleep.assert_not_called()

    def test_unreadable_timestamp_is_treated_as_no_recent_start(self):
        os.environ['AGENT_START_STAGGER_SECONDS'] = '1'
        read_text = Path.read_text
        def read(path, *args, **kwargs):
            if path.name == 'last-start':
                raise PermissionError('unreadable timestamp')
            return read_text(path, *args, **kwargs)
        with patch.object(Path, 'read_text', read):
            self.acquire()
        self.sleep.assert_not_called()

    def test_gate_serializes_simultaneous_memory_checks(self):
        entered, release, attempting = threading.Event(), threading.Event(), threading.Event()
        calls = []
        def memory():
            calls.append(threading.get_ident())
            if len(calls) == 2:  # first caller is inside the gate
                entered.set()
                if not release.wait(2):
                    raise RuntimeError('test did not release the gate')
            return 20.0
        self.memory.side_effect = memory
        acquired, errors = [], []
        def acquire():
            try:
                acquired.append(self.module.acquire_slot(poll_seconds=0.01))
            except BaseException as error:
                errors.append(error)
        first = threading.Thread(target=acquire)
        second = threading.Thread(target=acquire)
        flock = fcntl.flock
        def lock(handle, operation):
            if threading.current_thread() is second and handle.name == str(self.directory / 'start.lock'):
                attempting.set()
            return flock(handle, operation)
        self.enterContext(patch.object(fcntl, 'flock', side_effect=lock))
        first.start()
        try:
            self.assertTrue(entered.wait(2))
            second.start()
            self.assertTrue(attempting.wait(2))
            # Waiter registration now takes the gate before even the initial RAM probe.
            self.assertEqual(len(calls), 2)
        finally:
            release.set()
            first.join(3)
            if second.ident is not None:
                second.join(3)
            for handle in acquired:
                self.addCleanup(handle.close)
        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(acquired), 2)
        self.assertEqual(len(calls), 4)

    def test_error_inside_gate_releases_gate_and_count_slot(self):
        self.memory.side_effect = [20.0, RuntimeError('memory probe failed')]
        with self.assertRaisesRegex(RuntimeError, 'memory probe failed'):
            self.module.acquire_slot()
        for name in ('slot-0.lock', 'start.lock'):
            with (self.directory / name).open('a') as probe:
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertEqual(list((self.directory / 'waiters').glob('*.wait')), [])


class ExemptAgentTest(unittest.TestCase):
    def test_read_only_helpers_skip_slots(self):
        for agent_type in ('scout', 'Explore'):
            with self.subTest(agent_type=agent_type), \
                    patch.object(agent_slot.subprocess, 'Popen') as popen:
                agent_slot.start({'agent_id': 'a1', 'agent_type': agent_type})
                popen.assert_not_called()

    def test_other_agents_still_take_a_slot(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.dict(os.environ, {'AGENT_SLOTS_DIR': directory}), \
                patch.object(agent_slot, 'holder_paths',
                             return_value=(Path(directory, 'h.pid'), Path(directory, 'h.ready'))), \
                patch.object(agent_slot.subprocess, 'Popen', side_effect=RuntimeError('started')) as popen:
            with self.assertRaises(RuntimeError):
                agent_slot.start({'agent_id': 'a2', 'agent_type': 'designer'})
            popen.assert_called_once()


if __name__ == '__main__':
    unittest.main()
