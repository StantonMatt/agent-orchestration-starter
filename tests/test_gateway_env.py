"""Gateway preparation tools use fixture homes and never report key values."""
from contextlib import redirect_stdout
import copy
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import tomllib
import unittest
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
NAME = "PERSONAL_CODEX_GATEWAY_API_KEY"
KEY_RELATIVE = ".config/personal-codex-router/codex-client.env"
FAKE_KEY = "fixture-secret-never-output"
PROVIDER = '''model_provider = "gateway"
# Keep the surrounding bytes.
[model_providers.gateway] # provider comment
base_url = "http://127.0.0.1:8317/v1"
http_headers = { "X-Api-Key" = "fixture-secret-never-output", "Other" = "keep" }
experimental_bearer_token = "fixture-bearer-never-output"
'''


def load(path, name):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


tool = load(ROOT / "bin/codex-gateway-env", "gateway_env")
worker = load(ROOT / "skills/delegate-work/scripts/run_worker.py", "gateway_worker")
review = load(ROOT / "skills/review-fix-loop/scripts/run_review_pass.py", "gateway_review")


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="gateway-env-test-")
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name)
        self.env = {**os.environ, "HOME": str(self.home), "PYTHONDONTWRITEBYTECODE": "1"}
        self.env.pop(NAME, None)
        self.env.pop("CODEX_WITH_GATEWAY_BIN", None)
        self.environment = patch.dict(os.environ, self.env, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def key(self, data=None):
        path = self.home / KEY_RELATIVE
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.write_bytes(data if data is not None else (NAME + "=" + FAKE_KEY + "\n").encode())
        path.chmod(0o600)
        return path

    def config(self, text=PROVIDER, relative=".codex"):
        path = self.home / relative / "config.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
        path.chmod(0o640)
        return path

    def invoke(self, *args, ok=True):
        result = subprocess.run([sys.executable, "-B", str(ROOT / "bin/codex-gateway-env"), *args],
                                env=self.env, capture_output=True, text=True, timeout=15)
        self.assertNotIn(FAKE_KEY, result.stdout + result.stderr)
        self.assertNotIn("fixture-bearer-never-output", result.stdout + result.stderr)
        self.assertEqual(result.returncode, 0 if ok else 1, result.stderr)
        return result


class WrapperTests(Fixture):
    def setUp(self):
        super().setUp()
        self.stub_dir = self.home / "real"
        self.stub_dir.mkdir()
        self.stub = self.stub_dir / "codex"
        self.stub.write_text('#!' + sys.executable + '''
import json, os, sys
print(json.dumps({"set": bool(os.environ.get("PERSONAL_CODEX_GATEWAY_API_KEY")),
                  "argv": sys.argv[1:], "stdin": sys.stdin.read()}))
sys.exit(int(os.environ.get("STUB_EXIT", "0")))
''')
        self.stub.chmod(0o755)
        self.env["CODEX_WITH_GATEWAY_BIN"] = str(self.stub)

    def run_wrapper(self, *args):
        result = subprocess.run([str(ROOT / "bin/codex-with-gateway"), *args], input="input preserved\n",
                                env=self.env, capture_output=True, text=True, timeout=10)
        self.assertNotIn(FAKE_KEY, result.stdout + result.stderr)
        return result

    def test_valid_arguments_stdin_and_exit_status(self):
        self.key()
        self.env["STUB_EXIT"] = "23"
        result = self.run_wrapper("exec", "two words", "", "*", "--flag=a=b")
        self.assertEqual(result.returncode, 23)
        self.assertEqual(result.stderr, "")
        self.assertEqual(json.loads(result.stdout), dict(set=True,
                         argv=["exec", "two words", "", "*", "--flag=a=b"], stdin="input preserved\n"))

    def test_missing_file_unsets_inherited_value(self):
        self.env[NAME] = FAKE_KEY
        result = self.run_wrapper()
        self.assertEqual(result.returncode, 0)
        self.assertFalse(json.loads(result.stdout)["set"])
        self.assertEqual(len(result.stderr.splitlines()), 1)

    def test_malformed_file_unsets_inherited_value(self):
        cases = [b"", (NAME + "=\n").encode(), (NAME + "=" + FAKE_KEY).encode(),
                 (NAME + "=" + FAKE_KEY + "\nOTHER=bad\n").encode(),
                 (NAME + "=" + FAKE_KEY + "\n\n").encode(),
                 ("export " + NAME + "=" + FAKE_KEY + "\n").encode(),
                 (NAME + '="' + FAKE_KEY + '"\n').encode(),
                 (NAME + "=bad\r\n").encode(), (NAME + "=bad space\n").encode()]
        self.env[NAME] = FAKE_KEY
        for data in cases:
            with self.subTest(case=cases.index(data)):
                self.key(data)
                result = self.run_wrapper()
                self.assertEqual(result.returncode, 0)
                self.assertFalse(json.loads(result.stdout)["set"])
                self.assertEqual(len(result.stderr.splitlines()), 1)

    def test_shell_syntax_is_text_and_never_executed(self):
        marker = self.home / "must-not-exist"
        self.key((NAME + "=$(touch${IFS}" + str(marker) + ")\n").encode())
        result = self.run_wrapper()
        self.assertTrue(json.loads(result.stdout)["set"])
        self.assertFalse(marker.exists())

    def test_symlink_to_wrapper_on_path_is_skipped(self):
        self.key()
        first = self.home / "first"
        first.mkdir()
        (first / "codex").symlink_to(ROOT / "bin/codex-with-gateway")
        self.env.pop("CODEX_WITH_GATEWAY_BIN")
        self.env["PATH"] = str(first) + os.pathsep + str(self.stub_dir) + os.pathsep + os.defpath
        result = self.run_wrapper("--version")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["argv"], ["--version"])

    def test_override_pointing_to_wrapper_fails_without_loop(self):
        self.key()
        self.env["CODEX_WITH_GATEWAY_BIN"] = str(ROOT / "bin/codex-with-gateway")
        self.assertEqual(self.run_wrapper().returncode, 127)

    def test_override_command_name_is_resolved_on_path(self):
        self.key()
        self.env["CODEX_WITH_GATEWAY_BIN"] = "codex"
        self.env["PATH"] = str(self.stub_dir) + os.pathsep + os.defpath
        self.assertEqual(self.run_wrapper().returncode, 0)


class UtilityTests(Fixture):
    def test_extract_private_atomic_idempotent_and_refuses_different(self):
        self.config()
        self.invoke("extract")
        key = self.home / KEY_RELATIVE
        self.assertTrue(key.read_bytes() == (NAME + "=" + FAKE_KEY + "\n").encode())
        self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(key.parent.stat().st_mode), 0o700)
        inode = key.stat().st_ino
        self.assertTrue(json.loads(self.invoke("extract").stdout)["unchanged"])
        self.assertEqual(key.stat().st_ino, inode)
        self.key((NAME + "=other-fixture\n").encode())
        self.assertIn("differs", self.invoke("extract", ok=False).stderr)

    def test_extract_unchanged_tightens_loose_permissions(self):
        self.config()
        key = self.key()
        key.chmod(0o644)
        key.parent.chmod(0o755)
        self.assertTrue(json.loads(self.invoke("extract").stdout)["unchanged"])
        self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(key.parent.stat().st_mode), 0o700)

    def test_extract_explicit_home_and_gateway_fallback(self):
        source = self.config(PROVIDER.replace('model_provider = "gateway"', 'model_provider = "missing"'), "custom")
        self.assertEqual(json.loads(self.invoke("extract", "--home", str(source.parent)).stdout)["provider"], "gateway")

    def test_configured_gateway_fallback(self):
        provider = PROVIDER.replace('model_provider = "gateway"', '').replace('127.0.0.1:8317', 'gateway.example.org:9456')
        self.config(provider)
        self.env.update(CODEX_GATEWAY_HOST='other.example.org', CODEX_GATEWAY_PORT='9000')
        self.assertIn("missing", self.invoke("extract", ok=False).stderr)
        self.env["CODEX_GATEWAY_HOST"] = "gateway.example.org"
        self.assertEqual(json.loads(self.invoke("extract").stdout)["provider"], "gateway")

    def test_extract_explicit_active_provider_precedes_gateway_heuristic(self):
        self.config(PROVIDER.replace('127.0.0.1:8317', 'private-gateway.example.invalid') +
                    '[model_providers.second]\nbase_url="http://localhost:8317/v1"\n')
        self.assertEqual(json.loads(self.invoke("extract").stdout)["provider"], "gateway")

    def test_extract_ambiguous_gateway_refused(self):
        self.config(PROVIDER.replace('model_provider = "gateway"', '') +
                    '[model_providers.second]\nbase_url="http://localhost:8317/v1"\n')
        self.assertIn("ambiguous", self.invoke("extract", ok=False).stderr)
        self.assertFalse((self.home / KEY_RELATIVE).exists())

    def test_extract_refuses_symlink_key_file(self):
        self.config()
        target = self.home / "existing-key"
        target.write_text("untouched")
        path = self.home / KEY_RELATIVE
        path.parent.mkdir(parents=True)
        path.symlink_to(target)
        self.invoke("extract", ok=False)
        self.assertEqual(target.read_text(), "untouched")

    def test_check_safe_facts_all_homes_and_extra_home(self):
        path = self.config()
        self.key()
        link = self.home / ".t3/codex-home/config.toml"
        link.parent.mkdir(parents=True)
        link.symlink_to(path)
        self.config('broken = "unterminated', "extra")
        self.env[NAME] = FAKE_KEY
        result = self.invoke("check", "--home", str(self.home / "extra"))
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(len(rows), 5)
        self.assertTrue(rows[0]["valid"])
        self.assertTrue(rows[0]["variable_set"])
        self.assertEqual(rows[0]["mode"], "0o600")
        self.assertTrue(rows[1]["parse_ok"])
        self.assertTrue(rows[1]["providers"][0]["literal_equals_key_file"])
        self.assertTrue(rows[1]["providers"][0]["experimental_bearer_token_present"])
        self.assertTrue(rows[2]["is_symlink"])
        self.assertEqual(rows[2]["target_home"], str(path.parent))
        self.assertFalse(rows[3]["exists"])
        self.assertFalse(rows[4]["parse_ok"])

    def test_check_env_only_active_provider_under_private_hostname(self):
        text = 'model_provider="private"\n[model_providers.private]\nbase_url="https://private.example.invalid/v1"\n' + tool.MAPPING + '\n'
        self.config(text)
        result = self.invoke("check")
        row = json.loads(result.stdout.splitlines()[1])["providers"][0]
        self.assertEqual(row["provider"], "private")
        self.assertFalse(row["literal_present"])
        self.assertTrue(row["env_mapping_present"])

    def test_add_mapping_keeps_bytes_metadata_backup_and_is_idempotent(self):
        source = self.config()
        original = source.read_bytes()
        metadata = source.stat()
        self.invoke("add-mapping")
        after = source.read_bytes()
        self.assertEqual(after.replace((tool.MAPPING + "\n").encode(), b""), original)
        self.assertEqual(stat.S_IMODE(source.stat().st_mode), stat.S_IMODE(metadata.st_mode))
        self.assertEqual((source.stat().st_uid, source.stat().st_gid), (metadata.st_uid, metadata.st_gid))
        backups = list(source.parent.glob("config.toml.gateway-env-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), original)
        self.assertEqual(stat.S_IMODE(backups[0].stat().st_mode), 0o600)
        self.invoke("add-mapping")
        self.assertEqual(source.read_bytes(), after)
        self.assertEqual(len(list(source.parent.glob("config.toml.gateway-env-*"))), 1)

    def test_dry_run_makes_no_files(self):
        source = self.config()
        original = source.read_bytes()
        self.invoke("add-mapping", "--dry-run")
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(list(source.parent.iterdir()), [source])

    def test_symlink_target_with_other_name_preserved_and_edited_once(self):
        source = self.config()
        target = source.with_name("actual-config.toml")
        source.rename(target)
        source.symlink_to(target.name)
        link = self.home / ".t3/codex-home/config.toml"
        link.parent.mkdir(parents=True)
        link.symlink_to(source)
        self.invoke("add-mapping")
        self.assertTrue(source.is_symlink())
        self.assertTrue(link.is_symlink())
        self.assertEqual(os.readlink(source), target.name)
        self.assertEqual(tomllib.loads(target.read_text())["model_providers"]["gateway"]["env_http_headers"]["X-Api-Key"], NAME)
        self.assertEqual(len(list(source.parent.glob("actual-config.toml.gateway-env-*"))), 1)

    def test_existing_inline_environment_table_merged_without_changing_other_bytes(self):
        for inline in ('{}', '{ "Other" = "OTHER_ENV" }', '{ "Other" = "text } # \\\"" }'):
            with self.subTest(inline=inline):
                original = PROVIDER.replace('base_url =', 'env_http_headers = ' + inline + ' # preserve comment\nbase_url =')
                source = self.config(original)
                before = tomllib.loads(original)
                self.invoke("add-mapping")
                after = tomllib.loads(source.read_text())
                expected = copy.deepcopy(before)
                expected["model_providers"]["gateway"]["env_http_headers"]["X-Api-Key"] = NAME
                self.assertEqual(after, expected)
                self.assertIn("# preserve comment\n", source.read_text())
                self.invoke("add-mapping")

    def test_dotted_header_and_separate_http_header_table(self):
        original = PROVIDER.replace('http_headers = { "X-Api-Key" = "fixture-secret-never-output", "Other" = "keep" }\n', '')
        original += '[model_providers.gateway.http_headers]\n"X-Api-Key" = "' + FAKE_KEY + '"\n'
        source = self.config(original)
        self.invoke("add-mapping")
        self.assertEqual(source.read_text().replace(tool.MAPPING + "\n", ""), original)
        source = self.config(PROVIDER.replace('http_headers = { "X-Api-Key" = "fixture-secret-never-output", "Other" = "keep" }',
                                             'http_headers."X-Api-Key" = "' + FAKE_KEY + '"'))
        self.invoke("add-mapping")
        self.assertEqual(tomllib.loads(source.read_text())["model_providers"]["gateway"]["http_headers"]["X-Api-Key"], FAKE_KEY)

    def test_inline_or_dotted_whole_provider_and_nested_env_table_refused(self):
        cases = ['model_providers.gateway = { http_headers = { "X-Api-Key" = "fixture" } }\n',
                 'model_providers.gateway.http_headers."X-Api-Key" = "fixture"\n',
                 PROVIDER + '[model_providers.gateway.env_http_headers]\nOther="OTHER"\n',
                 PROVIDER.replace('base_url =', 'env_http_headers."Other"="OTHER"\nbase_url =')]
        for index, text in enumerate(cases):
            with self.subTest(case=index):
                source = self.config(text)
                self.invoke("add-mapping", ok=False)
                self.assertEqual(source.read_text(), text)
                self.assertFalse(list(source.parent.glob("config.toml.gateway-env-*")))

    def test_conflicting_env_mapping_refused(self):
        text = PROVIDER.replace('base_url =', 'env_http_headers = { "X-Api-Key"="ANOTHER_VARIABLE" }\nbase_url =')
        source = self.config(text)
        self.assertIn("conflicts", self.invoke("add-mapping", ok=False).stderr)
        self.assertEqual(source.read_text(), text)

    def test_quoted_provider_name_multiline_fake_headers_crlf_multiple_providers(self):
        original = ('notes = """\n[model_providers.fake]\nnot a table\n"""\n' +
                    PROVIDER.replace('model_provider = "gateway"\n', '').replace('model_providers.gateway', 'model_providers."gateway.name"') +
                    '[model_providers.two]\nhttp_headers = {"X-Api-Key" = "fixture-second"}\n').replace('\n', '\r\n')
        source = self.config(original)
        self.invoke("add-mapping")
        after = source.read_bytes()
        self.assertEqual(after.replace((tool.MAPPING + "\r\n").encode(), b""), original.encode())
        self.assertEqual(after.count(tool.MAPPING.encode()), 2)

    def test_failure_after_own_write_restores_bytes_and_metadata(self):
        source = self.config()
        original = source.read_bytes()
        real_replace = tool.atomic_replace
        calls = []
        def fail_after_first(path, data, metadata):
            calls.append(True)
            real_replace(path, data, metadata)
            if len(calls) == 1:
                raise RuntimeError("fixture failure after write")
        with patch.object(tool, "atomic_replace", side_effect=fail_after_first), redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(tool.SafeError, "restored backup"):
                tool.edit_mapping(source)
        self.assertEqual(len(calls), 2)
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(stat.S_IMODE(source.stat().st_mode), 0o640)

    def test_concurrent_writer_content_is_not_overwritten_by_restore(self):
        # The Codex app also writes this file; a failed check must not clobber it.
        source = self.config()
        real_replace = tool.atomic_replace
        calls = []
        def other_writer_first(path, data, metadata):
            calls.append(True)
            real_replace(path, data + b'\nconcurrent = true\n' if len(calls) == 1 else data, metadata)
        with patch.object(tool, "atomic_replace", side_effect=other_writer_first), redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(tool.SafeError, "not restored; backup kept"):
                tool.edit_mapping(source)
        self.assertEqual(len(calls), 1)
        self.assertIn(b'concurrent = true', source.read_bytes())

    def test_failure_before_write_leaves_config_untouched(self):
        source = self.config()
        original = source.read_bytes()
        with patch.object(tool, "atomic_replace", side_effect=OSError("fixture")), redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(tool.SafeError, "config unchanged"):
                tool.edit_mapping(source)
        self.assertEqual(source.read_bytes(), original)

    def test_parse_error_does_not_echo_bad_source(self):
        self.config('broken = "' + FAKE_KEY)
        self.invoke("extract", ok=False)
        self.invoke("add-mapping", ok=False)

    def test_probe_only_status_codes_no_response_body_or_redirect(self):
        observations = []
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                observations.append((self.path, self.headers.get("X-Api-Key") == FAKE_KEY))
                self.send_response(200 if observations[-1][1] else 401)
                self.end_headers()
                self.wfile.write(FAKE_KEY.encode())
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        self.config(PROVIDER.replace('127.0.0.1:8317', '127.0.0.1:' + str(server.server_port)))
        self.key()
        self.assertEqual(self.invoke("probe").stdout, "200\n401\n")
        self.assertEqual(observations, [("/v1/models", True), ("/v1/models", False)])


class LoaderTests(Fixture):
    def test_both_load_into_child_only_and_preserve_existing_environment(self):
        self.key()
        for module in (worker, review):
            env = module.gateway_child_environment()
            self.assertTrue(env.get(NAME) == FAKE_KEY)
            self.assertNotIn(NAME, os.environ)
            result = subprocess.run([sys.executable, "-c", 'import os; print(bool(os.environ.get("' + NAME + '")))'],
                                    env=env, capture_output=True, text=True, check=True)
            self.assertEqual(result.stdout, "True\n")
            with patch.dict(os.environ, {NAME: "inherited-fixture"}):
                self.assertTrue(module.gateway_child_environment()[NAME] == "inherited-fixture")
            with patch.dict(os.environ, {NAME: ""}):
                self.assertEqual(module.gateway_child_environment()[NAME], "")

    def test_invalid_and_missing_files_do_not_load(self):
        for module in (worker, review):
            self.assertNotIn(NAME, module.gateway_child_environment())
        self.key((NAME + "=" + FAKE_KEY + "\nOTHER=value\n").encode())
        for module in (worker, review):
            self.assertNotIn(NAME, module.gateway_child_environment())

    def test_review_temporary_home_has_mapping_and_no_key_file(self):
        self.key()
        source = self.config('model_provider="gateway"\n[model_providers.gateway]\n' + tool.MAPPING + '\n')
        (source.parent / "codex-client.env").write_text("must not copy")
        output = self.home / "review-output"
        output.mkdir()
        with patch.dict(os.environ, {"CODEX_HOME": str(source.parent)}):
            target = review.copy_codex_home_for_retry(output)
            try:
                self.assertEqual((target / "config.toml").read_bytes(), source.read_bytes())
                self.assertFalse((target / "codex-client.env").exists())
                self.assertFalse((target / KEY_RELATIVE).exists())
                self.assertTrue(review.gateway_child_environment().get(NAME) == FAKE_KEY)
            finally:
                review.remove_temp_codex_home(target, persist_session=False)
            self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
