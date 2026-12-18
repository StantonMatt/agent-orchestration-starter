#!/usr/bin/env python3
"""Antigravity (Neon) Stop hook: don't end a turn while a started command still runs.

A T3 child that ends its turn at "waiting for the typecheck" completes with no
final report, and the follow-up run Antigravity starts when the command ends
can leave no assistant result either, so the parent has to resume it (2026-12-16).
Antigravity's Stop payload has fullyIdle false while background work runs;
"continue" keeps the agent in the turn. After MAX_CONTINUES it may stop, so a
server left running on purpose can't loop forever. Bad input fails open.
"""

import json
import sys

MAX_CONTINUES = 5
REASON = (
    'A command you started is still running, so ending the turn now leaves no final '
    'report. If it is a check, test or build, wait for it with command_status and '
    'then finish with your report. Stop a server or watcher you no longer need; if '
    'you keep one running on purpose, give its port in your report.'
)


def decide(event):
    if (event.get('terminationReason') == 'NO_TOOL_CALL' and event.get('fullyIdle') is False
            and event.get('executionNum', 0) < MAX_CONTINUES):
        return {'decision': 'continue', 'reason': REASON}
    return {}


if __name__ == '__main__':
    print(json.dumps(decide(json.load(sys.stdin))))
