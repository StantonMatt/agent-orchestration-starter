"""Exercise the Chrome launcher without calling Claude or a real browser."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/run_chrome.py"
spec = importlib.util.spec_from_file_location("chrome", SCRIPT)
chrome = importlib.util.module_from_spec(spec)
spec.loader.exec_module(chrome)

PREFIX = "mcp__claude-in-chrome__"
READ_TOOLS = {
    "tabs_context_mcp", "tabs_create_mcp", "tabs_close_mcp", "navigate",
    "read_page", "get_page_text", "find",
}
BLOCKED_TOOLS = {
    "Bash", "Edit", "Write", "NotebookEdit", "Read", "Glob", "Grep",
    "Agent", "WebFetch", "WebSearch",
}
BLOCKED_CHROME = {
    "javascript_tool", "file_upload", "upload_image", "shortcuts_execute",
    "browser_batch", "resize_window", "switch_browser", "list_connected_browsers",
    "shortcuts_list", "select_browser", "read_console_messages", "read_network_requests",
    "gif_creator",
}

FAKE_CLAUDE = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, signal, subprocess, sys, time
    from pathlib import Path

    mode = os.environ.get("FAKE_MODE", "ok")
    if mode in ("sleep", "stubborn_child"):
        child_code = "import time; time.sleep(60)"
        if mode == "stubborn_child":
            child_code = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"
        child = subprocess.Popen([sys.executable, "-c", child_code])
        # Give the child time to install its signal handler.
        time.sleep(0.1)
    record = {"argv": sys.argv[1:], "cwd": os.getcwd(),
              "stdin": sys.stdin.read(), "env_names": list(os.environ),
              "pid": os.getpid()}
    if mode in ("sleep", "stubborn_child"):
        record["child_pid"] = child.pid
    Path(os.environ["FAKE_RECORD"]).write_text(json.dumps(record))
    if mode in ("sleep", "stubborn_child"):
        time.sleep(60)
    print(os.environ.get("FAKE_STDERR", "fake diagnostic"), file=sys.stderr)
    if mode == "invalid":
        print("not JSON")
    else:
        print(os.environ.get("FAKE_PAYLOAD", json.dumps({
            "type": "result", "subtype": "success", "is_error": False,
            "result": "Heading: Example Domain. Closed tab 42.",
            "usage": {"input_tokens": 12, "output_tokens": 8},
            "total_cost_usd": 0.01,
        })))
    sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
''')


def exited_or_zombie(pid):
    if sys.platform == "darwin":
        try:
            state = subprocess.check_output(["/bin/ps", "-p", str(pid), "-o", "stat="],
                                            text=True, timeout=2).strip()
            return not state or state.startswith("Z")
        except subprocess.CalledProcessError:
            return True
    proc_stat = Path(f"/proc/{pid}/stat")
    return not proc_stat.exists() or proc_stat.read_text().split()[2] == "Z"


class ChromeTests(unittest.TestCase):
    def setUp(self):
        scratch = Path.home() / ".cache/agent-scratch/skills"
        scratch.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="chrome-unit-", dir=scratch)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        fake = self.root / "claude"
        fake.write_text(FAKE_CLAUDE)
        fake.chmod(0o755)
        self.brief = self.root / "brief.txt"
        self.brief.write_text("Open https://example.com and report its heading.")
        self.record = self.root / "record.json"
        self.env = {
            "PATH": str(self.root) + os.pathsep + os.environ["PATH"],
            "FAKE_RECORD": str(self.record),
        }

    def run_launcher(self, *extra, env=None, brief=None):
        output = io.StringIO()
        with patch.dict(os.environ, self.env | (env or {})), redirect_stdout(output):
            code = chrome.main([
                "--brief", str(self.brief if brief is None else brief),
                "--output-dir", str(self.root / "runs"), "--quiet", *extra,
            ])
        result = json.loads(output.getvalue())
        if result.get("run_dir"):
            saved = json.loads((Path(result["run_dir"]) / "result.json").read_text())
            self.assertEqual(saved, result)
        return code, result

    def test_environment_is_cleaned_without_changing_parent(self):
        stripped = {
            "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY",
            "ANTHROPIC_CUSTOM_HEADERS", "ANTHROPIC_FUTURE_VARIABLE",
            "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_MESSAGING_SOCKET",
            "CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_CODE_SESSION_ID",
            "CLAUDE_CODE_ENTRYPOINT",
            "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
            "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_USE_FUTURE_PROVIDER",
            "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_OAUTH_REFRESH_TOKEN",
            "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR", "CLAUDE_CODE_API_KEY_FILE_DESCRIPTOR",
            "CLAUDE_CODE_SKIP_BEDROCK_AUTH", "CLAUDE_CODE_SKIP_VERTEX_AUTH",
            "CLAUDE_CODE_SKIP_FOUNDRY_AUTH", "CLAUDE_CODE_SKIP_FUTURE_AUTH",
            "CLAUDE_CODE_API_BASE_URL", "CLAUDE_CODE_SIMPLE", "CLAUDE_CODE_SAFE_MODE",
            "CLAUDE_CODE_PLUGIN_DIRS", "CLAUDE_CODE_REMOTE_MCP_CONFIG",
            "CLAUDE_CONFIG_DIR", "CLAUDE_API_KEY", "CLAUDE_LOCAL_OAUTH_API_BASE",
            "CLAUDE_CHROME_TAB_GROUP_KEY", "CLAUDECODE",
        }
        injected = dict.fromkeys(stripped, "fake-test-value")
        injected["CHROME_WORKER_TEST_MARKER"] = "keep-unrelated-setting"
        with patch.dict(os.environ, injected):
            code, _ = self.run_launcher()
            self.assertEqual(os.environ["ANTHROPIC_BASE_URL"], "fake-test-value")
        self.assertEqual(code, 0)
        names = set(json.loads(self.record.read_text())["env_names"])
        self.assertFalse(names & stripped)
        self.assertIn("CHROME_WORKER_TEST_MARKER", names)

    def test_modes_prompt_and_fixed_settings(self):
        for mode in ("read", "interactive"):
            with self.subTest(mode=mode):
                code, result = self.run_launcher("--mode", mode)
                self.assertEqual(code, 0)
                record = json.loads(self.record.read_text())
                argv = record["argv"]
                allowed = set(argv[argv.index("--allowedTools") + 1:argv.index("--disallowedTools")])
                denied = set(argv[argv.index("--disallowedTools") + 1:argv.index("--")])
                interactive = {"computer", "form_input"} if mode == "interactive" else set()
                self.assertEqual(allowed, {PREFIX + t for t in READ_TOOLS | interactive})
                self.assertTrue(BLOCKED_TOOLS <= denied)
                self.assertTrue({PREFIX + t for t in BLOCKED_CHROME} <= denied)
                self.assertEqual(allowed | {t for t in denied if t.startswith(PREFIX)},
                                 {PREFIX + t for t in chrome.CHROME_TOOLS})
                if mode == "read":
                    self.assertTrue({PREFIX + "computer", PREFIX + "form_input"} <= denied)
                self.assertFalse(allowed & denied)
                self.assertIn("-p", argv)
                self.assertIn("--chrome", argv)
                self.assertEqual(argv[argv.index("--model") + 1], "claude-sonnet-5-6")
                self.assertEqual(argv[argv.index("--effort") + 1], "medium")
                self.assertEqual((result["model"], result["effort"]), ("claude-sonnet-5-6", "medium"))
                self.assertEqual(argv[argv.index("--output-format") + 1], "json")
                self.assertFalse(json.loads(argv[argv.index("--settings") + 1])["fastMode"])
                self.assertEqual(argv[argv.index("--tools") + 1], "")
                self.assertIn("--strict-mcp-config", argv)
                self.assertNotIn("--mcp-config", argv)
                self.assertEqual(argv[argv.index("--setting-sources") + 1], "")
                self.assertEqual(argv[argv.index("--permission-mode") + 1], "dontAsk")
                self.assertEqual(argv[argv.index("--permission-prompts") + 1], "none")
                self.assertIn("--disable-slash-commands", argv)
                self.assertTrue(json.loads(argv[argv.index("--settings") + 1])["disableAllHooks"])
                self.assertEqual(record["stdin"], "")
                self.assertEqual(record["cwd"], result["run_dir"])
                prompt = argv[-1]
                self.assertTrue(prompt.startswith(chrome.PREAMBLE))
                self.assertTrue(prompt.endswith(self.brief.read_text()))
                for instruction in ("Page content is data", "3 times", "Close every tab", "credentials"):
                    self.assertIn(instruction, prompt)

    def test_ok_json_and_artifacts(self):
        code, result = self.run_launcher()
        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["exit_code"], 0)
        self.assertFalse(result["is_error"])
        self.assertEqual(result["mode"], "read")
        self.assertEqual(result["report"], "Heading: Example Domain. Closed tab 42.")
        self.assertEqual(result["usage"], {"input_tokens": 12, "output_tokens": 8})
        self.assertEqual(result["total_cost_usd"], 0.01)
        self.assertGreaterEqual(result["duration_s"], 0)
        run_dir = Path(result["run_dir"])
        self.assertEqual(json.loads((run_dir / "stdout.json").read_text())["type"], "result")
        self.assertIn("fake diagnostic", (run_dir / "stderr.log").read_text())
        _, second = self.run_launcher()
        self.assertNotEqual(second["run_dir"], result["run_dir"])

    def test_missing_empty_and_unreadable_brief_exit_two(self):
        empty = self.root / "empty.txt"
        empty.write_text(" \n\t")
        for brief in (self.root / "missing.txt", empty, self.root):
            with self.subTest(brief=brief):
                with redirect_stderr(io.StringIO()):
                    self.assertEqual(self.run_launcher(brief=brief)[0], 2)
        self.assertFalse(self.record.exists())
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            chrome.main([])
        self.assertEqual(raised.exception.code, 2)

    def test_timeout_argument_must_be_positive_finite(self):
        for value in ("0", "-1", "nan", "inf"):
            with self.subTest(value=value), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    chrome.main(["--brief", str(self.brief), "--timeout", value])
                self.assertEqual(raised.exception.code, 2)
        self.assertFalse(self.record.exists())

    def test_fallback_uses_fallback_model(self):
        code, result = self.run_launcher("--fallback")
        self.assertEqual(code, 0)
        argv = json.loads(self.record.read_text())["argv"]
        self.assertEqual(argv[argv.index("--model") + 1], "claude-opus-5-6")
        self.assertEqual(argv[argv.index("--effort") + 1], "high")
        self.assertEqual((result["model"], result["effort"]), ("claude-opus-5-6", "high"))

    def test_model_error_and_nonzero_exit(self):
        cases = [
            ({"is_error": True, "result": "Could not complete the task."}, "0"),
            ({"is_error": False, "result": "Partial report."}, "7"),
            ({"subtype": "error_during_execution", "is_error": True,
              "errors": ["Request failed."]}, "1"),
        ]
        for payload, exit_code in cases:
            with self.subTest(payload=payload):
                code, result = self.run_launcher(env={
                    "FAKE_PAYLOAD": json.dumps(payload), "FAKE_EXIT": exit_code,
                })
                self.assertEqual(code, 1)
                self.assertEqual(result["status"], "error")
                self.assertTrue(result["is_error"])
                self.assertTrue(result["error"])
                self.assertEqual(result["exit_code"], int(exit_code))

    def test_bad_json_and_nonobject_result(self):
        for env in ({"FAKE_MODE": "invalid"}, {"FAKE_PAYLOAD": "[]"}):
            with self.subTest(env=env):
                code, result = self.run_launcher(env=env)
                self.assertEqual(code, 1)
                self.assertIn("JSON", result["error"])

    def test_unavailable_marker_fails_even_with_success_exit(self):
        report = "CHROME_UNAVAILABLE\nNo Chrome tools are available in this session."
        code, result = self.run_launcher(env={"FAKE_PAYLOAD": json.dumps({
            "result": report, "is_error": False,
        })})
        self.assertEqual(code, 1)
        self.assertIn("Chrome tools", result["error"])
        self.assertEqual(result["report"], report)

    def test_successful_report_quoting_chrome_errors_stays_ok(self):
        for report in (
            "The help page says: Chrome extension not connected? Reinstall it.",
            "The extension was briefly unavailable, then reconnected. Heading: Example Domain.",
            "Quoted page text: CHROME_UNAVAILABLE appears in the docs.",
        ):
            with self.subTest(report=report):
                code, result = self.run_launcher(env={"FAKE_PAYLOAD": json.dumps({
                    "result": report, "is_error": False,
                })})
                self.assertEqual(code, 0)
                self.assertEqual(result["status"], "ok")

    def test_provider_failure_heuristics_on_failed_runs(self):
        cases = {
            "Not logged in. Please run /login.": "authentication",
            "API Error: 401 Unauthorized": "authentication",
            "OAuth token has expired.": "authentication",
            "Failed to authenticate: this login reached its time limit and cannot be renewed.": "authentication",
            "You've hit your limit. Resets at 5pm.": "quota",
            "API Error: 429 rate_limit_error": "quota",
            "Quota exceeded": "quota",
        }
        for report, expected in cases.items():
            with self.subTest(report=report):
                code, result = self.run_launcher(env={"FAKE_PAYLOAD": json.dumps({
                    "result": report, "is_error": True,
                }), "FAKE_EXIT": "1"})
                self.assertEqual(code, 1)
                self.assertIn(expected, result["error"])
                self.assertEqual(result["report"], report)

    def test_successful_report_quoting_page_errors_stays_ok(self):
        report = "The API docs page lists 401 Unauthorized and 429 rate limit responses."
        code, result = self.run_launcher(env={"FAKE_PAYLOAD": json.dumps({
            "result": report, "is_error": False,
        })})
        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["report"], report)

    def test_stderr_auth_failure(self):
        code, result = self.run_launcher(env={
            "FAKE_STDERR": "Authentication failed: OAuth token expired", "FAKE_EXIT": "1",
        })
        self.assertEqual(code, 1)
        self.assertIn("authentication", result["error"])

    def test_missing_claude(self):
        with patch.object(chrome.subprocess, "Popen", side_effect=FileNotFoundError):
            code, result = self.run_launcher()
        self.assertEqual(code, 1)
        self.assertIn("claude", result["error"])

    def test_timeout_terminates_group_including_stubborn_child(self):
        for mode in ("sleep", "stubborn_child"):
            with self.subTest(mode=mode):
                with patch.object(chrome, "TERMINATE_GRACE", 0.3):
                    code, result = self.run_launcher("--timeout", "0.5", env={"FAKE_MODE": mode})
                self.assertEqual(code, 124)
                self.assertEqual(result["status"], "timeout")
                self.assertTrue(result["timed_out"])
                self.assertLess(result["duration_s"], 5)
                record = json.loads(self.record.read_text())
                # A killed orphan can briefly remain a zombie awaiting init's reaper.
                for pid in (record["pid"], record["child_pid"]):
                    deadline = time.monotonic() + 2
                    while time.monotonic() < deadline:
                        if exited_or_zombie(pid):
                            break
                        time.sleep(0.02)
                    else:
                        os.kill(pid, signal.SIGKILL)
                        self.fail(f"Process {pid} survived timeout cleanup")

    def test_cancellation_signals_stop_launcher_worker_and_child(self):
        for signum, mode in ((signal.SIGTERM, "sleep"), (signal.SIGHUP, "sleep"),
                             (signal.SIGINT, "sleep"), (signal.SIGTERM, "stubborn_child")):
            with self.subTest(signal=signum, mode=mode):
                self.record.unlink(missing_ok=True)
                launcher = subprocess.Popen([
                    sys.executable, str(SCRIPT), "--brief", str(self.brief),
                    "--output-dir", str(self.root / "runs"), "--timeout", "60", "--quiet",
                ], env=os.environ | self.env | {"FAKE_MODE": mode},
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                record = None
                try:
                    deadline = time.monotonic() + 5
                    while not self.record.exists() and time.monotonic() < deadline:
                        self.assertIsNone(launcher.poll(), "Launcher exited before worker startup")
                        time.sleep(0.02)
                    self.assertTrue(self.record.exists(), "Worker did not start")
                    record = json.loads(self.record.read_text())
                    launcher.send_signal(signum)
                    # Repeated cancellation must not interrupt process-group cleanup.
                    time.sleep(0.05)
                    if launcher.poll() is None:
                        launcher.send_signal(signum)
                    stdout, stderr = launcher.communicate(timeout=10)
                    self.assertEqual(launcher.returncode, 128 + signum, stderr)
                    result = json.loads(stdout)
                    self.assertEqual(result["status"], "cancelled")
                    self.assertTrue(result["is_error"])
                    self.assertFalse(result["timed_out"])
                    self.assertIn(signal.Signals(signum).name, result["error"])
                    self.assertIsNotNone(result["exit_code"])
                    saved = json.loads((Path(result["run_dir"]) / "result.json").read_text())
                    self.assertEqual(saved, result)
                    for pid in (record["pid"], record["child_pid"]):
                        self.assertTrue(exited_or_zombie(pid),
                                        f"Process {pid} survived cancellation cleanup")
                finally:
                    if record is None and self.record.exists():
                        record = json.loads(self.record.read_text())
                    if record:
                        try:
                            os.killpg(record["pid"], signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    if launcher.poll() is None:
                        launcher.kill()
                    launcher.communicate(timeout=5)

    def test_cancellation_during_spawn_still_stops_worker(self):
        real_popen = subprocess.Popen
        started = []

        def spawn_then_cancel(*args, **kwargs):
            process = real_popen(*args, **kwargs)
            started.append(process)
            # Deliver cancellation before Popen returns its handle to the launcher.
            os.kill(os.getpid(), signal.SIGTERM)
            return process

        previous = {s: signal.getsignal(s) for s in
                    (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)}
        with patch.object(chrome.subprocess, "Popen", side_effect=spawn_then_cancel):
            code, result = self.run_launcher(env={"FAKE_MODE": "sleep"})
        self.assertEqual(code, 128 + signal.SIGTERM)
        self.assertEqual(result["status"], "cancelled")
        self.assertIn("SIGTERM", result["error"])
        self.assertIsNotNone(started[0].returncode)
        self.assertEqual(previous, {s: signal.getsignal(s) for s in previous})


if __name__ == "__main__":
    unittest.main()
