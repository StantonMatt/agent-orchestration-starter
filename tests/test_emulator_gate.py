"""The gate runs against a throwaway SDK whose `emulator.real` is a copy of bash."""
from pathlib import Path
import shutil
import subprocess
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
ACTOR = '''
import importlib.machinery, importlib.util, sys
loader = importlib.machinery.SourceFileLoader("gate", sys.argv[1])
gate = importlib.util.module_from_spec(importlib.util.spec_from_loader("gate", loader))
loader.exec_module(gate)
gate.POLL_SECONDS, free = 0.05, float(sys.argv[2])
gate.free_gib = lambda: free
sys.argv = sys.argv[3:]
gate.main()
'''
pytestmark = pytest.mark.skipif(sys.platform != 'linux', reason='the gate reads /proc')


@pytest.fixture
def emulator(tmp_path):
    sdk = tmp_path / 'sdk/emulator'
    sdk.mkdir(parents=True)
    shutil.copy('/bin/bash', sdk / 'emulator.real')
    (tmp_path / 'other-sdk').symlink_to(tmp_path / 'sdk')
    started = []

    def start(name, *flags, free=20, sdk='sdk'):
        """Prints `up` once the original runs, then lives until its stdin closes."""
        proc = subprocess.Popen(
            [sys.executable, '-c', ACTOR, str(ROOT / 'bin/emulator-gate'), str(free),
             str(tmp_path / sdk / 'emulator/emulator'), '-c', 'echo up; read', 'x', '-avd', name, *flags],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        started.append(proc)
        return proc

    yield start
    for proc in started:
        proc.kill()
        proc.communicate()


def test_third_headless_emulator_waits_for_a_place(emulator):
    first, second = emulator('a', '-no-window'), emulator('b', '-no-window', sdk='other-sdk')
    assert first.stdout.readline() == second.stdout.readline() == 'up\n'
    third = emulator('c', '-no-window')
    message = third.stderr.readline()
    assert f'a, PID {first.pid}' in message and f'b, PID {second.pid}' in message
    assert emulator('d', '-no-window').stderr.readline().startswith('[emulator] waiting: another')
    assert emulator('with-a-window').stdout.readline() == 'up\n'
    time.sleep(0.3)
    assert third.poll() is None
    first.stdin.close()
    assert third.stdout.readline() == 'up\n'


def test_simultaneous_starts_never_exceed_two(emulator):
    procs = [emulator(str(n), '-no-window') for n in range(5)]
    time.sleep(2)
    up = [p for p in procs if Path(f'/proc/{p.pid}/exe').resolve().name == 'emulator.real']
    assert len(up) == 2


def test_waits_for_free_memory(emulator):
    assert '6.0 GiB RAM is free' in emulator('a', '-no-window', free=6).stderr.readline()
