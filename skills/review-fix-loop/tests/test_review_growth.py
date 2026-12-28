"""Review-driven diff growth since round 1 is reported, never enforced by the helper."""
from contextlib import redirect_stdout, redirect_stderr
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('growth_helper', Path(__file__).resolve().parents[1] / 'scripts/run_review_pass.py')
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)
h.OPENAI_PAUSED = Path('/nonexistent')  # Not this machine's own switch.


def size(production, total):
    return {'production_lines': production, 'changed_lines': total}


# Round-1 and final sizes from real saved loops. Production for the last two is unknown;
# held flat so only the total rule is exercised.
GREW_TOO_MUCH = {
    'sample 1': (size(171, 609), size(631, 3028)),
    'sample 2': (size(31, 221), size(184, 1062)),
    'sample 3': (size(436, 882), size(1240, 4573)),
    'sample 4': (size(349, 834), size(551, 1733)),
}
ACCEPTABLE = {
    'sample 5': (size(58, 387), size(93, 464)),
    'sample 6': (size(63, 303), size(86, 380)),
    'sample 7': (size(2312, 4049), size(2558, 4821)),
    'sample 8': (size(816, 1806), size(1061, 2712)),
    'sample 9': (size(0, 1281), size(0, 2028)),
    'sample 10': (size(0, 3146), size(0, 4446)),
}


class GrowthThresholdTest(unittest.TestCase):
    def test_real_loops(self):
        for cases, expected in ((GREW_TOO_MUCH, True), (ACCEPTABLE, False)):
            for name, (first, final) in cases.items():
                with self.subTest(name=name):
                    growth = h.measure_review_growth(first, final)
                    self.assertIs(growth['exceeded'], expected, growth)
                    self.assertEqual(bool(growth['reasons']), expected)

    def test_limits_are_inclusive_and_use_the_minimums(self):
        self.assertTrue(h.measure_review_growth(size(10, 10), size(110, 10))['exceeded'])
        self.assertFalse(h.measure_review_growth(size(10, 10), size(109, 10))['exceeded'])
        self.assertTrue(h.measure_review_growth(size(400, 400), size(600, 400))['exceeded'])
        self.assertTrue(h.measure_review_growth(size(0, 100), size(0, 400))['exceeded'])
        self.assertFalse(h.measure_review_growth(size(0, 100), size(0, 399))['exceeded'])
        self.assertTrue(h.measure_review_growth(size(0, 1000), size(0, 2000))['exceeded'])

    def test_warning_names_sizes_and_next_step(self):
        first, final = GREW_TOO_MUCH['sample 1']
        warning = h.review_growth_warning(h.measure_review_growth(first, final))
        self.assertIn('production 171 → 631 (+460), total 609 → 3028 (+2419) since round 1', warning)
        self.assertIn('the lead decides', warning)

    def test_missing_or_malformed_round_one_size_is_unknown(self):
        for round_one in (None, {}, {'production_lines': '5', 'changed_lines': 9}):
            with self.subTest(round_one=round_one):
                growth = h.measure_review_growth(round_one, size(5, 9))
                self.assertIsNone(growth['exceeded'])
                self.assertIsNone(growth['round_one'])


class GrowthCaptureTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.repo = self.base / 'repo'
        self.repo.mkdir()
        self.output = self.base / 'reviews'
        for args in (('init', '-q'), ('config', 'user.name', 'Test'), ('config', 'user.email', 't@example.invalid')):
            self.git(*args)
        (self.repo / 'app.py').write_text('value = 1\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'baseline')
        self.ledger = self.base / 'ledger.md'
        self.ledger.write_text('S1 | round 1 | should | fixed\n')

    def git(self, *args):
        subprocess.run(['git', *args], cwd=self.repo, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def invoke(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(sys, 'argv', ['helper', '--repo', str(self.repo), '--output-dir', str(self.output), *args]), \
                redirect_stdout(stdout), redirect_stderr(stderr):
            code = h.main()
        self.assertEqual(code, 0, stderr.getvalue())
        return json.loads(stdout.getvalue()), stderr.getvalue()

    def capture(self, *args):
        result, stderr = self.invoke('--snapshot-only', '--capture-tree', *args)
        self.invoke('--snapshot-only', '--verify-review', result['review_state_path'])
        return result, stderr

    def round_two(self, first):
        return self.capture('--round', '2', '--ledger', str(self.ledger),
                            '--previous-review', first['review_state_path'])

    def write_lines(self, count):
        (self.repo / 'app.py').write_text(''.join(f'value_{i} = {i}\n' for i in range(count)))

    def state(self, result):
        return json.loads(Path(result['review_state_path']).read_text())

    def test_round_one_records_size_and_reports_no_growth(self):
        self.write_lines(20)
        first, _ = self.capture()
        self.assertIsNone(first['review_growth'])
        self.assertEqual(self.state(first)['round_one_size'], size(21, 21))

    def test_round_two_past_the_limit_warns_but_still_captures(self):
        self.write_lines(20)
        first, _ = self.capture()
        self.write_lines(200)
        second, stderr = self.round_two(first)
        growth = second['review_growth']
        self.assertTrue(growth['exceeded'])
        self.assertEqual((growth['round_one'], growth['current']), (size(21, 21), size(201, 201)))
        self.assertEqual(growth['production_delta'], 180)
        warning = 'review-driven growth: production 21 → 201 (+180), total 21 → 201 (+180)'
        self.assertTrue(any(line.startswith(warning) for line in second['scope_warnings']))
        self.assertIn(warning, stderr)
        state = self.state(second)
        self.assertEqual(state['round_one_size'], size(21, 21))
        self.assertTrue(state['valid'])
        # Round 3 still measures against round 1, not round 2.
        third, _ = self.capture('--round', '3', '--ledger', str(self.ledger),
                                '--previous-review', second['review_state_path'])
        self.assertEqual(third['review_growth']['round_one'], size(21, 21))

    def test_round_two_within_the_limit_stays_quiet(self):
        self.write_lines(20)
        first, _ = self.capture()
        self.write_lines(60)
        second, stderr = self.round_two(first)
        self.assertFalse(second['review_growth']['exceeded'])
        self.assertFalse(any('review-driven growth' in line for line in second['scope_warnings']))
        self.assertNotIn('review-driven growth', stderr)

    def test_old_state_without_round_one_size_reports_unknown(self):
        self.write_lines(20)
        first, _ = self.capture()
        path = Path(first['review_state_path'])
        state = json.loads(path.read_text())
        del state['round_one_size']
        path.write_text(json.dumps(state))
        self.write_lines(500)
        second, stderr = self.round_two(first)
        self.assertIsNone(second['review_growth']['exceeded'])
        self.assertNotIn('review-driven growth', stderr)
        self.assertIsNone(self.state(second)['round_one_size'])

    def test_cli_result_carries_growth_without_changing_the_verdict(self):
        self.write_lines(20)
        first, _ = self.capture()
        self.write_lines(200)

        def runner(command, *args):
            Path(command[command.index('--output-last-message') + 1]).write_text('VERDICT: APPROVE\nS1 resolved')
            completed = subprocess.CompletedProcess(command, 0, stderr='')
            completed.scope_cleanup = {'cleanup_guaranteed': True}
            return completed
        with patch.object(h, 'acquire_agent_slot', return_value=None), \
                patch.object(h, 'run_review', side_effect=runner):
            result, stderr = self.invoke('--round', '2', '--ledger', str(self.ledger),
                                         '--previous-review', first['review_state_path'],
                                         '--codex-only', '--no-temp-codex-home-retry')
        self.assertTrue(result['review_growth']['exceeded'])
        self.assertIn('review-driven growth', stderr)
        self.assertTrue(any('review-driven growth' in line for line in result['scope_warnings']))
        self.assertEqual((result['returncode'], result['verdict'], result['clean']), (0, 'APPROVE', True))
        self.assertTrue(self.state(result)['review_growth']['exceeded'])


if __name__ == '__main__':
    unittest.main()
