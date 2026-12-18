"""Launcher tests with mocked processes: no real Chrome is started or signalled."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import plistlib
import signal
import socket
import stat
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/agent_chrome.py"
spec = importlib.util.spec_from_file_location("agent_chrome", SCRIPT)
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


def completed(code=0, stdout="", stderr=""):
    return subprocess.CompletedProcess([], code, stdout, stderr)


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ac-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.dir = self.root / "agent-chrome"
        env = patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(self.root / "run")})
        env.start()
        self.addCleanup(env.stop)
        for name in ("node_binary", "chrome_binary"):
            stub = patch.object(launcher, name, return_value=f"/usr/bin/{name}")
            stub.start()
            self.addCleanup(stub.stop)

    def running(self, pid=4242):
        return {"running": True, "pid": pid, "socket": "/s.sock", "data_dir": str(self.dir), "service": "x"}

    def stopped(self, pid=None):
        return {"running": False, "pid": pid, "socket": "/s.sock", "data_dir": str(self.dir), "service": "x"}

    def test_data_dirs_and_names(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AGENT_CHROME_DATA_DIR", None)
            self.assertEqual(launcher.data_dir("linux"), Path.home() / ".local/share/agent-chrome")
            self.assertEqual(launcher.data_dir("darwin"), Path.home() / "Library/Application Support/agent-chrome")
        self.assertEqual(launcher.unit_name(launcher.default_data_dir("linux"), "linux"), "agent-chrome")
        self.assertEqual(launcher.unit_name(launcher.default_data_dir("darwin"), "darwin"), "local.agent-chrome")
        other = launcher.unit_name(self.dir, "linux")
        self.assertRegex(other, r"^agent-chrome-[0-9a-f]{10}$")
        self.assertEqual(launcher.socket_path(launcher.default_data_dir("linux"), "linux"),
                         self.root / "run/agent-chrome/default.sock")
        self.assertNotEqual(launcher.socket_path(self.dir, "linux").name, "default.sock")
        with patch.object(launcher, "runtime_dir", return_value=Path("/" + "x" * 120)):
            with self.assertRaises(launcher.AgentChromeError):
                launcher.socket_path(self.dir, "linux")

    def test_linux_launch_runs_the_broker_in_a_transient_unit_without_a_tcp_port(self):
        with patch.dict(os.environ, {"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"}):
            argv = launcher.launch_command(self.dir, "linux")
        self.assertEqual(argv[:3], ["systemd-run", "--user", f"--unit={launcher.unit_name(self.dir, 'linux')}"])
        for prop in ("--property=Type=exec", "--property=KillMode=control-group", "--collect"):
            self.assertIn(prop, argv)
        self.assertNotIn("--property=Restart", " ".join(argv))
        self.assertIn("--setenv=DISPLAY=:0", argv)
        broker = argv[argv.index("--") + 1:]
        self.assertEqual(broker[:2], ["/usr/bin/node_binary", str(launcher.BROKER)])
        self.assertEqual(broker[broker.index("--socket") + 1], str(launcher.socket_path(self.dir, "linux")))
        chrome = broker[broker.index("--", 2) + 1:]
        self.assertIn(f"--user-data-dir={self.dir}", chrome)
        # Without it, sites using Akamai or Turnstile can reject sign-in.
        self.assertIn("--disable-blink-features=AutomationControlled", chrome)
        self.assertFalse(any("remote-debugging" in a or "remote-allow-origins" in a for a in argv))
        self.assertEqual(broker[broker.index("--downloads") + 1], str(launcher.DOWNLOADS))
        self.assertNotIn(str(Path.home() / "Downloads"), argv)
        self.assertFalse(any(a.startswith("--profile-directory") for a in chrome))

    def test_macos_launchd_agent_in_the_gui_session(self):
        plist = launcher.launchd_plist(self.dir)
        self.assertEqual(plist["Label"], launcher.unit_name(self.dir, "darwin"))
        self.assertEqual(plist["LimitLoadToSessionType"], "Aqua")
        self.assertNotIn("KeepAlive", plist)
        self.assertTrue(plist["RunAtLoad"])
        self.assertIn(f"--user-data-dir={self.dir}", plist["ProgramArguments"])
        self.assertEqual(plist["ProgramArguments"][1], str(launcher.BROKER))
        plistlib.dumps(plist)  # serializable

    def test_session_env_falls_back_to_systemd_manager(self):
        out = "DISPLAY=:1\nWAYLAND_DISPLAY=wayland-1\nPATH=/bin\nSECRET=x\n"
        env = {k: v for k, v in os.environ.items() if k not in launcher.SESSION_ENV}
        with patch.dict(os.environ, env, clear=True), \
                patch.object(launcher.subprocess, "run", return_value=completed(stdout=out)):
            self.assertEqual(launcher.session_env("linux"), {"DISPLAY": ":1", "WAYLAND_DISPLAY": "wayland-1"})

    def test_owns_matches_only_this_data_folder(self):
        cases = {
            f"/opt/google/chrome/chrome --user-data-dir={self.dir} --remote-debugging-pipe": True,
            f"node agent_chrome_broker.mjs --socket s -- --user-data-dir={self.dir} --no-first-run": True,
            f"/opt/google/chrome/chrome --user-data-dir={self.dir}2 --remote-debugging-pipe": False,
            f"/opt/google/chrome/chrome --type=renderer --user-data-dir={self.dir}": False,
            "/opt/google/chrome/chrome --profile-directory=Profile 3": False,
        }
        for line, expected in cases.items():
            with self.subTest(line=line), patch.object(launcher, "process_args", return_value=[line]):
                self.assertEqual(launcher.owns(1, self.dir, "linux"), expected)
        with patch.object(launcher, "process_args", return_value=None):
            self.assertFalse(launcher.owns(1, self.dir, "linux"))

    def test_singleton_pid(self):
        self.dir.mkdir()
        os.symlink("host-name-31337", self.dir / "SingletonLock")
        self.assertEqual(launcher.singleton_pid(self.dir), 31337)

    def test_profile_preferences_turn_off_the_password_manager(self):
        (self.dir / "Default").mkdir(parents=True)
        (self.dir / "Default/Preferences").write_text(json.dumps({"profile": {"name": "x"}, "keep": 1}))
        launcher.set_profile_preferences(self.dir)
        prefs = json.loads((self.dir / "Default/Preferences").read_text())
        self.assertIs(prefs["credentials_enable_service"], False)
        self.assertIs(prefs["profile"]["password_manager_enabled"], False)
        self.assertEqual((prefs["keep"], prefs["profile"]["name"]), (1, "x"))
        fresh = self.root / "fresh"
        launcher.set_profile_preferences(fresh)
        self.assertIs(json.loads((fresh / "Default/Preferences").read_text())["credentials_enable_service"], False)

    def test_start_reuses_running_instance_and_writes_private_state(self):
        with patch.object(launcher, "status", return_value=self.running()), \
                patch.object(launcher, "launch") as launch:
            result = launcher.start(self.dir, platform="linux")
            again = launcher.start(self.dir, platform="linux")
        launch.assert_not_called()
        self.assertTrue(result["reused"] and again["reused"])
        state = self.dir / launcher.STATE_NAME
        self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o600)
        self.assertEqual(json.loads(state.read_text())["pid"], 4242)
        self.assertEqual(stat.S_IMODE(self.dir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.root / "run/agent-chrome").stat().st_mode), 0o700)

    def test_start_restarts_an_outdated_chrome_only_when_no_other_agent_or_tab_uses_it(self):
        old = self.running() | {"browser": "Chrome/158.0.8127.107"}
        new = self.running(pid=777) | {"browser": "Chrome/159.0.8154.58"}
        relaunch = launcher.relaunch_module()
        self.assertIsNotNone(relaunch)
        patches = [patch.object(launcher, "DOWNLOADS", self.root / "downloads"),
                   patch.object(launcher, "relaunch_module", return_value=relaunch),
                   patch.object(relaunch, "installed_version", return_value="159.0.8154.58"),
                   patch.object(launcher, "service_pid", return_value=None),
                   patch.object(launcher.time, "sleep")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        me, parent = os.getpid(), os.getppid()
        ps = {"own": f"{parent} 1 python3 run_agent_chrome.py --brief b\n{me} {parent} python3 x\n",
              "other": f"{parent} 1 python3 run_agent_chrome.py\n9 8 node /s/agent_chrome_mcp.mjs --mode read\n"}
        for case in ("own", "other", "tabs", "current"):
            with self.subTest(case=case):
                first = {"current": new, "tabs": old | {"pages": 2}}.get(case, old | {"pages": 1})
                statuses = iter([first, self.stopped(), new])
                with patch.object(launcher, "status", side_effect=lambda *a, **k: next(statuses)), \
                        patch.object(launcher.subprocess, "run", return_value=completed(stdout=ps.get(case, ps["own"]))), \
                        patch.object(launcher, "stop") as stop, patch.object(launcher, "launch") as launch:
                    result = launcher.start(self.dir, platform="linux")
                restarted = case == "own"
                self.assertEqual((stop.called, launch.called, result["reused"]), (restarted, restarted, not restarted))
                if restarted:
                    self.assertEqual(result["restarted_outdated"],
                                     "running Chrome/158.0.8127.107, installed 159.0.8154.58")
                elif case != "current":
                    self.assertIn("kept: ", result["outdated"])

    def test_start_launches_once_then_waits_for_the_socket(self):
        downloads = patch.object(launcher, "DOWNLOADS", self.root / "downloads")
        downloads.start()
        self.addCleanup(downloads.stop)
        statuses = iter([self.stopped(), self.stopped(), self.running(pid=777)])
        with patch.object(launcher, "status", side_effect=lambda *a, **k: next(statuses)), \
                patch.object(launcher, "service_pid", return_value=None), \
                patch.object(launcher, "launch") as launch, patch.object(launcher.time, "sleep"):
            result = launcher.start(self.dir, platform="linux")
        launch.assert_called_once()
        self.assertEqual((result["pid"], result["reused"], result["launched"]), (777, False, True))
        self.assertFalse(json.loads((self.dir / "Default/Preferences").read_text())["credentials_enable_service"])
        self.assertEqual(stat.S_IMODE((self.root / "downloads").stat().st_mode), 0o700)

    def test_start_waits_for_a_starting_broker_instead_of_launching_again(self):
        statuses = iter([self.stopped(pid=55), self.running(pid=55)])
        with patch.object(launcher, "status", side_effect=lambda *a, **k: next(statuses)), \
                patch.object(launcher, "launch") as launch, patch.object(launcher.time, "sleep"):
            result = launcher.start(self.dir, platform="linux")
        launch.assert_not_called()
        self.assertFalse(result["launched"])

    def test_start_times_out_with_a_pointer_to_the_log(self):
        with patch.object(launcher, "status", return_value=self.stopped()), \
                patch.object(launcher, "service_pid", return_value=None), \
                patch.object(launcher, "launch"), patch.object(launcher.time, "sleep"):
            with self.assertRaisesRegex(launcher.AgentChromeError, "agent-chrome.log"):
                launcher.start(self.dir, platform="linux", timeout=0)

    def test_launch_failure_is_reported(self):
        with patch.object(launcher, "launch_command", return_value=["systemd-run"]), \
                patch.object(launcher.subprocess, "run", return_value=completed(1, stderr="Failed to connect to bus")):
            with self.assertRaisesRegex(launcher.AgentChromeError, "bus"):
                launcher.launch(self.dir, "linux")

    def test_service_running_something_else_is_never_touched(self):
        """C1: a temp data folder must not stop the live unit (or any unit not using it)."""
        self.dir.mkdir()
        with patch.object(launcher, "service_pid", return_value=999), \
                patch.object(launcher, "owns", return_value=False), \
                patch.object(launcher, "find_running", return_value=None), \
                patch.object(launcher.subprocess, "run") as run, patch.object(launcher.os, "kill") as kill:
            with self.assertRaisesRegex(launcher.AgentChromeError, "not touching"):
                launcher.stop(self.dir, platform="linux")
            with patch.object(launcher, "status", return_value=self.stopped()):
                with self.assertRaisesRegex(launcher.AgentChromeError, "not touching"):
                    launcher.start(self.dir, platform="linux")
        run.assert_not_called()
        kill.assert_not_called()

    def test_stop_uses_the_service_when_its_process_owns_the_folder(self):
        self.dir.mkdir()
        alive = {4242: [True, False], 4000: [True, False]}
        with patch.object(launcher, "find_running", return_value=4242), \
                patch.object(launcher, "service_pid", return_value=4000), \
                patch.object(launcher, "owns", side_effect=lambda pid, *a: alive[pid].pop(0) if len(alive[pid]) > 1 else alive[pid][0]), \
                patch.object(launcher.subprocess, "run", return_value=completed()) as run, \
                patch.object(launcher.os, "kill") as kill, patch.object(launcher.time, "sleep"):
            result = launcher.stop(self.dir, platform="linux")
        self.assertEqual(run.call_args.args[0], ["systemctl", "--user", "stop", f"{launcher.unit_name(self.dir, 'linux')}.service"])
        kill.assert_not_called()
        self.assertEqual((result["stopped_pid"], result["stopped_service_pid"]), (4242, 4000))

    def test_stop_without_a_service_signals_only_the_verified_chrome(self):
        self.dir.mkdir()
        alive = iter([True, False, False])
        with patch.object(launcher, "find_running", return_value=4242), \
                patch.object(launcher, "service_pid", return_value=None), \
                patch.object(launcher, "owns", side_effect=lambda *a: next(alive)), \
                patch.object(launcher.os, "kill") as kill, patch.object(launcher.time, "sleep"):
            launcher.stop(self.dir, platform="darwin")
        kill.assert_called_once_with(4242, signal.SIGTERM)

    def test_stop_with_nothing_running_signals_nothing(self):
        self.dir.mkdir()
        with patch.object(launcher, "find_running", return_value=None), \
                patch.object(launcher, "service_pid", return_value=None), \
                patch.object(launcher.os, "kill") as kill, patch.object(launcher.subprocess, "run") as run:
            launcher.stop(self.dir, platform="linux")
        kill.assert_not_called()
        run.assert_not_called()

    def test_cdp_client_and_tab_cleanup_over_a_socket(self):
        path = self.root / "b.sock"
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(path))
        server.listen()
        self.addCleanup(server.close)
        targets = [{"targetId": "MINE", "type": "page", "url": "https://a"},
                   {"targetId": "USER", "type": "page", "url": "https://b"}]
        seen = []

        def serve():
            while True:
                try:
                    conn, _ = server.accept()
                except OSError:
                    return
                buffer = b""
                with conn:
                    while True:
                        chunk = conn.recv(4096)
                        if not chunk:
                            break
                        buffer += chunk
                        while b"\0" in buffer:
                            raw, _, buffer = buffer.partition(b"\0")
                            message = json.loads(raw)
                            seen.append(message["method"])
                            # An unrelated event first, then the reply in two pieces.
                            conn.sendall(b'{"method":"Target.targetCreated","params":{}}\0')
                            result = {"targetInfos": targets} if message["method"] == "Target.getTargets" else {"product": "Chrome/158"}
                            data = json.dumps({"id": message["id"], "result": result}).encode() + b"\0"
                            conn.sendall(data[:10])
                            conn.sendall(data[10:])

        threading.Thread(target=serve, daemon=True).start()
        self.assertEqual(launcher.probe(path), {"browser": "Chrome/158", "pages": 2})
        result = launcher.close_targets(path, ["MINE"])
        self.assertEqual(result, {"owned": 1, "closed": 1, "failed": 0})
        self.assertEqual(seen[-3:], ["Target.getTargets", "Target.createTarget", "Target.closeTarget"])
        self.assertIsNone(launcher.probe(self.root / "missing.sock"))

    def test_deps_timeout_becomes_a_launcher_error(self):
        target = self.root / "deps"
        with patch.object(launcher, "node_deps_dir", return_value=target), \
                patch.object(launcher.shutil, "which", return_value="/usr/bin/npm"), \
                patch.object(launcher.subprocess, "run", side_effect=subprocess.TimeoutExpired("npm", 600)):
            with self.assertRaisesRegex(launcher.AgentChromeError, "timed out"):
                launcher.ensure_node_deps()

    def test_cli_prints_json_and_status_exit_code(self):
        with patch.object(launcher, "status", return_value=self.stopped()), patch("builtins.print"):
            self.assertEqual(launcher.main(["status"]), 3)
        for error in (launcher.AgentChromeError("no display"), ValueError("bad"), subprocess.TimeoutExpired("x", 1)):
            with patch.object(launcher, "start", side_effect=error), patch("builtins.print") as printed:
                self.assertEqual(launcher.main(["start"]), 1)
            self.assertIn("error", json.loads(printed.call_args.args[0]))


if __name__ == "__main__":
    unittest.main()
