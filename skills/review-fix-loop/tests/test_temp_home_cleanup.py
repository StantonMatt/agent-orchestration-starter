"""Temporary Codex-home cleanup regressions runnable on Python 3.9 and later."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/run_review_pass.py'
spec = importlib.util.spec_from_file_location('cleanup_helper', SCRIPT)
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)


class TempHomeCleanupTest(unittest.TestCase):
    def test_readonly_tree_is_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'codex-home'
            rules = target / 'rules'
            rules.mkdir(parents=True)
            (target / 'auth.json').write_text('fake credentials')
            policy = rules / 'policy'
            policy.write_text('rule')
            policy.chmod(0o444)
            rules.chmod(0o555)
            try:
                h.remove_temp_codex_home(target, False)
                self.assertFalse(target.exists())
            finally:
                if rules.exists():
                    rules.chmod(0o755)

    def test_legacy_onerror_adapts_exception_tuple_and_retries(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'codex-home'
            rules = target / 'rules'
            rules.mkdir(parents=True)
            (target / 'auth.json').write_text('fake credentials')
            policy = rules / 'policy'
            policy.write_text('rule')
            rules.chmod(0o555)
            original_rmtree = h.shutil.rmtree
            calls = []

            # This signature rejects onexc even when run with modern Python.
            def legacy_rmtree(path, ignore_errors=False, onerror=None):
                calls.append(path)
                self.assertFalse((target / 'auth.json').exists())
                self.assertIsNotNone(onerror)
                try:
                    raise PermissionError('simulated readonly parent')
                except PermissionError:
                    onerror(os.unlink, str(policy), sys.exc_info())
                self.assertFalse(policy.exists())
                self.assertTrue(rules.stat().st_mode & 0o200)
                original_rmtree(path)

            try:
                with patch.object(h.sys, 'version_info', (3, 9, 6)), \
                        patch.object(h.shutil, 'rmtree', legacy_rmtree):
                    h.remove_temp_codex_home(target, False)
                self.assertEqual(calls, [target])
                self.assertFalse(target.exists())
            finally:
                if rules.exists():
                    rules.chmod(0o755)


if __name__ == '__main__':
    unittest.main()
