#!/usr/bin/env python3
"""Flag sign-in restrictions for a check against the user’s instructions.

Inspects brief text only. This is a narrow heuristic, not an authorization
check; malformed hook input fails open.
"""

import os
import json
import re
import sys


REASON = (
    'Keep any restrictions the user set. Check the brief against the sign-in '
    'permissions granted for this task. The sign-in tools grant no authority.'
)
NEGATIVE = r"(?:don't|do not|never)"
SIGNIN = r'(?:sign[ -]?in|log[ -]?in)'
SIGNED_IN = r'(?:signed[ -]?in|logged[ -]?in)'
SUBJECT = r"(?:(?:you're|you are|it's|it is|(?:the|this) browser is)\s+)?"
# These restrict account/provider choice, rather than forbidding sign-in.
SAFE_TARGET = (
    r"(?:\s+(?:to|into)\s+(?:any other|another|a different|the wrong|someone else's)\s+account\b|"
    r"\s+with\s+(?:(?:a\s+)?provider\s+the\s+login\s+(?:doesn't|does not)\s+name|"
    r'(?:an?\s+)?unnamed\s+provider)\b)'
)
# Preserve contractions and possessives when removing single-quoted examples.
QUOTED = re.compile(r'"[^"]*"|“[^”]*”|`[^`]*`|(?<!\w)\'.*?\'(?!\w)|(?<!\w)‘.*?’(?!\w)', re.DOTALL)
BROWSER = re.compile(r'\b(?:chrome|browser)\b|\bwebsite\s+sign[ -]?ins?\b')
# These are the cases where Website sign-ins requires asking the user.
SAFE_CONDITION = re.compile(
    r'\b(?:if|when|for)\b[^.!?;]*\b(?:'
    r'no\s+(?:saved\s+)?login\s+matches|'
    r'more than one\s+(?:saved\s+)?login\s+matches|'
    r'(?:tools?|helpers?)\s+(?:refus(?:e[sd]?|ing)|fail(?:s|ed|ing)?)|'
    r'(?:image|audio|puzzle)\s+captcha|'
    # SMS codes come through the SMS helper, so only its failure counts (above).
    r'passkey|security key|(?:phone-app\s+)?push approval|'
    r'(?:\w+\s+)?lock\s+is\s+(?:busy|held|taken))\b|'
    # Waiting for a shared-session lock defers a sign-in rather than forbidding it.
    r'\b(?:without|before|until)\s+(?:you\s+)?'
    r'(?:(?:hold(?:ing)?|hav(?:e|ing)|acquir(?:e|ing)|tak(?:e|ing)|get(?:ting)?)\s+)?'
    r'(?:the\s+)?(?:[\w-]+\s+)?lock\b'
)
PATTERNS = tuple(re.compile(pattern) for pattern in (
    r'\b' + NEGATIVE + r'\s+' + SIGNIN + r'\b(?!' + SAFE_TARGET + r')',
    r'\bwithout\s+(?:signing[ -]?in|logging[ -]?in)\b(?!' + SAFE_TARGET + r')',
    r'\bonly (?:if|when)\s+' + SUBJECT + r'already\s+' + SIGNED_IN + r'\b',
    r'\b(?:if|when)\s+' + SUBJECT + r'(?:not\s+' + SIGNED_IN + r'|(?:signed|logged)[ -]?out)'
    + r'\s*[,;:-]?\s*(?:then\s+)?(?:stop|skip|report)\b',
    r'\b' + NEGATIVE + r'\s+use\s+(?:the\s+)?(?:1password|(?:agents\s+)?vault)\b',
))


def has_restriction(event):
    if not isinstance(event, dict):
        return False
    key = {'Agent': 'prompt', 'mcp__t3-code__delegate_task': 'task'}.get(event.get('tool_name'))
    inputs = event.get('tool_input')
    if key is None or not isinstance(inputs, dict):
        return False
    brief = inputs.get(key)
    if not isinstance(brief, str):
        return False
    brief = QUOTED.sub(' ', brief)
    brief = re.sub(r'\s+', ' ', brief.lower().replace('’', "'").replace('‘', "'"))
    if not BROWSER.search(brief):
        return False
    # Match whole sentences, but let a safe condition cover only the
    # semicolon clause where the restriction starts.
    for sentence in re.split(r'(?<=[.!?])\s+', brief):
        for pattern in PATTERNS:
            for match in pattern.finditer(sentence):
                start = sentence.rfind(';', 0, match.start()) + 1
                end = sentence.find(';', match.start())
                if not SAFE_CONDITION.search(sentence[start:end if end >= 0 else None]):
                    return True
    return False


def main():
    if os.environ.get('STARTER_SIGNIN_TOOLS') != '1':
        return 0
    try:
        if has_restriction(json.load(sys.stdin)):
            print(json.dumps({'hookSpecificOutput': {
                'hookEventName': 'PreToolUse',
                'additionalContext': REASON,
            }}))
    except Exception:
        # Malformed input or an internal failure must not break every tool call.
        pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
