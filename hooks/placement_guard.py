#!/usr/bin/env python3
"""Send T3 helpers to a dedicated host while it has room, before this machine.

The compute-pool rule alone is easy to overlook. With no dedicated host in
config/compute-pool.json every call passes, and so does any error.
"""
import json
from pathlib import Path
import re
import socket
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'skills/delegate-work/scripts'))
import compute_pool as pool  # noqa: E402

# Terra drives this machine's Chrome, and Neon may not be set up on the dedicated host.
STAYS = re.compile(r'^\W*stays here:[ \t*]*[^\s*]|@Chrome\b', re.I | re.M)
REASON = (
    '{label} has room ({ram:.0f} GiB RAM free, load {load:.0%}, cap {cap} helpers), and is '
    'filled before this machine. Resend with its target.environmentId and target.projectId, following '
    '"Compute pool" in ~/.claude/skills/delegate-work/references/t3-code.md. If this task can\'t run '
    'there, or its cap is used up, resend it with a line "Stays here: <reason>" in the brief.'
)


def host_with_room(config):
    for host in config['hosts']:
        if (host['role'] != 'dedicated' or not host['enabled']
                or pool.matches_local(host, socket.gethostname())):
            continue
        result = pool.assess(pool.probe(host['ssh']), host, config['roles'])
        if result['eligible_for_new_work']:
            return dict(result, env_label=host['env_label'])


def reason(event):
    inputs = event['tool_input']
    target = inputs.get('target') or {}
    if (event['tool_name'] != 'mcp__t3-code__delegate_task' or target.get('environmentId')
            or target.get('providerInstanceId') == 'antigravity' or STAYS.search(inputs['task'])):
        return None
    host = host_with_room(pool.load_config(pool.CONFIG_PATH))
    return host and REASON.format(label=host['env_label'], ram=host['available_memory_gib'],
                                  load=host['load_per_core'], cap=host['task_cap'])


def main():
    try:
        message = reason(json.load(sys.stdin))
        if message:
            print(json.dumps({'hookSpecificOutput': {
                'hookEventName': 'PreToolUse',
                'permissionDecision': 'deny',
                'permissionDecisionReason': message,
            }}))
    except Exception:
        pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
