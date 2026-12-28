#!/usr/bin/env python3
"""Run one Codex worker (or, with --advisor, a read-only advisor) on a written brief."""

from __future__ import annotations

import argparse
from collections import deque
from contextlib import ExitStack
import ctypes
import fcntl
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import signal
import select
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from typing import Optional


def gateway_child_environment():
    """Load only the child environment; never source, log, or copy the key file.

    Kept local to each independently installed skill to avoid import-path coupling.
    """
    env = os.environ.copy()
    name = "PERSONAL_CODEX_GATEWAY_API_KEY"
    if name not in env:
        try:
            data = (Path.home() / ".config/personal-codex-router/codex-client.env").read_bytes()
            prefix = (name + "=").encode("ascii")
            value = data[len(prefix):-1]
            if (data.startswith(prefix) and data.endswith(b"\n") and value
                    and all(33 <= c <= 126 and c not in (34, 39) for c in value)):
                env[name] = value.decode("ascii")
        except OSError:
            pass
    return env

# Keep this lifecycle identical in both Codex launchers.
MEMORY_HIGH = "12G"
MEMORY_MAX = "16G"
MEMORY_SWAP_MAX = "2G"
SCOPE_START_TIMEOUT = 10.0
TERMINATE_GRACE = 10.0

def scope_processes(cgroup: str, excluded=(), errors=None, missing_is_empty=False) -> list[dict]:
    """Snapshot members, retaining unknown names and reporting incomplete reads."""
    import os

    errors = [] if errors is None else errors
    processes = {}
    if not cgroup:
        errors.append("missing cgroup")
        return []
    root = Path(cgroup)
    removed = False

    def read_error(exc):
        nonlocal removed
        # --collect removes the directory once the started scope is empty.
        # A missing membership file alone does not prove scope removal.
        if missing_is_empty and isinstance(exc, FileNotFoundError):
            try:
                root.stat()
            except FileNotFoundError:
                removed = True
                return
            except OSError as stat_error:
                errors.append(str(stat_error))
        errors.append(str(exc))

    # os.walk reports traversal failures; Path.rglob may silently skip them.
    files = [root / "cgroup.procs"]
    for directory, _, _ in os.walk(root, onerror=read_error):
        if Path(directory) != root:
            files.append(Path(directory) / "cgroup.procs")
    for file in files:
        try:
            values = file.read_text().split()
        except (OSError, UnicodeError) as exc:
            read_error(exc)
            continue
        for value in values:
            try:
                pid = int(value)
            except ValueError as exc:
                errors.append(str(exc))
                continue
            if pid in excluded:
                continue
            try:
                command = Path(f"/proc/{pid}/comm").read_text().strip()[:64]
            except (OSError, UnicodeError) as exc:
                # Membership is still known even when a name cannot be read.
                errors.append(str(exc))
                command = "<unknown>"
            processes[pid] = {"pid": pid, "command": command}
    return [] if removed else list(processes.values())


def memory_events(cgroup: str) -> dict:
    if not cgroup:
        return {}
    try:
        return dict((key, int(value)) for key, value in
                    (line.split() for line in Path(cgroup, "memory.events").read_text().splitlines()))
    except (OSError, ValueError):
        return {}


def kill_scope(cgroup: str, unit: str) -> None:
    def empty():
        if not cgroup:
            return False
        try:
            Path(cgroup).stat()
        except FileNotFoundError:
            return True  # --collect already removed the empty scope.
        except OSError:
            return False
        try:
            return "populated 0" in Path(cgroup, "cgroup.events").read_text().splitlines()
        except (OSError, UnicodeError):
            return False

    try:
        if not cgroup:
            raise OSError("missing cgroup")
        Path(cgroup, "cgroup.kill").write_text("1")
    except OSError:
        if empty():
            return
        try:
            subprocess.run(["systemctl", "--user", "kill", "--signal=SIGKILL", unit],
                           timeout=5, check=True, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as exc:
            if not empty():
                print(f"[cleanup] scope kill failed: {exc}", file=sys.stderr, flush=True)


# The supervisor owns Codex; the launcher owns the wrapper and the slot.
_SCOPE_ENTRY = r'''
import json, os, signal, subprocess, sys, threading, time
from pathlib import Path
marker = Path(sys.argv[1])
launcher_pid = int(sys.argv[2])
keep = sys.argv[3] == "1"
unit = sys.argv[4]
relative = next(line[3:] for line in Path("/proc/self/cgroup").read_text().splitlines()
                if line.startswith("0::"))
cgroup = Path("/sys/fs/cgroup" + relative)
def counters():
    try:
        return dict((key, int(value)) for key, value in
                    (line.split() for line in (cgroup / "memory.events").read_text().splitlines()))
    except (OSError, ValueError):
        return {}
record = {"cgroup": str(cgroup), "before": counters()}
lock = threading.Lock()
def save():
    with lock:
        temporary = marker.with_suffix(".tmp")
        temporary.write_text(json.dumps(record))
        os.replace(temporary, marker)
save()  # Publish the container before any child can exist.
stop = threading.Event()
try:
    child = subprocess.Popen(sys.argv[5:], start_new_session=True)
except OSError as exc:
    record["spawn_failed"] = str(exc)
    save()
    sys.exit(127)
pidfd = None
def leftovers():
    members = {}
    for directory, _, _ in os.walk(cgroup):
        try:
            pids = (Path(directory) / "cgroup.procs").read_text().split()
        except (OSError, UnicodeError):
            continue
        for value in pids:
            try:
                pid = int(value)
            except ValueError:
                continue
            if pid == os.getpid():
                continue
            try:
                command = Path(f"/proc/{pid}/comm").read_text().strip()[:64]
            except (OSError, UnicodeError):
                command = "<unknown>"
            members[pid] = {"pid": pid, "command": command}
    return list(members.values())
def kill_tree():
    for attempt in range(3):
        try:
            try:
                (cgroup / "cgroup.kill").write_text("1")
            except OSError:
                subprocess.run(["systemctl", "--user", "kill", "--signal=SIGKILL", unit],
                               timeout=5, check=True, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
            break
        except (OSError, subprocess.SubprocessError):
            if attempt == 0:
                if pidfd is not None:
                    try:
                        signal.pidfd_send_signal(pidfd, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            if attempt < 2:
                time.sleep(0.1)
            else:
                record["scope_kill_failed"] = "scope kill failed after three attempts; background processes may survive"
                print("[cleanup] " + record["scope_kill_failed"], file=sys.stderr, flush=True)
                try:
                    save()
                except OSError:
                    pass
def watch():
    while not stop.is_set():
        dead = False
        try:
            os.kill(launcher_pid, 0)
        except ProcessLookupError:
            dead = True
        values = counters()
        before = record["before"]
        oom = (values.get("oom_kill", 0) > before.get("oom_kill", 0)
               and values.get("max", 0) > before.get("max", 0))
        if dead or oom:
            record["after"] = values
            if not keep:
                record["leftover_processes"] = leftovers()
            try:
                save()
            except OSError:
                pass  # Recording failure must not prevent termination.
            if keep:
                child.kill()
            else:
                kill_tree()
            return
        stop.wait(0.1)
watcher = None
try:
    try:
        pidfd = os.pidfd_open(child.pid)
    except (AttributeError, OSError):
        pass  # Older Linux kernels/Python: cgroup cleanup remains authoritative.
    signal.signal(signal.SIGTERM, lambda *_: child.kill())
    record["child_pid"] = child.pid
    save()
    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    code = child.wait()
    stop.set()
    if watcher.ident is not None:
        watcher.join()  # Finish bounded watchdog retries before exiting.
    record["after"] = counters()
    record["child_returncode"] = code
    if not keep:
        record["leftover_processes"] = leftovers()
    save()
except BaseException as exc:
    child.kill()
    child.wait()
    print(f"[supervisor] child supervision failed: {exc}", file=sys.stderr, flush=True)
    record.pop("child_returncode", None)
    record["supervisor_failed"] = str(exc)
    try:
        save()  # Publish failure before the final scope kill kills this supervisor.
    except OSError:
        pass
    sys.exit(125)  # No completed child result means this is a supervisor failure.
finally:
    stop.set()
    if watcher is not None and watcher.ident is not None:
        watcher.join()
    if not keep:
        kill_tree()  # Last step also kills this supervisor, after publishing the result.
    if pidfd is not None:
        os.close(pidfd)
sys.exit(code)
'''


def build_scope_command(command: list[str], unit: str, marker: Path,
                        keep_processes: bool = False) -> list[str]:
    return ["systemd-run", "--user", "--scope", "--quiet", "--collect",
            "--expand-environment=no", "--unit=" + unit,
            "-p", "MemoryHigh=" + MEMORY_HIGH, "-p", "MemoryMax=" + MEMORY_MAX,
            "-p", "MemorySwapMax=" + MEMORY_SWAP_MAX, "-p", "OOMPolicy=continue", "--",
            sys.executable, "-c", _SCOPE_ENTRY, str(marker), str(os.getpid()),
            "1" if keep_processes else "0", unit, *command]


def signal_group(pid: int, signum: int) -> None:
    """Darwin returns EPERM for a group containing only unreaped zombies."""
    try:
        os.killpg(pid, signum)
    except PermissionError as error:
        if sys.platform != "darwin":
            raise
        try:
            rows = subprocess.check_output(["/bin/ps", "-A", "-o", "pgid=", "-o", "stat="],
                                           text=True, timeout=2).splitlines()
            if not rows:
                raise ValueError("empty process snapshot")
            members = [row.split() for row in rows]
            if any(len(row) != 2 for row in members):
                raise ValueError("invalid process snapshot")
            live = any(int(group) == pid and not state.startswith("Z") for group, state in members)
        except (OSError, subprocess.SubprocessError, ValueError):
            raise error
        if live:
            raise error
        raise ProcessLookupError("owned group has no live members") from None


def memory_scope_supported() -> bool:
    return sys.platform == "linux"


class MemoryScope:
    """Kill and verify the scoped subtree, then reap our wrapper before returning."""

    def __init__(self, command: list[str], label: str, keep_processes: bool = False):
        self.command = command
        self.label = label
        self.keep_processes = keep_processes
        self.directory = tempfile.TemporaryDirectory(prefix="codex-memory-")
        self.marker = Path(self.directory.name) / "started.json"
        self.unit = "codex-" + label + "-" + uuid.uuid4().hex + ".scope"
        self.scoped = True
        self.process = None
        self.record: dict = {}
        self.leftover_processes: dict = {}
        self.oom_killed = False
        self.startup_timed_out = False
        self.startup_failed = False
        self.supervisor_failed = False
        self.result = None
        self.old_sigterm = None
        if threading.current_thread() is threading.main_thread():
            self.old_sigterm = signal.signal(signal.SIGTERM, self._interrupted)

    @property
    def preserve_processes(self) -> bool:
        return self.keep_processes and not (self.startup_timed_out or self.startup_failed)

    def _interrupted(self, signum, frame) -> None:
        raise SystemExit(128 + signum)

    def sample(self) -> None:
        try:
            record = json.loads(self.marker.read_text())
            if isinstance(record, dict):
                self.record = record
        except (OSError, ValueError):
            pass
        before = self.record.get("before", {})
        after = (self.record["after"] if "after" in self.record else
                 memory_events(self.record["cgroup"]) if self.record.get("cgroup") else {})
        self.oom_killed |= (after.get("oom_kill", 0) > before.get("oom_kill", 0)
                           and after.get("max", 0) > before.get("max", 0))

    def start(self, **kwargs) -> subprocess.Popen:
        wrapped = build_scope_command(self.command, self.unit, self.marker, self.keep_processes)
        reason = "scope did not start"
        try:
            if not memory_scope_supported():
                raise OSError("systemd memory scopes are Linux-only; memory limits and verified subtree cleanup unavailable")
            self.process = subprocess.Popen(wrapped, start_new_session=True, **kwargs)
        except OSError as exc:
            reason = str(exc)
        else:
            deadline = time.monotonic() + SCOPE_START_TIMEOUT
            while True:
                self.sample()
                if self.record.get("cgroup") and self.record.get("child_pid"):
                    return self.process
                if self.process.poll() is not None:
                    self.process.wait()
                    self.sample()  # Startup may have been published between sample and poll.
                    self.startup_failed = not (self.record.get("spawn_failed") is not None
                                               or (self.record.get("cgroup") and self.record.get("child_pid")))
                    return self.process  # A markerless exit cannot prove no child started.
                if time.monotonic() >= deadline:
                    self.startup_timed_out = True
                    self.terminate()
                    self.process.wait()
                    return self.process  # Unresolved startup must never launch another copy.
                time.sleep(0.02)
        print("[memory] user scope unavailable; running unwrapped (" +
              " ".join(reason.split())[:180] + ")", file=sys.stderr, flush=True)
        self.scoped = False
        stderr_file = kwargs.get("stderr")
        if hasattr(stderr_file, "truncate"):
            stderr_file.seek(0)
            stderr_file.truncate()
        self.process = subprocess.Popen(self.command, start_new_session=True, **kwargs)
        return self.process

    def _snapshot_leftovers(self) -> None:
        if self.scoped and self.record.get("cgroup"):
            self.leftover_processes.update((p["pid"], p) for p in
                scope_processes(self.record["cgroup"], missing_is_empty=True))

    def terminate(self) -> None:
        """Request termination using only our Popen handle or the owned cgroup."""
        self.sample()
        if self.process is None or self.process.poll() is not None:
            return
        self._snapshot_leftovers()
        if self.scoped and not self.preserve_processes:
            # Let the supervisor stop its child even if both scope kills fail.
            self.process.send_signal(signal.SIGTERM)
            try:
                self.process.wait(timeout=TERMINATE_GRACE)
            except subprocess.TimeoutExpired:
                pass
            kill_scope(self.record.get("cgroup", ""), self.unit)
            if self.process.poll() is None:
                self.process.kill()  # Reap our wrapper even if the scope kill failed.
        elif self.preserve_processes:
            self.process.send_signal(signal.SIGTERM)
            try:
                self.process.wait(timeout=TERMINATE_GRACE)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        else:
            try:
                signal_group(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.process.kill()

    def wait(self) -> int:
        code = self.process.wait()
        self.sample()
        self.supervisor_failed = bool(self.scoped and (
            self.record.get("supervisor_failed") is not None
            or (self.record.get("child_pid") and "child_returncode" not in self.record)
            or (code == 125 and self.record.get("child_returncode") != 125)))
        code = 125 if self.supervisor_failed else self.record.get("child_returncode", code)
        return code or (1 if self.startup_failed or self.oom_killed else 0)

    def error(self) -> Optional[str]:
        self.sample()
        if self.oom_killed:
            return f"{self.label} killed: exceeded {MEMORY_MAX} memory limit"
        if self.startup_timed_out:
            return f"{self.label}: scope startup timed out"
        if self.record.get("spawn_failed") is not None:
            return f"{self.label}: child spawn failed: {self.record['spawn_failed']}"
        if self.startup_failed:
            return f"{self.label}: scope exited without confirming child startup"
        if self.supervisor_failed:
            return f"{self.label}: child supervisor failed"
        return None

    def cleanup_result(self) -> dict:
        return self.result or {"keep_processes": self.keep_processes, "cleanup_guaranteed": False,
                               "leftover_processes": [], "leftover_processes_remaining": []}

    def close(self) -> None:
        if self.result is not None:
            return
        # An interrupt during cleanup must propagate, not restart cleanup in an outer finally.
        self.result = self.cleanup_result()
        try:
            if not self.scoped and not self.preserve_processes and self.process is not None:
                try:
                    signal_group(self.process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                else:
                    time.sleep(0.1)
                    try:
                        signal_group(self.process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            self.terminate()
            self.sample()  # Read final counters before removing the marker.
            cgroup = self.record.get("cgroup", "") if self.scoped else ""
            self.leftover_processes.update((p["pid"], p) for p in
                                           self.record.get("leftover_processes", []))
            self._snapshot_leftovers()
            self.result["leftover_processes"] = list(self.leftover_processes.values())
            empty = False
            if cgroup and not self.preserve_processes:
                kill_scope(cgroup, self.unit)
                next_notice = time.monotonic() + 10
                while True:
                    now = time.monotonic()
                    if now >= next_notice:
                        self._snapshot_leftovers()
                        kill_scope(cgroup, self.unit)
                        members = scope_processes(cgroup, missing_is_empty=True)
                        names = " ".join(f"{p['pid']}({p['command']})" for p in members)
                        print(f"[cleanup] scope still has {len(members)} processes: {names}",
                              file=sys.stderr, flush=True)
                        next_notice = now + 10
                    try:
                        empty = "populated 0" in Path(cgroup, "cgroup.events").read_text().splitlines()
                    except FileNotFoundError:
                        try:
                            Path(cgroup).stat()
                        except FileNotFoundError:
                            empty = True
                        except OSError:
                            pass
                    except (OSError, UnicodeError):
                        pass  # Failed inspection cannot establish emptiness.
                    if empty:
                        break
                    time.sleep(0.1)
            if self.process is not None:
                self.process.wait()
            remaining = scope_processes(cgroup, missing_is_empty=True) if cgroup and not empty else []
            self.result = {"keep_processes": self.keep_processes,
                           "startup_timed_out": self.startup_timed_out,
                           "startup_failed": self.startup_failed,
                           "supervisor_failed": self.supervisor_failed,
                           "oom_killed": self.oom_killed,
                           "cleanup_guaranteed": self.scoped and not self.preserve_processes and empty,
                           "leftover_processes": list(self.leftover_processes.values()),
                           "leftover_processes_remaining": remaining}
        finally:
            if self.old_sigterm is not None:
                signal.signal(signal.SIGTERM, self.old_sigterm)
            self.directory.cleanup()


class StallDetector:
    """Require a full quiet, low-CPU window; sample the scope at most every 30s."""

    def __init__(self, scope: MemoryScope, minutes: float):
        scope.sample()
        self.cgroup = scope.record.get("cgroup", "") if scope.scoped else ""
        self.enabled = bool(minutes > 0 and self.cgroup)
        self.window = minutes * 60
        self.next_check = 0.0
        self.quiet_since = time.monotonic()
        self.samples = deque()
        self.last_event = None
        self.stalled_after_seconds = None

    def event(self, event) -> None:
        self.samples.clear()  # Next scheduled CPU sample starts a fresh full window.
        self.quiet_since = time.monotonic()
        item = event.get("item", {}) if isinstance(event, dict) else {}
        item = item if isinstance(item, dict) else {}
        event = event if isinstance(event, dict) else {}
        excerpt = item.get("text") or item.get("command") or event.get("message") or ""
        self.last_event = {"type": event.get("type"), "item_type": item.get("type"),
                           "excerpt": " ".join(str(excerpt).split())[:200]}

    def check(self) -> bool:
        now = time.monotonic()
        if not self.enabled or now < self.next_check:
            return False
        self.next_check = now + 30
        try:
            usage = dict(line.split() for line in Path(self.cgroup, "cpu.stat").read_text().splitlines())
            cpu = int(usage["usage_usec"])
            # Include nested cgroups; unreadable membership cannot rule out heavy.
            def failed(exc):
                raise exc
            heavy = False
            for directory, _, _ in os.walk(self.cgroup, onerror=failed):
                for pid in Path(directory, "cgroup.procs").read_text().split():
                    try:
                        comm = Path(f"/proc/{int(pid)}/comm").read_text().strip()
                    except FileNotFoundError:
                        continue  # Process exited between membership and comm reads.
                    heavy |= comm == "heavy"
        except (OSError, UnicodeError, ValueError, KeyError):
            self.samples.clear()  # Missing evidence must not kill a healthy run.
            self.quiet_since = now
            return False
        if heavy:
            self.samples.clear()
            self.quiet_since = now
            return False
        self.samples.append((now, cpu))
        while len(self.samples) > 1 and self.samples[1][0] <= now - self.window:
            self.samples.popleft()
        since, before = self.samples[0]
        elapsed = now - since
        if elapsed >= self.window and 0 <= cpu - before < elapsed * 10_000:
            self.stalled_after_seconds = round(now - self.quiet_since, 1)
            return True
        return False

    def result(self) -> dict:
        return {"stall_detection": self.enabled,
                "stalled": self.stalled_after_seconds is not None,
                "stalled_after_seconds": self.stalled_after_seconds, "last_event": self.last_event}


OPENAI_PAUSED = Path.home() / ".local/state/openai-paused"  # set by bin/openai-use
WORKER_MODEL = "gpt-6.3-astra"
WORKER_REASONING_EFFORT = "high"
CHROME_MODEL = "gpt-6.1-terra"
CHROME_REASONING_EFFORT = "medium"
THREE_D_MODEL = WORKER_MODEL
THREE_D_REASONING_EFFORT = "xhigh"
ADVISOR_MODEL = WORKER_MODEL
ADVISOR_MODELS = (ADVISOR_MODEL,)
ADVISOR_REASONING_EFFORT = "xhigh"
# Machine-wide agent slots shared with advisors, review passes and Claude subagents
# (see ~/.claude/hooks/agent_slot.py, which uses the same directory and limit).
DEFAULT_AGENT_SLOTS = 10
UNAVAILABLE_RETURN_CODE = 5
TIMEOUT_RETURN_CODE = 124
STALLED_RETURN_CODE = 6
RATE_LIMIT_RETRY_WAITS = (30.0, 90.0, 180.0)
_RATE_LIMIT_PATTERN = re.compile(
    r"(?:\b429\b|too\s+many\s+requests|rate\s+limit\s+exceeded|"
    r"rate_limit_exceeded|rate_limit_error)", re.IGNORECASE)
_OVERLOAD_PATTERN = re.compile(
    r"(?:\bserver_is_overloaded\b|\bservers\s+are\s+currently\s+overloaded\b|"
    r"\bmodel\s+is\s+at\s+capacity\b)", re.IGNORECASE)
_USAGE_EXHAUSTION_PATTERN = re.compile(
    r"(?:usage[\s_-]*limit|quota|usage[\s_-]*not[\s_-]*included|"
    r"credits?|(?:weekly|5[\s_-]*hour|plan)[\s_-]*limit|"
    r"limit[\s_-]*(?:reached|exceeded)[^\n]{0,80}"
    r"(?:weekly|5[\s_-]*hour|credits?|plan)|"
    r"upgrade(?:[\s_-]+your)?[\s_-]+plan|upgrade[\s_-]+to)", re.IGNORECASE)


def transient_failure_reason(error_text: str) -> str | None:
    """Classify retryable capacity/rate failures while keeping quota terminal."""
    if _USAGE_EXHAUSTION_PATTERN.search(error_text):
        return None
    if _OVERLOAD_PATTERN.search(error_text):
        return "overloaded"
    if _RATE_LIMIT_PATTERN.search(error_text):
        return "rate_limited"
    return None


def is_transient_rate_limit(error_text: str) -> bool:
    """Classify transient rate-limit or capacity failures."""
    return transient_failure_reason(error_text) is not None


def event_shows_work(event: dict) -> bool:
    """Treat every model item as work, including new tools, but not diagnostics."""
    if not isinstance(event, dict):
        return True  # Unknown output cannot prove the model never started.
    item = event.get("item")
    return (event.get("type") in ("item.started", "item.updated", "item.completed")
            and isinstance(item, dict) and bool(item.get("type"))
            and item["type"] != "error")


def attempt_did_work(outcome: dict, report: str) -> bool:
    """Use the same work evidence for retry safety and unavailable verdicts."""
    return bool(outcome["worked"] or report.strip())


WORKER_PREAMBLE = """You are a worker agent. An orchestrator wrote the brief below and will review your result.

- Do the task in the brief, within the current working directory and any directories it names.
- Do not commit, push, stash, reset, rebase, or create branches, and do not discard changes you did not make, unless the brief explicitly says to.
- Do not run review-fix-loop or other review loops; the orchestrator handles review.
- If the brief is ambiguous, make the most reasonable choice and say so in your report.
- Before you finish, stop any servers, watchers, or other background processes you started. Leftovers will be stopped automatically when you finish.
- Finish with a concise report: what you changed (files), commands and tests you ran with their results, and anything unfinished, uncertain, or needing a decision.

--- BRIEF ---
"""

ADVISOR_PREAMBLE = """You are an advisor. An orchestrator is stuck on the problem below and wants an independent second opinion.

- Investigate as much as you need: read code, logs, and docs, and run read-only commands.
- Do not change anything: no edits, commits, installs, or state-changing commands.
- Think independently. Do not simply accept the orchestrator's framing or earlier conclusions; say so if you think they are asking the wrong question.
- Finish with: your diagnosis or recommendation, the evidence for it, your confidence, the main alternatives you considered and why you rejected them, and what evidence would change your mind.

--- PROBLEM ---
"""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cd", help="Working directory for the worker.")
    parser.add_argument("--brief", help="File containing the task brief.")
    parser.add_argument("--read-only", action="store_true", default=None,
                        help="Read-only sandbox, for research and analysis that must not edit files.")
    parser.add_argument("--network", action="store_true", default=None,
                        help="Allow network access inside the write sandbox (package installs, fetches).")
    parser.add_argument("--add-dir", action="append",
                        help="Extra writable directory (repeatable).")
    parser.add_argument("--output-dir", help="Parent directory for this run's files; must be outside --cd.")
    parser.add_argument("--timeout", type=float, help="Stop the worker after this many seconds.")
    parser.add_argument("--stall-minutes", type=float, default=20,
                        help="Stop a scoped run after a quiet, low-CPU window (default: 20; 0 disables).")
    parser.add_argument("--keep-processes", action="store_true",
                        help="Keep and report background processes after the worker exits.")
    parser.add_argument("--quiet", action="store_true",
                        help="Don't print live progress lines to stderr (they're on by default).")
    role = parser.add_mutually_exclusive_group()
    role.add_argument("--advisor", action="store_true",
                      help="Consult the advisor model read-only for a second opinion instead of doing work.")
    role.add_argument("--chrome", action="store_true",
                      help=f"Run Chrome work with {CHROME_MODEL} at {CHROME_REASONING_EFFORT} effort.")
    role.add_argument("--three-d", "--complex", action="store_true",
                      help=f"Run complex or visual work with {THREE_D_MODEL} at {THREE_D_REASONING_EFFORT} effort.")
    parser.add_argument("--advisor-model", choices=ADVISOR_MODELS,
                        help="With --advisor: which Astra model to consult (default: %s)." % ADVISOR_MODEL)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--resume", help="Previous worker output directory or result.json.")
    action.add_argument("--forget", help="Delete the stored worker thread.")
    args = parser.parse_args()
    args.execution_overrides = any(value is not None for value in
                                   (args.cd, args.read_only, args.network, args.add_dir))
    args.read_only = bool(args.read_only)
    args.network = bool(args.network)
    args.add_dir = args.add_dir or []
    if not args.forget and (not args.brief or (not args.resume and not args.cd)):
        parser.error("--brief is required, and fresh workers require --cd")
    if not 0 <= args.stall_minutes < float("inf"):
        parser.error("--stall-minutes must be finite and nonnegative")
    if args.advisor_model and not args.advisor:
        parser.error("--advisor-model requires --advisor")
    return args


def codex_service_tier() -> str:
    return os.environ.get("CODEX_SERVICE_TIER", os.environ.get("SOL_SERVICE_TIER", "default"))


def build_worker_command(cwd: Path, report_path: Path, read_only: bool = False,
                         network: bool = False, add_dirs: tuple[str, ...] = (),
                         advisor: bool = False, service_tier: Optional[str] = None,
                         thread_id: Optional[str] = None, model: Optional[str] = None,
                         effort: Optional[str] = None) -> list[str]:
    model = model or (ADVISOR_MODEL if advisor else WORKER_MODEL)
    effort = effort or (ADVISOR_REASONING_EFFORT if advisor else WORKER_REASONING_EFFORT)
    service_tier = "default" if advisor else (service_tier if service_tier is not None
                                              else codex_service_tier())
    read_only = read_only or advisor
    command = ["codex", "exec", "--json", "--skip-git-repo-check",
               "-C", str(cwd), "-o", str(report_path),
               "-m", model,
               "-c", "model_reasoning_effort=" + json.dumps(effort),
               "-c", "service_tier=" + json.dumps(service_tier),
               "-s", "read-only" if read_only else "workspace-write"]
    if advisor:
        command.append("--ephemeral")
    command.extend(["-c", "sandbox_workspace_write.network_access=" +
                    str(bool(network and not read_only)).lower()])
    for directory in add_dirs:
        command.extend(["--add-dir", directory])
    if thread_id:
        command.extend(["resume", thread_id])
    command.append("-")  # the prompt arrives on stdin, which then closes
    return command


def event_error_text(event: dict) -> Optional[str]:
    if not isinstance(event, dict):
        return None
    if event.get("type") == "error":
        return str(event.get("message") or event)
    if event.get("type") == "turn.failed":
        error = event.get("error")
        return str(error.get("message") if isinstance(error, dict) else error or event)
    return None


def git_status(cwd: Path) -> Optional[list[str]]:
    try:
        completed = subprocess.run(["git", "status", "--porcelain"], cwd=cwd, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, text=True, check=False)
    except OSError:
        return None
    return completed.stdout.splitlines() if completed.returncode == 0 else None


def one_line(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def shell_command(command: str) -> str:
    """Strip Codex's `/bin/bash -lc '...'` wrapper for display."""
    for prefix in ("/bin/bash -lc ", "/bin/bash -c ", "bash -lc "):
        if command.startswith(prefix):
            command = command[len(prefix):]
            if len(command) > 1 and command[0] == command[-1] and command[0] in "\"'":
                command = command[1:-1]
            break
    return command


def progress_line(event: dict, base: Optional[Path] = None) -> Optional[str]:
    """A readable one-line description of a Codex event, or None to skip it."""
    if not isinstance(event, dict):
        return None
    kind = event.get("type")
    if kind == "error" or kind == "turn.failed":
        return "⚠ " + one_line(event_error_text(event) or "error", 300)
    item = event.get("item") if isinstance(event.get("item"), dict) else None
    if not item:
        return None
    item_type = item.get("type")
    if item_type == "command_execution":
        command = one_line(shell_command(str(item.get("command", ""))), 200)
        if kind == "item.started":
            return "▶ " + command
        if kind == "item.completed":
            exit_code = item.get("exit_code")
            return ("✓ " if exit_code == 0 else f"✗ exit {exit_code}: ") + command
        return None
    if kind != "item.completed":
        return None
    if item_type == "agent_message":
        return "💬 " + one_line(item.get("text", ""), 400)
    if item_type == "reasoning":
        return "💭 " + one_line(item.get("text", ""), 400)
    if item_type == "file_change":
        changes = item.get("changes") or []
        prefix = f"{base}{os.sep}" if base else None
        paths = [str(c.get("path", "?")) for c in changes if isinstance(c, dict)]
        paths = [path[len(prefix):] if prefix and path.startswith(prefix) else path for path in paths]
        return "✎ " + one_line(", ".join(paths) or "files changed", 300)
    if item_type == "mcp_tool_call":
        arguments = item.get("arguments") if isinstance(item.get("arguments"), dict) else {}
        label = arguments.get("title") or f"{item.get('server', '')}.{item.get('tool', '')}"
        return "🌐 " + one_line(label, 200)
    if item_type == "web_search":
        return "🔎 " + one_line(item.get("query", ""), 200)
    if item_type == "todo_list":
        items = item.get("items") or []
        done = sum(1 for t in items if isinstance(t, dict) and t.get("completed"))
        return f"☑ plan: {done}/{len(items)} steps done"
    return None


def available_gib() -> float:
    """Available/reclaimable RAM in GiB on Linux or macOS (inf if unreadable)."""
    if sys.platform == "darwin":
        try:
            report = subprocess.check_output(["/usr/bin/memory_pressure", "-Q"],
                                             text=True, timeout=2)
            percent = next(float(line.split(":", 1)[1].strip().rstrip("%"))
                           for line in report.splitlines()
                           if line.startswith("System-wide memory free percentage:"))
            total = int(subprocess.check_output(["/usr/sbin/sysctl", "-n", "hw.memsize"],
                                                text=True, timeout=2))
            if not 0 <= percent <= 100 or total <= 0:
                raise ValueError("invalid memory reading")
            return total * percent / 100 / 1024**3
        except (OSError, subprocess.SubprocessError, ValueError, StopIteration):
            return float("inf")
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 1048576
    except (OSError, ValueError, IndexError):
        pass
    return float("inf")


def acquire_slot(limit: Optional[int] = None, slots_dir: Optional[Path] = None,
                 poll_seconds: float = 2.0, on_wait=None, project=None):
    """Use the shared machine-wide limiter; omitted projects remain normal."""
    path = Path.home() / ".claude" / "hooks" / "agent_slot.py"
    spec = importlib.util.spec_from_file_location("agent_slot", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.acquire_slot(poll_seconds=poll_seconds, on_wait=on_wait,
                               project=project, limit=limit or None, directory=slots_dir or None,
                               memory_probe=available_gib)


def process_lines(process: subprocess.Popen, on_tick=None):
    """Drain events without waiting forever on stdout inherited by a server."""
    pending = b""
    exited_at = None
    eof = False
    while True:
        if on_tick is not None:
            on_tick()
        if process.poll() is not None:
            if exited_at is None:
                exited_at = time.monotonic()
            elif time.monotonic() - exited_at >= 0.2:
                # Drain buffered Codex events, but bound a retained server's output.
                break
        if eof:
            if process.poll() is not None:
                break
            time.sleep(0.1)
            continue
        ready, _, _ = select.select([process.stdout], [], [], 0.1)
        if ready:
            chunk = os.read(process.stdout.fileno(), 65536)
            if not chunk:
                eof = True
                continue
            pending += chunk
            while b"\n" in pending:
                line, pending = pending.split(b"\n", 1)
                yield (line + b"\n").decode("utf-8", errors="replace")
        elif process.poll() is not None:
            break
    if pending:
        yield pending.decode("utf-8", errors="replace")


def run_worker(command: list[str], brief_text: str, events_path: Path,
               timeout: Optional[float], show_progress: bool, base: Optional[Path] = None,
               keep_processes: bool = False, stall_minutes: float = 20,
               env: Optional[dict] = None, on_thread=None) -> dict:
    """Run codex, recording events; returns returncode, errors, whether the worker did any work, timeout."""
    errors: list[str] = []
    worked = False
    thread_id = None
    thread_conflict = False
    timed_out = False
    scope = MemoryScope(command, "worker", keep_processes)
    try:
        with tempfile.TemporaryFile("w+") as stdin_file, tempfile.TemporaryFile("w+") as stderr_file, \
                events_path.open("w", encoding="utf-8") as events_file:
            stdin_file.write(brief_text)
            stdin_file.seek(0)
            started = time.monotonic()
            deadline = started + timeout if timeout else None
            process = scope.start(stdin=stdin_file, stdout=subprocess.PIPE,
                                  stderr=stderr_file, text=True, env=env)
            timed_out = scope.startup_timed_out
            assert process.stdout is not None
            detector = StallDetector(scope, stall_minutes)

            def check_timeout() -> None:
                nonlocal timed_out
                if not timed_out and process.poll() is None and deadline and time.monotonic() >= deadline:
                    timed_out = True
                    scope.terminate()
                elif (not timed_out and process.poll() is None
                      and not select.select([process.stdout], [], [], 0)[0] and detector.check()):
                    scope.terminate()

            try:
                for line in process_lines(process, on_tick=check_timeout):
                    events_file.write(line)
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    detector.event(event)
                    if isinstance(event, dict) and event.get("type") == "thread.started":
                        emitted = event.get("thread_id")
                        if thread_id is None:
                            thread_id = emitted.lower() if valid_thread_id(emitted) else emitted
                            if on_thread is not None:
                                on_thread(emitted)
                        elif (emitted.lower() if valid_thread_id(emitted) else emitted) != thread_id:
                            errors.append("Conflicting thread.started IDs")
                            thread_conflict = True
                    if event_shows_work(event):
                        worked = True
                    error = event_error_text(event)
                    if error:
                        errors.append(error)
                    if show_progress:
                        progress = progress_line(event, base)
                        if progress:
                            elapsed = int(time.monotonic() - started)
                            print(f"[{elapsed // 60:02d}:{elapsed % 60:02d}] {progress}", file=sys.stderr, flush=True)
                returncode = scope.wait()
            finally:
                scope.close()
                process.stdout.close()
            if thread_conflict:
                returncode = 1
            memory_error = scope.error()
            if memory_error:
                returncode = returncode or 1
                errors.append(memory_error)
            stderr_file.seek(0)
            stderr_text = stderr_file.read().strip()
    finally:
        scope.close()
    if stderr_text and returncode != 0:
        errors.append(stderr_text[-2000:])
    return {"returncode": returncode, "errors": errors, "worked": worked, "timed_out": timed_out,
            "thread_id": thread_id, "thread_mismatch": thread_conflict,
            **scope.cleanup_result(), **detector.result()}


RESUME_PREAMBLE = """Continue your worker task. The original worker preamble's rules still apply.
Stop background processes before finishing unless this follow-up asks to keep them; report changes, checks and unfinished work concisely.

--- FOLLOW-UP ---
"""


def valid_thread_id(value) -> bool:
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value.lower()
    except ValueError:
        return False


def load_previous(path: str) -> tuple[Path, dict]:
    result_path = Path(path).expanduser().resolve()
    if result_path.is_dir():
        result_path /= "result.json"
    try:
        previous = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Cannot read previous worker result: {exc}") from exc
    if not isinstance(previous, dict) or previous.get("role") != "worker":
        raise ValueError("Only worker results can be resumed or forgotten; advisors are ephemeral")
    if not valid_thread_id(previous.get("thread_id")):
        raise ValueError("Previous worker has no valid UUID thread_id")
    previous["thread_id"] = previous["thread_id"].lower()
    home = previous.get("codex_home")
    if not isinstance(home, str) or not Path(home).is_absolute() or not Path(home).is_dir():
        raise ValueError("Previous worker codex_home must be an existing absolute directory")
    previous["codex_home"] = str(Path(home).resolve())
    return result_path, previous


def thread_directory() -> Path:
    return Path(os.environ.get("AGENT_SLOTS_DIR", str(Path.home() / ".cache/agent-slots")))


def lock_thread(thread_id: str):
    thread_id = thread_id.lower()
    # Keep the existing lock and marker paths so older workers can still resume safely.
    directory = thread_directory() / "sol-thread-locks"
    directory.mkdir(parents=True, exist_ok=True)
    handle = (directory / (thread_id + ".lock")).open("a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        raise ValueError(f"Worker thread {thread_id} is already running or being deleted") from exc
    return handle


def thread_marker(thread_id: str) -> Path:
    return thread_directory() / "sol-threads" / (thread_id.lower() + ".json")


def register_thread(thread_id: str, codex_home: str) -> None:
    """Persist ownership immediately, without a shared lock or extending its lifetime."""
    path = thread_marker(thread_id)
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            return
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as output:
            temporary = Path(output.name)
            json.dump({"thread_id": thread_id.lower(), "codex_home": codex_home,
                       "created_at": time.time()}, output)
            output.write("\n")
        os.replace(temporary, path)
    except (OSError, ValueError, TypeError) as exc:
        print(f"[threads] could not register worker: {one_line(exc, 180)}", file=sys.stderr)
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError as exc:
                print(f"[threads] marker cleanup failed: {one_line(exc, 180)}", file=sys.stderr)


def delete_thread(thread_id: str, codex_home: str) -> subprocess.CompletedProcess:
    command = ["codex", "delete", "--force", thread_id]
    launcher_pid = os.getpid()
    libc = ctypes.CDLL(None, use_errno=True) if sys.platform == "linux" else None

    def parent_death_signal():
        if libc.prctl(1, signal.SIGKILL, 0, 0, 0) != 0:  # PR_SET_PDEATHSIG
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error))
        # Cover the parent dying between fork and prctl.
        if os.getppid() != launcher_pid:
            os.kill(os.getpid(), signal.SIGKILL)

    def interrupted(signum, frame):
        raise SystemExit(128 + signum)

    process = None
    handles_signals = threading.current_thread() is threading.main_thread()
    old_sigterm = signal.signal(signal.SIGTERM, interrupted) if handles_signals else None
    try:
        process = subprocess.Popen(command, env={**gateway_child_environment(), "CODEX_HOME": codex_home},
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   preexec_fn=parent_death_signal if libc is not None else None)
        stdout, stderr = process.communicate(timeout=30)
        return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
    finally:
        if handles_signals:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
        try:
            if process is not None:
                if process.poll() is None:
                    process.kill()
                process.wait()
                process.stdout.close()
                process.stderr.close()
        finally:
            if handles_signals:
                signal.signal(signal.SIGTERM, old_sigterm)


def prune_threads() -> None:
    try:
        markers = list((thread_directory() / "sol-threads").glob("*.json"))
    except OSError as exc:
        print(f"[threads] pruning unavailable: {one_line(exc, 180)}", file=sys.stderr)
        return
    for marker in markers:
        try:
            if not valid_thread_id(marker.stem):
                continue
            record = json.loads(marker.read_text())
            if (not isinstance(record, dict) or record.get("thread_id") != marker.stem
                    or type(record.get("created_at")) not in (int, float)
                    or not math.isfinite(record["created_at"])):
                continue
            if record["created_at"] >= time.time() - 7 * 86400:
                continue
            home = record.get("codex_home")
            if not isinstance(home, str) or not Path(home).is_absolute():
                continue
            with lock_thread(record["thread_id"]):
                # Another pruner or launch may have changed ownership while we waited.
                if not marker.exists() or json.loads(marker.read_text()) != record:
                    continue
                deleted = delete_thread(record["thread_id"], home)
                if deleted.returncode:
                    raise ValueError(deleted.stderr or deleted.stdout or "delete failed")
                marker.unlink(missing_ok=True)
        except ValueError as exc:
            print(f"[threads] prune skipped: {one_line(exc, 180)}", file=sys.stderr)
        except (OSError, TypeError, subprocess.SubprocessError) as exc:
            print(f"[threads] prune failed: {one_line(exc, 180)}", file=sys.stderr)


def codex_version() -> Optional[str]:
    try:
        version = subprocess.run(["codex", "--version"], capture_output=True, text=True,
                                 timeout=5, check=False, env=gateway_child_environment())
        return version.stdout.strip() if version.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def failed_result(message: str) -> int:
    print(json.dumps({"status": "failed", "message": message, "errors": [message]}, indent=2))
    return 1


def main() -> int:
    args = parse_args()
    with ExitStack() as locks:
        previous = None
        previous_path = None
        try:
            if args.resume or args.forget:
                previous_path, previous = load_previous(args.resume or args.forget)
                if args.resume:
                    if args.execution_overrides or args.advisor or args.chrome or args.three_d:
                        raise ValueError("Resume inherits execution settings; omit --cd, --read-only, --network, --add-dir, --advisor, --chrome, --complex and --three-d")
                    required = {"cwd": str, "read_only": bool, "network": bool, "add_dirs": list,
                                "model": str, "reasoning_effort": str, "requested_service_tier": str}
                    if any(not isinstance(previous.get(key), kind) for key, kind in required.items()):
                        raise ValueError("Previous worker result is missing valid resume settings")
                    if not Path(previous["cwd"]).is_absolute() or not Path(previous["cwd"]).is_dir():
                        raise ValueError("Previous worker cwd must be an existing absolute directory")
                    if not all(previous[key] for key in ("model", "reasoning_effort", "requested_service_tier")):
                        raise ValueError("Previous worker has empty model, effort or service tier")
                    if not all(isinstance(directory, str) for directory in previous["add_dirs"]):
                        raise ValueError("Previous worker has invalid add_dirs")
                    args.cd = previous["cwd"]
                    args.read_only = previous["read_only"]
                    args.network = previous["network"]
                    args.add_dir = previous["add_dirs"]
                locks.enter_context(lock_thread(previous["thread_id"]))
        except (OSError, ValueError) as exc:
            return failed_result(str(exc))
        # Protect the requested thread before pruning, including an old follow-up.
        prune_threads()
        if args.forget:
            try:
                deleted = delete_thread(previous["thread_id"], previous["codex_home"])
                if deleted.returncode:
                    return failed_result(deleted.stderr or deleted.stdout or "codex delete failed")
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                return failed_result(str(exc))
            try:
                thread_marker(previous["thread_id"]).unlink(missing_ok=True)
            except (OSError, ValueError, TypeError) as exc:
                print(f"[threads] marker cleanup failed: {one_line(exc, 180)}", file=sys.stderr)
            print(json.dumps({"status": "forgotten", "thread_id": previous["thread_id"],
                              "codex_home": previous["codex_home"], "message": deleted.stdout.strip()}, indent=2))
            return 0
        return launch(args, previous, previous_path, locks)


def launch(args, previous, previous_path, locks) -> int:
    terra = previous["model"] == CHROME_MODEL if previous else args.chrome
    if OPENAI_PAUSED.exists() and not terra:
        return failed_result("OpenAI is paused by the user, except Terra for Chrome (`openai-use status`). Use the "
                             "\"Claude only\" column of your Models table: the native `advisor` agent for advice, "
                             "and do the rest yourself or with a Claude worker.")
    cwd = Path(args.cd).expanduser().resolve()
    if not cwd.is_dir():
        print(f"Working directory does not exist: {cwd}", file=sys.stderr)
        return 2
    brief_text = Path(args.brief).expanduser().read_text(encoding="utf-8")
    if not brief_text.strip():
        print("Brief is empty", file=sys.stderr)
        return 2
    output_parent = Path(args.output_dir or tempfile.gettempdir()).expanduser().resolve()
    if output_parent == cwd or cwd in output_parent.parents:
        print("Output directory must be outside the worker's directory", file=sys.stderr)
        return 2
    output_parent.mkdir(parents=True, exist_ok=True)
    output_dir = Path(tempfile.mkdtemp(prefix="codex-worker-", dir=output_parent))
    report_path = output_dir / "report.md"
    events_path = output_dir / "events.jsonl"
    service_tier = "default" if args.advisor else codex_service_tier()
    model = previous["model"] if previous else ((args.advisor_model or ADVISOR_MODEL) if args.advisor else
                                               THREE_D_MODEL if args.three_d else
                                               CHROME_MODEL if args.chrome else WORKER_MODEL)
    effort = previous["reasoning_effort"] if previous else (ADVISOR_REASONING_EFFORT if args.advisor else
                                                          THREE_D_REASONING_EFFORT if args.three_d else
                                                          CHROME_REASONING_EFFORT if args.chrome else WORKER_REASONING_EFFORT)
    if previous:
        service_tier = previous["requested_service_tier"]
    codex_home = previous["codex_home"] if previous else str(Path(os.environ.get("CODEX_HOME", "~/.codex")).expanduser().resolve())
    version = codex_version()
    preamble = RESUME_PREAMBLE if previous else (ADVISOR_PREAMBLE if args.advisor else WORKER_PREAMBLE)
    held_threads = set()

    def remember_thread(thread_id):
        if args.advisor or not valid_thread_id(thread_id):
            return
        thread_id = thread_id.lower()
        if previous and thread_id != previous["thread_id"]:
            return
        if not previous and thread_id not in held_threads:
            locks.enter_context(lock_thread(thread_id))
            held_threads.add(thread_id)
        register_thread(thread_id, codex_home)

    read_only = args.read_only or args.advisor
    if args.keep_processes and not args.advisor:
        preamble = preamble.replace(
            "stop any servers, watchers, or other background processes you started. "
            "Leftovers will be stopped automatically when you finish.",
            "stop background processes except those the brief asks to keep. "
            "The launcher will keep background processes; name each retained process with its port in your report.",
        )

    started = time.monotonic()
    def announce_wait(reason: str) -> None:
        if not args.quiet:
            print(f"[queue] {reason}; waiting for a free slot…", file=sys.stderr, flush=True)
    slot = acquire_slot(on_wait=announce_wait, project=cwd)
    queued_seconds = round(time.monotonic() - started, 1)
    if queued_seconds >= 1 and not args.quiet:
        print(f"[queue] got a slot after {queued_seconds:.0f}s; starting", file=sys.stderr, flush=True)
    started = time.monotonic()
    fast_fallback = False
    rate_limit_retries = 0
    last_attempt_reason = None
    cleanup_results = []
    attempts = []
    try:
        current_tier = service_tier
        fallback_pending = False
        attempt = 0
        while True:
            timeout = args.timeout
            if attempt and timeout:
                timeout -= time.monotonic() - started
                if timeout <= 0:
                    outcome["timed_out"] = True
                    break
            if attempt:
                if fallback_pending:
                    if not args.quiet:
                        print("[tier] requested fast tier refused; retrying with requested normal tier", file=sys.stderr, flush=True)
                    fallback_pending = False
                # Retry attempts always get fresh output; the same slot remains held.
                report_path.unlink(missing_ok=True)
                events_path.unlink(missing_ok=True)
            service_tier = current_tier
            command = build_worker_command(cwd, report_path, args.read_only, args.network,
                                           tuple(args.add_dir), args.advisor, service_tier,
                                           previous["thread_id"] if previous else None, model, effort)
            try:
                outcome = run_worker(command, preamble + brief_text, events_path, timeout, not args.quiet, cwd, args.keep_processes, args.stall_minutes,
                                     {**gateway_child_environment(), "CODEX_HOME": codex_home}, remember_thread)
            except FileNotFoundError as exc:
                outcome = {"returncode": 127, "errors": [f"codex CLI not found: {exc}"], "worked": False,
                           "timed_out": False}
            report = report_path.read_text(encoding="utf-8").strip() if report_path.exists() else ""
            if (previous and outcome.get("thread_id") is not None and outcome["thread_id"] != previous["thread_id"]):
                outcome["thread_mismatch"] = True
                outcome["returncode"] = 1
                outcome["errors"].append("Resumed worker did not emit the expected thread_id")
            attempts.append({"thread_id": outcome.get("thread_id"), "requested_service_tier": current_tier,
                             "returncode": outcome["returncode"]})
            cleanup_results.append(outcome)
            attempt_worked = attempt_did_work(outcome, report)
            cleanup_verified = bool(outcome.get("cleanup_guaranteed")) and not args.keep_processes
            retry_safe = (cleanup_verified and not attempt_worked
                          and not outcome.get("thread_mismatch")
                          and not outcome.get("startup_timed_out")
                          and not outcome.get("startup_failed")
                          and not outcome.get("supervisor_failed")
                          and not outcome.get("oom_killed")
                          and not outcome.get("timed_out")
                          and not outcome.get("stalled")
                          and outcome.get("returncode") not in (TIMEOUT_RETURN_CODE, STALLED_RETURN_CODE))
            last_attempt_reason = (transient_failure_reason("\n".join(outcome.get("errors", [])))
                                   if retry_safe and outcome.get("returncode") != 0 else None)
            terminal = (outcome.get("thread_mismatch") or outcome.get("startup_failed")
                        or outcome.get("startup_timed_out")
                        or outcome.get("supervisor_failed") or outcome.get("oom_killed")
                        or not cleanup_verified
                        or outcome["timed_out"] or outcome.get("stalled")
                        or outcome["returncode"] in (TIMEOUT_RETURN_CODE, STALLED_RETURN_CODE) or attempt_worked)
            if terminal:
                break
            if current_tier == "fast":
                current_tier = "default"
                fast_fallback = True
                fallback_pending = True
                attempt += 1
                continue
            if last_attempt_reason and rate_limit_retries < len(RATE_LIMIT_RETRY_WAITS):
                delay = RATE_LIMIT_RETRY_WAITS[rate_limit_retries]
                rate_limit_retries += 1
                if args.timeout and delay > max(0.0, args.timeout - (time.monotonic() - started)):
                    delay = max(0.0, args.timeout - (time.monotonic() - started))
                if not args.quiet:
                    shown_delay = int(delay) if float(delay).is_integer() else round(delay, 1)
                    retry_label = ("overloaded" if last_attempt_reason == "overloaded"
                                   else "rate limited (429)")
                    print(f"[retry] Codex {retry_label}; retrying in {shown_delay} s "
                          f"(attempt {rate_limit_retries + 1} of {len(RATE_LIMIT_RETRY_WAITS) + 1})",
                          file=sys.stderr, flush=True)
                time.sleep(delay)
                if args.timeout and time.monotonic() - started >= args.timeout:
                    outcome["timed_out"] = True
                    break
                attempt += 1
                continue
            break
    finally:
        if slot is not None:
            slot.close()
    report = report_path.read_text(encoding="utf-8").strip() if report_path.exists() else ""

    if previous and attempt_did_work(outcome, report) and outcome.get("thread_id") != previous["thread_id"]:
        if not outcome.get("thread_mismatch"):
            outcome["errors"].append("Resumed worker did not emit the expected thread_id")
        outcome["returncode"] = 1
    if outcome["timed_out"]:
        status, returncode = "timed_out", TIMEOUT_RETURN_CODE
    elif outcome.get("stalled"):
        status, returncode = "stalled", STALLED_RETURN_CODE
    elif outcome.get("thread_mismatch") or outcome.get("startup_failed") or outcome.get("supervisor_failed"):
        status, returncode = "failed", 1
    elif outcome["returncode"] == 0 and report:
        status, returncode = "completed", 0
    elif not attempt_did_work(outcome, report):
        # No model response (launch, connection, auth, model or quota failure).
        # The dashboard consumes these status codes. The model field identifies the actual selection.
        status = "advisor_unavailable" if args.advisor else "sol_unavailable"
        returncode = UNAVAILABLE_RETURN_CODE
    else:
        status, returncode = "failed", 1

    result = {
        "status": status,
        "role": "advisor" if args.advisor else "worker",
        "model": model,
        "reasoning_effort": effort,
        "thread_id": (None if outcome.get("thread_mismatch") else
                      outcome.get("thread_id") or (previous["thread_id"] if previous else None)),
        "codex_home": codex_home,
        "codex_version": version,
        "attempts": attempts,
        "read_only": read_only,
        "add_dirs": list(args.add_dir),
        "requested_service_tier": service_tier,
        "fast_fallback": fast_fallback,
        "rate_limit_retries": rate_limit_retries,
        "unavailable_reason": (last_attempt_reason or "unavailable")
        if status in ("sol_unavailable", "advisor_unavailable") else None,
        "cwd": str(cwd),
        "sandbox": "read-only" if read_only else "workspace-write",
        "network": bool(args.network and not read_only),
        "elapsed_seconds": round(time.monotonic() - started, 1),
        "queued_seconds": queued_seconds,
        "report": report,
        "report_path": str(report_path),
        "events_path": str(events_path),
        "git_status_after": git_status(cwd),
        "codex_returncode": outcome["returncode"],
        "timed_out": outcome["timed_out"],
        "stall_detection": outcome.get("stall_detection", False),
        "stalled_after_seconds": outcome.get("stalled_after_seconds"),
        "last_event": outcome.get("last_event"),
        "keep_processes": args.keep_processes,
        "cleanup_guaranteed": bool(cleanup_results) and all(
            item.get("cleanup_guaranteed", False) for item in cleanup_results),
        "leftover_processes": [process for item in cleanup_results for process in item.get("leftover_processes", [])],
        "leftover_processes_remaining": [process for item in cleanup_results for process in item.get("leftover_processes_remaining", [])],
        "startup_timed_out": any(item.get("startup_timed_out", False) for item in cleanup_results),
        "oom_killed": any(item.get("oom_killed", False) for item in cleanup_results),
    }
    if previous_path:
        result["resumed_from"] = str(previous_path)
    if outcome["errors"]:
        result["errors"] = outcome["errors"][-5:]
    result_path = output_dir / "result.json"
    result["result_path"] = str(result_path)
    result_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))
    return returncode


if __name__ == "__main__":
    raise SystemExit(main())
