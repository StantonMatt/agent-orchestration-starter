"""Codex Stop payload/rollout regressions, with anonymised runtime shapes."""

import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


HOOK = Path(__file__).resolve().parents[1] / 'chrome_tab_cleanup_check.py'
spec = importlib.util.spec_from_file_location('chrome_tab_cleanup_check', HOOK)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)
SESSION = '00000000-1111-7222-8333-444444444444'
TURN = 'turn-current'


def event(kind, payload):
    return dict(timestamp='2026-11-26T12:09:32Z', ordinal=1, type=kind, payload=payload)


def start(turn=TURN):
    return event('event_msg', dict(type='task_started', turn_id=turn, root_turn_id=turn,
                                  turn_attribution={}, started_at='2026-11-26T12:09:32Z'))


def node(code, nested=False):
    if nested:
        return event('response_item', dict(type='custom_tool_call', name='exec', call_id='call-1',
                     input='const r = await tools.mcp__node_repl__js({code: ' + json.dumps(code) + '}); text(r);'))
    return event('response_item', dict(type='function_call', name='mcp__node_repl__js',
                 call_id='call-1', arguments=json.dumps(dict(code=code))))


class ChromeTabCleanupTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.path = self.home / 'transcript.jsonl'
        self.payload = dict(session_id=SESSION, turn_id=TURN, cwd='/work/tree',
                            hook_event_name='Stop', stop_hook_active=False,
                            permission_mode='default', model='test-model',
                            transcript_path=str(self.path), last_assistant_message='Done.')

    def write(self, rows):
        self.path.write_text(''.join(json.dumps(row) + '\n' for row in rows))

    def run_hook(self, payload=None):
        result = subprocess.run([sys.executable, '-B', str(HOOK)],
                                input=json.dumps(self.payload if payload is None else payload),
                                text=True, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        return json.loads(result.stdout) if result.stdout else None

    def test_blocks_real_failure_pattern_in_direct_and_nested_node_calls(self):
        for nested in (False, True):
            for code in ('var chrome = await startAgentChrome({sessionName: "Test"});',
                         'var agent = await setupBrowserRuntime();',
                         'var blank = await browser.tabs.new();'):
                with self.subTest(nested=nested, code=code):
                    self.write([start(), event('turn_context', dict(turn_id=TURN)), node(code, nested)])
                    result = self.run_hook()
                    self.assertEqual(result['decision'], 'block')
                    self.assertIn('await finishAgentChrome({ keep: [blockedTab] })', result['reason'])

    def test_later_cleanup_passes_including_kept_blocker(self):
        for code in ('await finishAgentChrome();', 'await finishAgentChrome({ keep: [blockedTab] });'):
            self.write([start(), node('await startAgentChrome({});'), node(code, nested=True)])
            self.assertIsNone(self.run_hook())

    def test_new_chrome_work_after_cleanup_blocks(self):
        self.write([start(), node('await finishAgentChrome(); var tab = await browser.tabs.new();')])
        self.assertEqual(self.run_hook()['decision'], 'block')

    def test_explicit_tab_opener_after_cleanup_requires_another_finish(self):
        self.write([start(), node('await finishAgentChrome();'), node('var extra = await openAgentTab("https://example.com");')])
        self.assertEqual(self.run_hook()['decision'], 'block')

    def test_S4_saved_tab_followup_requires_cleanup_without_startup(self):
        for code in ('await clickWithDialog(tab, () => locator.click());',
                     'await tab.goto("https://example.com");',
                     'await tab.playwright.domSnapshot();',
                     'await blockedTab.markHandoff();',
                     'await tab.getJsDialog();',
                     'await browser.tabs.list();',
                     'await openAgentTab("https://example.com");'):
            with self.subTest(code=code):
                self.write([start('old-turn'), node('await startAgentChrome({});'), start(), node(code)])
                self.assertEqual(self.run_hook(), dict(decision='block', reason=check.REASON))
                self.write([start(), node(code), node('await finishAgentChrome();')])
                self.assertIsNone(self.run_hook())

    def test_names_merely_containing_tab_or_browser_do_not_count(self):
        for code in ('table.map(String);', 'stable.value;', 'const rows = tables.flat();',
                     'browserslist.data;', 'portable.x;'):
            with self.subTest(code=code):
                self.write([start(), node(code)])
                self.assertIsNone(self.run_hook())
        for code in ('await extraTab.close();', 'await tab2.goto("https://example.com");',
                     'await agent.browsers.list();', 'await tab?.reload();'):
            with self.subTest(code=code):
                self.write([start(), node(code)])
                self.assertEqual(self.run_hook()['decision'], 'block')

    def test_call_order_within_one_cell(self):
        self.write([start(), node('await setupBrowserRuntime(); await finishAgentChrome();')])
        self.assertIsNone(self.run_hook())

    def test_only_current_turn_counts(self):
        self.write([start('old-turn'), node('await startAgentChrome({});'), start(), node('say("hello");')])
        self.assertIsNone(self.run_hook())
        self.write([start('old-turn'), node('await finishAgentChrome();'), start(), node('await browser.tabs.new();')])
        self.assertEqual(self.run_hook()['decision'], 'block')

    def test_mismatched_or_absent_turn_fails_open(self):
        for rows in ([start('another-turn'), node('await startAgentChrome({});')],
                     [node('await startAgentChrome({});')],
                     [start(), event('turn_context', dict(turn_id='another-turn')), node('await browser.tabs.new();')]):
            self.write(rows)
            self.assertIsNone(self.run_hook())

    def test_text_comments_imports_and_outputs_do_not_count(self):
        self.write([start(), node('var { startAgentChrome, finishAgentChrome } = await import("helper");\n'
                                '// startAgentChrome();\n/* browser.tabs.new(); */\n'
                                'say("setupBrowserRuntime()");'),
                    event('response_item', dict(type='function_call_output', output='startAgentChrome()')),
                    event('response_item', dict(type='message', role='assistant', content=[dict(type='output_text', text='startAgentChrome()')]))])
        self.assertIsNone(self.run_hook())

    def test_finish_in_comment_or_string_does_not_clear_work(self):
        self.write([start(), node('await browser.tabs.new(); say("finishAgentChrome()"); // finishAgentChrome()')])
        self.assertEqual(self.run_hook()['decision'], 'block')

    def test_shell_or_other_tool_with_same_text_does_not_count(self):
        self.write([start(), event('response_item', dict(type='custom_tool_call', name='exec',
                    input='text(await tools.exec_command({cmd: "rg startAgentChrome()"}));'))])
        self.assertIsNone(self.run_hook())

    def test_nested_calls_support_literal_styles_and_leading_tool_fields(self):
        for code in ("'await browser.tabs.new();'", '`await browser.tabs.new();`',
                     '"await browser.tabs.new();"'):
            with self.subTest(code=code):
                call = event('response_item', dict(type='custom_tool_call', name='exec',
                             input='await tools.mcp__node_repl__js({ title: "Chrome", timeout_ms: 30000, code: ' + code + ' });'))
                self.write([start(), call])
                self.assertEqual(self.run_hook()['decision'], 'block')

    def test_nested_tool_name_in_shell_string_or_comment_is_ignored(self):
        source = 'await tools.mcp__node_repl__js({code: "await browser.tabs.new();"});'
        for code in ('// ' + source, '/* ' + source + ' */',
                     'await tools.exec_command({ cmd: ' + json.dumps(source) + ' });'):
            self.write([start(), event('response_item', dict(type='custom_tool_call', name='exec', input=code))])
            self.assertIsNone(self.run_hook())

    def test_stop_hook_active_is_silent_without_reading_rollout(self):
        self.payload['stop_hook_active'] = True
        with patch.object(check, 'transcript_path', side_effect=AssertionError('must not read')):
            with patch('sys.stdin', io.StringIO(json.dumps(self.payload))), patch('sys.stdout', new_callable=io.StringIO) as output:
                check.main()
        self.assertEqual(output.getvalue(), '')
        self.assertIsNone(self.run_hook())

    def test_null_transcript_path_finds_codex_and_t3_rollout_by_session(self):
        self.payload['transcript_path'] = None
        for root in (self.home / '.codex', self.home / '.t3' / 'codex-home'):
            with self.subTest(root=root):
                path = root / 'sessions/2026/11/26' / ('rollout-2026-11-26T12-09-32-' + SESSION + '.jsonl')
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps(start()) + '\n' + json.dumps(node('await browser.tabs.new();')) + '\n')
                with patch.object(Path, 'home', return_value=self.home), patch.dict('os.environ', {}, clear=True):
                    self.assertEqual(check.transcript_path(self.payload), path)
                    self.assertTrue(check.needs_cleanup(check.current_turn_calls(path, TURN)))
                path.unlink()

    def test_codex_home_override_and_nonmatching_session(self):
        self.payload['transcript_path'] = None
        root = self.home / 'runtime-home'
        path = root / 'sessions/2026/11/26' / ('rollout-' + SESSION + '.jsonl')
        path.parent.mkdir(parents=True)
        path.write_text('')
        with patch.object(Path, 'home', return_value=self.home), patch.dict('os.environ', {'CODEX_HOME': str(root)}):
            self.assertEqual(check.transcript_path(self.payload), path)
            self.payload['session_id'] = '../not-a-session'
            self.assertIsNone(check.transcript_path(self.payload))

    def test_malformed_missing_and_partial_transcripts_fail_open(self):
        self.assertIsNone(self.run_hook())
        for text in ('{broken', json.dumps(start()) + '\n{partial'):
            self.path.write_text(text)
            self.assertIsNone(self.run_hook())
        self.write([start(), node('await browser.tabs.new();')])
        self.assertIsNone(self.run_hook({}))
        self.assertIsNone(self.run_hook(dict(self.payload, turn_id=None)))

    def test_large_previous_turn_is_not_read(self):
        self.path.write_text('{invalid-old-row\n' + 'x' * 70000 + '\n' + json.dumps(start()) + '\n' + json.dumps(node('await browser.tabs.new();')) + '\n')
        self.assertEqual(self.run_hook()['decision'], 'block')

    def test_bounded_tail_without_start_fails_open(self):
        self.write([start(), node('await browser.tabs.new();')])
        with patch.object(check, 'MAX_TAIL_BYTES', 50):
            self.assertEqual(check.current_turn_calls(self.path, TURN), [])

    def test_codex_registration(self):
        config = json.loads((HOOK.parent / 'codex-hooks.json').read_text())
        self.assertIn(dict(type='command', command='python3 ~/.claude/hooks/chrome_tab_cleanup_check.py', timeout=5),
                      config['hooks']['Stop'][0]['hooks'])



if __name__ == '__main__':
    unittest.main()
