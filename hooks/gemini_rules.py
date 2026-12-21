#!/usr/bin/env python3
"""Write the global rules for Antigravity (Neon) to ~/.gemini/GEMINI.md and AGENTS.md.

Antigravity cuts each rule file at 24,000 bytes, so the rules are split at
"## " headings into the two files it loads as global rules. install.sh runs
this, and so does Neon's Stop hook, so the next session sees edited rules.
Files that already match are left alone.
"""
import os
from pathlib import Path
import re
import tempfile

LIMIT = 24000
SOURCE = Path(__file__).resolve().parents[1] / 'instructions/AGENTS.md'


def split(text):
    parts = ['']
    for section in re.split(r'(?m)^(?=## )', text):
        if parts[-1] and len((parts[-1] + section).encode()) > LIMIT:
            parts.append('')
        parts[-1] += section
    if len(parts) > 2 or any(len(part.encode()) > LIMIT for part in parts):
        raise SystemExit(f'error: the global rules no longer fit in two {LIMIT}-byte files for Antigravity')
    return parts + [''] * (2 - len(parts))


def main():
    directory = Path.home() / '.gemini'
    directory.mkdir(parents=True, exist_ok=True)
    for name, part in zip(('GEMINI.md', 'AGENTS.md'), split(SOURCE.read_text())):
        path = directory / name
        if not path.is_symlink() and path.is_file() and path.read_text() == part:
            continue
        # Replace any link at the path instead of writing through it; concurrent
        # sessions each use their own temporary file.
        handle, temporary = tempfile.mkstemp(dir=directory)
        with os.fdopen(handle, 'w') as file:
            file.write(part)
        os.replace(temporary, path)


if __name__ == '__main__':
    main()
