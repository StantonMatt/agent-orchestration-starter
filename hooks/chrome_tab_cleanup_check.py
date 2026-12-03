#!/usr/bin/env python3
"""One fail-open Codex Stop nudge when Chrome work has no final cleanup call.

When the current turn's node_repl code used the Chrome helpers or plugin APIs
and no later finishAgentChrome() call followed, block the stop once and ask
the agent to close its own tabs. Any parsing or IO problem lets the stop pass.
"""

import json
import os
from pathlib import Path
import re
import sys


REASON = (
    'This turn ran Chrome code without a later finishAgentChrome() call. '
    'Before ending, call await finishAgentChrome(); on an unresolved blocker, '
    'call await finishAgentChrome({ keep: [blockedTab] }), keeping only that '
    'blocked tab. Never keep a finished result or a page for reference. '
    'Report cleanup failures and any blocked tab ID, title, group and URL.'
)
MAX_TAIL_BYTES = 4 * 1024 * 1024
JS_STRING = r'"(?:\\.|[^"\\])*"|\x27(?:\\.|[^\x27\\])*\x27|`(?:\\.|[^`\\])*`'
COMMENTS_OR_STRINGS = re.compile(r'//[^\n]*|/\*[\s\S]*?\*/|' + JS_STRING)
NODE_CALL = re.compile(r'\btools\.\w*node_repl(?:__|\.)js\s*\(\s*\{')
CODE_FIELD = re.compile(r'(?:\bcode|"code"|\x27code\x27)\s*:\s*(' + JS_STRING + ')')
LEADING_FIELDS = re.compile(r'\s*(?:(?:title|timeout_ms|"title"|"timeout_ms")\s*:\s*(?:' + JS_STRING + r'|\d+)\s*,\s*)*')
CHROME_CALL = re.compile(r'\b(?:startAgentChrome|registerAgentChrome|openAgentTab|clickWithDialog|clickLikeAPerson|setupBrowserRuntime|finishAgentChrome)\s*\(|\b(?:tab|tabs|browser|[a-z]\w*(?:Tab|Browser)|tab\d+)\s*(?:\?\.|\.)|\bagent\s*\??\.\s*browsers\b')


def transcript_path(payload):
    path = payload.get('transcript_path')
    if isinstance(path, str) and path:
        return Path(path)
    session = payload.get('session_id', '')
    if not isinstance(session, str) or not re.fullmatch(r'[a-fA-F0-9-]{36}', session):
        return None
    # Some runtimes send no transcript_path; Codex keeps rollouts under its home.
    roots = [Path.home() / '.codex']
    if os.environ.get('CODEX_HOME'):
        roots.insert(0, Path(os.environ['CODEX_HOME']))
    for root in dict.fromkeys(roots):
        # Match only this session's filename; never read another session.
        found = list((root / 'sessions').glob('*/*/*/*' + session + '.jsonl'))
        if len(found) == 1:
            return found[0]
    return None


def reverse_rows(path):
    """Read a bounded tail backwards, stopping at the current turn's start."""
    with path.open('rb') as transcript:
        position = transcript.seek(0, 2)
        remaining = MAX_TAIL_BYTES
        fragment = b''
        while position and remaining:
            size = min(position, remaining, 65536)
            position -= size
            remaining -= size
            transcript.seek(position)
            parts = (transcript.read(size) + fragment).split(b'\n')
            fragment = parts.pop(0)
            for line in reversed(parts):
                if line.strip():
                    yield json.loads(line)
        if position == 0 and fragment.strip():
            yield json.loads(fragment)


def current_turn_calls(path, turn_id):
    calls = []
    for row in reverse_rows(path):
        payload = row.get('payload', {})
        if row.get('type') == 'event_msg' and payload.get('type') == 'task_started':
            return list(reversed(calls)) if payload.get('turn_id') == turn_id else []
        if row.get('type') == 'turn_context' and payload.get('turn_id') != turn_id:
            return []
        if row.get('type') == 'response_item' and payload.get('type') in ('function_call', 'custom_tool_call'):
            calls.append(payload)
    # An oversized/truncated tail cannot establish the turn boundary.
    return []


def node_code(call):
    name = call.get('name', '')
    if re.search(r'(?:^|__|\.)node_repl(?:__|\.)js$', name):
        args = json.loads(call.get('arguments', '{}'))
        code = args.get('code')
        if isinstance(code, str):
            yield code
    elif name in ('exec', 'functions.exec'):
        source = call.get('input', '')
        # functions.exec wraps MCP calls in JavaScript. Only literal code
        # arguments to node_repl.js count, never shell commands or tool output.
        visible = COMMENTS_OR_STRINGS.sub(lambda match: ' ' * len(match.group()), source)
        for match in NODE_CALL.finditer(visible):
            before = LEADING_FIELDS.match(source, match.end())
            field = CODE_FIELD.match(source, before.end())
            if field:
                code = decode_js_string(field.group(1))
                if code is not None:
                    yield code


def decode_js_string(literal):
    if literal.startswith('"'):
        return json.loads(literal)
    if literal.startswith('`') and '${' in literal:
        return None  # Dynamic code cannot be established without executing it.
    escapes = {'n': '\n', 'r': '\r', 't': '\t', 'b': '\b', 'f': '\f', 'v': '\v', '0': '\0', '\n': ''}

    def unescape(match):
        value = match.group(1)
        if value.startswith(('u', 'x')) and len(value) > 1:
            return chr(int(value[1:], 16))
        return escapes.get(value, value)

    return re.sub(r'\\(u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|[\s\S])', unescape, literal[1:-1])


def needs_cleanup(calls):
    dirty = False
    for call in calls:
        for code in node_code(call):
            code = COMMENTS_OR_STRINGS.sub(' ', code)
            for match in CHROME_CALL.finditer(code):
                dirty = not match.group().startswith('finishAgentChrome')
    return dirty


def main():
    try:
        payload = json.load(sys.stdin)
        if payload.get('stop_hook_active') or not payload.get('turn_id'):
            return
        path = transcript_path(payload)
        if path and needs_cleanup(current_turn_calls(path, payload['turn_id'])):
            print(json.dumps({'decision': 'block', 'reason': REASON}))
    except Exception:
        # Missing rollouts, partial writes and unknown formats must fail open.
        pass


if __name__ == '__main__':
    main()
