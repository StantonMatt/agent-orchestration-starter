#!/usr/bin/env python3
"""Trust this repo's own Codex hooks in one Codex home, as Codex's /hooks does.

Codex silently skips a new or changed hook until its registration is trusted;
the Chrome tab check (stop:0:1) went unrun that way for days (found 2026-12-19).
This trusts only hooks from <home>/hooks.json, where install.sh merges
codex-hooks.json, whose command runs a script in ~/.claude/hooks/ (written as
an absolute path by the installer). Writes go
through Codex's app-server config writer. Prints hook keys, never hashes.
Usage: codex_hook_trust.py <codex home>
"""

import json
import os
import shlex
import signal
import subprocess
import sys


TEMPLATE = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'codex-hooks.json')


def ours(command):
    """A command install_hooks.py writes for a script codex-hooks.json registers."""
    with open(TEMPLATE) as file:
        names = {hook['command'].rpartition('/')[2] for entries in json.load(file)['hooks'].values()
                 for item in entries for hook in item['hooks']}
    name = command.rpartition('/')[2].rstrip("'")
    return name in names and command in (
        'python3 ~/.claude/hooks/' + name,
        'python3 ' + shlex.quote(os.path.join(os.path.expanduser('~'), '.claude/hooks', name)))


def timed_out(*_):
    raise TimeoutError('codex app-server did not answer within 60 s')


def main(home):
    signal.signal(signal.SIGALRM, timed_out)
    signal.alarm(60)
    proc = subprocess.Popen(['codex', 'app-server'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True, env=dict(os.environ, CODEX_HOME=home))

    def request(id_, method, params):
        proc.stdin.write(json.dumps({'id': id_, 'method': method, 'params': params}) + '\n')
        proc.stdin.flush()
        for line in proc.stdout:
            message = json.loads(line)
            if message.get('id') == id_:
                if 'error' in message:
                    raise RuntimeError(f"{method}: {message['error'].get('message')}")
                return message['result']
        raise RuntimeError(f'{method}: no response')

    try:
        request(1, 'initialize', {'clientInfo': {'name': 'codex-hook-trust', 'version': '1'}})
        proc.stdin.write(json.dumps({'method': 'initialized'}) + '\n')
        listing = request(2, 'hooks/list', {'cwds': ['/']})
        source = os.path.join(home, 'hooks.json')
        updates = {hook['key']: {'trusted_hash': hook['currentHash']}
                   for entry in listing['data'] for hook in entry.get('hooks', [])
                   if hook.get('sourcePath') == source and ours(hook.get('command', ''))
                   and hook.get('trustStatus') in ('untrusted', 'modified')}
        if updates:
            request(3, 'config/batchWrite', {
                'edits': [{'keyPath': 'hooks.state', 'value': updates, 'mergeStrategy': 'upsert'}],
                'reloadUserConfig': True})
        for key in sorted(updates):
            print(f'trusted {key}')
    finally:
        proc.terminate()


if __name__ == '__main__':
    try:
        main(os.path.abspath(sys.argv[1]))
    except Exception as error:
        print(f'warning: Codex hook trust failed in {sys.argv[1]}: {error}', file=sys.stderr)
