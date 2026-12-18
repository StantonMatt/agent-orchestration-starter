#!/usr/bin/env python3
"""Start, check or stop the agents' own Chrome, driven over the DevTools protocol.

The agent Chrome is a normal visible Chrome window with its own data folder, so
its website logins persist and the user can watch and take over. It has no
DevTools TCP port: agent_chrome_broker.mjs starts it with
--remote-debugging-pipe and shares the pipe over a Unix socket in a 0700
directory, so pages cannot reach /json or the DevTools inspector. Chrome exits
when the broker does. Nothing here touches the user's own Chrome, the "Agent
Use" profile or any other Chrome process: every process it signals is first
checked for this data folder on its command line.

    agent_chrome.py start   # idempotent: reuses a running instance (restarts an outdated, unused one)
    agent_chrome.py status
    agent_chrome.py stop
    agent_chrome.py deps    # install the pinned Node packages

Prints one JSON object. Exit codes: 0 ok, 1 failure, 3 (status only) not running.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

UNIT = "agent-chrome"
LABEL = "local.agent-chrome"
STATE_NAME = "agent-chrome-state.json"
START_TIMEOUT = 30.0
STOP_TIMEOUT = 20.0
SOCKET_PATH_LIMIT = 100  # sun_path is 104 bytes on macOS, 108 on Linux
ANCHOR_URL = "about:blank#agent-chrome"
SCRIPTS = Path(__file__).resolve().parent
BROKER = SCRIPTS / "agent_chrome_broker.mjs"
# Same repo checkout: its installed-version reader is reused.
RELAUNCH_SCRIPT = SCRIPTS.parents[2] / "bin/chrome-relaunch-when-quiet"
WORKER = re.compile(r"agent_chrome_mcp\.mjs|run_agent_chrome\.py")
MAC_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
# Chrome's one browser-wide download folder (set by the broker); never ~/Downloads.
DOWNLOADS = Path.home() / ".cache/agent-chrome/downloads"
# Desktop session variables Chrome needs when systemd starts it.
SESSION_ENV = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR",
               "DBUS_SESSION_BUS_ADDRESS", "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP")
CHROME_FLAGS = (
    "--no-first-run", "--no-default-browser-check",
    # No start tab: the first run adds the anchor tab in its own minimized window.
    "--no-startup-window",
    # Parallel runs work in background windows; keep them responsive.
    "--disable-background-timer-throttling", "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding",
    # --remote-debugging-pipe sets navigator.webdriver, and bot sensors (Akamai,
    # Cloudflare Turnstile) then silently reject sign-ins.
    "--disable-blink-features=AutomationControlled",
)


class AgentChromeError(RuntimeError):
    pass


def data_dir(platform: str = sys.platform) -> Path:
    override = os.environ.get("AGENT_CHROME_DATA_DIR")
    if override:
        return Path(override).expanduser()
    return default_data_dir(platform)


def default_data_dir(platform: str = sys.platform) -> Path:
    if platform == "darwin":
        return Path.home() / "Library/Application Support/agent-chrome"
    return Path.home() / ".local/share/agent-chrome"


def instance_name(directory: Path, platform: str = sys.platform) -> str:
    """'default' for the standard data folder, else a short hash of the folder."""
    if directory == default_data_dir(platform):
        return "default"
    return hashlib.sha256(str(directory).encode()).hexdigest()[:10]


def unit_name(directory: Path, platform: str = sys.platform) -> str:
    name = instance_name(directory, platform)
    base = LABEL if platform == "darwin" else UNIT
    return base if name == "default" else f"{base}-{name}"


def runtime_dir(platform: str = sys.platform) -> Path:
    """A per-user 0700 directory for the broker socket (and the macOS plist)."""
    if platform == "darwin":
        return Path.home() / "Library/Application Support/agent-chrome-run"
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return Path(base) / "agent-chrome"


def socket_path(directory: Path | None = None, platform: str = sys.platform) -> Path:
    directory = directory or data_dir(platform)
    path = runtime_dir(platform) / f"{instance_name(directory, platform)}.sock"
    if len(str(path).encode()) > SOCKET_PATH_LIMIT:
        raise AgentChromeError(f"socket path too long for a Unix socket: {path}")
    return path


def state_path(directory: Path) -> Path:
    return directory / STATE_NAME


def read_state(directory: Path) -> dict:
    try:
        value = json.loads(state_path(directory).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def write_private_json(path: Path, value: dict) -> None:
    """Atomically replace `path` with a 0600 JSON file."""
    fd, temp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, indent=2)
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def record_state(directory: Path, current: dict, platform: str) -> None:
    write_private_json(state_path(directory), {
        "pid": current.get("pid"), "socket": current.get("socket"), "data_dir": str(directory),
        "service": current.get("service"), "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "platform": platform})


# --- processes ---

def process_args(pid: int, platform: str = sys.platform) -> list[str] | None:
    """Return a live process's argv, or None if it is gone or unreadable."""
    if platform == "darwin":
        try:
            out = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "command="], capture_output=True,
                                 text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return None
        line = out.stdout.strip()
        return [line] if out.returncode == 0 and line else None
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    if stat.rsplit(")", 1)[-1].split()[0] == "Z":
        return None
    return [part.decode(errors="replace") for part in raw.split(b"\0") if part]


def command_line(pid: int, platform: str = sys.platform) -> str | None:
    args = process_args(pid, platform)
    # Chrome rewrites its process title into one space-joined string, and macOS
    # ps joins argv the same way, so callers match whole space-delimited flags.
    return f" {' '.join(args)} " if args else None


def owns(pid: int, directory: Path, platform: str = sys.platform) -> bool:
    """True only for a live browser (or broker) process started with exactly this data folder."""
    line = command_line(pid, platform)
    return bool(line) and f" --user-data-dir={directory} " in line and " --type=" not in line


def singleton_pid(directory: Path) -> int | None:
    """Chrome's SingletonLock symlink points to '<host>-<pid>' while it runs."""
    try:
        target = os.readlink(directory / "SingletonLock")
    except OSError:
        return None
    _, _, pid = target.rpartition("-")
    return int(pid) if pid.isdigit() else None


def find_running(directory: Path, platform: str = sys.platform) -> int | None:
    """The Chrome browser process using this data folder, if any."""
    pid = singleton_pid(directory)
    if pid and owns(pid, directory, platform):
        return pid
    return None


def wait_gone(pid: int, directory: Path, platform: str, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while owns(pid, directory, platform):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.2)
    return True


# --- the broker socket (NUL-terminated JSON, as on Chrome's pipe) ---

class Cdp:
    """A minimal blocking CDP client over the broker socket."""

    def __init__(self, path: Path, timeout: float = 5.0):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(timeout)
        try:
            self.sock.connect(str(path))
        except OSError:
            self.sock.close()
            raise
        self.buffer = b""
        self.next_id = 1

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.sock.close()

    def call(self, method: str, params: dict | None = None) -> dict:
        request_id = self.next_id
        self.next_id += 1
        self.sock.sendall(json.dumps({"id": request_id, "method": method, "params": params or {}}).encode() + b"\0")
        while True:
            while b"\0" not in self.buffer:
                chunk = self.sock.recv(1 << 16)
                if not chunk:
                    raise OSError("broker closed the connection")
                self.buffer += chunk
            raw, _, self.buffer = self.buffer.partition(b"\0")
            message = json.loads(raw)
            if message.get("id") == request_id:
                if "error" in message:
                    raise AgentChromeError(f"{method}: {message['error'].get('message')}")
                return message.get("result", {})


def pages(path: Path) -> list[dict]:
    with Cdp(path) as cdp:
        return [t for t in cdp.call("Target.getTargets")["targetInfos"] if t.get("type") == "page"]


def close_targets(path: Path, owned: list[str]) -> dict:
    """Close these tabs, keeping Chrome alive with an unowned anchor tab.

    Chrome exits when its last window closes, and parallel runs that end
    together each see the other's tab as "someone else's", so instead of
    counting tabs, make sure the anchor tab exists before closing anything.
    """
    result = {"owned": len(owned), "closed": 0, "failed": 0}
    if not owned:
        return result
    try:
        with Cdp(path) as cdp:
            infos = [t for t in cdp.call("Target.getTargets")["targetInfos"] if t.get("type") == "page"]
            mine = [t["targetId"] for t in infos if t["targetId"] in owned]
            if mine and not any(t.get("url") == ANCHOR_URL for t in infos):
                anchor = cdp.call("Target.createTarget", {"url": ANCHOR_URL, "newWindow": True, "background": True})
                try:  # cosmetic: keep the anchor's window off the user's screen
                    window = cdp.call("Browser.getWindowForTarget", {"targetId": anchor["targetId"]})["windowId"]
                    cdp.call("Browser.setWindowBounds", {"windowId": window, "bounds": {"windowState": "minimized"}})
                except (AgentChromeError, OSError, KeyError):
                    pass
            for target in mine:
                try:
                    cdp.call("Target.closeTarget", {"targetId": target})
                    result["closed"] += 1
                except (AgentChromeError, OSError):
                    result["failed"] += 1
    except (AgentChromeError, OSError, ValueError, KeyError):
        result["failed"] = len(owned) - result["closed"]
    return result


def probe(path: Path) -> dict | None:
    try:
        with Cdp(path, timeout=3) as cdp:
            version = cdp.call("Browser.getVersion")
            targets = cdp.call("Target.getTargets")["targetInfos"]
    except (OSError, ValueError, KeyError, AgentChromeError):
        return None
    return {"browser": version.get("product"), "pages": sum(1 for t in targets if t.get("type") == "page")}


# --- service manager ---

def chrome_binary(platform: str = sys.platform) -> str:
    if platform == "darwin":
        if not Path(MAC_CHROME).exists():
            raise AgentChromeError("Google Chrome is not installed in /Applications.")
        return MAC_CHROME
    for name in ("google-chrome", "google-chrome-stable"):
        path = shutil.which(name)
        if path:
            return path
    raise AgentChromeError("Google Chrome is not installed (google-chrome not on PATH).")


def node_binary() -> str:
    path = shutil.which("node") or ("/opt/homebrew/bin/node" if Path("/opt/homebrew/bin/node").exists() else None)
    if not path:
        raise AgentChromeError("node is not installed; install Node.js 20+.")
    return path


def session_env(platform: str = sys.platform) -> dict[str, str]:
    """Desktop variables from this process, else from the systemd user manager."""
    env = {name: os.environ[name] for name in SESSION_ENV if os.environ.get(name)}
    if platform == "darwin" or ("DISPLAY" in env or "WAYLAND_DISPLAY" in env):
        return env
    try:
        out = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True,
                             text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return env
    for line in out.splitlines():
        name, _, value = line.partition("=")
        if name in SESSION_ENV and value and name not in env:
            env[name] = value
    return env


def broker_command(directory: Path, platform: str = sys.platform) -> list[str]:
    return [node_binary(), str(BROKER), "--socket", str(socket_path(directory, platform)),
            "--chrome", chrome_binary(platform), "--log", str(directory / "agent-chrome.log"),
            "--downloads", str(DOWNLOADS),
            "--", f"--user-data-dir={directory}", *CHROME_FLAGS]


def launch_command(directory: Path, platform: str = sys.platform) -> list[str]:
    """Linux: a transient user unit, so the broker and Chrome outlive the agent's turn."""
    setenv = [f"--setenv={name}={value}" for name, value in sorted(session_env(platform).items())]
    return ["systemd-run", "--user", f"--unit={unit_name(directory, platform)}", "--collect", "--quiet",
            "--property=Type=exec", "--property=KillMode=control-group", "--property=TimeoutStopSec=25",
            *setenv, "--", *broker_command(directory, platform)]


def launchd_plist(directory: Path) -> dict:
    """macOS: a GUI-session launchd agent (open -na cannot pass the pipe's fds)."""
    return {
        "Label": unit_name(directory, "darwin"),
        "ProgramArguments": broker_command(directory, "darwin"),
        "RunAtLoad": True,
        "LimitLoadToSessionType": "Aqua",
        "ProcessType": "Interactive",
        "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"},
    }


def service_pid(directory: Path, platform: str = sys.platform) -> int | None:
    """The running service's main (broker) process, or None."""
    name = unit_name(directory, platform)
    try:
        if platform == "darwin":
            out = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{name}"], capture_output=True,
                                 text=True, timeout=5)
            for line in out.stdout.splitlines():
                key, _, value = line.strip().partition(" = ")
                if key == "pid" and value.isdigit():
                    return int(value)
            return None
        out = subprocess.run(["systemctl", "--user", "show", "--property=MainPID", "--value", f"{name}.service"],
                             capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    value = out.stdout.strip()
    return int(value) if value.isdigit() and int(value) > 0 else None


def stop_service(directory: Path, platform: str = sys.platform) -> None:
    name = unit_name(directory, platform)
    if platform == "darwin":
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{name}"], capture_output=True, timeout=60)
    else:
        subprocess.run(["systemctl", "--user", "stop", f"{name}.service"], capture_output=True, timeout=60)


def checked_service_pid(directory: Path, platform: str) -> int | None:
    """The service's main process, refusing one that runs something else."""
    pid = service_pid(directory, platform)
    if pid and not owns(pid, directory, platform):
        raise AgentChromeError(f"service {unit_name(directory, platform)} runs a process that does not use "
                               f"{directory}; not touching it.")
    return pid


def set_profile_preferences(directory: Path) -> None:
    """Turn off Chrome's password manager, so it never offers to save vault passwords."""
    profile = directory / "Default"
    profile.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = profile / "Preferences"
    try:
        prefs = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(prefs, dict):
            prefs = {}
    except FileNotFoundError:
        prefs = {}
    except (OSError, ValueError):
        return  # Leave a file Chrome may be rewriting alone.
    prefs["credentials_enable_service"] = False
    prefs.setdefault("profile", {})["password_manager_enabled"] = False
    write_private_json(path, prefs)


# --- commands ---

def status(directory: Path | None = None, platform: str = sys.platform) -> dict:
    directory = directory or data_dir(platform)
    path = socket_path(directory, platform)
    pid = find_running(directory, platform)
    found = probe(path) if path.exists() else None
    result = {"running": bool(found and pid), "pid": pid, "socket": str(path), "data_dir": str(directory),
              "service": unit_name(directory, platform)}
    if found:
        result.update(found)
    if pid and not found:
        result["error"] = "A Chrome uses the agent data folder but its broker socket does not answer."
    return result


def relaunch_module():
    try:
        loader = importlib.machinery.SourceFileLoader("agent_chrome_relaunch", str(RELAUNCH_SCRIPT))
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        sys.modules[loader.name] = module  # its dataclasses look the module up
        loader.exec_module(module)
        return module
    except (OSError, ImportError, SyntaxError):
        return None


def outdated(current: dict, platform: str) -> str | None:
    """Why the running agent Chrome is older than the installed one, else None."""
    relaunch = current.get("browser") and relaunch_module()
    installed = relaunch and relaunch.installed_version(platform)
    if relaunch and relaunch.is_outdated(installed, current.get("browser")):
        return f"running {current.get('browser')}, installed {installed}"
    return None


def chrome_in_use() -> str | None:
    """Another live agent-chrome worker, outside this process's ancestry."""
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,args="], capture_output=True, text=True,
                             timeout=10, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return "can't list processes"
    rows = [line.split(None, 2) for line in out.splitlines()]
    parents = {int(row[0]): int(row[1]) for row in rows if len(row) >= 2}
    mine, pid = set(), os.getpid()
    while pid and pid not in mine:
        mine.add(pid)
        pid = parents.get(pid)
    for row in rows:
        if len(row) == 3 and int(row[0]) not in mine and WORKER.search(row[2]):
            return f"agent-chrome worker running: {' '.join(row[::2])[:120]}"
    return None


def start(directory: Path | None = None, platform: str = sys.platform, timeout: float = START_TIMEOUT) -> dict:
    directory = directory or data_dir(platform)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(directory, 0o700)
    run_dir = runtime_dir(platform)
    run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(run_dir, 0o700)
    with open(directory.parent / f".{directory.name}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # one start at a time per data folder
        current = status(directory, platform)
        restarted = None
        if current["running"]:
            old = outdated(current, platform)
            busy = old and (f"{current.get('pages')} tabs open" if current.get("pages", 0) > 1 else chrome_in_use())
            if not old or busy:
                if read_state(directory).get("pid") != current["pid"]:
                    record_state(directory, current, platform)
                return current | {"reused": True} | ({"outdated": f"{old}; kept: {busy}"} if busy else {})
            stop(directory, platform)  # only the start tab is open and no other run uses it
            restarted = old
            current = status(directory, platform)
        launched = False
        if not current["pid"] and not checked_service_pid(directory, platform):
            set_profile_preferences(directory)
            DOWNLOADS.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(DOWNLOADS, 0o700)
            launch(directory, platform)
            launched = True
        # Otherwise a broker is starting (or its Chrome is shutting down): wait for it.
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            current = status(directory, platform)
            if current["running"]:
                record_state(directory, current, platform)
                return current | {"reused": False, "launched": launched} | (
                    {"restarted_outdated": restarted} if restarted else {})
            time.sleep(0.25)
        raise AgentChromeError(f"agent Chrome did not answer on {socket_path(directory, platform)} within "
                               f"{timeout:g} s; see {directory / 'agent-chrome.log'}")


def launch(directory: Path, platform: str) -> None:
    if platform == "darwin":
        name = unit_name(directory, platform)
        plist = runtime_dir(platform) / f"{name}.plist"
        with open(plist, "wb") as handle:
            plistlib.dump(launchd_plist(directory), handle)
        os.chmod(plist, 0o600)
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{name}"], capture_output=True, timeout=30)
        command = ["launchctl", "bootstrap", f"gui/{os.getuid()}", str(plist)]
    else:
        command = launch_command(directory, platform)
    try:
        completed = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as error:
        raise AgentChromeError(f"could not launch Chrome: {error}") from None
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip().splitlines()[-1:] or [""]
        raise AgentChromeError(f"Chrome launch failed ({completed.returncode}): {detail[0][:300]}")


def stop(directory: Path | None = None, platform: str = sys.platform) -> dict:
    directory = directory or data_dir(platform)
    pid = find_running(directory, platform)
    service = checked_service_pid(directory, platform)
    if service:
        stop_service(directory, platform)  # the broker sends Browser.close
    elif pid:
        os.kill(pid, signal.SIGTERM)
    for process in (pid, service):
        if process and not wait_gone(process, directory, platform, STOP_TIMEOUT) and owns(process, directory, platform):
            os.kill(process, signal.SIGKILL)
    try:
        state_path(directory).unlink()
    except OSError:
        pass
    return {"running": False, "stopped_pid": pid, "stopped_service_pid": service, "data_dir": str(directory)}


# --- Node dependencies (Playwright MCP, ws), pinned by package-lock.json ---

def node_deps_dir() -> Path:
    digest = hashlib.sha256((SCRIPTS / "package-lock.json").read_bytes()).hexdigest()[:16]
    return Path.home() / ".cache/agent-chrome/node" / digest


def ensure_node_deps() -> Path:
    """Install the pinned packages once per lockfile into a shared cache."""
    target = node_deps_dir()
    if (target / ".complete").exists():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target.parent / ".install.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (target / ".complete").exists():
            return target
        npm = shutil.which("npm")
        if not npm:
            raise AgentChromeError("npm is not installed; install Node.js 20+.")
        staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=target.parent))
        try:
            for name in ("package.json", "package-lock.json"):
                shutil.copy2(SCRIPTS / name, staging / name)
            try:
                completed = subprocess.run([npm, "ci", "--ignore-scripts", "--no-audit", "--no-fund"],
                                           cwd=staging, capture_output=True, text=True, timeout=600)
            except subprocess.TimeoutExpired:
                raise AgentChromeError("npm ci timed out after 600 s") from None
            if completed.returncode != 0:
                raise AgentChromeError("npm ci failed: " + completed.stderr.strip()[-300:])
            (staging / ".complete").write_text("ok\n")
            if target.exists():
                shutil.rmtree(target)
            os.replace(staging, target)
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("start", "status", "stop", "deps"))
    args = parser.parse_args(argv)
    try:
        if args.action == "start":
            result = start()
        elif args.action == "status":
            result = status()
        elif args.action == "stop":
            result = stop()
        else:
            result = {"deps": str(ensure_node_deps())}
    except (AgentChromeError, OSError, subprocess.SubprocessError, ValueError) as error:
        print(json.dumps({"error": str(error)}), flush=True)
        return 1
    print(json.dumps(result, indent=2), flush=True)
    if args.action == "status" and not result["running"]:
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
