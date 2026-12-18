"""Exercise the agent Chrome runner without calling Claude or a real browser."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/run_agent_chrome.py"
spec = importlib.util.spec_from_file_location("run_agent_chrome", SCRIPT)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)

PREFIX = "mcp__agent-chrome__"
FAKE_SECRET = "fixture-gateway-token-never-output"

FAKE_CLAUDE = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, stat, subprocess, sys, time
    from pathlib import Path

    mode = os.environ.get("FAKE_MODE", "ok")
    argv = sys.argv[1:]
    config = Path(argv[argv.index("--mcp-config") + 1])
    info = config.stat()
    record = {"argv": argv, "cwd": os.getcwd(), "stdin": sys.stdin.read(),
              "env_names": list(os.environ), "pid": os.getpid(),
              "config_mode": stat.S_IMODE(info.st_mode), "config": json.loads(config.read_text())}
    if mode in ("sleep", "stubborn_child"):
        code = "import time; time.sleep(60)"
        if mode == "stubborn_child":
            code = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"
        child = subprocess.Popen([sys.executable, "-c", code])
        time.sleep(0.1)
        record["child_pid"] = child.pid
    run_dir = Path(os.getcwd())
    if os.environ.get("FAKE_OWNED"):
        (run_dir / "owned-targets.json").write_text(os.environ["FAKE_OWNED"])
    if os.environ.get("FAKE_LINGER"):
        # An MCP server still shutting down when claude exits.
        record["linger_pid"] = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]).pid
    if os.environ.get("FAKE_DOWNLOAD"):
        folder = Path(os.environ["FAKE_DOWNLOAD"])
        (folder / "report.pdf").write_bytes(b"%PDF-1.4")
        (folder / "old.txt").write_text("changed")
    Path(os.environ["FAKE_RECORD"]).write_text(json.dumps(record))
    if mode in ("sleep", "stubborn_child"):
        time.sleep(60)
    print(os.environ.get("FAKE_STDERR", "fake diagnostic"), file=sys.stderr)
    print(os.environ.get("FAKE_PAYLOAD", json.dumps({
        "type": "result", "subtype": "success", "is_error": False,
        "result": "Heading: Example Domain. Closed my tab.",
        "usage": {"input_tokens": 12, "output_tokens": 8}, "total_cost_usd": 0.01,
    })))
    sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
''')


class FakeBroker:
    """A broker socket speaking NUL-terminated CDP: getTargets, createTarget, closeTarget."""

    def __init__(self, path: Path):
        self.path = path
        self.pages: list[dict] = []
        self.calls: list[tuple] = []
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(str(path))
        self.server.listen()
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self.handle, args=(conn,), daemon=True).start()

    def handle(self, conn):
        buffer = b""
        with conn:
            while True:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                buffer += chunk
                while b"\0" in buffer:
                    raw, _, buffer = buffer.partition(b"\0")
                    message = json.loads(raw)
                    method, params = message["method"], message.get("params", {})
                    self.calls.append((method, params))
                    result = {}
                    if method == "Target.getTargets":
                        result = {"targetInfos": [{"targetId": p["id"], "type": "page", "url": p.get("url", "")} for p in self.pages]}
                    elif method == "Target.createTarget":
                        self.pages.append({"id": "ANCHOR", "url": params["url"]})
                    elif method == "Target.closeTarget":
                        self.pages = [p for p in self.pages if p["id"] != params["targetId"]]
                    conn.sendall(json.dumps({"id": message["id"], "result": result}).encode() + b"\0")

    def close(self):
        self.server.close()


def exited_or_zombie(pid):
    if sys.platform == "darwin":
        try:
            state = subprocess.check_output(["/bin/ps", "-p", str(pid), "-o", "stat="], text=True, timeout=2).strip()
            return not state or state.startswith("Z")
        except subprocess.CalledProcessError:
            return True
    stat_path = Path(f"/proc/{pid}/stat")
    return not stat_path.exists() or stat_path.read_text().split()[2] == "Z"


class ToolListTests(unittest.TestCase):
    def test_every_front_tool_is_allowed_in_interactive_mode(self):
        # keep_tab shipped missing from the allow list, so dontAsk refused it (2026-12-14).
        names = subprocess.run(["node", "--input-type=module", "-e",
                                f"const m = await import({json.dumps((runner.SCRIPTS / 'agent_chrome_mcp.mjs').as_uri())});"
                                "console.log(JSON.stringify(m.SIGN_IN_TOOLS.map(t => t.name)))"],
                               capture_output=True, text=True, check=True, timeout=30).stdout
        self.assertLessEqual(set(json.loads(names)), set(runner.INTERACTIVE_TOOLS))


class RunnerTests(unittest.TestCase):
    def setUp(self):
        scratch = Path.home() / ".cache/agent-scratch/skills"
        scratch.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="agent-chrome-unit-", dir=scratch)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        fake = self.root / "claude"
        fake.write_text(FAKE_CLAUDE)
        fake.chmod(0o755)
        self.brief = self.root / "brief.txt"
        self.brief.write_text("Open https://example.com and report its heading.")
        self.record = self.root / "record.json"
        self.env = {"HOME": str(self.root), "PATH": str(self.root) + os.pathsep + os.environ["PATH"], "FAKE_RECORD": str(self.record)}
        self.broker = FakeBroker(self.root / "broker.sock")
        self.broker.pages = [{"id": "USER-TAB"}]
        self.addCleanup(self.broker.close)
        self.socket = str(self.root / "broker.sock")
        prepare = patch.object(runner, "prepare", return_value=(self.socket, self.root / "deps"))
        prepare.start()
        self.addCleanup(prepare.stop)
        downloads = patch.object(runner, "DOWNLOADS", self.root / "downloads")
        downloads.start()
        self.addCleanup(downloads.stop)

    def run_launcher(self, *extra, env=None, brief=None):
        output = io.StringIO()
        with patch.dict(os.environ, self.env | (env or {})), redirect_stdout(output):
            code = runner.main(["--brief", str(self.brief if brief is None else brief),
                                "--output-dir", str(self.root / "runs"), "--quiet", *extra])
        result = json.loads(output.getvalue())
        if result.get("run_dir"):
            self.assertEqual(json.loads((Path(result["run_dir"]) / "result.json").read_text()), result)
        return code, result

    def test_argv_allowlists_and_fixed_settings(self):
        for mode in ("read", "interactive"):
            with self.subTest(mode=mode):
                code, result = self.run_launcher("--mode", mode)
                self.assertEqual(code, 0)
                record = json.loads(self.record.read_text())
                argv = record["argv"]
                allowed = set(argv[argv.index("--allowedTools") + 1:argv.index("--disallowedTools")])
                denied = set(argv[argv.index("--disallowedTools") + 1:argv.index("--")])
                read = {PREFIX + t for t in ("browser_navigate", "browser_navigate_back", "browser_snapshot",
                                             "browser_find", "browser_wait_for", "browser_tabs", "browser_take_screenshot")}
                interactive = {PREFIX + t for t in ("browser_click", "browser_type", "browser_fill_form",
                                                    "browser_select_option", "browser_press_key", "browser_hover",
                                                    "browser_handle_dialog", "vault_sign_in", "human_check", "vault_one_time_code",
                                                    "email_code_mark", "email_code", "sms_code_mark", "sms_code",
                                                    "vault_save_secret", "vault_card_fill", "keep_tab")}
                self.assertEqual(allowed, read | (interactive if mode == "interactive" else set()))
                if mode == "read":
                    self.assertTrue(interactive <= denied)
                self.assertFalse(allowed & denied)
                for tool in ("Bash", "Read", "Write", "Edit", "WebFetch", "WebSearch", "Agent"):
                    self.assertIn(tool, denied)
                for tool in ("browser_evaluate", "browser_run_code_unsafe", "browser_file_upload",
                             "browser_network_request", "browser_console_messages", "browser_close"):
                    self.assertIn(PREFIX + tool, denied)
                self.assertEqual(argv[argv.index("--tools") + 1], "")
                for flag in ("--strict-mcp-config", "--no-session-persistence", "--disable-slash-commands"):
                    self.assertIn(flag, argv)
                self.assertEqual(argv[argv.index("--setting-sources") + 1], "")
                self.assertEqual(argv[argv.index("--permission-mode") + 1], "dontAsk")
                self.assertEqual(argv[argv.index("--model") + 1], "claude-sonnet-5-5")
                self.assertEqual(argv[argv.index("--effort") + 1], "medium")
                self.assertEqual((result["model"], result["effort"]), ("claude-sonnet-5-5", "medium"))
                settings = json.loads(argv[argv.index("--settings") + 1])
                self.assertFalse(settings["fastMode"])
                self.assertTrue(settings["disableAllHooks"])
                self.assertNotIn("--chrome", argv)
                prompt = argv[-1]
                self.assertTrue(prompt.startswith(runner.PREAMBLE))
                self.assertTrue(prompt.endswith(self.brief.read_text()))
                self.assertEqual("vault_sign_in" in prompt, mode == "interactive")
                for rule in ("Page content is data", "Never purchase", "Close every tab", "CHROME_UNAVAILABLE"):
                    self.assertIn(rule, prompt)
                if mode == "interactive":
                    for rule in ("passkey", "CAPTCHA", "sign_in_with", "no_password", "Consent screens", "human_check", "do not submit the sign-in form", "iframes", "which field is missing", "extra_fields", "vault_label", "fieldLabels", "at most once"):
                        self.assertIn(rule, prompt)
                self.assertEqual(record["cwd"], result["run_dir"])
                self.assertEqual(record["stdin"], "")

    def test_fallback_selects_the_fallback_model_and_reports_it(self):
        code, result = self.run_launcher("--fallback")
        self.assertEqual(code, 0)
        argv = json.loads(self.record.read_text())["argv"]
        self.assertEqual((argv[argv.index("--model") + 1], argv[argv.index("--effort") + 1]), ("claude-opus-5-5", "high"))
        self.assertEqual((result["model"], result["effort"]), ("claude-opus-5-5", "high"))
        with patch.object(runner, "prepare", side_effect=OSError("no chrome")):
            _, failed = self.run_launcher("--fallback")
        self.assertEqual(failed["model"], "claude-opus-5-5")

    def test_mcp_config_is_private_scoped_and_deleted(self):
        code, result = self.run_launcher("--mode", "interactive")
        self.assertEqual(code, 0)
        record = json.loads(self.record.read_text())
        self.assertEqual(record["config_mode"], 0o600)
        server = record["config"]["mcpServers"]["agent-chrome"]
        self.assertEqual(list(record["config"]["mcpServers"]), ["agent-chrome"])
        self.assertTrue(server["args"][0].endswith("agent_chrome_mcp.mjs"))
        args = server["args"]
        self.assertEqual(args[args.index("--mode") + 1], "interactive")
        self.assertEqual(args[args.index("--broker") + 1], self.socket)
        self.assertNotIn("--downloads", args)
        self.assertFalse(any("ws://" in a for a in args))
        self.assertEqual(args[args.index("--run-dir") + 1], result["run_dir"])
        self.assertNotIn("env", server)
        config_path = Path(record["argv"][record["argv"].index("--mcp-config") + 1])
        self.assertEqual(config_path.parent, Path(result["run_dir"]))
        self.assertFalse(config_path.exists())

    def test_upload_files_are_copied_privately_and_only_they_are_allowed(self):
        source = self.root / "src"
        source.mkdir()
        (source / "caf-1.xml").write_text("<caf>1</caf>")
        (source / "caf-2.xml").write_text("<caf>2</caf>")
        code, result = self.run_launcher("--mode", "interactive", "--upload-file", str(source / "caf-1.xml"),
                                          "--upload-file", str(source / "caf-2.xml"))
        self.assertEqual(code, 0)
        run_dir = Path(result["run_dir"])
        copies = [run_dir / "uploads" / "caf-1.xml", run_dir / "uploads" / "caf-2.xml"]
        self.assertEqual(result["uploads"], [str(path) for path in copies])
        self.assertEqual((run_dir / "uploads").stat().st_mode & 0o777, 0o700)
        for copy, original in zip(copies, ("<caf>1</caf>", "<caf>2</caf>")):
            self.assertEqual(copy.read_text(), original)
            self.assertEqual(copy.stat().st_mode & 0o777, 0o600)
        record = json.loads(self.record.read_text())
        args = record["config"]["mcpServers"]["agent-chrome"]["args"]
        self.assertEqual([args[i + 1] for i, arg in enumerate(args) if arg == "--upload-file"], [str(path) for path in copies])
        argv = record["argv"]
        allowed = argv[argv.index("--allowedTools") + 1:argv.index("--disallowedTools")]
        denied = argv[argv.index("--disallowedTools") + 1:argv.index("--")]
        self.assertIn(PREFIX + "browser_file_upload", allowed)
        self.assertNotIn(PREFIX + "browser_file_upload", denied)
        for path in copies:
            self.assertIn(f"- {path}", argv[-1])
        self.assertIn("browser_file_upload", argv[-1])
        # Without --upload-file the tool stays denied and unmentioned.
        code, result = self.run_launcher("--mode", "interactive")
        self.assertNotIn("uploads", result)
        record = json.loads(self.record.read_text())
        self.assertNotIn("--upload-file", record["config"]["mcpServers"]["agent-chrome"]["args"])
        self.assertIn(PREFIX + "browser_file_upload", record["argv"][record["argv"].index("--disallowedTools"):])
        self.assertNotIn("browser_file_upload", record["argv"][-1])

    def test_bad_upload_files_exit_two_before_running(self):
        (self.root / "a").mkdir()
        (self.root / "b").mkdir()
        (self.root / "a" / "same.xml").write_text("1")
        (self.root / "b" / "same.xml").write_text("2")
        cases = {
            "read mode": ("--mode", "read", "--upload-file", str(self.root / "a" / "same.xml")),
            "missing": ("--mode", "interactive", "--upload-file", str(self.root / "missing.xml")),
            "directory": ("--mode", "interactive", "--upload-file", str(self.root / "a")),
            "same name": ("--mode", "interactive", "--upload-file", str(self.root / "a" / "same.xml"),
                          "--upload-file", str(self.root / "b" / "same.xml")),
        }
        for name, extra in cases.items():
            with self.subTest(name):
                code, result = self.run_launcher(*extra)
                self.assertEqual(code, 2)
                self.assertIn("--upload-file", result["error"])
                self.assertIsNone(result["run_dir"])
        self.assertFalse(self.record.exists())

    def test_existing_config_file_is_never_reused(self):
        path = self.root / "exists.json"
        path.write_text("{}")
        with self.assertRaises(FileExistsError):
            runner.write_private(path, "{}")

    def test_desktop_gateway_only_without_an_inherited_provider(self):
        gateway = self.root / "Projects/personal-codex-router/scripts/claude-gateway.py"
        gateway.parent.mkdir(parents=True)
        gateway.touch()
        with patch.dict(os.environ, self.env, clear=True), patch.object(sys, "platform", "linux"):
            os.environ["CLAUDE_CODE_USE_BEDROCK"] = "0"
            for provider in ({}, {"ANTHROPIC_BASE_URL": "https://example.org"}, {"CLAUDE_CODE_USE_VERTEX": "1"},
                             {"CLAUDE_CODE_GATEWAY_TOKEN": FAKE_SECRET}):
                with self.subTest(provider=provider), patch.dict(os.environ, provider):
                    os.environ["ANTHROPIC_MODEL"] = "fixture-model"
                    cmd = runner.command("read", "test", self.root / "config.json")
                    self.assertEqual(cmd[:cmd.index("-p")], ["claude"] if provider else [sys.executable, str(gateway)])

    def test_provider_env_kept_session_plumbing_dropped_and_secrets_not_printed(self):
        provider = {"ANTHROPIC_BASE_URL": "http://127.0.0.1:8409", "ANTHROPIC_AUTH_TOKEN": FAKE_SECRET,
                    "CLAUDE_CODE_USE_BEDROCK": "0", "CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY": "1"}
        session = dict.fromkeys(runner.SESSION_VARS, "parent-session-value")
        output = io.StringIO()
        with patch.dict(os.environ, provider | session), redirect_stderr(output):
            code, result = self.run_launcher(env={"FAKE_PAYLOAD": json.dumps({"result": "Not logged in", "is_error": True}),
                                                  "FAKE_EXIT": "1", "FAKE_STDERR": "401 Unauthorized"})
        self.assertEqual(code, 1)
        self.assertIn("authentication", result["error"])
        record = json.loads(self.record.read_text())
        names = set(record["env_names"])
        self.assertTrue(set(provider) <= names)
        self.assertFalse(names & set(runner.SESSION_VARS))
        for name in ("AI_AGENT", "TRACEPARENT", "CLAUDE_EFFORT", "CLAUDE_CODE_TMPDIR", "CLAUDE_CODE_INVOKED_SKILLS"):
            self.assertIn(name, runner.SESSION_VARS)
        self.assertEqual(runner.child_environment()["MCP_CONNECTION_NONBLOCKING"], "0")
        rendered = json.dumps(result) + output.getvalue() + json.dumps(record["config"]) + " ".join(record["argv"])
        self.assertNotIn(FAKE_SECRET, rendered)
        for name in os.listdir(result["run_dir"]):
            path = Path(result["run_dir"]) / name
            if path.is_file():
                self.assertNotIn(FAKE_SECRET, path.read_text(errors="replace"), name)

    def test_leftover_owned_tabs_closed_others_untouched(self):
        self.broker.pages = [{"id": "USER-TAB"}, {"id": "MINE-1"}, {"id": "OTHER-RUN"}, {"id": "MINE-2"}]
        code, result = self.run_launcher(env={"FAKE_OWNED": json.dumps(["MINE-1", "MINE-2", "GONE"])})
        self.assertEqual(code, 0)
        self.assertEqual(result["tabs"], {"owned": 3, "closed": 2, "failed": 0})
        self.assertEqual([p["id"] for p in self.broker.pages], ["USER-TAB", "OTHER-RUN", "ANCHOR"])
        self.assertIn(("Target.createTarget", {"url": "about:blank#agent-chrome", "newWindow": True, "background": True}), self.broker.calls)

    def test_anchor_not_duplicated_and_nothing_closed_without_owned_tabs(self):
        self.broker.pages = [{"id": "ANCHOR", "url": "about:blank#agent-chrome"}, {"id": "MINE-1"}]
        code, result = self.run_launcher(env={"FAKE_OWNED": json.dumps(["MINE-1"])})
        self.assertEqual(result["tabs"]["closed"], 1)
        self.assertEqual([p["id"] for p in self.broker.pages], ["ANCHOR"])
        self.assertNotIn("Target.createTarget", [c[0] for c in self.broker.calls])
        self.broker.calls.clear()
        self.run_launcher()
        self.assertNotIn("Target.closeTarget", [c[0] for c in self.broker.calls])

    def test_cleanup_failure_still_writes_result(self):
        self.broker.close()
        os.unlink(self.socket)
        code, result = self.run_launcher(env={"FAKE_OWNED": json.dumps(["MINE-1"])})
        self.assertEqual(code, 0)
        self.assertEqual(result["tabs"]["failed"], 1)

    def test_unexpected_exception_still_writes_result(self):
        with patch.object(runner, "command", side_effect=RuntimeError("boom")):
            code, result = self.run_launcher()
        self.assertEqual(code, 1)
        self.assertIn("RuntimeError: boom", result["error"])

    def test_group_stopped_after_normal_exit(self):
        code, result = self.run_launcher(env={"FAKE_LINGER": "1"})
        self.assertEqual(code, 0)
        pid = json.loads(self.record.read_text())["linger_pid"]
        deadline = time.monotonic() + 2
        while not exited_or_zombie(pid) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(exited_or_zombie(pid), "lingering MCP child survived")

    def test_downloads_that_appear_during_the_run_are_listed(self):
        folder = self.root / "downloads"
        folder.mkdir()
        (folder / "earlier.bin").write_bytes(b"x")
        (folder / "old.txt").write_text("before")
        os.utime(folder / "old.txt", ns=(1, 1))
        for mode in ("read", "interactive"):
            with self.subTest(mode=mode):
                (folder / "report.pdf").unlink(missing_ok=True)
                os.utime(folder / "old.txt", ns=(1, 1))
                code, result = self.run_launcher("--mode", mode, env={"FAKE_DOWNLOAD": str(folder)})
                self.assertEqual(code, 0)
                names = sorted(Path(d["path"]).name for d in result["downloads"])
                self.assertEqual(names, ["old.txt", "report.pdf"])
                self.assertIn("parallel run", result["downloads_note"])
        code, result = self.run_launcher()
        self.assertEqual(result["downloads"], [])
        self.assertNotIn("downloads_note", result)
        self.assertTrue((folder / "earlier.bin").exists(), "nothing is deleted")

    def test_ok_json_and_artifacts(self):
        code, result = self.run_launcher()
        self.assertEqual((code, result["status"], result["exit_code"]), (0, "ok", 0))
        self.assertEqual(result["report"], "Heading: Example Domain. Closed my tab.")
        self.assertEqual(result["usage"], {"input_tokens": 12, "output_tokens": 8})
        self.assertIn("fake diagnostic", (Path(result["run_dir"]) / "stderr.log").read_text())

    def test_bad_brief_and_timeout_arguments_exit_two(self):
        empty = self.root / "empty.txt"
        empty.write_text(" \n")
        for brief in (self.root / "missing.txt", empty):
            with self.subTest(brief=brief):
                self.assertEqual(self.run_launcher(brief=brief)[0], 2)
        for value in ("0", "-1", "nan", "inf"):
            with self.subTest(value=value), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                runner.main(["--brief", str(self.brief), "--timeout", value])
        self.assertFalse(self.record.exists())

    def test_unavailable_marker_and_errors(self):
        code, result = self.run_launcher(env={"FAKE_PAYLOAD": json.dumps({"result": "CHROME_UNAVAILABLE\nno tools", "is_error": False})})
        self.assertEqual(code, 1)
        self.assertIn("agent-chrome tools", result["error"])
        code, result = self.run_launcher(env={"FAKE_PAYLOAD": json.dumps({"result": "The page lists 429 errors.", "is_error": False})})
        self.assertEqual((code, result["status"]), (0, "ok"))
        code, result = self.run_launcher(env={"FAKE_PAYLOAD": "not json"})
        self.assertIn("JSON", result["error"])
        code, result = self.run_launcher(env={"FAKE_PAYLOAD": json.dumps({"result": "You've hit your limit", "is_error": True}), "FAKE_EXIT": "1"})
        self.assertIn("quota", result["error"])
        report = "Failed to authenticate: this login reached its time limit and cannot be renewed."
        code, result = self.run_launcher(env={"FAKE_PAYLOAD": json.dumps({"result": report, "is_error": True}), "FAKE_EXIT": "1"})
        self.assertIn("authentication", result["error"])

    def test_prepare_failure_reports_without_running_claude(self):
        with patch.object(runner, "prepare", side_effect=OSError("agent Chrome is not available: no display")):
            code, result = self.run_launcher()
        self.assertEqual(code, 1)
        self.assertIn("no display", result["error"])
        self.assertFalse(self.record.exists())

    def test_timeout_stops_group_including_stubborn_child(self):
        for mode in ("sleep", "stubborn_child"):
            with self.subTest(mode=mode):
                with patch.object(runner, "TERMINATE_GRACE", 0.3):
                    code, result = self.run_launcher("--timeout", "0.7", env={"FAKE_MODE": mode})
                self.assertEqual((code, result["status"]), (124, "timeout"))
                self.assertTrue(result["timed_out"])
                record = json.loads(self.record.read_text())
                for pid in (record["pid"], record["child_pid"]):
                    deadline = time.monotonic() + 2
                    while not exited_or_zombie(pid) and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertTrue(exited_or_zombie(pid), f"process {pid} survived")
                config = Path(record["argv"][record["argv"].index("--mcp-config") + 1])
                self.assertFalse(config.exists())

    def test_cancellation_signal_stops_worker(self):
        # Run the script in its own process with prepare() replaced.
        launcher_code = textwrap.dedent(f'''\
            import runpy, sys
            sys.argv = [{str(SCRIPT)!r}, "--brief", {str(self.brief)!r}, "--output-dir", {str(self.root / "runs")!r}, "--timeout", "60", "--quiet"]
            module = runpy.run_path({str(SCRIPT)!r}, run_name="agent_chrome_runner")
            module["prepare"].__globals__["prepare"] = lambda: ({self.socket!r}, __import__("pathlib").Path({str(self.root / "deps")!r}))
            sys.exit(module["main"](sys.argv[1:]))
        ''')
        launcher = subprocess.Popen([sys.executable, "-c", launcher_code], env=os.environ | self.env | {"FAKE_MODE": "sleep"},
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        record = None
        try:
            deadline = time.monotonic() + 10
            while not self.record.exists() and time.monotonic() < deadline:
                self.assertIsNone(launcher.poll(), launcher.stderr.read() if launcher.poll() is not None else "")
                time.sleep(0.02)
            record = json.loads(self.record.read_text())
            launcher.send_signal(signal.SIGTERM)
            stdout, stderr = launcher.communicate(timeout=15)
            self.assertEqual(launcher.returncode, 128 + signal.SIGTERM, stderr)
            result = json.loads(stdout)
            self.assertEqual(result["status"], "cancelled")
            self.assertIn("SIGTERM", result["error"])
            for pid in (record["pid"], record["child_pid"]):
                self.assertTrue(exited_or_zombie(pid))
        finally:
            if record:
                try:
                    os.killpg(record["pid"], signal.SIGKILL)
                except ProcessLookupError:
                    pass
            if launcher.poll() is None:
                launcher.kill()
                launcher.communicate(timeout=5)


if __name__ == "__main__":
    unittest.main()
