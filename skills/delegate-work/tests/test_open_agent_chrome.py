"""open_agent_chrome finds the agents' profile and opens a window without printing Local State."""
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/open_agent_chrome.py"
spec = importlib.util.spec_from_file_location("open_agent_chrome", SCRIPT)
oac = importlib.util.module_from_spec(spec)
spec.loader.exec_module(oac)

SECRET = "os-crypt-key-must-not-print"


class OpenAgentChromeTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.home = self.base / "home"
        self.bin = self.base / "bin"
        self.bin.mkdir()
        self.log = self.base / "launched"
        shim = self.bin / "google-chrome"
        shim.write_text(f'#!/bin/sh\nprintf "%s|%s\\n" "$XDG_CURRENT_DESKTOP" "$DBUS_SESSION_BUS_ADDRESS" > "{self.log}.env"\n'
                        f'printf "%s\\n" "$@" >> "{self.log}"\n')
        shim.chmod(0o755)
        # The user's systemd manager holds the desktop session's variables.
        self.session = self.base / "session"
        self.session.write_text("XDG_CURRENT_DESKTOP=KDE\nKDE_SESSION_VERSION=6\nDBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus\n")
        systemctl = self.bin / "systemctl"
        systemctl.write_text(f'#!/bin/sh\ncat "{self.session}"\n')
        systemctl.chmod(0o755)
        self.env = dict(os.environ, HOME=str(self.home), PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}")

    def write_state(self, profiles, platform="linux", active=(), lock=None):
        path = self.home / (".config/google-chrome" if platform == "linux" else "Library/Application Support/Google/Chrome") / "Local State"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"os_crypt": {"encrypted_key": SECRET},
                                    "profile": {"info_cache": {d: {"name": n} for d, n in profiles.items()},
                                                "last_active_profiles": list(active)}}))
        singleton = path.with_name("SingletonLock")
        singleton.unlink(missing_ok=True)
        if lock:
            singleton.symlink_to(lock)

    def run_script(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *args], env=self.env, text=True, capture_output=True)

    def wait_for_log(self, count=1):
        for _ in range(50):
            lines = self.log.read_text().splitlines() if self.log.exists() else []
            if len(lines) >= count:
                return lines
            time.sleep(0.05)
        self.fail("google-chrome was not started")

    @unittest.skipIf(sys.platform == "darwin", "Linux launcher")
    def test_opens_window_in_named_profile(self):
        self.write_state({"Default": "the user", "Profile 1": "Agent Use"})
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "opened Profile 1\n")
        self.assertEqual(self.wait_for_log(), ["--profile-directory=Profile 1"])
        self.assertNotIn(SECRET, result.stdout + result.stderr)

    @unittest.skipIf(sys.platform == "darwin", "Linux paths")
    def test_print_dir_and_name_override_do_not_launch(self):
        self.write_state({"Default": "the user", "Profile 3": "Bots"})
        result = self.run_script("--name", "Bots", "--print-dir")
        self.assertEqual((result.returncode, result.stdout), (0, "Profile 3\n"))
        time.sleep(0.2)
        self.assertFalse(self.log.exists())

    @unittest.skipIf(sys.platform == "darwin", "Linux paths")
    def test_missing_or_duplicate_profile_exits_two_without_launch(self):
        for profiles in ({"Default": "the user"}, {"Profile 1": "Agent Use", "Profile 2": "Agent Use"}):
            self.write_state(profiles)
            result = self.run_script()
            self.assertEqual(result.returncode, 2)
            self.assertIn("report the profile unavailable", result.stderr)
            self.assertNotIn(SECRET, result.stdout + result.stderr)
        self.assertFalse(self.log.exists())

    @unittest.skipIf(sys.platform == "darwin", "Linux paths")
    def test_skips_profile_open_in_live_chrome_only(self):
        live, host = f"{socket.gethostname()}-{os.getpid()}", socket.gethostname()
        cases = [  # (last_active_profiles, SingletonLock target, launches)
            (["Profile 1"], live, False),
            (["Default", "Profile 1"], live, False),
            (["Profile 1"], None, True),  # old session, Chrome not running
            (["Profile 1"], f"{host}-99999999", True),  # stale lock after a crash
            (["Profile 1"], f"other-host-{os.getpid()}", True),
            (["Default"], live, True),  # Chrome running with only the personal profile
        ]
        for active, lock, launches in cases:
            with self.subTest(active=active, lock=lock):
                self.log.unlink(missing_ok=True)
                (self.home / ".cache/open_agent_chrome.lock").unlink(missing_ok=True)
                self.write_state({"Default": "the user", "Profile 1": "Agent Use"}, active=active, lock=lock)
                result = self.run_script()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, "opened Profile 1\n" if launches else "Profile 1 is already open\n")
                if launches:
                    self.assertEqual(self.wait_for_log(), ["--profile-directory=Profile 1"])
                else:
                    self.assertFalse(self.log.exists())

    @unittest.skipIf(sys.platform == "darwin", "Linux paths")
    def test_repeated_and_parallel_calls_launch_once_until_grace_expires(self):
        self.write_state({"Profile 1": "Agent Use"})
        calls = [subprocess.Popen([sys.executable, str(SCRIPT)], env=self.env, text=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(6)]
        outputs = sorted(call.communicate()[0] for call in calls)
        self.assertEqual(outputs, ["Profile 1 is still starting\n"] * 5 + ["opened Profile 1\n"])
        self.assertEqual(self.run_script().stdout, "Profile 1 is still starting\n")
        self.assertEqual(len(self.wait_for_log()), 1)
        old = time.time() - oac.LAUNCH_GRACE - 1
        os.utime(self.home / ".cache/open_agent_chrome.lock", (old, old))
        self.assertEqual(self.run_script().stdout, "opened Profile 1\n")
        self.assertEqual(len(self.wait_for_log(count=2)), 2)

    @unittest.skipIf(sys.platform == "darwin", "Linux launcher")
    def test_never_starts_chrome_without_the_desktop_session(self):
        # A Codex worker's environment (2026-12-14): Chrome started from it lost every saved sign-in.
        self.write_state({"Profile 1": "Agent Use"})
        self.env = {"HOME": str(self.home), "PATH": self.env["PATH"], "XDG_RUNTIME_DIR": "/run/user/1000"}
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.wait_for_log(), ["--profile-directory=Profile 1"])
        self.assertEqual((self.log.parent / "launched.env").read_text(), "KDE|unix:path=/run/user/1000/bus\n")
        self.log.unlink()
        (self.home / ".cache/open_agent_chrome.lock").unlink()
        self.session.write_text("")
        result = self.run_script()
        self.assertEqual(result.returncode, 3)
        self.assertIn("outside the desktop session", result.stderr)
        time.sleep(0.2)
        self.assertFalse(self.log.exists())

    def test_unreadable_local_state_exits_one(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn("FileNotFoundError", result.stderr)

    def test_macos_paths_and_command(self):
        self.assertEqual(oac.open_command("Profile 2", "darwin"),
                         ["open", "-na", "Google Chrome", "--args", "--profile-directory=Profile 2"])
        self.assertEqual(oac.open_command("Profile 2", "linux"),
                         ["google-chrome", "--profile-directory=Profile 2"])
        old_home = os.environ.get("HOME")
        os.environ["HOME"] = str(self.home)
        self.addCleanup(lambda: os.environ.__setitem__("HOME", old_home) if old_home else os.environ.pop("HOME"))
        self.write_state({"Profile 2": "Agent Use"}, platform="darwin")
        self.assertEqual(oac.profile_dir("Agent Use", "darwin"), "Profile 2")


if __name__ == "__main__":
    unittest.main()
