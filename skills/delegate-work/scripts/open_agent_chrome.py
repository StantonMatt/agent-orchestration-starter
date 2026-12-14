#!/usr/bin/env python3
"""Open a window in the agents' Chrome profile, in the running Chrome or a new one.

Chrome extensions run only while their profile has a window open, so an agent
that can't see the "Agent Use" profile opens a window there, unless a live
Chrome already lists the profile as open or another call launched it moments
ago. Launches are serialized with a lock file. This never restarts or closes
Chrome. Prints only the profile directory; Local State holds other data that
must not be printed.
"""

import argparse
import fcntl
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

DEFAULT_NAME = "Agent Use"
LAUNCH_GRACE = 60  # seconds a launch may take before Chrome lists the profile as open


def local_state_path(platform: str = sys.platform) -> Path:
    if platform == "darwin":
        return Path.home() / "Library/Application Support/Google/Chrome/Local State"
    return Path.home() / ".config/google-chrome/Local State"


def profile_state(platform: str = sys.platform) -> dict:
    with open(local_state_path(platform), encoding="utf-8") as handle:
        return json.load(handle).get("profile", {})


def profile_dir(name: str, platform: str = sys.platform) -> str:
    """Return the profile directory named `name`; raise LookupError if none matches."""
    cache = profile_state(platform).get("info_cache", {})
    matches = sorted(d for d, info in cache.items() if isinstance(info, dict) and info.get("name") == name)
    if len(matches) != 1:
        raise LookupError(f"{len(matches)} Chrome profiles named {name!r}")
    return matches[0]


def chrome_running(platform: str = sys.platform) -> bool:
    """True if a live Chrome on this host holds SingletonLock, a symlink to "<host>-<pid>"."""
    try:
        host, _, pid = os.readlink(local_state_path(platform).with_name("SingletonLock")).rpartition("-")
    except OSError:
        return False
    if host != socket.gethostname() or not pid.isdigit():
        return False
    try:
        os.kill(int(pid), 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def profile_open(directory: str, platform: str = sys.platform) -> bool:
    """Chrome keeps last_active_profiles current while running; after a crash it is stale."""
    return directory in (profile_state(platform).get("last_active_profiles") or []) and chrome_running(platform)


def launch_env(environ=os.environ) -> dict:
    """The environment plus the session variables it lacks, from the user's systemd manager."""
    env = dict(environ)
    try:
        shown = subprocess.run(["systemctl", "--user", "show-environment"], env=env, capture_output=True,
                               text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        shown = ""
    for line in shown.splitlines():
        key, _, value = line.partition("=")
        if key and value and not value.startswith("$'") and not env.get(key):
            env[key] = value
    return env


def open_command(directory: str, platform: str = sys.platform) -> list:
    if platform == "darwin":
        # -n passes the arguments on even when Chrome is running; Chrome then
        # hands them to the running browser, which opens the window.
        return ["open", "-na", "Google Chrome", "--args", f"--profile-directory={directory}"]
    return ["google-chrome", f"--profile-directory={directory}"]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--name", default=DEFAULT_NAME, help="profile name (default: %(default)s)")
    parser.add_argument("--print-dir", action="store_true", help="print the profile directory without opening a window")
    args = parser.parse_args(argv)
    try:
        directory = profile_dir(args.name)
    except LookupError as error:
        print(f"no single Chrome profile named {args.name!r} ({error}); create or select the agent profile", file=sys.stderr)
        return 2
    except (OSError, ValueError) as error:
        print(f"can't read Chrome's profile list: {type(error).__name__}", file=sys.stderr)
        return 1
    if args.print_dir:
        print(directory)
        return 0
    # The lock file holds the last launched directory; its mtime is the launch time.
    lock_path = Path.home() / ".cache/open_agent_chrome.lock"
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with open(os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600), "r+", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if profile_open(directory):
                print(f"{directory} is already open")
                return 0
            if lock.read() == directory and time.time() - os.fstat(lock.fileno()).st_mtime < LAUNCH_GRACE:
                print(f"{directory} is still starting")
                return 0
            env = None
            if sys.platform != "darwin":
                env = launch_env()
                # Started without the session bus and a display (as from a worker's stripped
                # environment), Chrome can't reach the desktop keyring, so it can't decrypt its
                # saved sign-ins: every profile signs out and Google sync pauses.
                desktop = env.get("DBUS_SESSION_BUS_ADDRESS") and (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"))
                if not chrome_running() and not desktop:
                    print("not starting Chrome outside the desktop session: it couldn't reach the keyring and every "
                          "profile would lose its sign-ins; report that the user must open Chrome", file=sys.stderr)
                    return 3
            subprocess.Popen(open_command(directory), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
            lock.seek(0)
            lock.truncate()
            lock.write(directory)
    except (OSError, ValueError) as error:
        print(f"can't start Chrome: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    print(f"opened {directory}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
