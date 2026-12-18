"""Small cgroup/systemd stand-in; all real processes have owned Popen handles."""
import json
from pathlib import Path
import subprocess

PROCESSES = {}
REAL_POPEN = subprocess.Popen


def start(scope, **kwargs):
    kwargs.setdefault("start_new_session", True)
    scope.process = REAL_POPEN(scope.command, **kwargs)
    cgroup = Path(scope.directory.name) / 'cgroup'
    cgroup.mkdir()
    (cgroup / 'cgroup.procs').write_text('99999999\n')
    (cgroup / 'cgroup.events').write_text('populated 1\n')
    (cgroup / 'cgroup.kill').write_text('')
    (cgroup / 'memory.events').write_text('max 0\noom_kill 0\n')
    PROCESSES[str(cgroup)] = scope.process
    scope.marker.write_text(json.dumps({'cgroup': str(cgroup), 'before': {'max': 0, 'oom_kill': 0},
                                        'child_pid': scope.process.pid}))
    wait = scope.process.wait
    def publish_result(*args, **kwargs):
        code = wait(*args, **kwargs)
        if scope.marker.exists():
            record = json.loads(scope.marker.read_text())
            record['child_returncode'] = code
            scope.marker.write_text(json.dumps(record))
        return code
    scope.process.wait = publish_result
    return scope.process


def kill(cgroup, unit=None):
    root = Path(cgroup)
    if not root.exists():
        return
    (root / 'cgroup.kill').write_text('1')
    child = PROCESSES.get(cgroup)
    if child is not None and child.poll() is None:
        child.kill()
    for procs in root.rglob('cgroup.procs'):
        procs.write_text('')
    (root / 'cgroup.events').write_text('populated 0\n')
