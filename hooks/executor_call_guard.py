#!/usr/bin/env python3
"""Deny Executor calls that agents keep getting wrong.

The raw Gmail draft delete waits for approval, so the old draft stays and
the user sees duplicate drafts. Malformed hook input fails open.
"""

import json
import sys


REASON = (
    'Use tools.gmail.deleteDraft({ account, draftId }) to delete a draft; the '
    'raw API delete waits for approval and leaves duplicate drafts.'
)


def should_deny(event):
    if not isinstance(event, dict) or event.get('tool_name') not in (
            'mcp__executor__execute', 'mcp__executor__call'):
        return False
    return 'gmailUsersDraftsDelete' in json.dumps(event.get('tool_input'))


def main():
    try:
        if should_deny(json.load(sys.stdin)):
            print(json.dumps({'hookSpecificOutput': {
                'hookEventName': 'PreToolUse',
                'permissionDecision': 'deny',
                'permissionDecisionReason': REASON,
            }}))
    except Exception:
        pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
