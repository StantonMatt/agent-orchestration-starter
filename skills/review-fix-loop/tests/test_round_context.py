"""Bounded-round artifacts, stable tree capture and conservative verdict parsing."""
from contextlib import redirect_stdout, redirect_stderr
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('round_helper', Path(__file__).resolve().parents[1] / 'scripts/run_review_pass.py')
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)
h.OPENAI_PAUSED = Path('/nonexistent')  # Not this machine's own switch.


class VerdictTest(unittest.TestCase):
    def test_approval_can_include_nits_but_not_real_bugs(self):
        text = 'VERDICT: APPROVE\nS3 [nit] app.py:2 Unneeded guard. Fix: delete it.'
        self.assertEqual(h.parse_review_verdict(text), {
            'verdict': 'APPROVE', 'findings': {'blocker': 0, 'should': 0, 'nit': 1}})
        self.assertTrue(h.is_clean_review(text))
        for grade in ('blocker', 'should'):
            with self.subTest(grade=grade):
                self.assertFalse(h.is_clean_review(text + f'\nS4 [{grade}] app.py:4 Wrong case. Fix: narrow it.'))

    def test_changes_and_old_open_ids_override_clean_prose(self):
        for text in ('VERDICT: CHANGES\nNo actionable issues.',
                     'VERDICT: APPROVE\nS1 still open: retry still loses data.',
                     'VERDICT: APPROVE\n- [P1] Fix authorization'):
            with self.subTest(text=text):
                self.assertFalse(h.is_clean_review(text))
        self.assertTrue(h.is_clean_review('VERDICT: APPROVE\nS1 resolved'))

    def test_counts_and_unknown_fallback(self):
        text = ('VERDICT: CHANGES\nS1 [blocker] a:1 Broken. Fix: change.\n'
                'S2 [should] b:2 Broken. Fix: change.\nS3 [should] b:3 Broken. Fix: change.\n'
                'S4 [nit] c:1 Extra. Fix: delete.')
        self.assertEqual(h.parse_review_verdict(text)['findings'], {'blocker': 1, 'should': 2, 'nit': 1})
        for text in ('No actionable findings.', ''):
            self.assertEqual(h.parse_review_verdict(text)['verdict'], 'unknown')
        self.assertTrue(h.is_clean_review('No actionable findings.'))
        self.assertFalse(h.is_clean_review('No actionable findings.\nS1 [should] a:1 Broken. Fix: change.'))


class RoundContextTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.repo = self.base / 'repo'
        self.repo.mkdir()
        self.output = self.base / 'reviews'
        self.git('init', '-q')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.invalid')
        (self.repo / 'app.py').write_text('value = 1\n')
        (self.repo / 'unchanged.py').write_text('unchanged = True\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'baseline')
        self.brief = self.base / 'brief.md'
        self.brief.write_text('Intent: change value. Out of scope: other APIs. Checks: unit tests passed.')
        self.ledger = self.base / 'ledger.md'
        self.ledger.write_text('S1 | round 1 | should | fixed | app.py value corrected\n'
                               'S2 | round 1 | nit | declined: other API is out of scope\n')

    def git(self, *args, **kwargs):
        return subprocess.run(['git', *args], cwd=self.repo, check=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs).stdout

    def invoke(self, *args):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch.object(sys, 'argv', ['helper', '--repo', str(self.repo), '--output-dir', str(self.output), *args]), \
                redirect_stdout(stdout), redirect_stderr(stderr):
            code = h.main()
        return code, json.loads(stdout.getvalue()) if stdout.getvalue() else {}, stderr.getvalue()

    def capture(self, *args):
        code, result, error = self.invoke('--snapshot-only', '--capture-tree', *args)
        self.assertEqual(code, 0, error)
        return result

    def verify(self, result):
        code, _, error = self.invoke('--snapshot-only', '--verify-review', result['review_state_path'])
        self.assertEqual(code, 0, error)

    def round_two(self, first):
        return self.capture('--round', '2', '--ledger', str(self.ledger),
                            '--previous-review', first['review_state_path'])

    def test_tree_capture_preserves_inputs_and_delta_includes_untracked_and_deletions(self):
        (self.repo / 'app.py').write_text('value = 2\n')
        (self.repo / 'added.py').write_text('added = 1\n')
        status = self.git('status', '--porcelain=v1', '-uall')
        index = self.git('rev-parse', '--path-format=absolute', '--git-path', 'index').decode().strip()
        index_before = Path(index).read_bytes()
        refs = self.git('show-ref')
        fingerprint = h.worktree_fingerprint(self.repo)
        first = self.capture('--brief', str(self.brief))
        self.verify(first)
        self.assertEqual(h.worktree_fingerprint(self.repo), fingerprint)
        self.assertEqual(self.git('status', '--porcelain=v1', '-uall'), status)
        self.assertEqual(Path(index).read_bytes(), index_before)
        self.assertEqual(self.git('show-ref'), refs)
        self.assertFalse(list(Path(first['review_state_path']).parent.glob('snapshot.index*')))
        (self.repo / 'app.py').write_text('value = 3\n')
        (self.repo / 'added.py').unlink()
        (self.repo / 'new.py').write_text('new = 1\n')
        second = self.round_two(first)
        parent = Path(second['review_state_path']).parent
        delta = (parent / 'delta.patch').read_text()
        self.assertIn('-value = 2\n+value = 3', delta)
        self.assertIn('deleted file', delta)
        self.assertIn('added.py', delta)
        self.assertIn('new.py', delta)
        self.assertNotIn('unchanged.py', delta)
        context = Path(second['context_path']).read_text()
        for content in (self.brief.read_text(), self.ledger.read_text(), 'changed code only', 'S<n> resolved',
                        'only with new evidence', str(parent / 'delta.patch')):
            self.assertIn(content, context)
        self.ledger.write_text('later ledger mutation')
        self.assertNotIn('later ledger mutation', Path(second['context_path']).read_text())

    def test_capture_tracks_ignored_but_indexed_files_and_symlink_modes(self):
        (self.repo / '.gitignore').write_text('ignored\n')
        (self.repo / 'ignored').write_text('tracked despite ignore\n')
        self.git('add', '-f', 'ignored')
        (self.repo / 'link').symlink_to('app.py')
        first = self.capture()
        state = json.loads(Path(first['review_state_path']).read_text())
        tree = self.git('ls-tree', state['tree']).decode()
        self.assertIn('ignored', tree)
        self.assertIn('120000 blob', tree)
        self.assertIn('link', tree)

    def test_delta_includes_binary_contents_and_executable_mode_changes(self):
        (self.repo / 'image.bin').write_bytes(b'\0before')
        first = self.capture()
        self.verify(first)
        (self.repo / 'image.bin').write_bytes(b'\0after')
        (self.repo / 'app.py').chmod(0o755)
        second = self.round_two(first)
        delta = (Path(second['review_state_path']).parent / 'delta.patch').read_text()
        self.assertIn('GIT binary patch', delta)
        self.assertIn('old mode 100644\nnew mode 100755', delta)

    def test_split_index_is_preserved(self):
        self.git('update-index', '--split-index')
        index = Path(self.git('rev-parse', '--path-format=absolute', '--git-path', 'index').decode().strip())
        index_before = index.read_bytes()
        (self.repo / 'app.py').write_text('value = 2\n')
        first = self.capture()
        state = json.loads(Path(first['review_state_path']).read_text())
        self.assertEqual(self.git('show', state['tree'] + ':app.py'), b'value = 2\n')
        self.assertEqual(index.read_bytes(), index_before)

    def test_staging_only_delta_is_not_lost(self):
        first = self.capture()
        self.verify(first)
        (self.repo / 'app.py').write_text('value = 2\n')
        self.git('add', 'app.py')
        (self.repo / 'app.py').write_text('value = 1\n')
        second = self.round_two(first)
        parent = Path(second['review_state_path']).parent
        self.assertEqual((parent / 'delta.patch').read_bytes(), b'')
        self.assertIn('Staging changed too', Path(second['context_path']).read_text())
        self.assertIn('+value = 2', (parent / 'staged.patch').read_text())
        self.assertEqual((parent / 'previous-staged.patch').read_bytes(), b'')

    def test_nested_repository_is_a_full_path_fallback(self):
        nested = self.repo / 'nested'
        nested.mkdir()
        subprocess.run(['git', 'init', '-q', str(nested)], check=True)
        first = self.capture()
        self.assertIn('review these paths fully', Path(first['context_path']).read_text())
        self.assertIn('nested', Path(first['context_path']).read_text())
        self.verify(first)
        (nested / 'new.py').write_text('value = 2\n')
        second = self.round_two(first)
        self.assertIn('nested', Path(second['context_path']).read_text())

    def test_tracked_submodule_is_also_a_full_path_fallback(self):
        nested = self.repo / 'module'
        subprocess.run(['git', 'init', '-q', str(nested)], check=True)
        subprocess.run(['git', '-C', str(nested), '-c', 'user.name=Test', '-c',
                        'user.email=test@example.invalid', 'commit', '--allow-empty', '-qm', 'baseline'], check=True)
        self.git('add', 'module')
        first = self.capture()
        self.assertIn('module', Path(first['context_path']).read_text())
        self.verify(first)
        (nested / 'new.py').write_text('value = 2\n')
        second = self.round_two(first)
        self.assertIn('module', Path(second['context_path']).read_text())

    def test_unborn_repository(self):
        unborn = self.base / 'unborn'
        unborn.mkdir()
        subprocess.run(['git', 'init', '-q', str(unborn)], check=True)
        (unborn / 'new.py').write_text('value = 1\n')
        result = self.capture('--repo', str(unborn))
        state = json.loads(Path(result['review_state_path']).read_text())
        self.assertEqual(state['head'], 'unborn')

    def test_stale_native_review_is_invalid_and_cannot_be_a_base(self):
        first = self.capture()
        (self.repo / 'app.py').write_text('value = 9\n')
        code, result, _ = self.invoke('--snapshot-only', '--verify-review', first['review_state_path'])
        self.assertEqual(code, 3)
        self.assertTrue(result['snapshot_changed'])
        code, _, error = self.invoke('--snapshot-only', '--capture-tree', '--round', '2',
                                    '--ledger', str(self.ledger), '--previous-review', first['review_state_path'])
        self.assertEqual(code, 2)
        self.assertIn('must be valid', error)

    def test_round_admission_requires_previous_state_and_same_head(self):
        first = self.capture()
        self.verify(first)
        for round_number, message in (('3', 'immediately preceding'),):
            code, _, error = self.invoke('--snapshot-only', '--capture-tree', '--round', round_number,
                                        '--ledger', str(self.ledger), '--previous-review', first['review_state_path'])
            self.assertEqual(code, 2)
            self.assertIn(message, error)
        self.git('commit', '--allow-empty', '-qm', 'different HEAD')
        code, _, error = self.invoke('--snapshot-only', '--capture-tree', '--round', '2',
                                    '--ledger', str(self.ledger), '--previous-review', first['review_state_path'])
        self.assertEqual(code, 2)
        self.assertIn('HEAD changed', error)

    def test_ledger_inside_repository_is_rejected(self):
        first = self.capture()
        self.verify(first)
        ledger = self.repo / 'ledger.md'
        ledger.write_text('S1 fixed')
        code, _, error = self.invoke('--snapshot-only', '--capture-tree', '--round', '2',
                                    '--ledger', str(ledger), '--previous-review', first['review_state_path'])
        self.assertEqual(code, 2)
        self.assertIn('outside the repository', error)

    def test_round_arguments_are_validated_before_work_starts(self):
        for args in (['--round', '0'], ['--round', '2'], ['--capture-tree'], ['--verify-review', 'state'],
                     ['--snapshot-only', '--capture-tree', '--verify-review', 'state']):
            with self.subTest(args=args), patch.object(sys, 'argv', ['helper', *args]), \
                    redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stopped:
                h.parse_args()
            self.assertEqual(stopped.exception.code, 2)

    def test_default_opus_rounds_cover_both_sides_of_index_and_reject_concurrent_changes(self):
        (self.repo / 'app.py').write_text('value = 2\n')
        self.git('add', 'app.py')
        (self.repo / 'app.py').write_text('value = 3\n')
        (self.repo / 'extra.py').write_text('added = True\n')

        def runner(command, repo, events, *_):
            self.assertEqual(command[command.index('--model') + 1], 'claude-opus-5-6')
            if '--round' not in sys.argv:
                self.assertIn('+value = 2', (events.parent / 'staged.patch').read_text())
                diff = (events.parent / 'worktree.patch').read_text()
                self.assertIn('-value = 2\n+value = 3', diff)
                self.assertIn('+added = True', diff)
            else:
                self.assertIn('+value = 4', (events.parent / 'delta.patch').read_text())
                # Later rounds still get the full change, to close a round-1 coverage gap.
                self.assertIn('+added = True', (events.parent / 'worktree.patch').read_text())
                (repo / 'extra.py').unlink()
            events.write_text(json.dumps(dict(type='result', subtype='success', is_error=False,
                modelUsage={'claude-opus-5-6': {}}, result='VERDICT: APPROVE')) + '\n')
            return subprocess.CompletedProcess(command, 0, stderr='')

        with patch.object(h, 'acquire_agent_slot', return_value=None), patch.object(h, 'run_review', runner):
            code, first, _ = self.invoke('--brief', str(self.brief))
            self.assertEqual((code, first['verdict']), (0, 'APPROVE'))
            (self.repo / 'app.py').write_text('value = 4\n')
            code, second, _ = self.invoke('--round', '2', '--ledger', str(self.ledger),
                                          '--previous-review', first['review_state_path'])
            self.assertEqual((code, second['verdict'], second['clean']), (3, 'unknown', False))

    def test_failed_cli_state_cannot_be_validated_as_native(self):
        def runner(command, *args):
            Path(command[command.index('--output-last-message') + 1]).write_text('VERDICT: APPROVE')
            (self.repo / 'app.py').write_text('concurrent = True\n')
            return subprocess.CompletedProcess(command, 0, stderr='')
        with patch.object(h, 'acquire_agent_slot', return_value=None), \
                patch.object(h, 'run_review', side_effect=runner):
            code, result, _ = self.invoke('--codex-only', '--no-temp-codex-home-retry')
        self.assertEqual(code, 3)
        self.assertEqual(result['verdict'], 'unknown')
        self.assertFalse(result['clean'])
        self.assertFalse(json.loads(Path(result['review_state_path']).read_text())['valid'])
        code, _, error = self.invoke('--snapshot-only', '--verify-review', result['review_state_path'])
        self.assertEqual(code, 2)
        self.assertIn('only for native captures', error)

    def test_cli_receives_round_context_and_results_including_on_tier_retry(self):
        first = self.capture('--brief', str(self.brief))
        self.verify(first)
        (self.repo / 'app.py').write_text('value = 3\n')
        calls = []
        def runner(command, *args):
            calls.append(command)
            completed = subprocess.CompletedProcess(command, 1 if len(calls) == 1 else 0, stderr='fast tier refused')
            completed.scope_cleanup = {'cleanup_guaranteed': True}
            if len(calls) == 2:
                Path(command[command.index('--output-last-message') + 1]).write_text(
                    'VERDICT: APPROVE\nS1 resolved\nS2 resolved\nS3 [nit] app.py:1 Could narrow. Fix: delete.')
            return completed
        with patch.object(h, 'acquire_agent_slot', return_value=None), \
                patch.object(h, 'run_review', side_effect=runner), \
                patch.dict(os.environ, {'CODEX_SERVICE_TIER': 'fast'}):
            code, result, error = self.invoke('--round', '2', '--ledger', str(self.ledger),
                '--previous-review', first['review_state_path'], '--codex-only', '--no-temp-codex-home-retry')
        self.assertEqual(code, 0, error)
        self.assertEqual(result['round'], 2)
        self.assertEqual(result['verdict'], 'APPROVE')
        self.assertEqual(result['findings'], {'blocker': 0, 'should': 0, 'nit': 1})
        self.assertTrue(result['clean'])
        self.assertTrue(result['fast_fallback'])
        self.assertEqual(len(calls), 2)
        for command in calls:
            overrides = [command[i+1] for i, arg in enumerate(command) if arg == '-c']
            instructions = next(tomllib.loads(value)['developer_instructions'] for value in overrides
                                if value.startswith('developer_instructions='))
            self.assertIn(result['context_path'], instructions)
            self.assertIn('sandbox_mode="read-only"', overrides)
        self.assertTrue(json.loads(Path(result['review_state_path']).read_text())['valid'])


if __name__ == '__main__':
    unittest.main()
