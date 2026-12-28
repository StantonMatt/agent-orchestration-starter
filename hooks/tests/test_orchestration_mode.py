"""Router orchestration mode policy and SessionStart hook regressions, without network."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

HOOK = Path(__file__).resolve().parents[1] / 'orchestration_mode.py'
spec = importlib.util.spec_from_file_location('orchestration_mode', HOOK)
mode = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mode)
mode.PAUSE_FILE = Path('/nonexistent')  # Not this machine's own switch.

NOW = datetime(2026, 10, 15, 12, 0, tzinfo=timezone.utc)
CODEX = 'Orchestration mode: Codex + Claude (usable Codex accounts: a@example.test)'
UNKNOWN = 'Orchestration mode could not be determined: '


def base_url(request):
    return request.full_url.split('?', 1)[0]


def dashboard():
    return {
        'generated_at': NOW.isoformat(),
        'gateway': {
            'online': True,
            'accounts': [{
                'email': 'a@example.test', 'label': 'pro2', 'active': True, 'disabled': False,
                'access_state': 'enabled', 'auth_state': 'authenticated',
                'plan_type': 'pro', 'availability': {'state': 'ready'},
                'quota_error': None,
                'quota_checked_at': (NOW - timedelta(seconds=60)).isoformat(),
                'windows': [{
                    'slot': 'primary_window', 'status': 'allowed', 'label': 'Weekly',
                    'seconds': 604800, 'resets_at': int((NOW + timedelta(days=3)).timestamp()),
                    'measured_at': (NOW - timedelta(seconds=60)).isoformat(),
                }],
            }],
        },
    }


class ClassificationTest(unittest.TestCase):
    def setUp(self):
        self.data = dashboard()
        self.account = self.data['gateway']['accounts'][0]

    def classify(self):
        before = deepcopy(self.data)
        line = mode.classify(self.data, NOW)
        self.assertEqual(self.data, before, 'classification must not mutate the response')
        self.assertLess(len(line), 250)
        self.assertEqual(len(line.splitlines()), 1)
        return line

    def rejected(self, reason):
        self.assertEqual(self.classify(),
                         f'Orchestration mode: Claude only (no usable Codex account: a@example.test {reason})')

    def test_usable_pro_account(self):
        self.assertEqual(self.classify(), CODEX)
        self.assertEqual(mode.classify_mode(self.data, NOW), 'Codex + Claude')
        self.assertIsNone(mode.classify_mode({}, NOW))

    def test_email_preferred_over_label(self):
        self.account['label'] = 'old-plan-label'
        self.assertEqual(self.classify(), CODEX)

    def test_label_fallback_when_email_missing_or_empty(self):
        for email in (None, ''):
            with self.subTest(email=email):
                self.account['email'] = email
                self.assertEqual(self.classify(), CODEX.replace('a@example.test', 'pro2'))
        del self.account['email']
        self.assertEqual(self.classify(), CODEX.replace('a@example.test', 'pro2'))

    def test_account_index_fallback(self):
        del self.account['email']
        for label in (None, ''):
            with self.subTest(label=label):
                self.account['label'] = label
                self.assertEqual(self.classify(), CODEX.replace('a@example.test', 'account 1'))
        del self.account['label']
        self.assertEqual(self.classify(), CODEX.replace('a@example.test', 'account 1'))

    def test_control_characters_in_email_are_sanitised(self):
        self.account['email'] = 'a\x00@\x1bexample.test\n\t'
        self.assertEqual(self.classify(), CODEX)

    def test_inactive_ready_account_is_usable(self):
        self.account['active'] = False
        self.assertEqual(self.classify(), CODEX)

    def test_all_known_paid_plans(self):
        for plan in ('pro', 'plus', 'team', 'business', 'enterprise', 'edu', 'go', 'prolite', 'promax'):
            with self.subTest(plan=plan):
                self.account['plan_type'] = plan
                self.assertEqual(self.classify(), CODEX)

    def test_usable_account_does_not_need_a_minimum_remaining_percentage(self):
        window = self.account['windows'][0]
        for usage in ({}, {'remaining': 1}, {'used': 99}, {'remaining': 95}):
            with self.subTest(usage=usage):
                self.account['windows'][0] = dict(window, **usage)
                self.assertEqual(mode.classify_mode(self.data, NOW), 'Codex + Claude')

    def test_free_plan(self):
        self.account['plan_type'] = 'free'
        self.rejected('on the Free plan')

    def test_null_missing_and_unknown_plans(self):
        for plan in (None, '', '  '):
            with self.subTest(plan=plan):
                self.account['plan_type'] = plan
                self.rejected('unknown plan')
        for plan in ('future-plan', 'PRO'):
            with self.subTest(plan=plan):
                self.account['plan_type'] = plan
                self.rejected(f'unknown plan ({plan})')
        del self.account['plan_type']
        self.rejected('unknown plan')

    def test_turned_off_and_unconfirmed_routing(self):
        for change in ({'disabled': True}, {'access_state': 'disabled'},
                       {'access_state': 'disable_unconfirmed'}, {'access_state': None},
                       {'availability': {'state': 'disabled'}},
                       {'availability': {'state': 'disable_unconfirmed'}}):
            with self.subTest(change=change):
                self.data = dashboard()
                self.account = self.data['gateway']['accounts'][0]
                self.account.update(change)
                self.rejected('turned off for routing')

    def test_optional_access_state(self):
        del self.account['access_state']
        self.assertEqual(self.classify(), CODEX)

    def test_auth_not_authenticated(self):
        self.account['auth_state'] = 'signed_out'
        self.rejected('signed out')

    def test_availability_not_ready(self):
        for state in ('auth_required', 'quota_exhausted', 'rate_limited',
                      'provider_unavailable', 'unknown'):
            with self.subTest(state=state):
                self.account['availability']['state'] = state
                self.rejected(f'not ready ({state})')

    def test_on_credits_is_usable(self):
        self.account['availability'] = {'state': 'on_credits', 'scope': 'account'}
        self.account['windows'][0].update(status='rejected', remaining=0)
        self.assertEqual(mode.routing_mode(self.data, NOW), 'Codex + Claude')

    def test_model_scoped_cooldowns_are_usable(self):
        for state in ('rate_limited', 'provider_unavailable'):
            for active in (True, False):
                with self.subTest(state=state, active=active):
                    self.account['active'] = active
                    self.account['availability'] = {'state': state, 'scope': 'model'}
                    self.assertEqual(self.classify(), CODEX)

    def test_account_scoped_rate_limit_is_not_ready(self):
        self.account['availability'] = {'state': 'rate_limited', 'scope': 'account'}
        self.rejected('not ready (rate_limited)')

    def test_model_scoped_quota_exhaustion_is_not_ready(self):
        self.account['availability'] = {'state': 'quota_exhausted', 'scope': 'model'}
        self.rejected('not ready (quota_exhausted)')

    def test_inactive_account_scoped_provider_failure_is_not_ready(self):
        self.account['active'] = False
        self.account['availability'] = {'state': 'provider_unavailable', 'scope': 'account'}
        self.rejected('not ready (provider_unavailable)')

    def test_missing_availability(self):
        del self.account['availability']
        self.rejected('not ready (unknown)')

    def test_quota_error(self):
        self.account['quota_error'] = 'upstream failure with private details'
        self.rejected('quota error')

    def test_empty_quota_error_is_allowed(self):
        self.account['quota_error'] = ''
        self.assertEqual(self.classify(), CODEX)

    def test_missing_invalid_and_naive_quota_timestamps(self):
        for timestamp in (None, '', 'invalid', '2026-10-15T12:00:00'):
            with self.subTest(timestamp=timestamp):
                self.account['quota_checked_at'] = timestamp
                self.rejected('usage data stale')
        del self.account['quota_checked_at']
        self.rejected('usage data stale')

    def test_future_timestamp(self):
        self.account['quota_checked_at'] = (NOW + timedelta(seconds=31)).isoformat()
        self.rejected('usage data stale')

    def test_old_check_with_future_resets_is_usable(self):
        for seconds in (-30, 0, 181, 78 * 60, 2 * 86400):
            with self.subTest(age=seconds):
                self.account['quota_checked_at'] = (NOW - timedelta(seconds=seconds)).isoformat()
                self.assertEqual(self.classify(), CODEX)

    def test_passed_reset_is_stale(self):
        hourly = dict(self.account['windows'][0], slot='secondary_window', seconds=18000)
        self.account['windows'].append(hourly)
        for resets_at in (NOW.timestamp(), (NOW - timedelta(seconds=1)).timestamp()):
            with self.subTest(resets_at=resets_at):
                hourly['resets_at'] = resets_at
                self.rejected('usage data stale')
        hourly['resets_at'] = NOW.timestamp() + 0.5
        self.assertEqual(self.classify(), CODEX)

    def test_no_windows_is_stale(self):
        for windows in ([], None, 'bad', {}):
            with self.subTest(windows=windows):
                self.account['windows'] = windows
                self.rejected('usage data stale')
        del self.account['windows']
        self.rejected('usage data stale')

    def test_malformed_resets_at_is_stale(self):
        window = self.account['windows'][0]
        for resets_at in (True, None, '1793877315', float('nan'), float('inf'), [1793877315]):
            with self.subTest(resets_at=resets_at):
                window['resets_at'] = resets_at
                self.rejected('usage data stale')
        del window['resets_at']
        self.rejected('usage data stale')
        self.account['windows'] = [None]
        self.rejected('usage data stale')

    def test_generated_at_is_the_freshness_reference(self):
        self.data['generated_at'] = (NOW - timedelta(days=1)).isoformat()
        self.account['quota_checked_at'] = (NOW - timedelta(days=1, seconds=60)).isoformat()
        self.assertEqual(self.classify(), CODEX)
        self.data['generated_at'] = (NOW + timedelta(days=4)).isoformat()
        self.rejected('usage data stale')

    def test_invalid_generated_at_falls_back_to_local_utc_clock(self):
        for timestamp in (None, 'bad', '', '2026-10-15T12:00:00'):
            with self.subTest(timestamp=timestamp):
                self.data['generated_at'] = timestamp
                self.assertEqual(self.classify(), CODEX)
        del self.data['generated_at']
        self.assertEqual(self.classify(), CODEX)

    def test_utc_z_and_offset_timestamps(self):
        self.data['generated_at'] = '2026-10-15T12:00:00Z'
        self.account['quota_checked_at'] = '2026-10-15T08:59:00-03:00'
        self.assertEqual(self.classify(), CODEX)

    def test_offline_and_non_boolean_online(self):
        for online in (False, None, 1, 'true'):
            with self.subTest(online=online):
                self.data['gateway']['online'] = online
                self.assertEqual(self.classify(), UNKNOWN + 'gateway reported offline')

    def test_mixed_accounts_and_claude_accounts_ignored(self):
        free = dict(self.account, email='b@example.test', label='pro1', plan_type='free')
        self.data['gateway']['accounts'].insert(0, free)
        self.data['gateway']['claude_accounts'] = [dict(self.account, label='claude')]
        self.assertEqual(self.classify(), CODEX)

    def test_multiple_usable_accounts(self):
        self.data['gateway']['accounts'].append(dict(self.account, email='c@example.test', plan_type='plus'))
        self.assertEqual(self.classify(), CODEX.replace('a@example.test', 'a@example.test, c@example.test'))

    def test_first_failure_per_account(self):
        self.account.update(plan_type='free', auth_state='signed_out', disabled=True)
        self.data['gateway']['accounts'].append(dict(self.account, email='b@example.test', label='pro1', disabled=False,
                                                    auth_state='authenticated'))
        self.assertEqual(self.classify(), 'Orchestration mode: Claude only '
                         '(no usable Codex account: a@example.test turned off for routing; '
                         'b@example.test on the Free plan)')

    def test_no_codex_accounts(self):
        self.data['gateway']['claude_accounts'] = [self.account]
        self.data['gateway']['accounts'] = []
        self.assertEqual(self.classify(), 'Orchestration mode: Claude only (no Codex accounts)')

    def test_invalid_response_shapes_do_not_select_a_mode(self):
        for value in (None, [], {}, {'gateway': []},
                      {'gateway': {'online': True, 'accounts': 'bad'}},
                      {'gateway': {'online': True, 'accounts': [None]}}):
            with self.subTest(value=value):
                self.assertTrue(mode.classify(value, NOW).startswith(UNKNOWN))

    def test_long_or_multiline_labels_stay_one_short_line(self):
        del self.account['email']
        self.account['label'] = 'pro2\n\x1b' + 'x' * 300
        self.data['gateway']['accounts'] *= 20
        self.classify()

    def test_long_or_multiline_emails_stay_one_short_line(self):
        self.account['email'] = 'a\n\x1b' + 'x' * 300 + '@example.test'
        self.data['gateway']['accounts'] *= 20
        self.classify()


class ClaudeClassificationTest(unittest.TestCase):
    classify = ClassificationTest.classify
    rejected = ClassificationTest.rejected

    def setUp(self):
        ClassificationTest.setUp(self)
        self.gateway = self.data['gateway']
        self.gateway['checked_at'] = (NOW - timedelta(seconds=60)).isoformat()
        self.claude = {
            'key': 'claude.json', 'auth_index': 'claude-1', 'email': 'c@example.test',
            'disabled': False, 'status': 'active', 'routing_enabled': True,
            'runtime_available': True,
        }
        self.usage = {
            'provider': 'claude', 'key': 'claude.json', 'auth_index': 'claude-1',
            'email': 'c@example.test', 'status': 'ok', 'error': None,
            'checked_at': (NOW - timedelta(seconds=60)).isoformat(),
            'fresh_until': (NOW + timedelta(days=4)).isoformat(),
            'extra_usage': {'enabled': False},
            'windows': [{
                'kind': 'seven_day', 'seconds': 604800, 'used': 100, 'used_pct': 100,
                'remaining': 0, 'resets_at': (NOW + timedelta(days=3)).timestamp(),
                'measured_at': (NOW - timedelta(seconds=60)).isoformat(),
            }],
        }
        self.claude['_gateway_usage'] = self.usage
        self.gateway['claude_accounts'] = [self.claude]
        self.window = self.usage['windows'][0]

    def codex_only(self, reason):
        self.assertEqual(self.classify(), 'Orchestration mode: Codex only '
                         f'(no usable Claude account: c@example.test {reason})')

    def test_claude_disabled_and_routing_off(self):
        for change in ({'disabled': True}, {'status': 'disabled'}, {'routing_enabled': False}):
            with self.subTest(change=change):
                self.setUp()
                self.claude.update(change)
                del self.claude['_gateway_usage']
                self.codex_only('turned off for routing')

    def test_claude_runtime_unavailable(self):
        for change in ({'runtime_available': False}, {'status': 'error'}):
            with self.subTest(change=change):
                self.setUp()
                self.claude.update(change)
                del self.claude['_gateway_usage']
                self.codex_only('not ready (provider_unavailable)')

    def test_claude_shared_limit_exhaustion(self):
        for kind, label in (('five_hour', '5-hour'), ('seven_day', 'weekly')):
            for status in (None, 'rejected'):
                with self.subTest(kind=kind, status=status):
                    self.window.update(kind=kind, status=status)
                    self.codex_only(f'{label} limit exhausted')

    def test_claude_each_numeric_exhaustion_field(self):
        for field, value in (('used', 100), ('used_pct', 100), ('remaining', 0)):
            with self.subTest(field=field):
                self.setUp()
                for key in ('used', 'used_pct', 'remaining'):
                    self.window.pop(key)
                self.window[field] = value
                self.codex_only('weekly limit exhausted')

    def test_all_claude_accounts_must_be_blocked(self):
        other = dict(self.claude, email='d@example.test', disabled=True)
        self.gateway['claude_accounts'].append(other)
        self.assertEqual(self.classify(), 'Orchestration mode: Codex only '
                         '(no usable Claude account: c@example.test weekly limit exhausted; '
                         'd@example.test turned off for routing)')
        other.update(disabled=False, _gateway_usage=None)
        self.assertEqual(self.classify(), CODEX)

    def test_missing_or_malformed_claude_accounts_stays_mixed(self):
        for accounts in (None, [], 'bad', {}, [None], [self.claude, None], [{}]):
            with self.subTest(accounts=accounts):
                self.gateway['claude_accounts'] = accounts
                self.assertEqual(self.classify(), CODEX)
        del self.gateway['claude_accounts']
        self.assertEqual(self.classify(), CODEX)

    def test_stale_or_ambiguous_runtime_snapshot_stays_mixed(self):
        self.claude['disabled'] = True
        for checked in (None, 'bad', '2026-10-15T12:00:00',
                        (NOW + timedelta(seconds=1)).isoformat(),
                        (NOW - timedelta(seconds=901)).isoformat()):
            with self.subTest(checked=checked):
                self.gateway['checked_at'] = checked
                self.assertEqual(self.classify(), CODEX)
        del self.gateway['checked_at']
        self.assertEqual(self.classify(), CODEX)
        self.gateway['checked_at'] = (NOW - timedelta(seconds=900)).isoformat()
        self.codex_only('turned off for routing')

    def test_old_generated_at_does_not_revive_expired_claude_limit(self):
        self.data['generated_at'] = (NOW - timedelta(days=1)).isoformat()
        self.account['quota_checked_at'] = (NOW - timedelta(days=1, seconds=60)).isoformat()
        self.window['resets_at'] = (NOW - timedelta(seconds=1)).timestamp()
        self.assertEqual(self.classify(), CODEX)

    def test_near_limit_or_model_limit_stays_mixed(self):
        for change in ({'used': 99, 'used_pct': 99, 'remaining': 1, 'status': 'allowed_warning'},
                       {'kind': 'weekly_model'}, {'kind': 'seven_day_fable'}):
            with self.subTest(change=change):
                self.setUp()
                self.claude.update(near_limit=True, near_limit_windows=['seven_day'])
                self.window.update(change)
                self.assertEqual(self.classify(), CODEX)

    def test_recovery_history_is_not_a_current_cooldown(self):
        self.window.update(used=40, used_pct=40, remaining=60)
        for outcome in ('pending', 'failed', 'cleared', 'retried'):
            with self.subTest(outcome=outcome):
                self.claude['cooldown_recovery'] = {'outcome': outcome, 'completed_at': NOW.isoformat()}
                self.assertEqual(self.classify(), CODEX)

    def test_missing_invalid_and_failed_usage_stays_mixed(self):
        for usage in (None, [], {}, dict(self.usage, status='stale'),
                      dict(self.usage, status='error'), dict(self.usage, error='private details'),
                      dict(self.usage, checked_at=None), dict(self.usage, checked_at='bad'),
                      dict(self.usage, checked_at='2026-10-15T12:00:00'),
                      dict(self.usage, checked_at=(NOW + timedelta(seconds=1)).isoformat()),
                      dict(self.usage, windows=None), dict(self.usage, windows=[None])):
            with self.subTest(usage=usage):
                self.claude['_gateway_usage'] = usage
                self.assertEqual(self.classify(), CODEX)
        del self.claude['_gateway_usage']
        self.assertEqual(self.classify(), CODEX)

    def test_unambiguous_full_usage_account_fallback(self):
        self.gateway['usage_accounts'] = [self.usage]
        self.codex_only('weekly limit exhausted')
        del self.claude['_gateway_usage']
        self.codex_only('weekly limit exhausted')
        self.gateway['usage_accounts'].append(dict(self.usage))
        self.assertEqual(self.classify(), CODEX)

    def test_usage_binding_and_conflicts_stay_mixed(self):
        for key in ('provider', 'key', 'auth_index', 'email'):
            with self.subTest(key=key):
                self.setUp()
                self.usage[key] = 'other'
                self.assertEqual(self.classify(), CODEX)
        for key in ('key', 'auth_index', 'email'):
            with self.subTest(missing=key):
                self.setUp()
                del self.claude[key]
                self.assertEqual(self.classify(), CODEX)
        for rows in (None, 'bad', [None], [], [dict(self.usage, checked_at=NOW.isoformat())]):
            with self.subTest(rows=rows):
                self.setUp()
                self.gateway['usage_accounts'] = rows
                self.assertEqual(self.classify(), CODEX)

    def test_invalid_expired_or_implausible_reset_stays_mixed(self):
        for reset in (None, True, '1793877315', float('nan'), float('inf'), 10 ** 1000,
                      NOW.timestamp(), NOW.timestamp() - 1,
                      (NOW + timedelta(days=9)).timestamp()):
            with self.subTest(reset=reset):
                self.window['resets_at'] = reset
                self.assertEqual(self.classify(), CODEX)

    def test_ambiguous_window_fields_stay_mixed(self):
        for change in ({'invalid_reset': True}, {'measured_at': None},
                       {'measured_at': '2026-10-15T12:00:00'},
                       {'measured_at': (NOW + timedelta(seconds=1)).isoformat()},
                       {'remaining': 1}, {'used': 99}, {'status': 'allowed_warning'},
                       {'status': 'allowed'}, {'status': 'future-status'}, {'used': True},
                       {'used': float('nan')}, {'used': float('inf')}, {'used': 10 ** 1000},
                       {'used': '100'}, {'used': None}, {'used': -1}, {'used': 101}):
            with self.subTest(change=change):
                self.setUp()
                self.window.update(change)
                self.assertEqual(self.classify(), CODEX)
        self.setUp()
        self.usage['windows'].append(dict(self.window))
        self.assertEqual(self.classify(), CODEX)

    def test_established_window_valid_until_reset_without_fresh_until_extension(self):
        self.usage['checked_at'] = (NOW - timedelta(days=2)).isoformat()
        self.window['measured_at'] = self.usage['checked_at']
        self.usage['fresh_until'] = (NOW - timedelta(days=1)).isoformat()
        self.codex_only('weekly limit exhausted')
        self.window['resets_at'] = NOW.timestamp()
        self.usage['fresh_until'] = (NOW + timedelta(days=3)).isoformat()
        self.assertEqual(self.classify(), CODEX)

    def test_extra_paid_usage_stays_mixed(self):
        for extra in ({'enabled': True}, {}, None, 'bad'):
            with self.subTest(extra=extra):
                self.usage['extra_usage'] = extra
                if extra is None:
                    self.codex_only('weekly limit exhausted')
                else:
                    self.assertEqual(self.classify(), CODEX)

    def test_plus_with_unusable_claude_is_codex_only(self):
        self.account['plan_type'] = 'plus'
        self.codex_only('weekly limit exhausted')
        self.claude['disabled'] = True
        self.codex_only('turned off for routing')

    def test_plus_with_usable_claude_is_mixed(self):
        self.account['plan_type'] = 'plus'
        self.window.update(used=40, used_pct=40, remaining=60)
        self.assertEqual(self.classify(), CODEX)

    def test_no_usable_codex_still_claude_only(self):
        self.account['windows'][0].update(remaining=5)
        self.claude['disabled'] = True
        self.assertEqual(mode.classify_mode(self.data, NOW), 'Codex only')
        self.assertEqual(mode.routing_mode(self.data, NOW), 'Codex only')
        self.account['disabled'] = True
        self.assertEqual(mode.classify_mode(self.data, NOW), 'Claude only')
        self.assertEqual(mode.routing_mode(self.data, NOW), 'Claude only')
        self.rejected('turned off for routing')
        self.gateway['accounts'] = []
        self.assertEqual(self.classify(), 'Orchestration mode: Claude only (no Codex accounts)')


class FetchTest(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {}, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)

    @staticmethod
    def response(value=None, status=200, raw=None):
        response = io.BytesIO(raw if raw is not None else json.dumps(value).encode())
        response.status = status
        return response

    def test_read_only_request_headers_and_timeout(self):
        opener = Mock(return_value=self.response(dashboard()))
        self.assertEqual(mode.fetch_dashboard(opener=opener), dashboard())
        request = opener.call_args.args[0]
        self.assertEqual(base_url(request), 'http://127.0.0.1:8320/api/overview')
        self.assertEqual(request.get_method(), 'GET')
        self.assertEqual(dict((k.lower(), v) for k, v in request.header_items()),
                         {'x-router-request': '1'})
        self.assertEqual(opener.call_args.kwargs['timeout'], 3)
        opener.assert_called_once()

    def test_first_url_fails_second_succeeds(self):
        opener = Mock(side_effect=[URLError('name resolution failed'), self.response(dashboard())])
        urls = ['https://one.example.test/api/overview', 'https://two.example.test/api/overview']
        self.assertEqual(mode.fetch_dashboard(urls, opener), dashboard())
        self.assertEqual([base_url(call.args[0]) for call in opener.call_args_list], urls)

    def test_requests_only_recent_usage_history(self):
        opener = Mock(return_value=self.response(dashboard()))
        mode.fetch_dashboard(opener=opener)
        query = parse_qs(urlsplit(opener.call_args.args[0].full_url).query)
        since = datetime.fromisoformat(query['since'][0].replace('Z', '+00:00'))
        self.assertIsNotNone(since.tzinfo)
        self.assertLess(abs((datetime.now(timezone.utc) - since).total_seconds()), 60)

    def test_unreachable_fetch_raises(self):
        opener = Mock(side_effect=URLError(TimeoutError('timed out')))
        with self.assertRaisesRegex(mode.DashboardError, 'router dashboard unreachable: timed out'):
            mode.fetch_dashboard(opener=opener)
        opener.assert_called_once()

    def test_custom_url_disables_fallback(self):
        os.environ['ORCHESTRATION_MODE_URL'] = 'http://example.test/overview'
        opener = Mock(return_value=self.response(dashboard()))
        mode.fetch_dashboard(opener=opener)
        self.assertEqual(base_url(opener.call_args.args[0]), 'http://example.test/overview')
        opener.assert_called_once()

    def test_non_200_status_has_no_mode_and_does_not_retry(self):
        for response in (self.response(status=503),
                         HTTPError('http://127.0.0.1:8320/api/overview', 401, 'Unauthorized', {}, io.BytesIO())):
            with self.subTest(response=response):
                opener = Mock(side_effect=response) if isinstance(response, Exception) else Mock(return_value=response)
                with self.assertRaisesRegex(mode.DashboardError, 'router dashboard HTTP (503|401)'):
                    mode.fetch_dashboard(opener=opener)
                opener.assert_called_once()

    def test_bad_json_and_encoding_do_not_retry(self):
        for raw in (b'not JSON', b'\xff'):
            with self.subTest(raw=raw):
                opener = Mock(return_value=self.response(raw=raw))
                with self.assertRaisesRegex(mode.DashboardError, 'invalid JSON'):
                    mode.fetch_dashboard(opener=opener)
                opener.assert_called_once()

    def test_deadline_bounds_a_stalled_request(self):
        def stalled(*args, **kwargs):
            time.sleep(10)
        with patch.object(mode, 'REQUEST_TIMEOUT', 0.02):
            started = time.monotonic()
            with self.assertRaisesRegex(mode.DashboardError, 'timed out'):
                mode.fetch_dashboard(opener=stalled)
            self.assertLess(time.monotonic() - started, 1)


class InterfaceTest(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        env = patch.dict(os.environ, {'HOME': home.name}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.snapshot = Path(home.name) / '.local/state/router-orchestration/mode.json'

    def invoke(self, args=(), fetch=None):
        output = io.StringIO()
        with patch.object(sys, 'stdin', io.StringIO('{}')), patch.object(sys, 'stdout', output):
            result = mode.main(list(args), fetch=fetch or (lambda: dashboard()), now=NOW)
        self.assertEqual(result, 0)
        self.assertEqual(len(output.getvalue().splitlines()), 1)
        return output.getvalue()

    def test_hook_json_shape(self):
        self.assertEqual(json.loads(self.invoke()), {'hookSpecificOutput': {
            'hookEventName': 'SessionStart', 'additionalContext': CODEX,
        }})

    def test_status_output(self):
        self.assertEqual(self.invoke(['--status']), CODEX + '\n')

    def test_static_setup_and_environment_override_skip_dashboard(self):
        rules = Path.home() / '.claude/CLAUDE.md'
        rules.parent.mkdir()
        fetch = Mock(return_value=dashboard())
        for name in mode.SNAPSHOT_MODES:
            rules.write_text('## Setups\n\nActive setup: ' + name + '\n')
            self.assertEqual(self.invoke(['--status'], fetch), 'Orchestration mode: ' + name + '\n')
        os.environ['ORCHESTRATION_MODE'] = 'Codex only'
        self.assertEqual(self.invoke(['--status'], fetch), 'Orchestration mode: Codex only\n')
        os.environ['ORCHESTRATION_MODE'] = 'invalid'
        self.assertEqual(self.invoke(['--status'], fetch), UNKNOWN + 'invalid configured setup\n')
        fetch.assert_not_called()

    def test_local_mode_uses_only_fresh_observations(self):
        self.snapshot.parent.mkdir(parents=True)
        fetch = Mock(return_value=dashboard())
        for name, age in [('Codex + Claude', 0), ('Codex only', 60), ('Claude only', 180)]:
            checked = (NOW - timedelta(seconds=age)).isoformat()
            self.snapshot.write_text(json.dumps({'mode': name, 'checked_at': checked}))
            expected = 'Orchestration mode: ' + name
            self.assertEqual(self.invoke(['--status'], fetch), expected + '\n')
            self.assertEqual(json.loads(self.invoke(fetch=fetch))['hookSpecificOutput']['additionalContext'], expected)
        fetch.assert_not_called()

    def test_unusable_local_mode_never_fetches_or_echoes_fields(self):
        os.environ['ORCHESTRATION_MODE'] = 'Claude only'
        self.snapshot.parent.mkdir(parents=True)
        fetch = Mock(return_value=dashboard())
        record = {'mode': 'Codex only', 'checked_at': NOW.isoformat()}
        for value in (None, '{', {}, [], dict(record, mode='private'), dict(record, extra='private'),
                      dict(record, mode='Codex + Claude · Reserve (private)'),
                      dict(record, checked_at='invalid'), dict(record, checked_at=NOW.replace(tzinfo=None).isoformat()),
                      dict(record, checked_at=(NOW + timedelta(seconds=1)).isoformat()),
                      dict(record, checked_at=(NOW - timedelta(seconds=181)).isoformat())):
            with self.subTest(value=value):
                if value is not None:
                    self.snapshot.write_text(value if isinstance(value, str) else json.dumps(value))
                line = self.invoke(['--status'], fetch)
                self.assertTrue(line.startswith(UNKNOWN))
                self.assertNotIn('private', line)
        fetch.assert_not_called()

    def test_unreachable_hook_reports_no_mode(self):
        with patch.object(sys, 'platform', 'linux'):
            output = self.invoke(fetch=Mock(side_effect=mode.DashboardError('router dashboard unreachable: timed out')))
        self.assertEqual(json.loads(output)['hookSpecificOutput']['additionalContext'],
                         UNKNOWN + 'router dashboard unreachable: timed out')

    def test_unexpected_exception_still_exits_zero(self):
        for args in ([], ['--status']):
            with self.subTest(args=args):
                output = self.invoke(args, fetch=Mock(side_effect=RuntimeError('private details\n')))
                line = output.strip() if args else json.loads(output)['hookSpecificOutput']['additionalContext']
                self.assertEqual(line, UNKNOWN + 'unexpected error (RuntimeError)')

    def test_hook_does_not_wait_for_stdin_eof(self):
        script = '''
import importlib.util
from datetime import datetime, timezone
spec = importlib.util.spec_from_file_location('mode', %r)
mode = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mode)
raise SystemExit(mode.main([], fetch=lambda: {'gateway': {'online': True, 'accounts': []}},
                           now=datetime.now(timezone.utc)))
''' % str(HOOK)
        process = subprocess.Popen([sys.executable, '-B', '-c', script], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            process.stdin.write(b'{}')
            process.stdin.flush()  # Leave the input open, as a stalled caller might.
            self.assertEqual(process.wait(timeout=2), 0)
            self.assertEqual(json.loads(process.stdout.read())['hookSpecificOutput']['additionalContext'],
                             'Orchestration mode: Claude only (no Codex accounts)')
            self.assertEqual(process.stderr.read(), b'')
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=2)
            process.stdin.close()
            process.stdout.close()
            process.stderr.close()


class PausedOpenAITest(unittest.TestCase):
    def test_paused_means_claude_only_without_the_dashboard(self):
        with patch.object(mode, 'PAUSE_FILE', HOOK), patch('sys.stdout', io.StringIO()) as out:
            self.assertEqual(mode.routing_mode(dashboard(), NOW), 'Claude only')
            mode.main(['--status'], fetch=Mock(side_effect=AssertionError('no request needed')))
        self.assertEqual(out.getvalue(), 'Orchestration mode: Claude only '
                                         '(OpenAI paused by the user, except Terra for Chrome)\n')

    def test_guard_refuses_codex_targets_only_while_paused(self):
        def refused(inputs, pause=HOOK):
            with patch.object(mode, 'PAUSE_FILE', pause), patch('sys.stdout', io.StringIO()) as out, \
                    patch('sys.stdin', io.StringIO(json.dumps({'tool_input': inputs}))):
                mode.guard()
            return '"deny"' in out.getvalue()
        astra = {'target': {'providerInstanceId': 'codex', 'model': 'gpt-6.3-astra'}}
        for inputs in (astra, {'target': {'model': 'gpt-6.3-astra'}}, {'target': {'providerInstanceId': 'codex'}},
                       {'threads': [{'title': 'x'}, astra]},
                       {'modelSelection': {'instanceId': 'codex_direct', 'model': 'gpt-6.3-astra'}}):
            self.assertTrue(refused(inputs), inputs)
            self.assertFalse(refused(inputs, Path('/nonexistent')), inputs)
        for inputs in ({'task': 'x'}, {'threadId': 'x'},
                       {'target': {'providerInstanceId': 'codex', 'model': 'gpt-6.1-terra'}},
                       {'target': {'providerInstanceId': 'claudeAgent', 'model': 'claude-opus-5-6'}},
                       {'modelSelection': {'instanceId': 'antigravity', 'model': 'gemini-4-neon'}}):
            self.assertFalse(refused(inputs), inputs)


if __name__ == '__main__':
    unittest.main()
