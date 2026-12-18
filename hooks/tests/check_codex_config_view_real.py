"""Opt-in real-file smoke check: emits booleans only, never viewer/source text.

Not a unittest: ordinary tests must never open a real credential file. Run this
script explicitly for an authorized smoke check of the default and T3 homes.
"""

from pathlib import Path
import re
import subprocess
import sys
import tomllib


VIEWER = Path(__file__).resolve().parents[2] / 'bin' / 'codex-config-view'
SENSITIVE = re.compile(r'key|token|secret|header|auth|env|password|bearer|credential|cookie', re.I)


def masked_values(original, rendered, sensitive=False):
    if isinstance(original, dict):
        return (isinstance(rendered, dict) and original.keys() == rendered.keys()
                and all(masked_values(value, rendered[key], sensitive or bool(SENSITIVE.search(key)))
                        for key, value in original.items()))
    if isinstance(original, list):
        return (isinstance(rendered, list) and len(original) == len(rendered)
                and all(masked_values(a, b, sensitive) for a, b in zip(original, rendered)))
    return not sensitive or rendered == '<redacted>'


def header_values(value, in_headers=False):
    if isinstance(value, dict):
        return [secret for key, item in value.items()
                for secret in header_values(item, in_headers or key.lower() in ('http_headers', 'headers'))]
    if isinstance(value, list):
        return [secret for item in value for secret in header_values(item, in_headers)]
    return [value] if in_headers and isinstance(value, str) and len(value) > 12 else []


def main():
    failed = False
    for label, home, args in (
            ('default', Path.home() / '.codex', []),
            ('t3', Path.home() / '.t3' / 'codex-home', ['--t3'])):
        print(label + '_exists=' + str((home / 'config.toml').is_file()))
        try:
            with (home / 'config.toml').open('rb') as source:
                original = tomllib.load(source)
            result = subprocess.run([sys.executable, '-B', str(VIEWER)] + args,
                                    capture_output=True, text=True, timeout=10)
            print(label + '_viewer_ok=' + str(result.returncode == 0))
            parsed = tomllib.loads(result.stdout)
            masked = masked_values(original, parsed)
            values = header_values(original)
            absent = all(value not in result.stdout for value in values)
            print(label + '_header_values_checked=' + str(bool(values)))
            print(label + '_sensitive_values_masked=' + str(masked))
            print(label + '_header_values_absent=' + str(absent))
            clean = (result.returncode == 0 and not result.stderr and isinstance(parsed, dict)
                     and masked and bool(values) and absent)
        except Exception:
            clean = False
        print(label + '_clean=' + str(clean))
        if not clean:
            failed = True
    return int(failed)


if __name__ == '__main__':
    sys.exit(main())
