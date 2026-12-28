#!/usr/bin/env python3
from __future__ import annotations

import fcntl
import importlib.util
import io
import json
import os
from unittest.mock import patch
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace


HELPER_PATH = Path(__file__).resolve().parents[1] / "scripts" / "run_review_pass.py"


def load_helper():
    spec = importlib.util.spec_from_file_location("run_review_pass", HELPER_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load helper: {HELPER_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


helper = load_helper()
helper.OPENAI_PAUSED = Path("/nonexistent")  # Not this machine's own switch.

RATE_LIMIT_CLASSIFICATION_CASES = (
    ('429 Too Many Requests: usage limit reached', False),
    ("429 Too Many Requests: You've hit your usage limit", False),
    ('429 Too Many Requests: usage_limit_reached', False),
    ('429 Too Many Requests: usage-limit reached', False),
    ('429 Too Many Requests: quota', False),
    ('429 Too Many Requests: insufficient_quota', False),
    ('429 Too Many Requests: exceeded your current quota', False),
    ('429 Too Many Requests: usage_not_included', False),
    ('429 Too Many Requests: weekly limit reached', False),
    ('429 Too Many Requests: 5-hour limit reached', False),
    ('429 Too Many Requests: credits exhausted', False),
    ('429 Too Many Requests: upgrade your plan', False),
    ('429 Too Many Requests: upgrade to Pro', False),
    ('429 Too Many Requests: Rate limit exceeded', True),
    ('rate_limit_exceeded', True),
    ('429 Too Many Requests', True),
    ('429 Too Many Requests: retry after 5 seconds (short cooldown)', True),
    ('rate_limit_error: retry in 2 seconds', True),
    ('server_is_overloaded', True),
    ('Our servers are currently overloaded. Please try again later.', True),
    ('Selected model is at capacity', True),
    ('server_is_overloaded: usage_limit_reached quota', False),
    ('Selected model is at capacity: usage limit reached', False),
    ('503 Service Unavailable', False),
    ('Service Unavailable', False),
)


def run(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )


class ReviewPassHelperTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name)
        config = base / 'projects.conf'
        config.write_text('# no priority projects\n')
        self.enterContext(patch.object(helper, 'available_gib', return_value=20.0))
        self.enterContext(patch.object(time, 'time', return_value=1000.0))
        environment = patch.dict(os.environ, {
            'AGENT_SLOTS_DIR': str(base / 'slots'),
            'AGENT_PRIORITY_CONFIG': str(config),
            'AGENT_SLOTS_MAX': '10',
            'AGENT_MIN_FREE_GIB': '6',
            'AGENT_START_STAGGER_SECONDS': '0',
        })
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("CODEX_THREAD_ID", None)

    def test_rate_limit_classifier_table(self):
        for error_text, expected in RATE_LIMIT_CLASSIFICATION_CASES:
            with self.subTest(error_text=error_text):
                self.assertEqual(helper.is_transient_rate_limit(error_text), expected)

    def _run_pass_with_attempts(self, mode, service_tier="default", keep_processes=False):
        self.gateway_child_observations = []
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            repo.mkdir()
            run(["git", "init", "-q"], repo)
            run(["git", "config", "user.email", "test@example.com"], repo)
            run(["git", "config", "user.name", "Test"], repo)
            (repo / "tracked.txt").write_text("initial\n")
            run(["git", "add", "tracked.txt"], repo)
            run(["git", "commit", "-q", "-m", "init"], repo)
            (repo / "tracked.txt").write_text("changed\n")
            output = base / "output"
            calls = []

            class Slot:
                def close(self):
                    pass

            def fake_review(command, repo, events_path, env, stream, keep_processes=False, stall_minutes=20):
                self.gateway_child_observations.append(bool(env.get("PERSONAL_CODEX_GATEWAY_API_KEY")))
                calls.append(command)
                review_path = Path(command[command.index("--output-last-message") + 1])
                current = len(calls)
                if mode in ("rate_limit_then_success", "overload_then_success") and current > 1:
                    events_path.write_text("{}\n")
                    review_path.write_text("CLEAN_REVIEW: no findings\n")
                    code, stderr = 0, ""
                elif mode == "after_work":
                    events_path.write_text(json.dumps({"type": "item.started", "item": {"type": "agent_message"}}) + "\n")
                    code, stderr = 1, "429 Too Many Requests"
                elif mode == "overload_with_quota":
                    events_path.write_text(json.dumps({"type": "error", "message": "server_is_overloaded: usage_limit_reached quota"}) + "\n")
                    code, stderr = 1, "server_is_overloaded: usage_limit_reached quota"
                elif mode == "service_unavailable":
                    events_path.write_text(json.dumps({"type": "error", "message": "503 Service Unavailable"}) + "\n")
                    code, stderr = 1, "503 Service Unavailable"
                elif mode == "usage_limited":
                    events_path.write_text(json.dumps({"type": "error", "message": "usage_limit_reached quota"}) + "\n")
                    code, stderr = 1, "usage_limit_reached quota"
                elif mode == "overload_then_success":
                    events_path.write_text(json.dumps({"type": "error", "message": "Selected model is at capacity"}) + "\n")
                    code, stderr = 1, "Selected model is at capacity"
                elif mode == "overloaded":
                    events_path.write_text(json.dumps({"type": "error", "message": "server_is_overloaded"}) + "\n")
                    code, stderr = 1, "server_is_overloaded"
                else:
                    events_path.write_text(json.dumps({"type": "error", "message": "429 Too Many Requests: Rate limit exceeded"}) + "\n")
                    code, stderr = 1, "429 Too Many Requests: Rate limit exceeded"
                completed = subprocess.CompletedProcess(command, code, stderr=stderr)
                completed.scope_cleanup = {"cleanup_guaranteed": not keep_processes,
                                          "stalled": False, "timed_out": False}
                return completed

            args = SimpleNamespace(
                repo=str(repo), codex_only=True, snapshot_only=False, estimate_only=False, output_dir=str(output),
                title=None, codex_home=None, use_cli_config=False, no_temp_codex_home_retry=True,
                stream=False, keep_processes=keep_processes, stall_minutes=20, persist_session=False,
            )
            stats = {"total": 1, "production_lines": 1, "test_lines": 0, "other_lines": 0,
                     "unstaged": 1, "staged": 0, "untracked": 0, "untracked_files": 0,
                     "changed_files": 1, "binary_files": 0, "lockfile_lines": 0, "errors": []}
            stdout = io.StringIO()
            with patch.dict(os.environ, {"CODEX_SERVICE_TIER": service_tier}), \
                    patch.object(helper, "acquire_agent_slot", return_value=Slot()), \
                    patch.object(helper, "collect_change_stats", return_value=stats), \
                    patch.object(helper, "worktree_fingerprint", return_value="same"), \
                    patch.object(helper, "run_review", side_effect=fake_review), \
                    patch.object(helper, "RATE_LIMIT_RETRY_WAITS", (0.0, 0.0, 0.0)), \
                    patch("sys.stdout", stdout):
                code = helper.run_pass(args)
            return code, json.loads(stdout.getvalue()), calls

    def test_gateway_file_reaches_review_launch_environment_and_retry(self):
        name = "PERSONAL_CODEX_GATEWAY_API_KEY"
        with tempfile.TemporaryDirectory() as temporary:
            key = Path(temporary) / ".config/personal-codex-router/codex-client.env"
            key.parent.mkdir(parents=True)
            key.write_text(name + "=fixture-review-key\n")
            with patch.dict(os.environ, {"HOME": temporary}):
                os.environ.pop(name, None)
                code, result, calls = self._run_pass_with_attempts("rate_limit_then_success")
                self.assertEqual(code, 0)
                self.assertEqual(result["status"], "completed")
                self.assertEqual(self.gateway_child_observations, [True, True])
                self.assertNotIn(name, os.environ)

    def test_rate_limited_no_work_retries_and_then_completes(self):
        code, result, calls = self._run_pass_with_attempts("rate_limit_then_success")
        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["rate_limit_retries"], 1)
        self.assertIsNone(result["unavailable_reason"])
        self.assertEqual(len(calls), 2)

    def test_persistent_rate_limit_reports_rate_limited_after_retries(self):
        code, result, calls = self._run_pass_with_attempts("persistent")
        self.assertNotEqual(code, 0)
        self.assertEqual(result["rate_limit_retries"], 3)
        self.assertEqual(result["unavailable_reason"], "rate_limited")
        self.assertEqual(len(calls), 4)

    def test_overload_no_work_retries_and_then_completes(self):
        code, result, calls = self._run_pass_with_attempts("overload_then_success")
        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["rate_limit_retries"], 1)
        self.assertIsNone(result["unavailable_reason"])
        self.assertEqual(len(calls), 2)

    def test_persistent_overload_reports_overloaded_after_retries(self):
        code, result, calls = self._run_pass_with_attempts("overloaded")
        self.assertNotEqual(code, 0)
        self.assertEqual(result["rate_limit_retries"], 3)
        self.assertEqual(result["unavailable_reason"], "overloaded")
        self.assertEqual(len(calls), 4)

    def test_overload_with_usage_limit_is_not_retried(self):
        code, result, calls = self._run_pass_with_attempts("overload_with_quota")
        self.assertNotEqual(code, 0)
        self.assertEqual(result["rate_limit_retries"], 0)
        self.assertEqual(result["unavailable_reason"], "unavailable")
        self.assertEqual(len(calls), 1)

    def test_bare_service_unavailable_is_not_retried(self):
        code, result, calls = self._run_pass_with_attempts("service_unavailable")
        self.assertNotEqual(code, 0)
        self.assertEqual(result["rate_limit_retries"], 0)
        self.assertEqual(result["unavailable_reason"], "unavailable")
        self.assertEqual(len(calls), 1)

    def test_usage_limit_is_not_retried(self):
        code, result, calls = self._run_pass_with_attempts("usage_limited")
        self.assertNotEqual(code, 0)
        self.assertEqual(result["rate_limit_retries"], 0)
        self.assertEqual(result["unavailable_reason"], "unavailable")
        self.assertEqual(len(calls), 1)

    def test_rate_limit_after_work_is_not_retried(self):
        code, result, calls = self._run_pass_with_attempts("after_work")
        self.assertNotEqual(code, 0)
        self.assertEqual(result["rate_limit_retries"], 0)
        self.assertIsNone(result["unavailable_reason"])
        self.assertEqual(len(calls), 1)

    def test_rate_limited_keep_processes_is_not_retried_or_marked_retryable(self):
        code, result, calls = self._run_pass_with_attempts("persistent", keep_processes=True)
        self.assertNotEqual(code, 0)
        self.assertEqual(result["rate_limit_retries"], 0)
        self.assertEqual(result["unavailable_reason"], "unavailable")
        self.assertEqual(len(calls), 1)

    def test_rate_limited_fast_attempt_uses_default_fallback(self):
        code, result, calls = self._run_pass_with_attempts("rate_limit_then_success", service_tier="fast")
        self.assertEqual(code, 0)
        self.assertTrue(result["fast_fallback"])
        self.assertEqual(result["rate_limit_retries"], 0)
        self.assertEqual(len(calls), 2)


    def test_no_actionable_regressions_counts_as_clean(self) -> None:
        for text in ("The changes match the implementation; no actionable regressions were found.",
                     "No actionable regressions were identified."):
            with self.subTest(text=text):
                self.assertEqual(helper.classify_review_text(text), (True, "clean_phrase_no_actionable_issues"))

    def test_verdict_line_after_preamble(self) -> None:
        pre = "I'm reading the one-line change in `steps.tsx`.\n\n"
        cases = [
            (pre + "VERDICT: APPROVE\nS1 resolved", "APPROVE", (True, "explicit_verdict")),
            (pre + "VERDICT: CHANGES\nS1 [should] a.py:1 Broken. Fix: change.", "CHANGES",
             (False, "finding_signal_graded")),
            ("VERDICT: CHANGES\nCoverage: no findings in X.\n```\nVERDICT: APPROVE\n```", "CHANGES", (False, "explicit_verdict")),
            ("S1 [nit] a.py:1 Extra. Fix: delete.\nVERDICT: APPROVE", "unknown", (False, "finding_signal_graded")),
            ("S1 still open: drops data.\nVERDICT: APPROVE", "unknown", (False, "finding_signal_still_open")),
        ]
        for text, verdict, classified in cases:
            with self.subTest(text=text):
                self.assertEqual(helper.parse_review_verdict(text)["verdict"], verdict)
                self.assertEqual(helper.classify_review_text(text), classified)

    def test_clean_review_classifier_reports_reason(self) -> None:
        self.assertEqual(
            helper.classify_review_text("CLEAN_REVIEW: no findings"),
            (True, "clean_marker"),
        )
        self.assertEqual(
            helper.classify_review_text("I found no actionable correctness issues."),
            (True, "clean_phrase_no_actionable_issues"),
        )
        self.assertEqual(
            helper.classify_review_text(
                'No actionable issues.\n::code-comment{title="Bug"}'
            ),
            (False, "finding_signal_code_comment"),
        )
        self.assertEqual(
            helper.classify_review_text("No actionable issues.\n\n## Findings\n- [P1] Bug"),
            (False, "finding_signal_priority_marker"),
        )
        self.assertEqual(
            helper.classify_review_text(
                "No actionable issues.\n\n- [P1] Preserve existing values."
            ),
            (False, "finding_signal_priority_marker"),
        )
        self.assertEqual(
            helper.classify_review_text(
                "No actionable issues.\n\n### [P2] Missing retry protection"
            ),
            (False, "finding_signal_priority_marker"),
        )
        self.assertEqual(
            helper.classify_review_text(
                "No actionable issues.\n\n[P3] Add coverage for this changed behavior"
            ),
            (False, "finding_signal_priority_marker"),
        )
        self.assertEqual(
            helper.classify_review_text("I found one issue: this can drop data."),
            (False, "finding_signal_found_count"),
        )
        self.assertEqual(
            helper.classify_review_text(
                "No actionable issues.\n\nFound one issue: this can drop data."
            ),
            (False, "finding_signal_found_count"),
        )
        self.assertEqual(
            helper.classify_review_text(
                "No actionable issues.\n\nThere are two regressions in the changed behavior."
            ),
            (False, "finding_signal_there_are_count"),
        )
        self.assertEqual(
            helper.classify_review_text(
                "This is not CLEAN_REVIEW; the reviewer found something ambiguous."
            ),
            (False, "ambiguous_no_clean_phrase"),
        )


    def test_numstat_separates_production_test_and_other_lines(self) -> None:
        parsed = helper.parse_numstat(
            "10\t2\tsrc/app.ts\n"
            "5\t1\ttests/app.test.ts\n"
            "2\t0\tdocs/notes.md\n"
        )
        self.assertEqual(parsed["changed_lines"], 20)
        self.assertEqual(parsed["production_lines"], 12)
        self.assertEqual(parsed["test_lines"], 6)
        self.assertEqual(parsed["other_lines"], 2)

    def test_change_stats_include_unstaged_and_untracked_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            run(["git", "init", "-q"], repo)
            run(["git", "config", "user.email", "test@example.com"], repo)
            run(["git", "config", "user.name", "Test"], repo)
            (repo / "tracked.txt").write_text("one\ntwo\nthree\n", encoding="utf-8")
            run(["git", "add", "tracked.txt"], repo)
            run(["git", "commit", "-q", "-m", "init"], repo)

            (repo / "tracked.txt").write_text(
                "one\ntwo changed\nthree\nfour\n",
                encoding="utf-8",
            )
            (repo / "untracked.txt").write_text("alpha\nbeta\n", encoding="utf-8")

            stats = helper.collect_change_stats(repo)
            self.assertEqual(stats["unstaged"], 3)
            self.assertEqual(stats["untracked"], 2)
            self.assertEqual(stats["untracked_files"], 1)
            self.assertEqual(stats["total"], 5)
            self.assertEqual(stats["production_lines"], 5)
            self.assertEqual(stats["changed_files"], 2)
            self.assertEqual(stats["errors"], [])

    def test_worktree_fingerprint_tracks_every_review_input(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            run(["git", "init", "-q"], repo)
            run(["git", "config", "user.email", "test@example.com"], repo)
            run(["git", "config", "user.name", "Test"], repo)
            (repo / ".gitignore").write_text("ignored-cache/\n", encoding="utf-8")
            (repo / "tracked.txt").write_text("one\n", encoding="utf-8")
            run(["git", "add", "."], repo)
            run(["git", "commit", "-q", "-m", "init"], repo)

            clean = helper.worktree_fingerprint(repo)
            (repo / "tracked.txt").write_text("two\n", encoding="utf-8")
            unstaged = helper.worktree_fingerprint(repo)
            self.assertNotEqual(clean, unstaged)

            run(["git", "add", "tracked.txt"], repo)
            staged = helper.worktree_fingerprint(repo)
            self.assertNotEqual(unstaged, staged)

            (repo / "untracked.txt").write_text("alpha\n", encoding="utf-8")
            untracked = helper.worktree_fingerprint(repo)
            self.assertNotEqual(staged, untracked)
            (repo / "untracked.txt").write_text("beta\n", encoding="utf-8")
            self.assertNotEqual(untracked, helper.worktree_fingerprint(repo))

            ignored_dir = repo / "ignored-cache"
            ignored_dir.mkdir()
            before_ignored_write = helper.worktree_fingerprint(repo)
            (ignored_dir / "results.json").write_text("{}\n", encoding="utf-8")
            self.assertEqual(before_ignored_write, helper.worktree_fingerprint(repo))

    def test_changed_snapshot_invalidates_successful_reviewer(self) -> None:
        self.assertEqual(helper.effective_review_returncode(0, False), 0)
        self.assertEqual(
            helper.effective_review_returncode(0, True),
            helper.WORKTREE_CHANGED_RETURN_CODE,
        )
        self.assertEqual(helper.effective_review_returncode(7, True), 7)

    def test_estimate_only_fails_fast_outside_git_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            completed = run(
                [
                    sys.executable,
                    str(HELPER_PATH),
                    "--repo",
                    tmp,
                    "--estimate-only",
                ],
                Path(tmp),
            )
            self.assertEqual(completed.returncode, 2)
            self.assertIn("Not a git repository", completed.stderr)

    def test_estimate_only_reports_scope_breakdown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            run(["git", "init", "-q"], repo)
            run(["git", "config", "user.email", "test@example.com"], repo)
            run(["git", "config", "user.name", "Test"], repo)
            (repo / "src").mkdir()
            (repo / "tests").mkdir()
            (repo / "src" / "app.ts").write_text("export const value = 1;\n", encoding="utf-8")
            (repo / "tests" / "app.test.ts").write_text("test('value', () => {});\n", encoding="utf-8")
            run(["git", "add", "."], repo)
            run(["git", "commit", "-q", "-m", "init"], repo)
            (repo / "src" / "app.ts").write_text("export const value = 2;\n", encoding="utf-8")
            (repo / "tests" / "app.test.ts").write_text(
                "test('value', () => { expect(2).toBe(2); });\n",
                encoding="utf-8",
            )

            completed = run(
                [
                    sys.executable,
                    str(HELPER_PATH),
                    "--repo",
                    str(repo),
                    "--estimate-only",
                ],
                repo,
            )
            self.assertEqual(completed.returncode, 0)
            result = json.loads(completed.stdout)
            self.assertNotIn("risk_profile", result)
            self.assertNotIn("reasoning_effort", result)
            self.assertGreater(result["change_stats"]["production_lines"], 0)
            self.assertGreater(result["change_stats"]["test_lines"], 0)
            self.assertEqual(result["change_stats"]["changed_files"], 2)

    def test_scope_warnings_surface_reviewability_risks(self) -> None:
        warnings = helper.build_scope_warnings(
            {
                "total": 60000,
                "production_lines": 900,
                "untracked_files": 30,
                "binary_files": 2,
                "lockfile_lines": 40000,
                "errors": ["git diff failed"],
            }
        )
        self.assertTrue(any("change stats had errors" in item for item in warnings))
        self.assertTrue(any("very large diff" in item for item in warnings))
        self.assertTrue(any("oversized implementation slice" in item for item in warnings))
        self.assertTrue(any("large untracked file count" in item for item in warnings))
        self.assertTrue(any("binary files present" in item for item in warnings))
        self.assertTrue(any("dominates diff" in item for item in warnings))


class StartGateTest(unittest.TestCase):
    module = helper

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        config = self.directory / 'projects.conf'
        config.write_text('# no priority projects in these gate tests\n')
        environment = patch.dict(os.environ, {
            'AGENT_SLOTS_DIR': str(self.directory),
            'AGENT_PRIORITY_CONFIG': str(config),
            'AGENT_SLOTS_MAX': '2',
            'AGENT_MIN_FREE_GIB': '10',
            'AGENT_START_STAGGER_SECONDS': '0',
        })
        environment.start()
        self.addCleanup(environment.stop)
        memory = patch.object(self.module, 'available_gib', return_value=20.0)
        self.memory = memory.start()
        self.addCleanup(memory.stop)
        self.now = 1000.0
        self.delays = []
        clock = patch.object(time, 'time', side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        sleeper = patch.object(time, 'sleep', side_effect=self.advance)
        self.sleep = sleeper.start()
        self.addCleanup(sleeper.stop)

    def advance(self, seconds):
        self.delays.append(seconds)
        if len(self.delays) > 100:
            raise AssertionError('limiter did not make progress with the fake clock')
        self.now += seconds

    def acquire(self, **kwargs):
        slot = self.module.acquire_agent_slot(**kwargs)
        self.addCleanup(slot.close)
        return slot

    def test_consecutive_starts_are_spaced(self):
        os.environ['AGENT_START_STAGGER_SECONDS'] = '1'
        first = self.acquire()
        started = self.now
        second = self.acquire()
        self.assertEqual(self.now - started, 1)
        self.assertEqual(self.delays, [1])
        self.assertNotEqual(first.name, second.name)

    def test_zero_stagger_disables_delay(self):
        self.acquire()
        self.acquire()
        self.sleep.assert_not_called()
        self.assertEqual(self.memory.call_count, 4)  # initial and gated checks for each start

    def test_memory_drop_after_delay_releases_both_locks_and_retries(self):
        os.environ['AGENT_SLOTS_MAX'] = '1'
        os.environ['AGENT_START_STAGGER_SECONDS'] = '1'
        self.acquire().close()
        last_start = (self.directory / 'last-start').read_text()
        readings = iter([20.0, 20.0, 2.0, 3.0, 20.0, 20.0])
        reading_times = []
        def memory():
            reading_times.append(self.now)
            return next(readings)
        self.memory.side_effect = memory
        waits, poll_checks = [], []
        def sleep(seconds):
            # Every wait, including the failed final RAM check, releases all gates.
            for name in ('slot-0.lock', 'start.lock'):
                with (self.directory / name).open('a') as probe:
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual((self.directory / 'last-start').read_text(), last_start)
            poll_checks.append(seconds)
            self.advance(seconds)
        self.sleep.side_effect = sleep
        self.acquire(poll_seconds=1, on_wait=waits.append)
        self.assertEqual(reading_times, [1000, 1001, 1001, 1002, 1003, 1003])
        self.assertEqual(poll_checks, [1, 1, 1])
        self.assertEqual(waits, [
            'normal agent: start gap gate; spacing agent starts (next start in 1.0s)',
            'normal agent: RAM gate; only 2 GiB is free (agents need 10 GiB)',
        ])

    def test_wait_message_is_emitted_only_when_the_gate_changes(self):
        os.environ['AGENT_START_STAGGER_SECONDS'] = '2'
        (self.directory / 'last-start').write_text(str(self.now))
        self.memory.side_effect = [20.0, 2.0, 3.0, 20.0, 20.0, 20.0]
        waits = []
        self.acquire(poll_seconds=0.5, on_wait=waits.append)
        self.assertEqual(waits, [
            'normal agent: start gap gate; spacing agent starts (next start in 2.0s)',
            'normal agent: RAM gate; only 2 GiB is free (agents need 10 GiB)',
            'normal agent: start gap gate; spacing agent starts (next start in 0.5s)',
        ])
        self.assertEqual(self.delays, [0.5] * 4)

    def test_default_stagger_is_10_seconds(self):
        os.environ.pop('AGENT_START_STAGGER_SECONDS')
        self.now = 101.0
        (self.directory / 'last-start').write_text('100')
        waits = []
        self.acquire(on_wait=waits.append)
        self.assertEqual(self.delays, [2, 2, 2, 2, 1])
        self.assertEqual(self.now, 110)
        self.assertEqual(waits, [
            'normal agent: start gap gate; spacing agent starts (next start in 9.0s)',
        ])

    def test_stale_and_invalid_timestamps_never_delay(self):
        os.environ['AGENT_START_STAGGER_SECONDS'] = '1'
        for value in ('0', '9999999999999', 'not a timestamp', 'nan', 'inf', '-inf', ''):
            with self.subTest(value=value):
                (self.directory / 'last-start').write_text(value)
                self.acquire().close()
                self.sleep.assert_not_called()
        (self.directory / 'last-start').write_bytes(b'\xff')
        self.acquire()
        self.sleep.assert_not_called()

    def test_unreadable_timestamp_is_treated_as_no_recent_start(self):
        os.environ['AGENT_START_STAGGER_SECONDS'] = '1'
        read_text = Path.read_text
        def read(path, *args, **kwargs):
            if path.name == 'last-start':
                raise PermissionError('unreadable timestamp')
            return read_text(path, *args, **kwargs)
        with patch.object(Path, 'read_text', read):
            self.acquire()
        self.sleep.assert_not_called()

    def test_gate_serializes_simultaneous_memory_checks(self):
        entered, release, attempting = threading.Event(), threading.Event(), threading.Event()
        calls = []
        def memory():
            calls.append(threading.get_ident())
            if len(calls) == 2:  # first caller is inside the gate
                entered.set()
                if not release.wait(2):
                    raise RuntimeError('test did not release the gate')
            return 20.0
        self.memory.side_effect = memory
        acquired, errors = [], []
        def acquire():
            try:
                acquired.append(self.module.acquire_agent_slot(poll_seconds=0.01))
            except BaseException as error:
                errors.append(error)
        first = threading.Thread(target=acquire)
        second = threading.Thread(target=acquire)
        flock = fcntl.flock
        def lock(handle, operation):
            if threading.current_thread() is second and handle.name == str(self.directory / 'start.lock'):
                attempting.set()
            return flock(handle, operation)
        self.enterContext(patch.object(fcntl, 'flock', side_effect=lock))
        first.start()
        try:
            self.assertTrue(entered.wait(2))
            second.start()
            self.assertTrue(attempting.wait(2))
            # Waiter registration now takes the gate before even the initial RAM probe.
            self.assertEqual(len(calls), 2)
        finally:
            release.set()
            first.join(3)
            if second.ident is not None:
                second.join(3)
            for handle in acquired:
                self.addCleanup(handle.close)
        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(acquired), 2)
        self.assertEqual(len(calls), 4)

    def test_error_inside_gate_releases_gate_and_count_slot(self):
        self.memory.side_effect = [20.0, RuntimeError('memory probe failed')]
        with self.assertRaisesRegex(RuntimeError, 'memory probe failed'):
            self.module.acquire_agent_slot()
        for name in ('slot-0.lock', 'start.lock'):
            with (self.directory / name).open('a') as probe:
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertEqual(list((self.directory / 'waiters').glob('*.wait')), [])


if __name__ == "__main__":
    unittest.main()
