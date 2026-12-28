"""Worker runs use the fixed model, feed the brief on stdin, and classify outcomes."""
from contextlib import redirect_stderr, redirect_stdout
import fcntl
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import textwrap
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import fake_systemd

spec = importlib.util.spec_from_file_location('worker', Path(__file__).resolve().parents[1] / 'scripts/run_worker.py')
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)
worker.OPENAI_PAUSED = Path('/nonexistent')  # Not this machine's own switch.

review_spec = importlib.util.spec_from_file_location(
    'run_review_pass', Path(__file__).resolve().parents[2] / 'review-fix-loop' / 'scripts' / 'run_review_pass.py')
review_helper = importlib.util.module_from_spec(review_spec)
review_spec.loader.exec_module(review_helper)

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

# A stand-in `codex`: records argv and stdin, then behaves per FAKE_MODE.
FAKE_CODEX = textwrap.dedent('''\
    #!/usr/bin/env python3
    import fcntl, json, os, sys, time
    if sys.argv[1:] == ["--version"]:
        print("codex-cli 0.161.0")
        sys.exit(0)
    if sys.argv[1:3] == ["delete", "--force"]:
        json.dump({"argv": sys.argv[1:], "codex_home": os.environ["CODEX_HOME"]},
                  open(os.environ["FAKE_DELETE_RECORD"], "w"))
        sys.exit(int(os.environ.get("FAKE_DELETE_CODE", "0")))
    record = os.environ["FAKE_RECORD"]
    brief = sys.stdin.read()
    with open(os.path.join(os.environ["AGENT_SLOTS_DIR"], "slot-0.lock"), "a") as slot:
        try:
            fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
            slot_held = False
        except BlockingIOError:
            slot_held = True
    attempt = {"argv": sys.argv[1:], "stdin": brief, "slot_held": slot_held, "codex_home": os.environ.get("CODEX_HOME"),
               "gateway_env_set": bool(os.environ.get("PERSONAL_CODEX_GATEWAY_API_KEY"))}
    json.dump(attempt, open(record, "w"))
    with open(os.environ["FAKE_HISTORY"], "a") as history:
        history.write(json.dumps(attempt) + "\\n")
    mode = os.environ["FAKE_MODE"]
    prior_attempts = max(0, len(open(os.environ["FAKE_HISTORY"]).read().splitlines()) - 1)
    report = sys.argv[sys.argv.index("-o") + 1]
    def emit(event): print(json.dumps(event), flush=True)
    thread_id = sys.argv[sys.argv.index("resume") + 1] if "resume" in sys.argv else "11111111-1111-4111-8111-111111111111"
    if 'service_tier="default"' in sys.argv and "resume" not in sys.argv:
        thread_id = "22222222-2222-4222-8222-222222222222"
    if mode == "wrong_thread":
        thread_id = "33333333-3333-4333-8333-333333333333"
    if mode != "missing_thread" and not (mode == "reject_fast_no_thread" and 'service_tier="fast"' in sys.argv):
        emit({"type": "thread.started", "thread_id": thread_id})
    emit({"type": "turn.started"})
    if mode.startswith("reject_fast") and 'service_tier="fast"' in sys.argv:
        open(report, "w").write(" ")
        emit({"type": "error", "message": "fast tier refused"})
        sys.exit(1)
    if mode == "non_object_event":
        emit(json.loads(os.environ["FAKE_EVENT"]))
        sys.exit(1)
    if mode == "hang_before_work":
        time.sleep(60)
    if mode == "failed_with_report":
        open(report, "w").write("Partial model response.")
        sys.exit(1)
    if mode == "failed_item":
        emit({"type": os.environ.get("FAKE_ITEM_EVENT", "item.started"),
              "item": {"type": os.environ["FAKE_ITEM_TYPE"]}})
        sys.exit(1)
    if mode == "unavailable":
        emit({"type": "error", "message": "stream error: error sending request: connection refused"})
        emit({"type": "turn.failed", "error": {"message": "connection refused"}})
        sys.exit(1)
    if mode in ("rate_limited", "rate_limit_then_success", "overloaded", "overload_then_success",
                "overload_with_quota", "service_unavailable", "usage_limited"):
        if mode in ("rate_limit_then_success", "overload_then_success") and prior_attempts >= 1:
            pass
        else:
            message = {
                "rate_limited": "429 Too Many Requests: Rate limit exceeded",
                "rate_limit_then_success": "429 Too Many Requests: Rate limit exceeded",
                "overloaded": "server_is_overloaded: Our servers are currently overloaded",
                "overload_then_success": "Selected model is at capacity",
                "overload_with_quota": "server_is_overloaded: usage_limit_reached quota",
                "service_unavailable": "503 Service Unavailable",
                "usage_limited": "usage_limit_reached: You've hit your usage limit (quota)",
            }[mode]
            emit({"type": "error", "message": message})
            emit({"type": "turn.failed", "error": {"message": message}})
            sys.exit(1)
    if mode == "rate_limit_after_work":
        emit({"type": "item.completed", "item": {"type": "agent_message", "text": "started"}})
        emit({"type": "turn.failed", "error": {"message": "429 Too Many Requests"}})
        sys.exit(1)
    emit({"type": "item.completed", "item": {"type": "agent_message", "text": "working"}})
    emit({"type": "item.started", "item": {"type": "command_execution", "command": "/bin/bash -lc 'python3 -m unittest'"}})
    emit({"type": "item.completed", "item": {"type": "command_execution", "command": "/bin/bash -lc 'python3 -m unittest'", "exit_code": 0, "status": "completed"}})
    emit({"type": "item.completed", "item": {"type": "file_change", "changes": [{"path": "stats.py", "kind": "update"}]}})
    if mode == "failed":
        emit({"type": "turn.failed", "error": {"message": "tool crashed"}})
        sys.exit(1)
    if mode == "hang":
        time.sleep(60)
    if mode != "reject_fast_missing_report":
        open(report, "w").write("Changed stats.py; tests pass.")
    emit({"type": "turn.completed"})
''')


def start_fake_codex(scope, **kwargs):
    return fake_systemd.start(scope, **kwargs)


class WorkerTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        scope_start = patch.object(worker.MemoryScope, 'start', start_fake_codex)
        scope_start.start()
        self.addCleanup(scope_start.stop)
        self.enterContext(patch.object(worker, 'kill_scope', side_effect=fake_systemd.kill))
        self.base = Path(directory.name)
        self.cwd = self.base / 'repo'
        self.cwd.mkdir()
        self.codex_home = self.base / 'codex-home'
        self.codex_home.mkdir()
        bin_dir = self.base / 'bin'
        bin_dir.mkdir()
        fake = bin_dir / 'codex'
        fake.write_text(FAKE_CODEX)
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        self.record = self.base / 'record.json'
        self.history = self.base / 'history.jsonl'
        self.brief = self.base / 'brief.md'
        self.brief.write_text('Fix the bug in stats.py.')
        environment = patch.dict(os.environ, {'PATH': f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                                              'FAKE_RECORD': str(self.record), 'FAKE_HISTORY': str(self.history),
                                              'FAKE_MODE': 'completed', 'CODEX_HOME': str(self.codex_home),
                                              'FAKE_DELETE_RECORD': str(self.base / 'deleted.json')})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop('SOL_SERVICE_TIER', None)
        os.environ['CODEX_SERVICE_TIER'] = 'fast'  # Exercise opt-in fallback and tier inheritance.
        config = self.base / 'projects.conf'
        config.write_text('# no priority projects\n')
        os.environ.update({
            'AGENT_SLOTS_DIR': str(self.base / 'slots'),
            'AGENT_PRIORITY_CONFIG': str(config),
            'AGENT_SLOTS_MAX': '10',
            'AGENT_MIN_FREE_GIB': '6',
            'AGENT_START_STAGGER_SECONDS': '0',
        })
        self.enterContext(patch.object(worker, 'available_gib', return_value=20.0))
        self.enterContext(patch.object(worker, 'RATE_LIMIT_RETRY_WAITS', (0.0, 0.0, 0.0)))
        self.enterContext(patch.object(time, 'time', return_value=1000.0))

    def invoke(self, *extra):
        argv = ['run_worker', '--cd', str(self.cwd), '--brief', str(self.brief),
                '--output-dir', str(self.base / 'out'), *extra]
        stdout, self.stderr = io.StringIO(), io.StringIO()
        with patch.object(sys, 'argv', argv), redirect_stdout(stdout), redirect_stderr(self.stderr):
            code = worker.main()
        return code, json.loads(stdout.getvalue()) if stdout.getvalue() else None

    def recorded(self):
        return json.loads(self.record.read_text())

    def attempts(self):
        return [json.loads(line) for line in self.history.read_text().splitlines()]

    def test_paused_openai_refuses_every_route_except_terra(self):
        with patch.object(worker, 'OPENAI_PAUSED', self.base):
            for extra in ((), ('--advisor',), ('--three-d',)):
                code, result = self.invoke(*extra)
                self.assertEqual((code, result['status']), (1, 'failed'))
                self.assertIn('OpenAI is paused', result['message'])
            self.assertFalse(self.record.exists())
            code, result = self.invoke('--chrome')
            self.assertEqual((code, result['model']), (0, worker.CHROME_MODEL))

    def test_rate_limit_classifier_table(self):
        for error_text, expected in RATE_LIMIT_CLASSIFICATION_CASES:
            with self.subTest(error_text=error_text):
                self.assertEqual(worker.is_transient_rate_limit(error_text), expected)

    def test_worker_and_review_rate_limit_classifiers_agree(self):
        for error_text, _ in RATE_LIMIT_CLASSIFICATION_CASES:
            with self.subTest(error_text=error_text):
                self.assertEqual(
                    worker.is_transient_rate_limit(error_text),
                    review_helper.is_transient_rate_limit(error_text),
                )

    def test_worker_and_codex_review_accept_legacy_tier_until_overridden(self):
        os.environ['SOL_SERVICE_TIER'] = 'fast'
        del os.environ['CODEX_SERVICE_TIER']
        for override, tier in (({}, 'fast'), ({'CODEX_SERVICE_TIER': 'default'}, 'default')):
            with self.subTest(tier=tier), patch.dict(os.environ, override):
                self.assertIn(f'service_tier="{tier}"', worker.build_worker_command(self.cwd, self.base / 'report'))
                self.assertIn(f'service_tier="{tier}"', review_helper.build_review_command(self.base / 'review'))

    def test_completed_run_uses_fixed_model_and_feeds_brief_on_stdin(self):
        del os.environ['CODEX_SERVICE_TIER']
        code, result = self.invoke()
        self.assertEqual(code, 0)
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['report'], 'Changed stats.py; tests pass.')
        self.assertEqual((result['model'], result['reasoning_effort']), ('gpt-6.3-astra', 'high'))
        argv = self.recorded()['argv']
        self.assertEqual(argv[argv.index('-m') + 1], 'gpt-6.3-astra')
        self.assertIn('model_reasoning_effort="high"', argv)
        self.assertIn('service_tier="default"', argv)
        self.assertEqual((result['requested_service_tier'], result['fast_fallback']), ('default', False))
        self.assertNotIn('service_tier', result)
        self.assertEqual(argv[argv.index('-s') + 1], 'workspace-write')
        self.assertEqual(argv[-1], '-')
        stdin = self.recorded()['stdin']
        self.assertTrue(stdin.startswith(worker.WORKER_PREAMBLE))
        self.assertTrue(stdin.endswith('Fix the bug in stats.py.'))

    def test_gateway_file_reaches_spawned_worker_without_changing_parent_environment(self):
        name = 'PERSONAL_CODEX_GATEWAY_API_KEY'
        home = self.base / 'fixture-home'
        key = home / '.config/personal-codex-router/codex-client.env'
        key.parent.mkdir(parents=True)
        key.write_text(name + '=fixture-worker-key\n')
        hook = home / '.claude/hooks/agent_slot.py'
        hook.parent.mkdir(parents=True)
        hook.symlink_to(Path(__file__).resolve().parents[3] / 'hooks/agent_slot.py')
        with patch.dict(os.environ, {'HOME': str(home)}):
            os.environ.pop(name, None)
            code, result = self.invoke()
            self.assertEqual((code, result['status']), (0, 'completed'))
            self.assertTrue(self.recorded()['gateway_env_set'])
            self.assertNotIn(name, os.environ)
            self.assertEqual(self.recorded()['codex_home'], str(self.codex_home))

    def test_chrome_uses_terra_medium_and_keeps_worker_tier_and_sandbox_options(self):
        for tier in ('fast', 'default'):
            with self.subTest(tier=tier), patch.dict(os.environ, CODEX_SERVICE_TIER=tier):
                code, result = self.invoke('--chrome', '--read-only')
                self.assertEqual((code, result['status']), (0, 'completed'))
                self.assertEqual((result['role'], result['model'], result['reasoning_effort']),
                                 ('worker', 'gpt-6.1-terra', 'medium'))
                argv = self.recorded()['argv']
                self.assertEqual(argv[argv.index('-m') + 1], 'gpt-6.1-terra')
                self.assertIn('model_reasoning_effort="medium"', argv)
                self.assertIn('service_tier="' + tier + '"', argv)
                self.assertEqual(result['requested_service_tier'], tier)
                self.assertEqual(argv[argv.index('-s') + 1], 'read-only')
                self.assertNotIn('--ephemeral', argv)

    def test_chrome_and_advisor_are_mutually_exclusive(self):
        with patch.object(worker, 'acquire_slot') as acquire:
            with self.assertRaises(SystemExit) as error:
                self.invoke('--chrome', '--advisor')
        self.assertEqual(error.exception.code, 2)
        acquire.assert_not_called()
        self.assertIn('not allowed with argument', self.stderr.getvalue())
        self.assertFalse(self.record.exists())

    def test_complex_and_three_d_use_astra_xhigh_with_worker_settings(self):
        for flag, tier in (('--three-d', 'fast'), ('--three-d', 'default'), ('--complex', 'default')):
            with self.subTest(flag=flag, tier=tier), patch.dict(os.environ, CODEX_SERVICE_TIER=tier):
                code, result = self.invoke(flag, '--network', '--add-dir', '/renders')
                self.assertEqual((code, result['status']), (0, 'completed'))
                self.assertEqual((result['role'], result['model'], result['reasoning_effort']),
                                 ('worker', 'gpt-6.3-astra', 'xhigh'))
                argv = self.recorded()['argv']
                self.assertEqual(argv[argv.index('-m') + 1], 'gpt-6.3-astra')
                self.assertIn('model_reasoning_effort="xhigh"', argv)
                self.assertIn('service_tier="' + tier + '"', argv)
                self.assertEqual(result['requested_service_tier'], tier)
                self.assertEqual(argv[argv.index('-s') + 1], 'workspace-write')
                self.assertIn('sandbox_workspace_write.network_access=true', argv)
                self.assertEqual(argv[argv.index('--add-dir') + 1], '/renders')
                self.assertNotIn('--ephemeral', argv)
                self.assertTrue(self.recorded()['stdin'].startswith(worker.WORKER_PREAMBLE))

    def test_three_d_rejects_other_roles_before_launch(self):
        for flag in ('--chrome', '--advisor'):
            with self.subTest(flag=flag), patch.object(worker, 'acquire_slot') as acquire:
                with self.assertRaises(SystemExit) as error:
                    self.invoke('--three-d', flag)
                self.assertEqual(error.exception.code, 2)
                acquire.assert_not_called()
                self.assertFalse(self.record.exists())

    def test_sandbox_and_network_options(self):
        self.invoke('--network', '--add-dir', '/extra')
        argv = self.recorded()['argv']
        self.assertIn('sandbox_workspace_write.network_access=true', argv)
        self.assertEqual(argv[argv.index('--add-dir') + 1], '/extra')
        self.invoke('--read-only', '--network')
        argv = self.recorded()['argv']
        self.assertEqual(argv[argv.index('-s') + 1], 'read-only')
        self.assertNotIn('sandbox_workspace_write.network_access=true', argv)

    def test_failure_before_any_model_output_is_sol_unavailable(self):
        os.environ['FAKE_MODE'] = 'unavailable'
        code, result = self.invoke()
        self.assertEqual(code, worker.UNAVAILABLE_RETURN_CODE)
        self.assertEqual(result['status'], 'sol_unavailable')
        self.assertTrue(any('connection refused' in error for error in result['errors']))

    def test_rate_limited_no_work_retries_and_then_completes(self):
        os.environ.update(FAKE_MODE='rate_limit_then_success', CODEX_SERVICE_TIER='default')
        code, result = self.invoke()
        self.assertEqual((code, result['status']), (0, 'completed'))
        self.assertEqual(result['rate_limit_retries'], 1)
        self.assertIsNone(result['unavailable_reason'])
        self.assertIn('[retry] Codex rate limited (429)', self.stderr.getvalue())

    def test_persistent_rate_limit_reports_rate_limited_after_retries(self):
        os.environ.update(FAKE_MODE='rate_limited', CODEX_SERVICE_TIER='default')
        code, result = self.invoke()
        self.assertEqual(code, worker.UNAVAILABLE_RETURN_CODE)
        self.assertEqual(result['status'], 'sol_unavailable')
        self.assertEqual(result['rate_limit_retries'], 3)
        self.assertEqual(result['unavailable_reason'], 'rate_limited')
        self.assertEqual(len(self.attempts()), 4)

    def test_overload_no_work_retries_and_then_completes(self):
        os.environ.update(FAKE_MODE='overload_then_success', CODEX_SERVICE_TIER='default')
        code, result = self.invoke()
        self.assertEqual((code, result['status']), (0, 'completed'))
        self.assertEqual(result['rate_limit_retries'], 1)
        self.assertIsNone(result['unavailable_reason'])
        self.assertIn('[retry] Codex overloaded', self.stderr.getvalue())

    def test_persistent_overload_reports_overloaded_after_retries(self):
        os.environ.update(FAKE_MODE='overloaded', CODEX_SERVICE_TIER='default')
        code, result = self.invoke()
        self.assertEqual(code, worker.UNAVAILABLE_RETURN_CODE)
        self.assertEqual(result['status'], 'sol_unavailable')
        self.assertEqual(result['rate_limit_retries'], 3)
        self.assertEqual(result['unavailable_reason'], 'overloaded')
        self.assertEqual(len(self.attempts()), 4)

    def test_advisor_persistent_overload_reports_overloaded_after_retries(self):
        os.environ.update(FAKE_MODE='overloaded', CODEX_SERVICE_TIER='default')
        code, result = self.invoke('--advisor')
        self.assertEqual(code, worker.UNAVAILABLE_RETURN_CODE)
        self.assertEqual(result['status'], 'advisor_unavailable')
        self.assertEqual(result['rate_limit_retries'], 3)
        self.assertEqual(result['unavailable_reason'], 'overloaded')
        self.assertEqual(len(self.attempts()), 4)

    def test_overload_with_usage_limit_is_not_retried(self):
        os.environ.update(FAKE_MODE='overload_with_quota', CODEX_SERVICE_TIER='default')
        code, result = self.invoke()
        self.assertEqual(code, worker.UNAVAILABLE_RETURN_CODE)
        self.assertEqual(result['rate_limit_retries'], 0)
        self.assertEqual(result['unavailable_reason'], 'unavailable')
        self.assertEqual(len(self.attempts()), 1)

    def test_bare_service_unavailable_is_not_retried(self):
        os.environ.update(FAKE_MODE='service_unavailable', CODEX_SERVICE_TIER='default')
        code, result = self.invoke()
        self.assertEqual(code, worker.UNAVAILABLE_RETURN_CODE)
        self.assertEqual(result['rate_limit_retries'], 0)
        self.assertEqual(result['unavailable_reason'], 'unavailable')
        self.assertEqual(len(self.attempts()), 1)

    def test_usage_limit_is_not_retried(self):
        os.environ.update(FAKE_MODE='usage_limited', CODEX_SERVICE_TIER='default')
        code, result = self.invoke()
        self.assertEqual(code, worker.UNAVAILABLE_RETURN_CODE)
        self.assertEqual(result['rate_limit_retries'], 0)
        self.assertEqual(result['unavailable_reason'], 'unavailable')
        self.assertEqual(len(self.attempts()), 1)

    def test_rate_limit_after_work_is_failed_without_retry(self):
        os.environ.update(FAKE_MODE='rate_limit_after_work', CODEX_SERVICE_TIER='default')
        code, result = self.invoke()
        self.assertEqual((code, result['status']), (1, 'failed'))
        self.assertEqual(result['rate_limit_retries'], 0)
        self.assertIsNone(result['unavailable_reason'])
        self.assertEqual(len(self.attempts()), 1)

    def test_rate_limited_keep_processes_is_not_retried_or_marked_retryable(self):
        os.environ.update(FAKE_MODE='rate_limited', CODEX_SERVICE_TIER='default')
        code, result = self.invoke('--keep-processes')
        self.assertEqual(code, worker.UNAVAILABLE_RETURN_CODE)
        self.assertEqual(result['status'], 'sol_unavailable')
        self.assertEqual(result['rate_limit_retries'], 0)
        self.assertEqual(result['unavailable_reason'], 'unavailable')
        self.assertEqual(len(self.attempts()), 1)

    def test_rate_limited_fast_attempt_uses_default_fallback_then_retries_default(self):
        os.environ.update(FAKE_MODE='rate_limit_then_success')
        code, result = self.invoke()
        self.assertEqual((code, result['status']), (0, 'completed'))
        self.assertTrue(result['fast_fallback'])
        self.assertEqual(result['rate_limit_retries'], 0)
        self.assertEqual(len(self.attempts()), 2)

    def test_missing_codex_cli_is_sol_unavailable(self):
        with patch.dict(os.environ, {'PATH': '/nonexistent'}):
            code, result = self.invoke()
        self.assertEqual(code, worker.UNAVAILABLE_RETURN_CODE)
        self.assertEqual(result['status'], 'sol_unavailable')
        self.assertFalse(result['cleanup_guaranteed'])

    def test_failure_after_work_started_is_failed_not_unavailable(self):
        os.environ['FAKE_MODE'] = 'failed'
        code, result = self.invoke()
        self.assertEqual(code, 1)
        self.assertEqual(result['status'], 'failed')
        self.assertIn('tool crashed', result['errors'])
        self.assertEqual(len(self.attempts()), 1)
        self.assertFalse(result['fast_fallback'])

    def test_default_tier_override_disables_fast(self):
        os.environ['CODEX_SERVICE_TIER'] = 'default'
        os.environ['FAKE_MODE'] = 'reject_fast'
        code, result = self.invoke()
        self.assertEqual(code, 0)
        self.assertIn('service_tier="default"', self.recorded()['argv'])
        self.assertEqual((result['requested_service_tier'], result['fast_fallback']), ('default', False))
        self.assertEqual(len(self.attempts()), 1)

    def test_fast_refusal_retries_with_one_slot_and_fresh_output(self):
        os.environ['FAKE_MODE'] = 'reject_fast'
        with patch.object(worker, 'acquire_slot', wraps=worker.acquire_slot) as acquire:
            code, result = self.invoke('--network', '--add-dir', '/extra')
        self.assertEqual(code, 0)
        acquire.assert_called_once()
        attempts = self.attempts()
        self.assertEqual(len(attempts), 2)
        self.assertTrue(all(attempt['slot_held'] for attempt in attempts))
        self.assertIn('service_tier="fast"', attempts[0]['argv'])
        self.assertIn('service_tier="default"', attempts[1]['argv'])
        self.assertEqual(attempts[0]['stdin'], attempts[1]['stdin'])
        self.assertIn('sandbox_workspace_write.network_access=true', attempts[1]['argv'])
        self.assertEqual((result['requested_service_tier'], result['fast_fallback']), ('default', True))
        self.assertNotIn('errors', result)
        self.assertNotIn('fast tier refused', Path(result['events_path']).read_text())
        self.assertIn('[tier] requested fast tier refused; retrying with requested normal tier', self.stderr.getvalue())

    def test_fallback_cannot_reuse_failed_attempt_report(self):
        os.environ['FAKE_MODE'] = 'reject_fast_missing_report'
        code, result = self.invoke()
        self.assertEqual(code, 1)
        self.assertEqual(result['report'], '')
        self.assertFalse(Path(result['report_path']).exists())
        self.assertTrue(result['fast_fallback'])

    def test_normal_tier_failure_is_not_retried_again(self):
        os.environ['FAKE_MODE'] = 'unavailable'
        code, result = self.invoke()
        self.assertEqual(code, worker.UNAVAILABLE_RETURN_CODE)
        self.assertEqual(len(self.attempts()), 2)
        self.assertEqual((result['requested_service_tier'], result['fast_fallback']), ('default', True))

    def test_each_work_item_and_partial_report_prevent_fallback(self):
        for mode, item_type in [('failed_item', item) for item in (
                'agent_message', 'command_execution', 'file_change', 'reasoning',
                'mcp_tool_call', 'web_search', 'todo_list', 'future_model_tool')
                               ] + [('failed_with_report', '')]:
            with self.subTest(mode=mode, item_type=item_type):
                self.history.unlink(missing_ok=True)
                os.environ['FAKE_MODE'] = mode
                os.environ['FAKE_ITEM_TYPE'] = item_type
                code, result = self.invoke()
                self.assertEqual((code, result['status']), (1, 'failed'))
                self.assertEqual(len(self.attempts()), 1)
                self.assertEqual((result['requested_service_tier'], result['fast_fallback']), ('fast', False))

    def test_mcp_events_at_every_stage_prevent_retry(self):
        for event in ('item.started', 'item.updated', 'item.completed'):
            with self.subTest(event=event):
                self.history.unlink(missing_ok=True)
                os.environ.update(FAKE_MODE='failed_item', FAKE_ITEM_TYPE='mcp_tool_call',
                                  FAKE_ITEM_EVENT=event)
                code, result = self.invoke()
                self.assertEqual((code, result['status']), (1, 'failed'))
                self.assertEqual(len(self.attempts()), 1)

    def test_diagnostic_error_item_does_not_count_as_work(self):
        os.environ.update(FAKE_MODE='failed_item', FAKE_ITEM_TYPE='error')
        code, result = self.invoke()
        self.assertEqual((code, result['status']), (worker.UNAVAILABLE_RETURN_CODE, 'sol_unavailable'))
        self.assertEqual(len(self.attempts()), 2)

    def test_partial_report_is_failed_for_worker_and_advisor_at_either_tier(self):
        for extra, tier in (((), 'fast'), ((), 'default'), (('--advisor',), 'default')):
            with self.subTest(extra=extra, tier=tier):
                self.history.unlink(missing_ok=True)
                os.environ.update(FAKE_MODE='failed_with_report', CODEX_SERVICE_TIER=tier)
                code, result = self.invoke(*extra)
                self.assertEqual((code, result['status']), (1, 'failed'))
                self.assertEqual(result['report'], 'Partial model response.')
                self.assertEqual(len(self.attempts()), 1)

    def test_unwrapped_run_reports_cleanup_not_guaranteed(self):
        def unscoped(scope, **kwargs):
            scope.scoped = False
            scope.process = fake_systemd.REAL_POPEN(scope.command, start_new_session=True, **kwargs)
            return scope.process
        with patch.object(worker.MemoryScope, 'start', unscoped):
            code, result = self.invoke()
        self.assertEqual(code, 0)
        self.assertFalse(result['cleanup_guaranteed'])
        self.assertEqual(json.loads(Path(result['result_path']).read_text()), result)

    def test_quiet_suppresses_fallback_progress(self):
        os.environ['FAKE_MODE'] = 'reject_fast'
        code, result = self.invoke('--quiet')
        self.assertEqual(code, 0)
        self.assertTrue(result['fast_fallback'])
        self.assertEqual(self.stderr.getvalue(), '')

    def test_timeout_before_work_does_not_retry(self):
        os.environ['FAKE_MODE'] = 'hang_before_work'
        code, result = self.invoke('--timeout', '0.2')
        self.assertEqual(code, worker.TIMEOUT_RETURN_CODE)
        self.assertEqual(len(self.attempts()), 1)
        self.assertEqual((result['requested_service_tier'], result['fast_fallback']), ('fast', False))

    def test_timeout_stops_the_worker(self):
        os.environ['FAKE_MODE'] = 'hang'
        code, result = self.invoke('--timeout', '1')
        self.assertEqual(code, worker.TIMEOUT_RETURN_CODE)
        self.assertEqual(result['status'], 'timed_out')
        self.assertLess(result['elapsed_seconds'], 10)

    def test_advisor_uses_astra_xhigh_read_only_with_advisor_preamble(self):
        os.environ['CODEX_SERVICE_TIER'] = 'fast'
        code, result = self.invoke('--advisor', '--network')
        self.assertEqual(code, 0)
        self.assertEqual((result['role'], result['model'], result['reasoning_effort']), ('advisor', 'gpt-6.3-astra', 'xhigh'))
        self.assertEqual((result['sandbox'], result['network']), ('read-only', False))
        argv = self.recorded()['argv']
        self.assertEqual(argv[argv.index('-m') + 1], 'gpt-6.3-astra')
        self.assertIn('model_reasoning_effort="xhigh"', argv)
        self.assertIn('service_tier="default"', argv)
        self.assertEqual((result['requested_service_tier'], result['fast_fallback']), ('default', False))

    def test_advisor_model_selects_astra_6_3_at_xhigh(self):
        code, result = self.invoke('--advisor', '--advisor-model', 'gpt-6.3-astra')
        self.assertEqual(code, 0)
        self.assertEqual((result['role'], result['model'], result['reasoning_effort']), ('advisor', 'gpt-6.3-astra', 'xhigh'))
        argv = self.recorded()['argv']
        self.assertEqual(argv[argv.index('-m') + 1], 'gpt-6.3-astra')
        self.assertIn('model_reasoning_effort="xhigh"', argv)
        self.assertIn('service_tier="default"', argv)
        self.assertEqual(argv[argv.index('-s') + 1], 'read-only')
        self.assertNotIn('sandbox_workspace_write.network_access=true', argv)
        self.assertTrue(self.recorded()['stdin'].startswith(worker.ADVISOR_PREAMBLE))

    def test_unreachable_advisor_is_advisor_unavailable(self):
        os.environ['FAKE_MODE'] = 'unavailable'
        code, result = self.invoke('--advisor')
        self.assertEqual(code, worker.UNAVAILABLE_RETURN_CODE)
        self.assertEqual(result['status'], 'advisor_unavailable')

    def test_live_progress_is_readable_and_result_is_saved(self):
        code, result = self.invoke()
        lines = self.stderr.getvalue().splitlines()
        self.assertTrue(any(line.endswith('💬 working') for line in lines))
        self.assertTrue(any(line.endswith('▶ python3 -m unittest') for line in lines))
        self.assertTrue(any(line.endswith('✓ python3 -m unittest') for line in lines))
        self.assertTrue(any(line.endswith('✎ stats.py') for line in lines))
        self.assertTrue(all(line.startswith('[00:') for line in lines))
        self.assertEqual(json.loads(Path(result['result_path']).read_text())['status'], 'completed')

    def test_file_change_paths_are_shown_relative_to_the_worker_folder(self):
        event = {"type": "item.completed", "item": {"type": "file_change", "changes": [
            {"path": str(self.cwd / "src" / "a.py")}, {"path": "/elsewhere/b.py"}]}}
        self.assertEqual(worker.progress_line(event, self.cwd), '✎ src/a.py, /elsewhere/b.py')

    def test_quiet_suppresses_progress(self):
        self.invoke('--quiet')
        self.assertEqual(self.stderr.getvalue(), '')

    def test_slots_are_limited_and_released(self):
        held = [worker.acquire_slot(limit=2) for _ in range(2)]
        for handle in held:
            self.addCleanup(handle.close)
        waits = []
        def wait(reason):
            waits.append(reason)
            held[0].close()  # a worker finishing frees its slot
        slot = worker.acquire_slot(limit=2, poll_seconds=0, on_wait=wait)
        self.addCleanup(slot.close)
        self.assertEqual(waits, [
            'normal agent: capacity gate; all agent slots are in use across chats'])
        self.assertEqual(slot.name, held[0].name)

    def test_agents_wait_while_free_memory_is_below_the_floor(self):
        os.environ['AGENT_MIN_FREE_GIB'] = '10'
        readings = iter([2.0, 3.0] + [20.0] * 100)
        waits = []
        with patch.object(worker, 'available_gib', lambda: next(readings)):
            slot = worker.acquire_slot(poll_seconds=0.01, on_wait=waits.append)
        slot.close()
        self.assertEqual(waits, ['normal agent: RAM gate; only 2 GiB is free (agents need 10 GiB)'])

    def test_workers_and_advisors_both_wait_for_a_slot(self):
        os.environ['AGENT_SLOTS_MAX'] = '1'
        acquire_slot = worker.acquire_slot
        for extra in ((), ('--advisor',)):
            with self.subTest(extra=extra):
                held = acquire_slot()
                self.addCleanup(held.close)
                clock = [100.0]
                def acquire(**kwargs):
                    notify = kwargs['on_wait']
                    def wait(reason):
                        notify(reason)
                        clock[0] += 2
                        held.close()
                    return acquire_slot(project=kwargs['project'], on_wait=wait, poll_seconds=0)
                timer = SimpleNamespace(**vars(time))
                timer.monotonic = lambda: clock[0]
                with patch.object(worker, 'acquire_slot', side_effect=acquire) as queued, \
                        patch.object(worker, 'time', timer):
                    code, result = self.invoke(*extra)
                queued.assert_called_once()
                self.assertEqual(queued.call_args.kwargs['project'], self.cwd.resolve())
                self.assertEqual(code, 0)
                self.assertEqual(result['queued_seconds'], 2)
                self.assertIn('normal agent: capacity gate', self.stderr.getvalue())
                self.assertIn('waiting for a free slot', self.stderr.getvalue())

    def test_output_inside_working_directory_is_rejected(self):
        argv = ['run_worker', '--cd', str(self.cwd), '--brief', str(self.brief),
                '--output-dir', str(self.cwd / 'out')]
        with patch.object(sys, 'argv', argv), redirect_stdout(io.StringIO()), \
                patch('sys.stderr', io.StringIO()):
            self.assertEqual(worker.main(), 2)
        self.assertFalse((self.cwd / 'out').exists())
        self.assertFalse(self.record.exists())


    def test_unverified_cleanup_prevents_fast_fallback(self):
        outcome = {'returncode': 1, 'errors': ['fast tier refused'], 'worked': False,
                   'timed_out': False, 'cleanup_guaranteed': False}
        with patch.object(worker, 'run_worker', return_value=outcome) as run:
            code, result = self.invoke()
        run.assert_called_once()
        self.assertEqual(code, worker.UNAVAILABLE_RETURN_CODE)
        self.assertFalse(result['fast_fallback'])

    def test_keep_processes_changes_prompt_and_saved_result(self):
        code, result = self.invoke('--keep-processes')
        self.assertEqual(code, 0)
        self.assertTrue(result['keep_processes'])
        self.assertNotIn('Leftovers will be stopped automatically', self.recorded()['stdin'])
        self.assertIn('launcher will keep background processes', self.recorded()['stdin'])
        self.assertEqual(json.loads(Path(result['result_path']).read_text()), result)

    def test_non_object_events_produce_result_and_suppress_fallback(self):
        for event in ('[]', 'null', '42', '"text"'):
            with self.subTest(event=event), patch.dict(os.environ, {'FAKE_MODE': 'non_object_event', 'FAKE_EVENT': event}):
                code, result = self.invoke()
                self.assertEqual(code, 1)
                self.assertEqual(result['status'], 'failed')
                self.assertFalse(result['fast_fallback'])
                self.assertIsNone(worker.progress_line(json.loads(event)))
                self.assertIsNone(worker.event_error_text(json.loads(event)))
                self.assertTrue(worker.event_shows_work(json.loads(event)))
                self.assertEqual(json.loads(Path(result['result_path']).read_text()), result)
                self.assertEqual(len(self.attempts()), 1)
            self.history.unlink()





class StartGateTest(unittest.TestCase):
    module = worker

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
        slot = self.module.acquire_slot(**kwargs)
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
                acquired.append(self.module.acquire_slot(poll_seconds=0.01))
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
            self.module.acquire_slot()
        for name in ('slot-0.lock', 'start.lock'):
            with (self.directory / name).open('a') as probe:
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertEqual(list((self.directory / 'waiters').glob('*.wait')), [])


if __name__ == '__main__':
    unittest.main()
