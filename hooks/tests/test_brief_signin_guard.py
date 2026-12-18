"""Worker brief guard regressions use synthetic events, never browser sessions."""

import importlib.util
import os
import json
from pathlib import Path
import subprocess
import sys
import unittest


HOOK = Path(__file__).resolve().parents[1] / 'brief_signin_guard.py'
spec = importlib.util.spec_from_file_location('brief_signin_guard', HOOK)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)
TOOLS = {'Agent': 'prompt', 'mcp__t3-code__delegate_task': 'task'}
BROWSER_BRIEF = 'Use @Chrome and read skills/delegate-work/references/chrome.md. '
REAL_BRIEF = BROWSER_BRIEF + "Optional, only if already signed in to Vercel in this browser (don't sign in to Vercel)"


def event(tool, brief):
    return {'hook_event_name': 'PreToolUse', 'tool_name': tool,
            'tool_input': {TOOLS[tool]: brief}}


class BriefSigninGuardTest(unittest.TestCase):
    def run_hook(self, raw):
        result = subprocess.run([sys.executable, '-B', str(HOOK)], env=dict(os.environ, STARTER_SIGNIN_TOOLS='1'), input=raw,
                                text=True, capture_output=True, timeout=5)
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        return result.stdout

    def check_briefs(self, briefs, warn):
        for tool in TOOLS:
            for brief in briefs:
                with self.subTest(tool=tool, brief=brief):
                    payload = event(tool, brief)
                    self.assertEqual(bool(guard.has_restriction(payload)), warn)
                    output = self.run_hook(json.dumps(payload))
                    if warn:
                        self.assertEqual(json.loads(output), {'hookSpecificOutput': {
                            'hookEventName': 'PreToolUse', 'additionalContext': guard.REASON}})
                    else:
                        self.assertEqual(output, '')

    def test_real_vercel_brief_flagged_for_both_tools(self):
        self.check_briefs([REAL_BRIEF], True)

    def test_signin_restrictions_flagged(self):
        self.check_briefs([BROWSER_BRIEF + brief for brief in [
            "Don't sign in to Vercel.", 'Do not log in.', 'Never sign-in.',
            'Don’t signin.', 'Never login.', 'Proceed without signing in.',
            'Inspect without logging-in.', 'Proceed without signingin.',
            'Only if you’re already signed-in.', "Only if it's already loggedin.",
            'Only if you are already logged in.', 'Only if it is already signed in.',
            'If not signed in, stop.', 'If not logged-in, skip.',
            'If you’re not signedin, then report the blocker.',
            'If it is not logged in: report.', "Don't use the vault.",
            'Do not use 1Password.', 'Never use the Agents vault.',
            'DO NOT\nSIGN IN.', "Don't use the vault/1Password.",
        ]], True)

    def test_narrow_signin_and_change_restrictions_allowed(self):
        self.check_briefs([BROWSER_BRIEF + brief for brief in [
            "Don't sign in to another account.", 'Do not login to a different account.',
            'Never sign-in to another account.',
            "Don't sign in with a provider the login doesn't name.",
            'Do not log in with a provider the login does not name.',
            "Don't create an account.", 'Never type a password or code yourself.',
            "Don't change settings.", 'Do not make purchases or send messages.',
            'Inspect the deployment; sign in from the Agents vault if needed.',
            'Summarise the source files and run the focused checks.',
        ]], False)

    def test_allowance_does_not_mask_another_restriction(self):
        self.check_briefs([BROWSER_BRIEF + brief for brief in [
            "Don't sign in to another account. Don't sign in to Vercel.",
            "Don't change settings. Inspect without signing in.",
        ]], True)

    def test_s1_account_and_provider_restrictions_allowed(self):
        self.check_briefs(['Do not sign in to any other account.'], False)
        self.check_briefs([BROWSER_BRIEF + brief for brief in [
            'Do not sign in to any other account.',
            'Do not sign in to another account.',
            'Do not log in to a different account.',
            'Never sign in to the wrong account.',
            "Don't sign in to someone else's account.",
            'Do not log in to someone else’s account.',
            "Don't sign in with a provider the login doesn't name.",
            'Do not log in with an unnamed provider.',
        ]], False)

    def test_s2_required_signin_stops_allowed(self):
        self.check_briefs([
            'If no saved login matches, do not sign in; ask the user.',
        ], False)
        self.check_briefs([BROWSER_BRIEF + brief for brief in [
            'If no saved login matches, do not sign in; ask the user.',
            'If no login matches, do not sign in.',
            'When more than one saved login matches, do not sign in.',
            'Do not sign in if more than one login matches.',
            'If the tools refuse or fail, do not sign in.',
            'If the tool fails, never log in.',
            'If an image CAPTCHA appears, do not sign in.',
            'If there is an audio CAPTCHA, do not log in.',
            'When a puzzle CAPTCHA appears, never sign in.',
            'If a passkey is required, do not sign in.',
            'If the SMS helper fails, do not sign in.',
            'If phone-app push approval is required, do not sign in.',
            'If the sii lock is busy, do not sign in to SII; wait and retry.',
            'When the lock is held, never log in.',
            'Do not sign in to SII without the sii lock.',
            'Do not sign in until you hold the previred lock.',
            'Do not sign in before acquiring the SII lock.',
            'Never log in without holding the bank lock.',
            'Do not sign in before taking the eft-ftp lock.',
            'Do not sign in without having the lock.',
            'Do not sign in before getting the gmail lock.',
        ]], False)
        self.check_briefs([BROWSER_BRIEF + brief for brief in [
            'If no saved login matches, ask the user. Do not sign in.',
            'If the browser is signed out, do not sign in.',
            'If the browser is signed out, stop.',
            'When signed out, skip.',
            'If this browser is logged out, report the blocker.',
            'If not signed in, stop.',
            'Proceed only if already signed in.',
            'Proceed only when already signed in.',
            'Do not sign in; if no saved login matches, report the blocker.',
            'If not signed in; stop.',
            'If the sii lock is busy, wait. Do not sign in to SII.',
            'Do not sign in; release the lock when done.',
            'Use Chrome without signing in and release the lock when done.',
            'Do not sign in without asking, then take the lock.',
            'If an SMS code is required, do not sign in.',
            'If a text code is required, never log in.',
        ]], True)

    def test_s3_quotes_and_non_browser_briefs_ignored(self):
        self.check_briefs([
            'Test this rejected fixture: "Do not sign in to Vercel." No browser actions.',
            'Do not log in to the server; inspect local files.',
            'Do not sign in to Vercel.',
        ], False)
        self.check_briefs([BROWSER_BRIEF + brief for brief in [
            'Test this rejected fixture: "Do not sign in to Vercel." No browser actions.',
            'Test this rejected fixture: “Do not sign in to Vercel.”',
            "Test this rejected fixture: 'Do not sign in to Vercel.'",
            "Test this rejected fixture: 'Don't sign in to Vercel.'",
            'Test this rejected fixture: ‘Do not sign in to Vercel.’',
            'Test this rejected fixture: ‘Don’t sign in to Vercel.’',
            'Test this rejected fixture: "Do not\nsign in to Vercel."',
            'Test this rejected fixture: `Do not sign in to Vercel.`',
            'Test this rejected fixture: ```\nDo not sign in to Vercel.\n```',
        ]], False)
        self.check_briefs([
            prefix + ' Do not sign in to Vercel.'
            for prefix in ('Chrome.', '@Chrome.', 'Read chrome.md.',
                           'Use a browser.', 'Inspect the website sign-in.')
        ], True)
        self.check_briefs([
            BROWSER_BRIEF + 'Fixture: "Do not sign in to Vercel." Do not sign in.',
            BROWSER_BRIEF + "Use the user's account; don't sign in to Vercel.",
        ], True)

    def test_non_brief_tools_and_wrong_fields_ignored(self):
        for payload in (
                {'tool_name': 'Bash', 'tool_input': {'command': REAL_BRIEF, 'prompt': REAL_BRIEF}},
                {'tool_name': 'Read', 'tool_input': {'prompt': REAL_BRIEF}},
                {'tool_name': 'Agent', 'tool_input': {'task': REAL_BRIEF}},
                {'tool_name': 'mcp__t3-code__delegate_task', 'tool_input': {'prompt': REAL_BRIEF}}):
            with self.subTest(payload=payload):
                self.assertFalse(guard.has_restriction(payload))
                self.assertEqual(self.run_hook(json.dumps(payload)), '')

    def test_malformed_input_fails_open(self):
        for raw in ('{', 'null', '[]', '1', '"text"', '{}',
                    '{"tool_name": "Agent", "tool_input": null}',
                    '{"tool_name": "Agent", "tool_input": {"prompt": []}}',
                    '{"tool_name": [], "tool_input": {}}'):
            with self.subTest(raw=raw):
                self.assertEqual(self.run_hook(raw), '')


if __name__ == '__main__':
    unittest.main()
