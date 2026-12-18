"""The masked viewer only sees synthetic configs in these tests."""

import importlib.machinery
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest


VIEWER = Path(__file__).resolve().parents[2] / 'bin' / 'codex-config-view'
loader = importlib.machinery.SourceFileLoader('codex_config_view', str(VIEWER))
spec = importlib.util.spec_from_loader(loader.name, loader)
viewer = importlib.util.module_from_spec(spec)
loader.exec_module(viewer)
checker_spec = importlib.util.spec_from_file_location(
    'check_codex_config_view_real', Path(__file__).with_name('check_codex_config_view_real.py'))
checker = importlib.util.module_from_spec(checker_spec)
checker_spec.loader.exec_module(checker)


class CodexConfigViewTest(unittest.TestCase):
    def test_recursive_masking_and_useful_settings(self):
        config = tomllib.loads('''model = "gpt-6.1-sol"
model_provider = "gateway"
enabled = true
limit = 42
path = "/home/test/Projects/longpath1234567890"
api_key = "fake-key"
ordinary = "AbCdEf01234567890123456789"
prefix = "sk-fixture"
unicode = "hello 🌎"
created = 2026-11-24T12:30:00Z
negative = -inf
[model_providers.gateway]
base_url = "https://example.invalid/v1"
http_headers = { "X-Api-Key" = "fixture-header", nested = { innocent = 12 } }
env_http_headers = { authorization = "FIXTURE_ENV_VAR" }
[[mcp_servers.tools.items]]
name = "visible"
env = { VALUE = "fake-env" }
[credentials]
innocent = ["fake-array", { name = "fake-nested" }]
''')
        output = viewer.render(config)
        result = tomllib.loads(output)
        self.assertIn('[[mcp_servers.tools.items]]', output)
        for secret in ('fake-key', 'AbCdEf01234567890123456789', 'sk-fixture',
                       'fixture-header', 'FIXTURE_ENV_VAR', 'fake-env',
                       'fake-array', 'fake-nested'):
            self.assertNotIn(secret, output)
        for key in ('model', 'model_provider', 'enabled', 'limit', 'path', 'unicode', 'created'):
            self.assertEqual(result[key], config[key])
        gateway = result['model_providers']['gateway']
        self.assertEqual(gateway['base_url'], 'https://example.invalid/v1')
        self.assertEqual(gateway['http_headers']['nested']['innocent'], viewer.MASK)
        self.assertEqual(result['mcp_servers']['tools']['items'][0]['name'], 'visible')

    def test_sensitive_keys_at_any_depth_and_value_type(self):
        for key in ('KEY', 'access_token', 'clientSecret', 'headers', 'auth', 'env',
                    'password', 'bearer', 'credential', 'cookie'):
            with self.subTest(key=key):
                output = viewer.render({key: {'innocent': [True, 123, 'fixture']}})
                self.assertEqual(tomllib.loads(output)[key]['innocent'], [viewer.MASK] * 3)

    def test_credential_shapes(self):
        for value in ('sk-short', 'ghp_short', 'github_pat_fake', 'xoxb-fixture',
                      'Bearer fixture', 'A12345678901234567890'):
            with self.subTest(value=value):
                self.assertEqual(viewer.mask(value), viewer.MASK)
        for value in ('gpt-6.1', 'model-123', '/long/path12345678901234567890',
                      'words with spaces 12345678901234567890', True, 123):
            self.assertEqual(viewer.mask(value), value)

    def test_quoted_keys_and_special_strings_round_trip(self):
        config = {'a.b': {'X-Key': 'fixture', 'ordinary': 'a\n"b\\c\t🌎\x7f'},
                  'array': [{'name': 'visible', 'token': 'fake'}]}
        self.assertEqual(tomllib.loads(viewer.render(config)), viewer.mask(config))

    def test_real_smoke_checker_detects_fixture_leaks_without_opening_real_files(self):
        config = {'http_headers': {'X-Api-Key': 'fake-header-key-1234567890'},
                  'env': {'INNOCENT': 'fixture-env'}, 'model': 'visible'}
        self.assertFalse(checker.masked_values(config, config))
        self.assertTrue(checker.masked_values(config, tomllib.loads(viewer.render(config))))
        self.assertEqual(checker.header_values(config), ['fake-header-key-1234567890'])

    def run_viewer(self, args, env=None):
        return subprocess.run([sys.executable, '-B', str(VIEWER)] + args,
                              capture_output=True, text=True, env=env)

    def test_cli_home_default_and_t3(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            for child, model in (('.codex', 'desktop'), ('.t3/codex-home', 't3')):
                folder = home / child
                folder.mkdir(parents=True)
                (folder / 'config.toml').write_text('model = "' + model + '"\napi_key = "fake"\n')
            env = dict(os.environ, HOME=directory)
            for args, model in (([], 'desktop'), (['--t3'], 't3'),
                                (['--home', str(home / '.codex')], 'desktop')):
                result = self.run_viewer(args, env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(tomllib.loads(result.stdout), {'model': model, 'api_key': viewer.MASK})

    def test_parse_and_read_errors_never_echo_source(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'config.toml'
            for contents in ('api_key = "fake-leak"\nbroken = [',
                             'api_key = fixture-unquoted-secret'):
                path.write_text(contents)
                result = self.run_viewer(['--home', directory])
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, '')
                self.assertEqual(result.stderr, 'codex-config-view: cannot read or parse config.toml\n')
            path.unlink()
            self.assertEqual(self.run_viewer(['--home', directory]).returncode, 1)


if __name__ == '__main__':
    unittest.main()
