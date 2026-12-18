"""Executor call guard regressions use synthetic events, never Executor."""

import json
from pathlib import Path
import subprocess
import sys
import unittest


HOOK = Path(__file__).resolve().parents[1] / 'executor_call_guard.py'
# The call from the ALF / SAG emails thread that left a duplicate draft.
REAL_CODE = ('return await tools.gmail.api.users.gmailUsersDraftsDelete('
             '{ accountId: acct, userId: "me", id: "r8604540650650362500" });')


def run_hook(tool, tool_input):
    result = subprocess.run(
        [sys.executable, '-B', str(HOOK)], text=True, capture_output=True, timeout=5,
        input=json.dumps({'hook_event_name': 'PreToolUse', 'tool_name': tool,
                          'tool_input': tool_input}))
    assert (result.returncode, result.stderr) == (0, ''), result
    return json.loads(result.stdout)['hookSpecificOutput'] if result.stdout else None


class ExecutorCallGuardTest(unittest.TestCase):
    def test_cases(self):
        cases = [
            ('mcp__executor__execute', {'code': REAL_CODE}, True),
            ('mcp__executor__call', {'calls': [{'path': 'tools.gmail.api.users.gmailUsersDraftsDelete',
                                                'input': {'id': 'r1'}}]}, True),
            ('mcp__executor__execute', {'code': 'return await tools.gmail.deleteDraft('
                                                '{ account: "a@b.c", draftId: "r1" });'}, False),
            ('mcp__executor__execute', {'code': 'return await tools.gmail.api.users.'
                                                'gmailUsersDraftsGet({ id: "r1" });'}, False),
            ('Bash', {'command': 'grep gmailUsersDraftsDelete SKILL.md'}, False),
        ]
        for tool, tool_input, deny in cases:
            with self.subTest(tool=tool, tool_input=tool_input):
                output = run_hook(tool, tool_input)
                self.assertEqual(output is not None, deny)
                if deny:
                    self.assertEqual(output['permissionDecision'], 'deny')
                    self.assertIn('tools.gmail.deleteDraft', output['permissionDecisionReason'])


if __name__ == '__main__':
    unittest.main()
