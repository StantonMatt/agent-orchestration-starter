"""Antigravity Stop hook: keep a Neon turn going while a started command runs."""

import json
from pathlib import Path
import subprocess
import sys
import unittest

HOOK = Path(__file__).resolve().parents[1] / 'antigravity_idle_stop.py'


def run(event):
    out = subprocess.run([sys.executable, str(HOOK)], input=event, capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


class IdleStopTest(unittest.TestCase):
    def test_decisions(self):
        busy = dict(terminationReason='NO_TOOL_CALL', fullyIdle=False, executionNum=0)
        for event, keeps_going in [
            (busy, True),
            (dict(busy, executionNum=4), True),
            (dict(busy, executionNum=5), False),
            (dict(busy, fullyIdle=True), False),
            (dict(busy, terminationReason='USER_CANCELED'), False),
            (dict(busy, terminationReason='ERROR'), False),
            ({}, False),
        ]:
            with self.subTest(event=event):
                result = run(json.dumps(event))
                self.assertEqual(result.get('decision') == 'continue', keeps_going)
                if keeps_going:
                    self.assertIn('command_status', result['reason'])


if __name__ == '__main__':
    unittest.main()
