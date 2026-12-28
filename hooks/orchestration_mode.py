#!/usr/bin/env python3
"""Report router-backed provider availability to a Claude Code SessionStart hook.

Run with --status to recheck the mode mid-session. Use the dashboard, a local snapshot or an explicit setup.
Run with --guard as a PreToolUse hook: while OpenAI is paused, it refuses T3 calls that pick Codex,
except Terra.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import signal
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

DEFAULT_URLS = ('http://127.0.0.1:8320/api/overview',)
REQUEST_TIMEOUT = 3
MAX_RESPONSE_BYTES = 1024 * 1024
MAX_LINE_LENGTH = 240
PAID_PLANS = {'pro', 'plus', 'team', 'business', 'enterprise', 'edu', 'go', 'prolite', 'promax'}
UNKNOWN = 'Orchestration mode could not be determined: '
MIXED = 'Codex + Claude'
SNAPSHOT_MODES = (MIXED, 'Codex only', 'Claude only')
# `openai-use off` creates this file, `openai-use on` removes it.
PAUSE_FILE = Path.home() / '.local/state/openai-paused'
PAUSED = 'OpenAI paused by the user, except Terra for Chrome'


class DashboardError(Exception):
    """A short, user-facing reason why the dashboard cannot determine a mode."""


def short_text(value, limit=MAX_LINE_LENGTH):
    text = ' '.join(str(value).split())
    text = ''.join(character for character in text if character.isprintable())
    return text if len(text) <= limit else text[:limit - 1] + '…'


def timestamp(value):
    """Accept timezone-aware ISO8601 values; an unzoned timestamp is ambiguous."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def usage_current(account, reference):
    """A usage reading stays valid until each of its windows resets; stricter than the dashboard on purpose."""
    checked = timestamp(account.get('quota_checked_at'))
    if checked is None or (checked - reference).total_seconds() > 30:
        return False
    windows = account.get('windows')
    if not isinstance(windows, list) or not windows:
        return False
    for window in windows:
        resets_at = window.get('resets_at') if isinstance(window, dict) else None
        if (isinstance(resets_at, bool) or not isinstance(resets_at, (int, float))
                or not math.isfinite(resets_at) or resets_at <= reference.timestamp()):
            return False
    return True


def account_reason(account, reference):
    """Return the first failed usability check, or None for a usable account."""
    availability = account.get('availability')
    state = availability.get('state') if isinstance(availability, dict) else None
    scope = availability.get('scope') if isinstance(availability, dict) else None
    if (account.get('disabled') is True
            or ('access_state' in account and account['access_state'] != 'enabled')
            or state in ('disabled', 'disable_unconfirmed')):
        return 'turned off for routing'
    if account.get('auth_state') != 'authenticated':
        return 'signed out'
    plan = account.get('plan_type')
    if plan == 'free':
        return 'on the Free plan'
    if not isinstance(plan, str) or plan not in PAID_PLANS:
        return f'unknown plan ({short_text(plan, 40)})' if isinstance(plan, str) and plan.strip() else 'unknown plan'
    # on_credits: windows are spent but the dashboard confirmed credits will be billed.
    if state not in ('ready', 'on_credits') and not (state in ('rate_limited', 'provider_unavailable')
                                                     and scope == 'model'):
        return f'not ready ({short_text(state or "unknown", 40)})'
    if account.get('quota_error') not in (None, ''):
        return 'quota error'
    if not usage_current(account, reference):
        return 'usage data stale'
    return None


def finite_number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def claude_usage(account, gateway):
    """Use only an unambiguous credential-bound observation, never an email-only join."""
    def matches(row):
        return (isinstance(row, dict) and row.get('provider') == 'claude'
                and all(isinstance(account.get(key), str) and account[key]
                        and row.get(key) == account[key] for key in ('key', 'auth_index'))
                and isinstance(account.get('email'), str) and bool(account['email'])
                and str(row.get('email') or '').casefold() == account['email'].casefold())

    bound = account.get('_gateway_usage')
    if 'usage_accounts' not in gateway:
        return bound if matches(bound) else None
    rows = gateway['usage_accounts']
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        return None
    rows = [row for row in rows if matches(row)]
    if len(rows) != 1 or (bound is not None and bound != rows[0]):
        return None
    return rows[0]


def claude_reason(account, gateway, reference):
    """Return a proven account-wide block; None also covers unknown availability."""
    if (account.get('disabled') is True or account.get('status') == 'disabled'
            or account.get('routing_enabled') is False):
        return 'turned off for routing'
    # These are the producer's account-wide availability signals. Recovery
    # history and model-only cooldowns do not prove the whole account is blocked.
    if account.get('runtime_available') is False or account.get('status') == 'error':
        return 'not ready (provider_unavailable)'
    usage = claude_usage(account, gateway)
    if not usage or usage.get('status') != 'ok' or usage.get('error') not in (None, ''):
        return None
    checked = timestamp(usage.get('checked_at'))
    if checked is None or checked > reference:
        return None
    extra = usage.get('extra_usage')
    if extra is not None and (not isinstance(extra, dict) or extra.get('enabled') is not False):
        return None  # Extra paid usage may still accept work after a shared limit.
    windows = usage.get('windows')
    if not isinstance(windows, list) or any(not isinstance(row, dict) for row in windows):
        return None
    for kind, label in (('five_hour', '5-hour'), ('seven_day', 'weekly')):
        rows = [row for row in windows if row.get('kind') == kind]
        if len(rows) != 1:
            continue
        row = rows[0]
        measured = timestamp(row.get('measured_at', usage.get('checked_at')))
        reset = row.get('resets_at')
        # Like the router's window_fresh, a measured window lasts until its
        # reset (at most eight days). fresh_until cannot extend it past reset.
        if (measured is None or measured > reference or row.get('invalid_reset')
                or not finite_number(reset)
                or not reference.timestamp() < reset <= measured.timestamp() + 8 * 86400):
            continue
        values = [row[key] for key in ('used', 'used_pct', 'remaining') if key in row]
        if not values or any(not finite_number(value) or not 0 <= value <= 100 for value in values):
            continue
        # Any contradictory positive allowance or warning leaves the mode mixed.
        if (all(row[key] == 100 for key in ('used', 'used_pct') if key in row)
                and ('remaining' not in row or row['remaining'] == 0)
                and row.get('status') in (None, 'rejected')):
            return f'{label} limit exhausted'
    return None


def claude_rejections(gateway, now):
    """Require a recent runtime snapshot and proof for every configured account."""
    checked = timestamp(gateway.get('checked_at'))
    if checked is None or not 0 <= (now - checked).total_seconds() <= 900:
        return []
    accounts = gateway.get('claude_accounts')
    if not isinstance(accounts, list) or not accounts or any(not isinstance(row, dict) for row in accounts):
        return []
    rejected = []
    for index, account in enumerate(accounts, 1):
        reason = claude_reason(account, gateway, now)
        if reason is None:
            return []
        label = short_text(account.get('email') or account.get('label') or f'account {index}', 60)
        rejected.append(f'{label} {reason}')
    return rejected


def _decision(data, now):
    """Keep the provider choice separate from the local diagnostic detail."""
    if PAUSE_FILE.exists():
        return 'Claude only', PAUSED
    if not isinstance(data, dict) or not isinstance(data.get('gateway'), dict):
        return None, 'invalid dashboard response'
    gateway = data['gateway']
    if gateway.get('online') is not True:
        return None, 'gateway reported offline'
    accounts = gateway.get('accounts', [])
    if not isinstance(accounts, list) or any(not isinstance(account, dict) for account in accounts):
        return None, 'invalid Codex accounts'
    reference = timestamp(data.get('generated_at')) or now
    usable, rejected = [], []
    for index, account in enumerate(accounts, 1):
        label = short_text(account.get('email') or account.get('label') or f'account {index}', 60)
        reason = account_reason(account, reference)
        if reason is None:
            usable.append(label)
        else:
            rejected.append(f'{label} {reason}')
    if usable:
        claude = claude_rejections(gateway, now)
        if claude:
            return 'Codex only', f'no usable Claude account: {"; ".join(claude)}'
        return MIXED, f'usable Codex accounts: {", ".join(usable)}'
    if rejected:
        return 'Claude only', f'no usable Codex account: {"; ".join(rejected)}'
    return 'Claude only', 'no Codex accounts'


def routing_mode(data, now):
    """Return the public routing label without account details."""
    return _decision(data, now)[0]


classify_mode = routing_mode  # older senders


def classify(data, now):
    mode, detail = _decision(data, now)
    if mode is None:
        return UNKNOWN + detail
    return short_text(f'Orchestration mode: {mode} ({detail})')


def configured_mode():
    """Honor a manual selection on hosts without a dashboard, including older installs."""
    setup = os.environ.get('ORCHESTRATION_MODE')
    if setup is None:
        try:
            rules = (Path.home() / '.claude/CLAUDE.md').read_text(encoding='utf-8')
        except FileNotFoundError:
            return None
        match = re.search(r'^Active setup:(.*)$', rules, re.M)
        if not match:
            return None
        setup = match.group(1).strip()
    if setup not in SNAPSHOT_MODES:
        return UNKNOWN + 'invalid configured setup'
    return 'Orchestration mode: ' + setup


def snapshot_mode(path, now):
    """Only an absent opt-in directory permits contacting the dashboard."""
    try:
        path.parent.stat()
    except FileNotFoundError:
        return None
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return UNKNOWN + 'local snapshot unavailable'
    if (not isinstance(data, dict) or data.keys() != {'mode', 'checked_at'}
            or data['mode'] not in SNAPSHOT_MODES):
        return UNKNOWN + 'invalid local snapshot'
    checked = timestamp(data['checked_at'])
    now = now or datetime.now(timezone.utc)
    if checked is None or not 0 <= (now - checked).total_seconds() <= 180:
        return UNKNOWN + 'invalid or stale local snapshot'
    return 'Orchestration mode: ' + data['mode']


@contextmanager
def request_deadline():
    """Bound DNS, connect and body reads together, including a stalled response."""
    def expired(signum, frame):
        raise TimeoutError('timed out')
    previous_handler = signal.signal(signal.SIGALRM, expired)
    previous_timer = signal.setitimer(signal.ITIMER_REAL, REQUEST_TIMEOUT)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous_handler)
        signal.setitimer(signal.ITIMER_REAL, *previous_timer)


def fetch_dashboard(urls=None, opener=None):
    """Fetch one overview; try the fallback only after a connection failure."""
    if urls is None:
        override = os.environ.get('ORCHESTRATION_MODE_URL')
        urls = (override,) if override else DEFAULT_URLS
    opener = opener or urlopen
    # Without `since`, the overview includes all usage history and outgrows the size cap.
    since = 'since=' + quote(datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'))
    reason = 'no dashboard URL'
    for url in urls:
        url += ('&' if '?' in url else '?') + since
        request = Request(url, headers={'X-Router-Request': '1'}, method='GET')
        try:
            with request_deadline(), opener(request, timeout=REQUEST_TIMEOUT) as response:
                if response.status != 200:
                    raise DashboardError(f'router dashboard HTTP {response.status}')
                raw = response.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise DashboardError('router dashboard response too large')
                try:
                    return json.loads(raw)
                except (ValueError, UnicodeError):
                    raise DashboardError('router dashboard returned invalid JSON') from None
        except HTTPError as error:
            error.close()
            raise DashboardError(f'router dashboard HTTP {error.code}') from None
        except (URLError, OSError) as error:
            cause = error.reason if isinstance(error, URLError) else error
            reason = 'timed out' if isinstance(cause, TimeoutError) else short_text(cause, 100)
    raise DashboardError(f'router dashboard unreachable: {reason}')


def discard_stdin():
    """Consume available hook input without waiting for a caller to close its pipe."""
    try:
        descriptor = sys.stdin.fileno()
        blocking = os.get_blocking(descriptor)
        try:
            os.set_blocking(descriptor, False)
            os.read(descriptor, 65536)
        finally:
            os.set_blocking(descriptor, blocking)
    except (OSError, ValueError):
        pass  # Empty/unavailable input does not affect the mode.


def main(args=None, *, fetch=None, now=None):
    args = sys.argv[1:] if args is None else args
    status = '--status' in args
    try:
        if not status:
            discard_stdin()
        if args not in ([], ['--status']):
            raise DashboardError('unsupported arguments')
        line = (classify(None, now) if PAUSE_FILE.exists() else
                snapshot_mode(Path.home() / '.local/state/router-orchestration/mode.json', now))
        if line is None:
            line = configured_mode()
        if line is None:
            data = (fetch or fetch_dashboard)()
            line = classify(data, now if now is not None else datetime.now(timezone.utc))
    except DashboardError as error:
        if sys.platform == "darwin" and str(error).startswith("router dashboard unreachable:"):
            line = (UNKNOWN + "gateway unreachable. If configured, use codex_direct for Terra "
                    "and claudeAgent_direct for Claude on this Mac.")
        else:
            line = UNKNOWN + str(error)
    except Exception as error:
        line = UNKNOWN + f'unexpected error ({type(error).__name__})'
    line = short_text(line)
    if status:
        print(line)
    else:
        print(json.dumps({'hookSpecificOutput': {
            'hookEventName': 'SessionStart', 'additionalContext': line,
        }}))
    return 0


def guard():
    """Refuse a helper, thread or model switch on Codex, except Terra, while OpenAI is paused."""
    try:
        inputs = json.load(sys.stdin)['tool_input']
        targets = [item.get('target') or item.get('modelSelection') or {}
                   for item in (inputs, *inputs.get('threads', []))]
        codex = any(str(target.get('providerInstanceId') or target.get('instanceId') or target.get('driverKind')
                        or target.get('model')).startswith(('codex', 'gpt-'))
                    and 'terra' not in str(target.get('model')) for target in targets)
        if codex and PAUSE_FILE.exists():
            print(json.dumps({'hookSpecificOutput': {
                'hookEventName': 'PreToolUse',
                'permissionDecision': 'deny',
                'permissionDecisionReason': PAUSED + ' (`openai-use status`). Use the "Claude only" column of your '
                'Models table instead, on `claudeAgent`: `claude-opus-5-6` xhigh for Astra\'s design work and '
                '`claude-fable-5-2` for advice. Terra still drives Chrome: name its model in the call.',
            }}))
    except Exception:
        pass
    return 0


if __name__ == '__main__':
    sys.exit(guard() if sys.argv[1:] == ['--guard'] else main())
