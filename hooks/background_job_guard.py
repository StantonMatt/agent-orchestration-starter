#!/usr/bin/env python3
"""Claude Code PreToolUse guard: long agent jobs must use run_in_background.

Review passes, worker launches, CI waits and `heavy` jobs started with a shell
`&`, `nohup`, `setsid` or `disown` are invisible to the harness: nothing wakes
the session when they finish and they outlive the turn as orphans. Starting
them with the Bash tool's run_in_background keeps them tracked. It also blocks a
top-level fixed `sleep` of 30 seconds or more, which only wastes time, and a
`pkill -f` whose pattern matches the command itself, which kills the calling
shell instead of the target, a `pkill` or `killall` that would also stop processes
another thread or service started, and `osascript` or `sfltool dumpbtm` over ssh,
which open a permission or password dialog on the Mac.

Inspects command text without running it. Job mentions count conservatively,
except in plain read/search commands and heredoc bodies. Parse failures fall
back to scanning the raw command for a job and a detachment marker.
"""

import json
import os
import re
import shlex
import subprocess
import sys


JOB = re.compile(
    r'run_review_pass\.py|focused-review\.sh|run_worker\.py|run_chrome\.py|'
    r'ci-wait\.sh|(?<![\w.-])heavy(?![\w.-])'
)
DETACHER = re.compile(r'(?:^|[\s(])(?:\S*/)?(?:nohup|setsid)(?=\s|$)')
RAW_BACKGROUND = re.compile(r'(?<!&)&(?!&)|\b(?:nohup|setsid|disown)\b')
READ_TOOLS = {'echo', 'printf', 'rg', 'grep', 'cat', 'head', 'tail', 'less',
              'ls', 'wc'}
SIMPLE = re.compile(r'&&|\|\||[|();\n]')
QUOTED = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"")
HEREDOC = re.compile(r"(?<!<)<<(?!<)(-?)\s*(['\"]?)(\w+)\2")
REASON = (
    'Blocked: this starts a review, worker, CI wait or heavy job detached from the '
    'harness (&, nohup, setsid or disown). Run it as its own Bash call with '
    'run_in_background: true so its completion wakes the session.'
)
SLEEP = re.compile(r'\s*sleep((?:\s+(?:\d+\.?\d*|\.\d+)[smhd]?)+)\s*')
UNITS = {'s': 1, 'm': 60, 'h': 3600, 'd': 86400}
SLEEP_REASON = (
    'Blocked: a fixed sleep of 30 seconds or more wastes time. Run the thing you are '
    'waiting for as its own Bash call with run_in_background: true so its completion '
    'wakes the session, or use an event wait (watch_pull_request or a Monitor '
    'until-loop), instead of sleeping first.'
)


def unquote_except_delimiters(line):
    """Blank quoted text, except a quoted heredoc delimiter such as <<'EOF'."""
    return QUOTED.sub(
        lambda m: m.group(0) if re.search(r'<<-?\s*$', line[:m.start()]) else ' ' * len(m.group(0)),
        line,
    )


def drop_heredoc_bodies(command):
    """Keep every heredoc header line (it is shell syntax); drop only the bodies."""
    lines, out, pending = command.split('\n'), [], []
    for line in lines:
        if pending:
            dash, word = pending[0]
            if (line.lstrip('\t') if dash else line) == word:
                pending.pop(0)
            continue
        out.append(line)
        # Strip header comments without looking at quotes in the body. A body
        # may contain unmatched shell quotes, since it is data rather than syntax.
        header, quoted = shell_syntax(line)
        header = restore_quotes(header, quoted)
        pending = [(m.group(1) == '-', m.group(3)) for m in HEREDOC.finditer(unquote_except_delimiters(header))]
    if pending:
        raise ValueError('Unterminated heredoc')
    return '\n'.join(out)


def shell_syntax(command):
    """Protect quoted/escaped words from syntax splitting and strip shell comments."""
    quoted, out, i = {}, [], 0
    prefix = '__guard_quote_'
    while prefix in command:
        prefix += '_'
    word_started = False
    while i < len(command):
        char = command[i]
        if char == '#' and not word_started:
            end = command.find('\n', i)
            i = len(command) if end == -1 else end
            continue
        if char in "'\"\\":
            if char == "'" and i > 0 and command[i - 1] == '$':
                raise ValueError('ANSI-C quoting requires the raw-text fallback')
            start = i
            if char == '\\':
                i += 2
                if command[start + 1:i] == '\n':
                    continue
            else:
                i += 1
                while i < len(command):
                    if command[i] == char:
                        i += 1
                        break
                    if char == '"' and command[i] == '\\':
                        i += 1
                    i += 1
            key = f'{prefix}{len(quoted)}__'
            quoted[key] = command[start:i]
            out.append(key)
            word_started = True
            continue
        out.append(char)
        word_started = not (char.isspace() or char in ';&|()<>')
        i += 1
    return ''.join(out), quoted


def restore_quotes(text, quoted):
    for key, value in quoted.items():
        text = text.replace(key, value)
    return text


def normalized_scan(command, strip_comments=True):
    """Remove shell quoting/escapes for matching, stripping only real comments.

    This also works on incomplete quotes and ANSI-C quotes in the fallback.
    It is a conservative text scan, not shell evaluation.
    """
    out, quote, ansi, word_started, i = [], None, False, False, 0
    while i < len(command):
        char = command[i]
        if strip_comments and char == '#' and quote is None and not word_started:
            end = command.find('\n', i)
            i = len(command) if end == -1 else end
            continue
        if char == '\\' and (quote != "'" or ansi):
            i += 1
            if i < len(command) and command[i] != '\n':
                out.append(command[i])
                word_started = True
            i += 1
            continue
        if char in "'\"":
            if quote is None:
                quote = char
                ansi = char == "'" and i > 0 and command[i - 1] == '$'
            elif quote == char:
                quote = None
            word_started = True
        else:
            out.append(char)
            if quote is None:
                word_started = not (char.isspace() or char in ';&|()<>')
        i += 1
    if quote is not None and strip_comments:
        # An incomplete quote makes comment boundaries uncertain. Preserve all
        # potential detachment markers in the conservative fallback scan.
        return normalized_scan(command, strip_comments=False)
    return ''.join(out).replace('\\', '')


def has_shell_expansion(command):
    """Recognize substitutions only where shell quoting permits expansion."""
    quote, i = None, 0
    while i < len(command):
        char = command[i]
        if quote == "'":
            if char == "'":
                quote = None
        elif char == '\\':
            if quote is None or command[i + 1:i + 2] in ('$', '`', '"', '\\', '\n'):
                i += 1
        elif char == quote:
            quote = None
        elif char in "'\"" and quote is None:
            quote = char
        elif char == '`' or command[i:i + 2] == '$(':
            return True
        elif quote is None and command[i:i + 2] in ('<(', '>('):
            return True
        i += 1
    return False


def is_read_command(simple, quoted):
    words = shlex.split(restore_quotes(simple, quoted))
    while words and re.match(r'^[A-Za-z_][A-Za-z_0-9]*=', words[0]):
        words.pop(0)
    return bool(words) and (words[0] in READ_TOOLS or
                            (words[0] == 'git' and words[1:2] in
                             (['grep'], ['log'], ['show'])))


def command_jobs(text, quoted):
    """Yield detacher status for broad job mentions outside plain read commands."""
    restored = restore_quotes(text, quoted)
    # Read tools can still run jobs through expansion or pass their arguments to
    # an executing pipeline stage. In those segments, no read exemption applies.
    read_exemption = not (has_shell_expansion(restored) or
                          re.search(r'-(?:exec(?:dir)?|ok(?:dir)?)(?=\s|$)',
                                    normalized_scan(restored)))
    if any(not is_read_command(stage, quoted) for stage in re.split(r'(?<!\|)\|(?!\|)', text)[1:]):
        read_exemption = False
    for simple in SIMPLE.split(text):
        if read_exemption and is_read_command(simple, quoted):
            continue
        simple = normalized_scan(restore_quotes(simple, quoted))
        job = JOB.search(simple)
        if job:
            yield bool(DETACHER.search(simple[:job.start() + 1]))


def lists(command):
    """Split into command lists ended by ; newline (foreground) or & (background).

    A trailing `&` backgrounds its whole pipeline / && || chain, never a command in
    an earlier list; inside ( ) it ends only the group's own list. A newline right
    after && || | continues the list.
    """
    stack, completed, i, text = [[]], [[]], 0, command
    while i < len(text):
        current = stack[-1]
        if text[i:i + 2] in ('&&', '||'):
            current.append(text[i:i + 2])
            i += 2
            continue
        char = text[i]
        if char == '(':
            stack.append([])
            completed.append([])
        elif char == ')' and len(stack) > 1:
            inner = ''.join(completed.pop() + stack.pop())
            stack[-1].append('(' + inner + ')')
        elif char == '&' and (i == 0 or text[i - 1] not in '<>') and text[i + 1:i + 2] != '>':
            yield ''.join(current), True
            completed[-1].extend(current + [';'])
            stack[-1] = []
        elif char == '\n' and re.search(r'(?:&&|\|\||\|)\s*$', ''.join(current)):
            current.append(' ')
        elif char in ';\n':
            yield ''.join(current), False
            completed[-1].extend(current + [';'])
            stack[-1] = []
        else:
            current.append(char)
        i += 1
    while len(stack) > 1:
        inner = ''.join(completed.pop() + stack.pop())
        stack[-1].append('(' + inner)
    yield ''.join(stack[-1]), False


def should_deny(event):
    if event.get('tool_name') != 'Bash':
        return False
    command = (event.get('tool_input') or {}).get('command')
    if not isinstance(command, str):
        return False
    try:
        return parsed_should_deny(command)
    except Exception:
        # Shell syntax is intentionally approximate. Unsupported syntax or an
        # internal parser error must never let a detached job fail open.
        # Heredoc bodies are data and may contain unmatched quotes. The raw
        # fallback cannot reconstruct their quote context safely enough to
        # remove comments without potentially hiding a later background job.
        scan = normalized_scan(command, strip_comments='<<' not in command)
        return bool(JOB.search(scan) and RAW_BACKGROUND.search(scan))


def parsed_should_deny(command):
    plain, quoted = shell_syntax(drop_heredoc_bodies(command))
    parts = list(lists(plain))
    for index, (text, backgrounded) in enumerate(parts):
        jobs = list(command_jobs(text, quoted))
        if not jobs:
            continue
        if backgrounded or any(jobs):
            return True
        # `job ...; disown`: disown right after the job's list.
        following = parts[index + 1][0] if index + 1 < len(parts) else ''
        if re.match(r'\s*disown\b', normalized_scan(restore_quotes(following, quoted))):
            return True
    return False


def long_sleep(event):
    """A top-level `sleep N` of 30s or more, alone or in a ; && || newline list.

    Sleeps in loop/if bodies, groups, pipelines, quotes, heredocs and comments
    pass. Unparseable commands pass: a false block costs more than a missed sleep.
    """
    command = (event.get('tool_input') or {}).get('command')
    if event.get('tool_name') != 'Bash' or not isinstance(command, str):
        return False
    try:
        plain, _ = shell_syntax(drop_heredoc_bodies(command))
    except Exception:
        return False
    if re.search(r'\bcase\b', plain):  # case patterns' `)` would skew depth
        return False
    depth = 0
    for segment in re.split(r'&&|\|\||[;\n]', re.sub(r'\|\s*\n', '| ', plain)):
        words = segment.split()
        while words and words[0] in ('do', 'then', 'else', 'elif', 'done', 'fi'):
            word = words.pop(0)
            depth += (word in ('do', 'then')) - (word in ('done', 'fi', 'elif'))
        match = SLEEP.fullmatch(' '.join(words))
        if depth == 0 and match and sum(
                float(arg.rstrip('smhd')) * UNITS.get(arg[-1], 1)
                for arg in match.group(1).split()) >= 30:
            return True
        depth += (segment.count('(') + words.count('{')
                  - segment.count(')') - words.count('}'))
    return False


SELF_KILL_REASON = (
    'Blocked: `pkill -f`, or `pgrep -f` feeding kill, also matches this Bash call\'s own '
    'shell, whose command line contains the pattern. It kills the shell and the target '
    'keeps running. Use a pattern that can\'t match itself, such as '
    '`pkill -f \'[r]un_proof.py\'`, or find the PID with `pgrep -af \'[r]un_proof.py\'` '
    'and run `kill <pid>`.'
)
PREFIX = re.compile(r'do|then|else|\{|sudo|env|nice|timeout|xargs|exec|-.*|\d+[smhd]?|[A-Za-z_]\w*=.*')
REDIRECT = re.compile(r'(?:(?:(?<=\s)|^)\d+)?(?:&>>?|>&|>>?|<)\s*\S+')

MAC_PROMPT = re.compile(
    r'(?:^|[;&|(\n])\s*(?:timeout\s+\S+\s+|\w+=\S*\s+)*ssh\s[\s\S]*?(?<![\w.-])'
    r'(?:osascript[\s\'",]+(?:-|<|\S+\.(?:scpt|applescript)\b)|sfltool[\s\'",]+dumpbtm)')
SEARCH = re.compile(r'\b(?:grep|rg)\s[^;&|\n]*')
MAC_PROMPT_REASON = (
    'Blocked: osascript and `sfltool dumpbtm` open a permission or password dialog on the '
    'Mac that only the user can answer. Use a command that needs no permission, such as '
    '`lsappinfo front`, `pgrep -x` or `launchctl print`. If the user is at the Mac and '
    'agreed to the dialog, put MAC_PROMPT_OK=1 in front of the command.'
)


def mac_prompt(event):
    command = (event.get('tool_input') or {}).get('command')
    return (event.get('tool_name') == 'Bash' and isinstance(command, str)
            and 'MAC_PROMPT_OK=1' not in command and bool(MAC_PROMPT.search(SEARCH.sub('', command))))


def process_commands(event):
    """(tool, args, feeds_kill) for each pkill, killall and pgrep; unparseable commands pass."""
    command = (event.get('tool_input') or {}).get('command')
    if event.get('tool_name') != 'Bash' or not isinstance(command, str):
        return
    try:
        # "$(pgrep …)" runs its command like $(pgrep …), so drop the outer quotes.
        plain, quoted = shell_syntax(re.sub(r'"(\$\((?:pkill|killall|pgrep)\b[^()]*\))"', r'\1',
                                            drop_heredoc_bodies(command)))
    except Exception:
        return
    parts = ['', '', *re.split(r'(&&|\|\||\|&?|;|(?<![<>])&(?![>&])|[()\n])', plain), '', '']
    for index in range(2, len(parts) - 2, 2):
        segment, before, after = parts[index], ''.join(parts[index - 2:index]), parts[index + 1:index + 3]
        try:
            words = shlex.split(restore_quotes(REDIRECT.sub(' ', segment), quoted))
        except ValueError:
            continue
        while words and PREFIX.fullmatch(words[0]):
            words.pop(0)
        tool = words[0].rsplit('/', 1)[-1] if words else ''
        if tool in ('pkill', 'killall', 'pgrep'):
            # kill $(pgrep …) or pgrep … | xargs kill, with no filter in between
            yield tool, words[1:], bool(
                (after[0] == ')' and re.search(r'\bkill\b(?!\s+-0\b).*\$\($', before))
                or re.match(r'\|&?\s*xargs\b.*\bkill\b(?!\s+-0\b)', ''.join(after)))


def self_kill(event):
    """`pkill -f PATTERN` (or `pgrep -f` with kill) whose pattern matches the command.

    Linux pkill skips only itself, so it also matches the Bash tool's own
    `bash -c` shell.
    """
    command = (event.get('tool_input') or {}).get('command')
    for tool, args, _ in process_commands(event):
        if tool == 'killall' or (tool == 'pgrep' and not re.search(r'\bkill\b', command)):
            continue
        full = any(a == '--full' or re.fullmatch(r'-[a-z]*f[a-z]*', a) for a in args)
        patterns = [a for a in args if not a.startswith('-')]
        if not full or not patterns:
            continue
        try:
            if re.search(patterns[-1], command):
                return True
        except re.error:
            if patterns[-1] in command:
                return True
    return False


FOREIGN_KILL_REASON = (
    'Blocked: this would also stop processes that this thread did not start:\n{others}\n'
    '{own}Stop only what you started, with `kill <pid>`, or `systemctl --user stop <unit>` '
    'for your own unit. If one listed above is yours, such as a helper\'s leftover, confirm '
    'that first and then kill its PID.'
)
SIGNAL = re.compile(r'-(?:\d+|(?:SIG)?[A-Z]{2,}\d*)|--signal=.*|-e|--echo')
OWNER = re.compile(rb'(?:^|\0)(T3CODE_THREAD_ID|CLAUDE_CODE_SESSION_ID)=([^\0]+)')


def owner(pid, key):
    """The thread or session id in a process's environment, or in its nearest parent's
    that has one: Chrome's children overwrite theirs."""
    while pid > 1:
        try:
            with open(f'/proc/{pid}/environ', 'rb') as file:
                found = dict(OWNER.findall(file.read()))
            if found:
                return found.get(key.encode(), b'').decode()
        except PermissionError:
            pass
        with open(f'/proc/{pid}/stat') as file:
            pid = int(file.read().rpartition(')')[2].split()[1])
    return ''


def foreign_kill(event):
    """The reason to block a pkill, killall or pgrep-fed kill that reaches another
    thread's processes, a service or an app, found by running the same search now.

    T3 and Claude Code put their ids in the environment of all they start. Linux only.
    """
    key = 'T3CODE_THREAD_ID' if os.environ.get('T3CODE_THREAD_ID') else 'CLAUDE_CODE_SESSION_ID'
    me = os.environ.get('T3CODE_THREAD_ID') or event.get('session_id')
    if not me or not os.path.exists('/proc/self/environ'):
        return None
    own, others = [], []
    for tool, args, feeds_kill in process_commands(event):
        if (tool == 'pgrep' and not feeds_kill) or '-0' in args or any(re.search(r'\$[\w{(]|`', a) for a in args):
            continue
        if '--signal' in args:
            del args[args.index('--signal'):args.index('--signal') + 2]
        args = [a for a in args if not SIGNAL.fullmatch(a)]
        if tool == 'killall':
            args = ['-x', '|'.join(re.escape(a[:15]) for a in args if not a.startswith('-'))]
        found = subprocess.run(['pgrep', *args], capture_output=True, text=True, timeout=3).stdout
        for pid in map(int, found.split()):
            try:
                if os.stat(f'/proc/{pid}').st_uid != os.getuid():
                    continue
                who = owner(pid, key)
                if who == me:
                    own.append(str(pid))
                    continue
                with open(f'/proc/{pid}/cgroup') as file:
                    unit = re.search(r'([^/]+\.service)$', file.read().strip())
                with open(f'/proc/{pid}/cmdline', errors='replace') as file:
                    line = file.read().replace('\0', ' ')[:80]
                others.append(f'  {pid} ({"thread " + who if who else unit[1] if unit else "no thread id"}) {line}')
            except (FileNotFoundError, ProcessLookupError):
                continue
    if not others:
        return None
    more = [f'  and {len(others) - 8} more'] if len(others) > 8 else []
    return FOREIGN_KILL_REASON.format(
        others='\n'.join(others[:8] + more),
        own=f'This thread started: {" ".join(own)}. ' if own else '')


def main():
    try:
        event = json.load(sys.stdin)
        reason = (REASON if should_deny(event) else SLEEP_REASON if long_sleep(event)
                  else SELF_KILL_REASON if self_kill(event)
                  else MAC_PROMPT_REASON if mac_prompt(event) else foreign_kill(event))
        if reason:
            print(json.dumps({'hookSpecificOutput': {
                'hookEventName': 'PreToolUse',
                'permissionDecision': 'deny',
                'permissionDecisionReason': reason,
            }}))
    except Exception:
        # Malformed input or an internal failure must not break every tool call.
        pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
