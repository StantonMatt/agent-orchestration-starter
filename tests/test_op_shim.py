"""bin/op always runs the real op as the Agents service account."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SHIM = ROOT / 'bin/op'
TOKEN = 'ops_test-token-do-not-print'

FAKE_OP = """#!/bin/sh
echo "fake-op args:$*"
echo "token-set:${OP_SERVICE_ACCOUNT_TOKEN:+yes}"
echo "biometric:${OP_BIOMETRIC_UNLOCK_ENABLED:-unset}"
echo "connect:${OP_CONNECT_HOST:-unset}"
if [ "$OP_SERVICE_ACCOUNT_TOKEN" = "$EXPECTED_TOKEN" ]; then echo token-match; fi
"""


class OpShimTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home = self.base / 'home with spaces'
        self.token_file = self.home / '.config/op/agents-service-account.token'
        self.token_file.parent.mkdir(parents=True)
        self.token_file.write_text(TOKEN + '\n')
        # Installed layout: ~/.local/bin/op -> repo shim, ahead of the real op.
        self.local_bin = self.home / '.local/bin'
        self.local_bin.mkdir(parents=True)
        (self.local_bin / 'op').symlink_to(SHIM)
        self.real_bin = self.base / 'real bin'
        self.real_bin.mkdir()
        fake = self.real_bin / 'op'
        fake.write_text(FAKE_OP)
        fake.chmod(0o755)
        self.env = {
            'HOME': str(self.home),
            'PATH': os.pathsep.join([str(self.local_bin), str(self.real_bin), '/usr/bin', '/bin']),
            'EXPECTED_TOKEN': TOKEN,
        }

    def run_op(self, *args, env=None, command=None):
        return subprocess.run([str(command or self.local_bin / 'op'), *args],
                              env=env or self.env, text=True, capture_output=True, timeout=20)

    def assert_no_token(self, result):
        self.assertNotIn(TOKEN, result.stdout)
        self.assertNotIn(TOKEN, result.stderr)

    def test_passes_token_file_through_environment(self):
        result = self.run_op('whoami', '--format', 'json')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('fake-op args:whoami --format json', result.stdout)
        self.assertIn('token-match', result.stdout)
        self.assertIn('biometric:false', result.stdout)
        self.assert_no_token(result)

    def test_xtrace_never_prints_token(self):
        result = self.run_op('whoami', env={**self.env, 'SHELLOPTS': 'xtrace'})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('token-match', result.stdout)
        self.assert_no_token(result)
        traced = subprocess.run(['bash', '-x', str(self.local_bin / 'op'), 'whoami'], env=self.env,
                                text=True, capture_output=True, timeout=20)
        self.assertEqual(traced.returncode, 0, traced.stderr)
        self.assert_no_token(traced)

    def test_empty_variable_reads_token_file(self):
        result = self.run_op('whoami', env=dict(self.env, OP_SERVICE_ACCOUNT_TOKEN=''))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('token-match', result.stdout)

    def test_keeps_existing_token(self):
        self.token_file.unlink()
        env = dict(self.env, OP_SERVICE_ACCOUNT_TOKEN='ops_existing', EXPECTED_TOKEN='ops_existing')
        result = self.run_op('whoami', env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('token-match', result.stdout)

    def test_missing_token_file_refuses(self):
        self.token_file.unlink()
        result = self.run_op('whoami')
        self.assertEqual(result.returncode, 1)
        self.assertNotIn('fake-op', result.stdout)
        self.assertIn('refusing', result.stderr)
        self.assertIn(str(self.token_file), result.stderr)

    def test_unreadable_or_empty_token_file_refuses(self):
        self.token_file.write_text(' \n')
        result = self.run_op('whoami')
        self.assertEqual(result.returncode, 1)
        self.assertNotIn('fake-op', result.stdout)
        self.assertIn('empty', result.stderr)
        if os.geteuid() != 0:
            self.token_file.write_text(TOKEN)
            self.token_file.chmod(0)
            result = self.run_op('whoami')
            self.assertEqual(result.returncode, 1)
            self.assertNotIn('fake-op', result.stdout)
            self.assert_no_token(result)

    def test_drops_connect_server_variables(self):
        env = dict(self.env, OP_CONNECT_HOST='http://connect', OP_CONNECT_TOKEN='x',
                   OP_BIOMETRIC_UNLOCK_ENABLED='true')
        result = self.run_op('whoami', env=env)
        self.assertIn('connect:unset', result.stdout)
        self.assertIn('biometric:false', result.stdout)

    def test_skips_itself_and_other_shim_copies(self):
        # The shim's own directory and a second copy of it come before the real op.
        copy_dir = self.base / 'other checkout'
        copy_dir.mkdir()
        shutil.copy2(SHIM, copy_dir / 'op')
        env = dict(self.env, PATH=os.pathsep.join(
            [str(self.local_bin), str(copy_dir), str(SHIM.parent), str(self.real_bin), '/usr/bin', '/bin']))
        for command in (self.local_bin / 'op', copy_dir / 'op'):
            result = self.run_op('vault', 'list', env=env, command=command)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('fake-op args:vault list', result.stdout)

    def test_no_real_op_fails_without_recursing(self):
        env = dict(self.env, PATH=os.pathsep.join([str(self.local_bin), str(SHIM.parent), '/bin-missing']))
        result = self.run_op('whoami', env=env)
        self.assertEqual(result.returncode, 127)
        self.assertIn('not found on PATH', result.stderr)
        self.assert_no_token(result)

if __name__ == '__main__':
    unittest.main()
