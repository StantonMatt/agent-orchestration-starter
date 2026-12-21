#!/usr/bin/env python3
"""PreToolUse guard for Claude Code, Codex and Antigravity (Neon): never delete
the shared scratch root ~/.cache/agent-scratch, a folder above it, a project
folder in it, a project's shared reviews/ or workers/ folder, or a scratch
path a user service uses.

A Neon cleanup's `rm -rf ~/.cache/agent-scratch/<project>` deleted a live
demo's service scripts, a nightly archive and runbooks (2026-12-19); a
scratch tidy deleted live demo files on 2026-12-06; and cleanups of
`<project>/reviews` wiped other threads' review passes. Task subfolders and
single files stay deletable unless a service uses them.

Commands are read lexically: follows ~, $HOME, variables set earlier in the
command, simple braces and `cd`, and checks rm -r, find -delete or -exec rm,
xargs rm -r fed from a protected path, sh -c/ssh/eval payloads, heredocs fed to
a shell, and Python or Node recursive deletes of a literal path. Unknown
variables and unparseable text pass. The only files read are user systemd
units, drop-ins and LaunchAgents, plus the files they name (one level), to
find the scratch paths services use (a live demo proxy runs from one).
"""

import ast
import fnmatch
import json
import os
import posixpath
import re
import shlex
import sys


HOME = os.path.expanduser('~')
ROOT = [part for part in posixpath.join(HOME, '.cache/agent-scratch').split('/') if part]
SHARED = ('reviews', 'workers')
GLOB = re.compile(r'[*?\[]')
PUNCTUATION = set(';&|()')
WRAPPERS = {'sudo', 'doas', 'command', 'exec', 'nice', 'ionice', 'nohup', 'setsid',
            'time', 'builtin', 'env', 'timeout', 'xargs', 'export', 'local'}
SHELLS = {'sh', 'bash', 'zsh', 'dash', 'ksh', 'eval', 'ssh', 'su', 'runuser'}
DELETERS = {'rm', 'find'}
INTERPRETER = re.compile(r'(?:python[\d.]*|node|deno|bun)$')
HEREDOC = re.compile(r"(?<!<)<<(?!<)-?\s*(['\"]?)(\w+)\1")
# Plain, :? and :- expansions keep the value; trimming or replacing ones are unknown.
VARIABLE = re.compile(r'\$(?:\{(\w+)(?::?[-?][^}]*)?\}|(\w+))')
CODE_DELETE = re.compile(
    r'(rmtree|rmSync|rimraf(?:\.sync)?|fs\.rm|promises\.rm)\(\s*'
    r'(?:[\w.]+\(\s*)*([\'"])([^\'"\n]+)\2')
UNIT_DIRS = ('~/.config/systemd/user', '~/Library/LaunchAgents')
SCRATCH_REF = re.compile(r'\.cache/agent-scratch/([^\s\'"`;:,<>|&()=]+)')
_units = None
UNIT_REASON = (
    'Blocked: the user service {unit} uses this path. Move its files to '
    '~/.local/share/<project>/ and repoint the unit first, or remove the unit if it is '
    'retired; ask the thread that owns it.'
)
REASON = (
    'Blocked: this deletes ~/.cache/agent-scratch, a folder above it, a project folder '
    'in it or that project\'s shared reviews/ or workers/ folder, or runs a find or '
    'xargs cleanup that starts at one of them. Other threads, services and timers use '
    'them. Delete only what this task created, by name: your own subfolder '
    '(rm -rf ~/.cache/agent-scratch/<project>/reviews/<task>) or files '
    '(rm -f ~/.cache/agent-scratch/<project>/<file>). Durable project state belongs '
    'in ~/.local/share/<project>/.'
)


def braces(word):
    match = re.search(r'\{([^{}$]*,[^{}]*)\}', word)
    if not match:
        return [word]
    return [out for part in match.group(1).split(',')
            for out in braces(word[:match.start()] + part + word[match.end():])]


def expand(word, state):
    """The word after tilde and known-variable expansion, or None if unknown."""
    word = VARIABLE.sub(lambda m: state['vars'].get(m.group(1) or m.group(2), m.group(0)), word)
    if word == '~' or word.startswith('~/'):
        word = HOME + word[1:]
    return None if '$' in word or '`' in word or word.startswith('~') else word


def resolve(word, state):
    """The lexical absolute path a word names, or None when it can't be known."""
    word = expand(word, state)
    if word is None:
        return None
    if not word.startswith('/'):
        if not state['cwd']:
            return None
        word = posixpath.join(state['cwd'], word)
    return posixpath.normpath(word)


def shared(rel):
    """A folder under the root that other tasks share."""
    return len(rel) == 1 or (len(rel) == 2 and rel[1] in SHARED)


def first(values):
    """The first truthy value (True, or the unit a hit names), else False."""
    return next((value for value in values if value), False)


def protected(word, state):
    """Would a recursive delete of this word reach the root, an ancestor, a shared
    folder (True) or a path a service uses (that unit's name)?"""
    for expanded in braces(word):
        path = resolve(expanded, state)
        if path is None:
            continue
        parts = [part for part in path.split('/') if part]
        glob_at = next((i for i, part in enumerate(parts) if GLOB.search(part)), len(parts))
        fixed = parts[:glob_at]
        if fixed == ROOT[:len(fixed)]:
            # The root or a folder above it, or a glob that can match the next
            # component on the way down (~/.cache/* matches agent-scratch).
            if glob_at == len(parts) or len(fixed) == len(ROOT):
                return True
            following, pattern = ROOT[len(fixed)], parts[glob_at]
            if fnmatch.fnmatchcase(following, pattern) and (
                    pattern.startswith('.') or not following.startswith('.')):
                return True
        elif fixed[:len(ROOT)] == ROOT:
            rel = tuple(fixed[len(ROOT):])
            if shared(rel):
                if glob_at == len(parts):
                    return True
                # Every entry of a shared folder (<project>/*), or a glob naming reviews/workers.
                pattern = parts[glob_at]
                if glob_at == len(parts) - 1 and (
                        re.fullmatch(r'[.*?]+', pattern)
                        or (len(rel) == 1 and any(fnmatch.fnmatchcase(n, pattern) for n in SHARED))):
                    return True
            unit = service_using(parts[len(ROOT):])
            if unit:
                return unit
    return False


def service_using(target):
    """The unit using a path at or under the target, or holding the target in its
    working dir. Target components may be globs."""
    return next((unit for ref, unit in unit_refs().items()
                 if all(fnmatch.fnmatchcase(r, t) for r, t in zip(ref, target))), None)


def scratch_parts(word, state):
    """Components under the scratch root of each path the word names."""
    for expanded in braces(word):
        path = resolve(expanded, state)
        parts = [part for part in (path or '').split('/') if part]
        if len(parts) > len(ROOT) and parts[:len(ROOT)] == ROOT:
            yield parts[len(ROOT):]


def scratch_refs(path):
    """Paths under the scratch root that a small text file names, as component tuples."""
    try:
        if not os.path.isfile(path) or os.path.getsize(path) > 1 << 20:
            return []
        with open(path, errors='ignore') as file:
            text = file.read()
    except OSError:
        return []
    refs = (tuple(part for part in posixpath.normpath(match.group(1)).split('/') if part)
            for match in SCRATCH_REF.finditer(text))
    return [ref for ref in refs if len(ref) > 1]  # project folders are protected anyway


def unit_refs():
    """{scratch path: unit} from user units, drop-ins and LaunchAgents, plus the
    scripts and env files they name."""
    global _units
    if _units is None:
        _units = {}
        for base in map(os.path.expanduser, UNIT_DIRS):
            for folder, _, names in os.walk(base):
                for name in names:
                    unit = os.path.join(folder, name)
                    for ref in scratch_refs(unit):
                        label = os.path.relpath(unit, base)
                        _units.setdefault(ref, label)
                        for inner in scratch_refs(posixpath.join('/', *ROOT, *ref)):
                            _units.setdefault(inner, label)
    return _units


def split_heredocs(command):
    """Shell lines (with bodies fed to a shell) and code bodies fed to an interpreter."""
    out, code, pending = [], [], []
    for line in command.split('\n'):
        if pending:
            delimiter, kind = pending[0]
            if line.strip() == delimiter:
                pending.pop(0)
            elif kind == 'shell':
                out.append(line)
            elif kind == 'code':
                code.append(line)
            continue
        out.append(line)
        for match in HEREDOC.finditer(line):
            # The command before the marker, or one it is piped into (cat <<'EOF' | bash).
            header = line[:match.start()] + ' ' + line[match.end():].partition('|')[2]
            names = {posixpath.basename(word) for word in re.findall(r'[\w./-]+', header)}
            kind = ('code' if any(INTERPRETER.match(name) for name in names)
                    else 'shell' if names & SHELLS else None)
            pending.append((match.group(2), kind))
    return out, '\n'.join(code)


def simple_commands(text):
    """Simple commands (word lists) in order, with the operator that ends each."""
    lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    current = []
    for token in lexer:
        if set(token) <= PUNCTUATION:
            yield current, token
            current = []
        else:
            current.append(token)
    yield current, ''


def command_words(raw, state):
    """Words from the real command on: drops sudo/timeout/xargs-style prefixes,
    records VAR=value assignments, and skips wrapper option values and ssh/eval."""
    index = 0
    while index < len(raw):
        word = raw[index]
        assignment = re.fullmatch(r'(\w+)=(.*)', word, re.S)
        if assignment:
            state['vars'][assignment.group(1)] = expand(assignment.group(2), state) or '$?'
        elif not (posixpath.basename(word.lstrip('\\')) in WRAPPERS or (index and word.startswith('-'))):
            break
        index += 1
    words = raw[index:]
    first = posixpath.basename(words[0].lstrip('\\')) if words else ''
    if first not in DELETERS and (index or first in ('ssh', 'eval')):
        # After a wrapper option's value (xargs -n 1, timeout 30), the next deleter,
        # shell or interpreter; after ssh/eval, an unquoted deleter.
        def target(name):
            return name in DELETERS or (first not in ('ssh', 'eval') and (
                name in SHELLS or bool(INTERPRETER.match(name))))
        later = [i for i, word in enumerate(words) if target(posixpath.basename(word))]
        if later:
            words = words[later[0]:]
    return words


def find_deletes(args):
    return '-delete' in args or any(
        arg in ('-exec', '-execdir', '-ok', '-okdir') and index + 1 < len(args)
        and posixpath.basename(args[index + 1]) == 'rm' for index, arg in enumerate(args))


def check_simple(raw, state, depth, piped_paths):
    words = command_words(raw, state)
    name = posixpath.basename(words[0].lstrip('\\')) if words else ''
    args = words[1:]
    if name in SHELLS:
        hit = first(deletes_protected(arg, state, depth + 1) for arg in args if re.search(r'\s', arg))
        if hit:
            return hit
    if INTERPRETER.match(name):
        hit = first(code_deletes(arg, state) for arg in args)
        if hit:
            return hit
    if name in ('cd', 'pushd'):
        target = next((arg for arg in args if not arg.startswith('-')), '~')
        state['cwd'] = resolve(target, state)
    elif name == 'rm':
        targets = [arg for arg in args if not arg.startswith('-')]
        if not any(arg == '--recursive' or re.fullmatch(r'-[a-zA-Z]*[rR][a-zA-Z]*', arg)
                   for arg in args):
            # Even one file a service runs or loads (a script, an env file) breaks it.
            return first(service_using(parts) for target in targets
                         for parts in scratch_parts(target, state))
        return (first(protected(target, state) for target in targets)
                or ('xargs' in [posixpath.basename(word) for word in raw] and piped_paths))
    elif name == 'find' and find_deletes(args):
        starts = []
        for arg in args:
            if arg.startswith(('-', '(', '!')) and arg not in ('-H', '-L', '-P'):
                break
            if arg not in ('-H', '-L', '-P'):
                starts.append(arg)
        return first(protected(start, state) for start in starts or ['.'])
    return False


def code_deletes(code, state):
    """Python is parsed, so only real rmtree calls count, not text that mentions one."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        tree = None
    paths = [match.group(3) for match in CODE_DELETE.finditer(code)
             if match.group(1) != 'rmtree' or tree is None]
    if tree is not None:
        for node in ast.walk(tree):
            func = getattr(node, 'func', None)
            if getattr(func, 'attr', getattr(func, 'id', None)) == 'rmtree' and node.args:
                arg = node.args[0]
                # Unwrap expanduser('…'), Path('…') and Path('…').expanduser().
                while isinstance(arg, ast.Call):
                    arg = arg.args[0] if arg.args else getattr(arg.func, 'value', None)
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    paths.append(arg.value)
    return first(protected(path, state) for path in paths)


def deletes_protected(command, state, depth=0):
    if depth > 4:
        return False
    state = {'cwd': state['cwd'], 'vars': dict(state['vars'])}
    lines, code = split_heredocs(command)
    hit = code_deletes(code, state)
    if hit:
        return hit
    try:
        # ' ; ' after each newline ends a # comment at its own line and still
        # separates the commands.
        parsed = list(simple_commands('\n'.join(lines).replace('\\\n', ' ').replace('\n', '\n ; ')))
    except ValueError:
        # Unbalanced quotes somewhere: check each line on its own instead.
        return len(lines) > 1 and first(deletes_protected(line, state, depth + 1) for line in lines)
    piped_paths = False
    for words, operator in parsed:
        if not words:
            continue  # the ' ; ' after a line ending in | must not end the pipeline
        hit = check_simple(words, state, depth, piped_paths)
        if hit:
            return hit
        piped_paths = operator == '|' and (
            piped_paths or any(protected(word, state) for word in words[1:]))
    return False


def main():
    try:
        event = json.load(sys.stdin)
        call = event.get('toolCall')
        if isinstance(call, dict):  # Antigravity run_command
            args = call.get('args') or {}
            command, cwd = args.get('CommandLine'), args.get('Cwd') or event.get('cwd')
        elif event.get('tool_name') == 'Bash':  # Claude Code and Codex
            command, cwd = (event.get('tool_input') or {}).get('command'), event.get('cwd')
        else:
            command = None
        hit = isinstance(command, str) and deletes_protected(
            command, {'cwd': cwd if isinstance(cwd, str) else None, 'vars': {'HOME': HOME}})
        if hit:
            reason = UNIT_REASON.format(unit=hit) if isinstance(hit, str) else REASON
            print(json.dumps({'decision': 'deny', 'reason': reason} if isinstance(call, dict)
                             else {'hookSpecificOutput': {
                                 'hookEventName': 'PreToolUse',
                                 'permissionDecision': 'deny',
                                 'permissionDecisionReason': reason}}))
    except Exception:
        # Malformed input or an internal failure must not break every tool call.
        pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
