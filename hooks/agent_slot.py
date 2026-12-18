#!/usr/bin/env python3
"""Machine-wide agent slots, shared by Codex workers, advisors, review passes and Claude subagents.

Slots are flock()ed files in AGENT_SLOTS_DIR (default ~/.cache/agent-slots); the kernel drops a
lock when its holder exits, so slots never leak. Claude subagents get a slot through hooks:

    agent_slot.py start   SubagentStart hook: start a holder for this subagent, wait until it has a slot
    agent_slot.py stop    SubagentStop hook: stop that subagent's holder
    agent_slot.py hold <agent_id> <watch_pid> [project]   (internal) hold a slot until stopped or watch_pid exits
"""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from typing import Optional

DEFAULT_LIMIT = 10
MAX_HOLD_SECONDS = 12 * 3600  # backstop if a SubagentStop never arrives
# Read-only helpers run inside the chat's own process and use little memory, so they skip slots.
EXEMPT_AGENT_TYPES = {"scout", "Explore"}


def slot_limit() -> int:
    return int(os.environ.get("AGENT_SLOTS_MAX", DEFAULT_LIMIT))


def slots_dir() -> Path:
    return Path(os.environ.get("AGENT_SLOTS_DIR", Path.home() / ".cache" / "agent-slots"))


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


def resolved_project(project) -> Optional[Path]:
    if not project:
        return None
    try:
        return Path(project).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def priority_prefixes() -> list[Path]:
    """Read live policy; an absent, unreadable or empty policy preserves the old cap."""
    config = Path(os.environ.get("AGENT_PRIORITY_CONFIG",
                                 Path.home() / ".config" / "agent-priority" / "projects.conf"))
    try:
        lines = config.read_text().splitlines()
    except (OSError, UnicodeError):
        return []
    prefixes = []
    for line in lines:
        line = line.split("#", 1)[0].strip()
        if line:
            prefix = resolved_project(line)
            if prefix is not None:
                prefixes.append(prefix)
    return prefixes


def is_priority(project: Optional[Path], prefixes: list[Path]) -> bool:
    return project is not None and any(project.is_relative_to(prefix) for prefix in prefixes)


def recorded_project(handle) -> Optional[Path]:
    try:
        handle.seek(0)
        record = json.load(handle)
        return resolved_project(record.get("project")) if isinstance(record, dict) else None
    except (OSError, ValueError, TypeError):
        return None  # Older holders have no metadata; count them as normal.


def write_project(handle, project: Optional[Path]) -> None:
    handle.seek(0)
    handle.truncate()
    json.dump({"project": str(project) if project is not None else None}, handle)
    handle.flush()


def priority_waiting(waiters: Path, prefixes: list[Path]) -> bool:
    """Called under start.lock; a flock, rather than a PID, proves a waiter is alive."""
    found = False
    for path in waiters.glob("*.wait"):
        try:
            probe = path.open("r+")
        except FileNotFoundError:
            continue
        with probe:
            try:
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                found |= is_priority(recorded_project(probe), prefixes)
            else:
                path.unlink(missing_ok=True)  # Dead waiter: the kernel released its lock.
    return found


def acquire_slot(poll_seconds: float = 2.0, on_wait=None, project=None, *,
                 limit: Optional[int] = None, directory: Optional[Path] = None,
                 memory_probe=None):
    """Wait for a priority-aware slot; return its locked file. Close it to release.

    Existing callers without a project remain normal. All registration and admission
    decisions use start.lock; waiting never reserves a count slot or the start gate.
    """
    directory = Path(directory) if directory is not None else slots_dir()
    directory.mkdir(parents=True, exist_ok=True)
    waiters = directory / "waiters"
    waiters.mkdir(exist_ok=True)
    limit = slot_limit() if limit is None else limit
    min_free = float(os.environ.get("AGENT_MIN_FREE_GIB", "6"))
    stagger = max(0.0, float(os.environ.get("AGENT_START_STAGGER_SECONDS", "10")))
    memory_probe = memory_probe or available_gib
    project = resolved_project(project)
    last_wait = None
    waiter = None
    waiter_path = None
    try:
        with open(directory / "start.lock", "a") as gate:
            fcntl.flock(gate, fcntl.LOCK_EX)
            fd, name = tempfile.mkstemp(suffix=".wait", dir=waiters)
            waiter_path = Path(name)
            waiter = os.fdopen(fd, "w+")
            fcntl.flock(waiter, fcntl.LOCK_EX)
            write_project(waiter, project)
        while True:
            free = memory_probe()
            sleep_seconds = poll_seconds
            with open(directory / "start.lock", "a") as gate:
                fcntl.flock(gate, fcntl.LOCK_EX)
                prefixes = priority_prefixes()
                priority = is_priority(project, prefixes)
                agent_class = "priority" if priority else "normal"
                has_priority_waiter = priority_waiting(waiters, prefixes)
                reason = None
                handles = []
                try:
                    if not priority and has_priority_waiter:
                        blocking_gate = "priority waiters"
                        reason = "priority agents are waiting"
                    elif free < min_free:
                        blocking_gate = "RAM"
                        reason = f"only {free:.0f} GiB is free (agents need {min_free:.0f} GiB)"
                    else:
                        normal_holders = 0
                        for index in range(limit):
                            handle = open(directory / f"slot-{index}.lock", "a+")
                            try:
                                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            except BlockingIOError:
                                normal_holders += not is_priority(recorded_project(handle), prefixes)
                                handle.close()
                            else:
                                handles.append(handle)
                        if not priority and prefixes and normal_holders >= min(7, limit):
                            blocking_gate = "normal cap"
                            reason = f"{normal_holders} normal agents hold slots (maximum {min(7, limit)})"
                        elif not handles:
                            blocking_gate = "capacity"
                            reason = "all agent slots are in use across chats"
                        else:
                            delay = 0.0
                            try:
                                elapsed = time.time() - float((directory / "last-start").read_text())
                                if 0 <= elapsed < stagger:
                                    delay = stagger - elapsed
                            except (OSError, ValueError, UnicodeError):
                                pass
                            if delay > 0:
                                blocking_gate = "start gap"
                                reason = f"spacing agent starts (next start in {delay:.1f}s)"
                                sleep_seconds = min(poll_seconds, delay)
                            else:
                                # RAM can drop between the initial probe and admission.
                                free = memory_probe()
                                if free < min_free:
                                    blocking_gate = "RAM"
                                    reason = f"only {free:.0f} GiB is free (agents need {min_free:.0f} GiB)"
                                else:
                                    handle = handles[0]
                                    write_project(handle, project)
                                    (directory / "last-start").write_text(str(time.time()))
                                    waiter_path.unlink(missing_ok=True)
                                    waiter.close()
                                    return handles.pop(0)
                finally:
                    for handle in handles:
                        handle.close()
            wait_key = (agent_class, blocking_gate)
            if on_wait and wait_key != last_wait:
                on_wait(f"{agent_class} agent: {blocking_gate} gate; {reason}")
            last_wait = wait_key
            time.sleep(sleep_seconds)
    finally:
        if waiter_path is not None:
            waiter_path.unlink(missing_ok=True)
        if waiter is not None:
            waiter.close()


def holder_paths(agent_id: str) -> tuple[Path, Path]:
    safe = "".join(ch for ch in agent_id if ch.isalnum() or ch in "-_") or "unknown"
    base = slots_dir() / "holders"
    return base / f"{safe}.pid", base / f"{safe}.ready"


def process_identity(pid: int) -> Optional[str]:
    """Alive process plus start time and command; reject zombies and PID reuse."""
    try:
        os.kill(pid, 0)
        if sys.platform == "darwin":
            record = subprocess.check_output(
                ["/bin/ps", "-p", str(pid), "-o", "stat=", "-o", "lstart=", "-o", "comm="],
                text=True, timeout=2).strip()
            state, identity = record.split(None, 1)
            return identity if not state.startswith("Z") else None
        stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return stat[19] if stat[0] != "Z" else None  # starttime, field 22
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def claude_pid() -> Optional[int]:
    """The Claude Code process running this hook: the nearest ancestor whose command mentions claude."""
    pid = os.getppid()
    for _ in range(8):
        try:
            if sys.platform == "darwin":
                record = subprocess.check_output(
                    ["/bin/ps", "-p", str(pid), "-o", "ppid=", "-o", "args="],
                    text=True, timeout=2).strip().split(None, 1)
                parent, cmdline = int(record[0]), record[1]
            else:
                cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
                stat = Path(f"/proc/{pid}/stat").read_text()
                parent = int(stat.rsplit(")", 1)[1].split()[1])
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            return None
        if sys.platform == "darwin":
            # A hook's shell arguments include ~/.claude too; it is not Claude.
            executable = Path(cmdline.split()[0]).name.lower()
            is_claude = executable == "claude" or (executable == "node" and "claude" in cmdline.lower())
        else:
            is_claude = "claude" in cmdline.lower()
        if is_claude:
            return pid
        pid = parent
        if pid <= 1:
            return None
    return None


def hold(agent_id: str, watch_pid: int, project=None) -> None:
    pid_file, ready_file = holder_paths(agent_id)
    identity = process_identity(watch_pid) if watch_pid else None
    slot = acquire_slot(project=project, on_wait=lambda reason: print(
        f"[queue] {reason}", file=sys.stderr, flush=True))
    ready_file.write_text(str(os.getpid()))
    started = time.monotonic()
    try:
        while time.monotonic() - started < MAX_HOLD_SECONDS:
            if watch_pid and (identity is None or process_identity(watch_pid) != identity):
                break
            time.sleep(2)
    finally:
        slot.close()
        for path in (pid_file, ready_file):
            path.unlink(missing_ok=True)


def start(payload: dict) -> None:
    agent_id = str(payload.get("agent_id") or "")
    if not agent_id or payload.get("agent_type") in EXEMPT_AGENT_TYPES:
        return
    pid_file, ready_file = holder_paths(agent_id)
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    ready_file.unlink(missing_ok=True)
    tool_input = payload.get("tool_input")
    project = (tool_input.get("cwd") if isinstance(tool_input, dict) else None)
    project = project or payload.get("cwd") or os.getcwd()
    holder = subprocess.Popen(
        [sys.executable, os.path.abspath(__file__), "hold", agent_id, str(claude_pid() or 0), str(project)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        start_new_session=True,
    )
    pid_file.write_text(str(holder.pid))
    # Relay wait messages without giving the detached holder the hook's output pipe.
    assert holder.stderr is not None
    os.set_blocking(holder.stderr.fileno(), False)
    try:
        while True:
            message = holder.stderr.read()
            if message:
                print(message.decode(errors="replace"), end="", file=sys.stderr, flush=True)
            if ready_file.exists() or holder.poll() is not None:
                return  # A broken holder must never block a subagent.
            time.sleep(0.5)
    finally:
        holder.stderr.close()


def stop(payload: dict) -> None:
    pid_file, _ = holder_paths(str(payload.get("agent_id") or ""))
    try:
        os.kill(int(pid_file.read_text()), signal.SIGTERM)
    except (OSError, ValueError):
        pass


def main() -> int:
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "hold":
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        hold(sys.argv[2], int(sys.argv[3]), sys.argv[4] if len(sys.argv) > 4 else None)
        return 0
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, OSError):
        return 0  # never break a session over a malformed hook payload
    if command == "start":
        start(payload)
    elif command == "stop":
        stop(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
