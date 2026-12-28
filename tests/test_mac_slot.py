"""Turns on a shared Mac, with its idle time and memory pressure faked."""
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
ACTOR = '''
import importlib.machinery, importlib.util, sys
from pathlib import Path
loader = importlib.machinery.SourceFileLoader("slot", sys.argv[1])
slot = importlib.util.module_from_spec(importlib.util.spec_from_loader("slot", loader))
loader.exec_module(slot)
slot.POLL_SECONDS, sys.platform = 0.05, "darwin"
slot.idle_seconds = lambda: 0 if (Path.home() / "touched").exists() else 900
slot.memory_short = lambda: (Path.home() / "short").exists()
if "MINUTE" in __import__("os").environ:
    wait = slot.subprocess.Popen.wait
    slot.subprocess.Popen.wait = lambda self, timeout=None: wait(self, timeout and timeout / 60)
sys.argv = sys.argv[1:]
slot.main()
'''


@pytest.fixture
def slot(tmp_path):
    started = []
    signal.alarm(30)  # A turn that never comes would block a read for good.

    def start(*args, job='echo up; read; exit 7', **env):
        """`up` once it has its turn, then it lives until its stdin closes."""
        if args[0] != 'status':
            args = (*args, 'bash', '-c', job)
        base = {key: value for key, value in os.environ.items() if not key.startswith('MAC_SLOT')}
        proc = subprocess.Popen([sys.executable, '-c', ACTOR, str(ROOT / 'bin/mac-slot'), *args],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                env={**base, 'HOME': str(tmp_path), **env})
        started.append(proc)
        return proc

    yield start
    signal.alarm(0)
    for proc in started:
        proc.terminate()
        proc.communicate()


def up(proc):
    return proc.stdout.readline() == 'up\n'


def test_turns_go_in_line_order(slot):
    shares = [slot('share') for _ in range(3)]
    assert all(map(up, shares))
    fourth = slot('share')
    assert 'waiting: share' in fourth.stderr.readline()
    alone = slot('alone')
    assert '1 ahead in line' in alone.stderr.readline()
    late = slot('share')
    assert '2 ahead in line' in late.stderr.readline()
    shares[0].stdin.close()
    assert up(fourth) and shares[0].wait() == 7
    for proc in (*shares[1:], fourth):
        proc.stdin.close()
    assert up(alone)
    time.sleep(0.3)
    status = slot('status').communicate()[0]
    assert status.splitlines()[1].startswith('waiting: share') and 'echo up' not in status
    alone.kill()  # A crash gives the turn back.
    assert up(late)


def test_the_user_goes_first(slot, tmp_path):
    (tmp_path / 'touched').touch()
    alone = slot('alone')
    assert 'last 3 minutes' in alone.stderr.readline()
    share = slot('share')
    assert up(share)
    share.stdin.close()
    (tmp_path / '.config/agents').mkdir(parents=True)
    mode = tmp_path / '.config/agents/compute-pool-location'
    mode.write_text('travel\n')
    held = slot('share')
    assert 'travel mode' in held.stderr.readline()
    asked = slot('alone', MAC_SLOT_NOW='1')
    assert up(asked)
    asked.stdin.close()
    held.stdin.close()
    mode.unlink()
    (tmp_path / 'touched').unlink()
    assert up(alone)


def test_short_memory_allows_one_job(slot, tmp_path):
    (tmp_path / 'short').touch()
    first = slot('share')
    assert up(first)
    assert 'short of memory' in slot('share').stderr.readline()


def test_a_turn_ends_with_its_time_or_its_owner(slot):
    for mode in ('alone', 'share'):
        late = slot(mode, '--max-min', '1', MINUTE='1')
        assert up(late) and late.wait(timeout=10) == 124
    assert 'mac-slot share' in slot('share', '--max-min', '31').communicate()[1]
    # Like mac-gui-run inside a script: the shell dies at once, the part that cleans up takes longer.
    stopped = slot('share', job='''bash -c 'trap "sleep 0.5; echo cleaned; exit" TERM; echo up; while :; do sleep 0.1; done'; :''')
    assert up(stopped)
    stopped.send_signal(signal.SIGTERM)
    assert stopped.wait(timeout=10) == 143 and stopped.stdout.read() == 'cleaned\n'


def test_a_waiting_job_whose_caller_left_never_starts(slot):
    first = slot('alone')
    assert up(first)
    orphan = slot('share')
    orphan.stderr.readline()
    orphan.stderr.close()
    first.stdin.close()
    assert not up(orphan)


def test_commands_inside_a_turn_do_not_queue(slot):
    assert up(slot('alone'))
    assert up(slot('share', MAC_SLOT='alone'))
    assert slot('alone', MAC_SLOT='share').wait() == 1
