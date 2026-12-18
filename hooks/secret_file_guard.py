#!/usr/bin/env python3
"""Claude Code and Codex PreToolUse guard for gateway credential disclosure
and whole 1Password item dumps.

Inspects tool arguments only; never opens a protected file or invokes a shell.
Blocks literal protected file and directory references, with narrow read and
metadata exceptions. Does not expand wildcards or braces or infer ancestor reads;
this is a disclosure guard, not a shell sandbox.
"""

import json
import posixpath
import re
import shlex
import sys


PROTECTED = re.compile(
    r'(?:\.codex/+config\.toml|\.t3/+codex-home/+config\.toml|'
    r'\$(?:CODEX_HOME|\{CODEX_HOME\})/+config\.toml)(?![\w./-])'
)
# Files that hold the gateway key and that agents never need to read: the
# key file, config.toml backups, and the ChatGPT app's own Codex home. Unlike
# PROTECTED, no read exceptions (anchored greps, metadata) apply to them.
SECRET_FILE = re.compile(
    r'codex-client\.env(?![\w.-])'
    r'|config\.toml\.(?:gateway-env|before|bak)[\w.-]*'
    r'|codex-shared-client/+codex-home/+config\.toml(?![\w./-])'
)
# Literal references to the key file's folder or anything in it. It also holds the
# router's other credentials; agents never need it, so every reference is denied.
SECRET_DIRECTORY_RAW = re.compile(r'\.config/+personal-codex-router(?![\w.-])')
SECRET_DIRECTORY_WORD = re.compile(r'(?:^|/)\.config/+personal-codex-router(?:/|$)')
KEY = r'[A-Za-z_](?:[A-Za-z0-9_-]|\\\.)*'
SETTING_PATTERN = re.compile(
    r'\^(?P<keys>' + KEY + r'|\(' + KEY + r'(?:\|' + KEY + r')*\))'
    r'(?: | =|=|\\s|\[ =\])'
)
SENSITIVE_KEY = re.compile(r'key|token|secret|header|auth|env|password|bearer|credential|cookie', re.I)
REASON = (
    'Blocked: this file holds the gateway API key. Use codex-config-view '
    '(or codex-config-view --t3) to read a masked config. For anchored grep, use '
    "grep -nE '^(model|model_provider) ' <file> or "
    r"grep -nE '^\[(plugins|mcp_servers)' <file>. "
    'Use the Write tool when writing text that only mentions the protected path.'
)
# A whole 1Password item printed where the agent reads it: plain output shows
# full card numbers, and --format json shows concealed values too (a card's CVV
# leaked through a JSON filter on 2026-12-13). Discarded output, JSON piped into
# op item edit/create and deliberate single-field reads (--fields, op read) pass.
# A quote or backtick right after `get` marks text that only names the command.
OP_ITEM_GET = re.compile(r'''(?<![\w.-])op\s+item\s+get\b(?![`'"])''')
VAULT_REASON = (
    'Blocked: this prints a whole 1Password item where you read it. Plain '
    '`op item get` shows full card numbers and --format json shows concealed '
    'values too. Use vault-meta "<item>" for titles, URLs, field labels, types '
    'and op:// references without the secrets. To use one secret, pipe op read '
    'or op item get --fields <label> --reveal straight into the command that '
    'uses it. If this only mentions the command in text, write it with the Write tool.'
)
# agent-device daemon auth tokens: T3's per-host device configs and each state
# dir's daemon.json (T3's and the Mac's ~/.agent-device); the Mac's device-claims
# hold claim owner tokens. Running the wrapper device_open returns never names them.
DEVICE_TOKEN_FILE = re.compile(r'\.t3/+userdata/+device/+hosts(?![\w.-])'
                               r'|agent-device/+(?:daemon\.json|device-claims)(?![\w.-])')
DEVICE_REASON = ('Blocked: this holds the agent-device daemon auth token. Run the '
                 'agent-device command device_open returned; never read its config files. '
                 'If this only mentions the path in text, write it with the Write tool.')


def device_token_reference(event, inputs):
    cwd = event.get('cwd')
    command = inputs.get('command') if event.get('tool_name') == 'Bash' else None
    values = ([command] + nested_words(command) if isinstance(command, str)
              else [inputs.get(key) for key in ('file_path', 'notebook_path', 'path')])
    return any(isinstance(value, str) and (
        DEVICE_TOKEN_FILE.search(value)
        or DEVICE_TOKEN_FILE.search(posixpath.normpath(resolve_path(value, cwd))))
        for value in values + [cwd])


def vault_item_dump(command):
    command = re.sub(r'\\\n', ' ', command)  # join backslash-continued lines
    for match in OP_ITEM_GET.finditer(command):
        rest = re.split(r'\n|;|&&|\|\||(?<![>&])&(?!>)', command[match.end():], maxsplit=1)[0]
        args, _, piped = rest.partition('|')
        json_output = re.search(r'--format[= ]+json\b', args)
        if (not re.search(r'--(?:vault|format|reveal)\b', args)
                or (re.search(r'--(?:fields|otp|share-link)\b', args) and not json_output)
                or re.search(r'(?<![02-9&])>\s*/dev/null|&>\s*/dev/null', args)
                or re.search(r'\bop\s+item\s+(?:edit|create)\b', piped)):
            continue
        return True
    return False


def protected(value):
    return isinstance(value, str) and bool(PROTECTED.search(value))


def secret_directory_reference(command, cwd):
    """Any mention of the key file's folder, raw, as a shell word, or via cwd."""
    if isinstance(cwd, str) and SECRET_DIRECTORY_WORD.search(posixpath.normpath(cwd)):
        return True
    if SECRET_DIRECTORY_RAW.search(command):
        return True
    words = nested_words(command)
    if any(SECRET_DIRECTORY_WORD.search(posixpath.normpath(resolve_path(word, cwd)))
           for word in words):
        return True
    # After cd/pushd (at any nesting level, so `cd X && sh -c '…'` counts) the
    # initial cwd no longer says where a relative word points, so a relative
    # word starting with the folder's name is denied outright.
    changes_dir = any(word in ('cd', 'pushd') for word in words)
    # Values after `=`, `:` or a redirection count too (dd if=…, --file=…), as
    # does any relative path with the name as a component (../name, a/../name).
    # A `$` is what shlex leaves of Bash $'…' quoting, so it is dropped. Absolute
    # and ~/~user paths were checked above, so a same-named repo elsewhere stays
    # allowed; ~+ and ~- expand to the current and previous directory.
    return changes_dir and any(
        not re.match(r'/|~(?![+-])', piece)
        and re.search(r'(?:^|/)personal-codex-router(?:/|$)', piece)
        for word in words for piece in re.split(r'[=:<>]', word)
        for piece in [piece.replace('$', '')] if piece)


def nested_words(command, depth=0):
    """Shell words of the command and of nested sh -c/ssh/eval payloads."""
    try:
        words = [word for word in words_for(command) if isinstance(word, str)]
    except ValueError:
        return []  # Callers also check the raw text.
    nested = []
    if depth < 4:
        for word in words:
            if word != command and any(char.isspace() or char in ';|&<>()' for char in word):
                nested.extend(nested_words(word, depth + 1))
    return words + nested


def secret_file(value):
    return isinstance(value, str) and bool(SECRET_FILE.search(posixpath.normpath(value)))


def protected_path(value):
    """Recognize literal paths, including harmless repeated slashes or dot parts."""
    return isinstance(value, str) and protected(posixpath.normpath(value))


def protected_directory(value):
    if not isinstance(value, str):
        return False
    path = posixpath.normpath(value)
    return (path in ('$CODEX_HOME', '${CODEX_HOME}')
            or any(path == suffix or path.endswith('/' + suffix)
                   for suffix in ('.codex', '.t3', '.t3/codex-home')))


def protected_directory_parent(value):
    """A wildcard word may still name its protected parent directory literally."""
    if not isinstance(value, str):
        return False
    prefix = re.split(r'[*?\[]', value, maxsplit=1)
    return (len(prefix) == 2 and '/' in prefix[0]
            and protected_directory(posixpath.dirname(prefix[0])))


def router_path(value):
    return (isinstance(value, str)
            and bool(SECRET_DIRECTORY_WORD.search(posixpath.normpath(value))))


def resolve_path(value, cwd):
    """Resolve relative arguments lexically; never inspect the filesystem."""
    if (isinstance(value, str) and isinstance(cwd, str) and cwd
            and not value.startswith(('~', '$'))):
        return posixpath.join(cwd, value)
    return value


def protected_reference(value):
    return protected_path(value) or protected_directory(value) or protected_directory_parent(value)


def safe_setting_pattern(pattern):
    # A delimiter is mandatory: ^model alone also matches model_api_key.
    # Dots in setting names must be escaped so they cannot act as wildcards.
    match = SETTING_PATTERN.fullmatch(pattern)
    return bool(match) and not SENSITIVE_KEY.search(match.group('keys').replace('\\.', '.'))


def safe_header_pattern(pattern):
    # Every alternative must remain under the literal start-of-header prefix.
    # Reject escapes that can introduce new lines and any top-level alternation.
    if not pattern.startswith(r'^\[') or any(c in pattern for c in '\n\r\x00'):
        return False
    if pattern[3:4] in ('*', '?', '+', '{'):
        return False
    # Bracket classes are rejected outright: their literal-] rules ([](], []]
    # and [^]]) make a hand parser easy to fool, and header greps never need them.
    depth, escaped = 0, False
    for char in pattern[3:]:
        if escaped:
            if char in 'nr|(){}?+':
                return False
            escaped = False
        elif char == '\\':
            escaped = True
        elif char in '[]':
            return False
        elif char == '(':
            depth += 1
        elif char == ')':
            depth -= 1
            if depth < 0:
                return False
        elif char == '|' and depth == 0:
            return False
    return depth == 0 and not escaped


def safe_grep(args, cwd=None):
    """Accept only known non-context, non-inverting flags and anchored patterns."""
    patterns = []
    files = []
    positional_pattern = True
    options = True
    index = 0
    while index < len(args):
        arg = args[index]
        if options and arg == '--':
            options = False
        elif options and arg.startswith('--'):
            if arg in ('--line-number', '--count', '--quiet', '--no-messages',
                       '--extended-regexp', '--with-filename', '--no-filename'):
                pass
            elif arg == '--regexp' or arg.startswith('--regexp='):
                if arg == '--regexp':
                    index += 1
                    if index == len(args):
                        return False
                    patterns.append(args[index])
                else:
                    patterns.append(arg.split('=', 1)[1])
                positional_pattern = False
            else:
                return False
        elif options and arg.startswith('-') and arg != '-':
            flags = arg[1:]
            while flags:
                flag, flags = flags[0], flags[1:]
                if flag == 'e':
                    if flags:
                        patterns.append(flags)
                        flags = ''
                    else:
                        index += 1
                        if index == len(args):
                            return False
                        patterns.append(args[index])
                    positional_pattern = False
                elif flag not in 'nEcqHs':
                    return False
        elif positional_pattern:
            patterns.append(arg)
            positional_pattern = False
        else:
            files.append(arg)
        index += 1
    files = [resolve_path(path, cwd) for path in files]
    return (bool(patterns) and all(safe_setting_pattern(p) or safe_header_pattern(p) for p in patterns)
            and bool(files) and any(protected_path(path) for path in files)
            and all(not protected_reference(path)
                    or (protected_path(path) and not any(char in path for char in '*?[')
                        and PROTECTED.search(posixpath.normpath(path)).end()
                        == len(posixpath.normpath(path))) for path in files))


def safe_argv(words, depth, cwd=None):
    if not words or depth > 4:
        return False
    command, args = posixpath.basename(words[0]), words[1:]
    if command in ('grep', 'rg'):
        return safe_grep(args, cwd)
    if command == 'codex-config-view':
        return (not args or args == ['--t3']
                or (len(args) == 2 and args[0] == '--home')
                or (len(args) == 1 and args[0].startswith('--home=')))
    if command == 'test':
        return (len(args) == 2 and (
            args[0] in ('-e', '-f', '-d', '-L', '-h', '-r', '-w', '-x', '-s')
            and protected_reference(resolve_path(args[1], cwd))))
    if command == '[':
        return len(args) == 3 and args[2] == ']' and safe_argv(['test'] + args[:2], depth, cwd)
    if command in ('ls', 'stat', 'readlink'):
        # Metadata does not disclose file contents.
        paths = [resolve_path(arg, cwd) for arg in args]
        return any(protected_reference(path) for path in paths)
    if command == 'find':
        return safe_find(args, cwd)
    if command == 'cd':
        return len(args) == 1 and protected_directory(resolve_path(args[0], cwd))
    if command in ('sh', 'bash', 'dash', 'zsh') and len(args) == 2 and args[0] == '-c':
        return safe_command(args[1], depth + 1, cwd)
    if command == 'ssh' and len(args) >= 2 and not args[0].startswith('-'):
        # ssh joins its command arguments with spaces for the remote shell;
        # local quoting does not protect metacharacters from that second parse.
        return safe_command(' '.join(args[1:]), depth + 1, cwd)
    return False


def safe_find(args, cwd):
    # Metadata-only find. Unknown predicates fail closed; especially execution
    # and -files0-from, which reads a file rather than traversing a directory.
    if not args or not protected_reference(resolve_path(args[0], cwd)):
        return False
    arity = {'-maxdepth': 1, '-mindepth': 1, '-type': 1, '-xtype': 1,
             '-name': 1, '-iname': 1, '-path': 1, '-ipath': 1,
             '-lname': 1, '-ilname': 1, '-printf': 1,
             '-print': 0, '-print0': 0,
             '-ls': 0, '-prune': 0, '-true': 0, '-false': 0,
             '-a': 0, '-and': 0, '-o': 0, '-or': 0, '!': 0, '-not': 0}
    index = 1
    while index < len(args):
        option = args[index]
        count = arity.get(option)
        # -fprint* write to a file; an unresolved destination could be the config.
        if count is None or index + count >= len(args):
            return False
        index += count + 1
    return True


def git_message(words):
    """Recognize only commit messages and a small set of standalone flags."""
    if words[:1] == ['git']:
        words = list(words)
        while words[1:2] == ['-C'] and len(words) >= 3:
            if protected_reference(words[2]):
                return False
            del words[1:3]
    if words[:2] != ['git', 'commit']:
        return False
    index, message = 2, False
    while index < len(words):
        arg = words[index]
        if arg in ('-m', '--message', '-F', '--file'):
            index += 1
            if index == len(words) or (arg in ('-F', '--file') and words[index] != '-'):
                return False
            message = True
        elif arg.startswith('--message='):
            message = True
        elif arg not in ('-a', '--all', '--amend', '--allow-empty', '--no-verify', '--signoff', '-s'):
            return False
        index += 1
    return message


def inert_text_only(command, cwd):
    """Allow literal documentation text only in narrowly parsed shell forms."""
    if '\x00' in command:
        return False
    if '\n' in command:
        header, rest = command.split('\n', 1)
        match = re.search(r"<<\s*'([A-Za-z_][A-Za-z0-9_]*)'", header)
        if not match or rest.splitlines()[-1:] != [match.group(1)]:
            return False
        # An earlier delimiter could end the body and execute the remaining text.
        if match.group(1) in rest.splitlines()[:-1]:
            return False
        if any(char in header for char in ('`', '$', '\r', '\x00')):
            return False
        try:
            words = words_for(header)
        except ValueError:
            return False
        delimiter = match.group(1)
        if words[-2:] == ['<<', delimiter] and git_message(words[:-2]):
            return any(words[i:i + 2] in (['-F', '-'], ['--file', '-'])
                       for i in range(len(words) - 1))
        if len(words) == 5 and words[0] == 'cat':
            if words[1] in ('>', '>>') and words[3:] == ['<<', delimiter]:
                destination = words[2]
            elif words[1:3] == ['<<', delimiter] and words[3] in ('>', '>>'):
                destination = words[4]
            else:
                return False
            return not protected_reference(resolve_path(destination, cwd))
        return False
    if any(char in command for char in ('`', '\r', '\x00')) or '$(' in command:
        return False
    try:
        words = words_for(command)
    except ValueError:
        return False
    if any(word and all(c in ';&|<>()' for c in word) for word in words):
        return False
    return git_message(words)


def words_for(command):
    lexer = shlex.shlex(command, posix=True, punctuation_chars=';&|<>()')
    lexer.whitespace_split = True
    lexer.commenters = ''
    return list(lexer)


def safe_command(command, depth=0, cwd=None):
    # Do not grant exceptions for substitutions, redirections, multiple commands,
    # or control characters. Quoted remote commands are checked recursively.
    if any(char in command for char in ('`', '\n', '\r', '\x00')) or '$(' in command:
        return False
    try:
        words = words_for(command)
    except ValueError:
        return False
    if any(word and all(char in ';&|<>()' for char in word) for word in words):
        return False
    return safe_argv(words, depth, cwd)


def command_references(command, depth=0, cwd=None, secrets_only=False):
    # Keep raw literal matches, including references inside executable code.
    if secrets_only:
        if SECRET_FILE.search(command) or secret_directory_reference(command, cwd):
            return True
    elif protected(command):
        return True
    reference = secret_file if secrets_only else protected_reference
    try:
        words = words_for(command)
    except ValueError:
        # A malformed quote must not hide a literal protected path. This
        # fallback is only for reference detection, never for granting an allow.
        return any(reference(resolve_path(word, cwd))
                   for word in re.split(r'''[\s'";|&<>]+''', command) if word)
    if any(reference(resolve_path(word, cwd)) for word in words):
        return True
    # ssh and shell -c carry a second command inside one quoted argument.
    return depth < 4 and any(
        word != command and any(char.isspace() or char in ';|&' for char in word)
        and command_references(word, depth + 1, cwd, secrets_only) for word in words)


def should_deny(event):
    if not isinstance(event, dict):
        return False
    inputs = event.get('tool_input')
    if not isinstance(inputs, dict):
        return False
    cwd = event.get('cwd')
    # Both clients normalize shell calls (including Codex exec_command) to
    # Bash with a string tool_input.command, and accept the same deny JSON.
    if event.get('tool_name') == 'Bash':
        command = inputs.get('command')
        if not isinstance(command, str):
            return False
        if command_references(command, cwd=cwd, secrets_only=True):
            return True
        return (command_references(command, cwd=cwd)
                and not inert_text_only(command, cwd)
                and not safe_command(command, cwd=cwd))
    if event.get('tool_name') == 'Grep':
        path = resolve_path(inputs.get('path', cwd), cwd)
        return (protected_reference(path) or secret_file(path)
                or router_path(path))
    # Read and NotebookRead use these keys. Also guard other file tools with a
    # conventional path input when registered with a broader matcher.
    return any(protected_path(path) or secret_file(path) or router_path(path)
               for path in (resolve_path(inputs.get(key), cwd)
                            for key in ('file_path', 'notebook_path', 'path')))


def deny_reason(event):
    if should_deny(event):
        return REASON
    inputs = event.get('tool_input') if isinstance(event, dict) else None
    if isinstance(inputs, dict) and device_token_reference(event, inputs):
        return DEVICE_REASON
    command = inputs.get('command') if isinstance(inputs, dict) else None
    if isinstance(command, str) and event.get('tool_name') == 'Bash' and vault_item_dump(command):
        return VAULT_REASON
    return None


def main():
    try:
        reason = deny_reason(json.load(sys.stdin))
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
