"""Decision logic and safety paths of bin/chrome-relaunch-when-quiet."""
import contextlib
import datetime as dt
import io
import json
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import plistlib
import signal
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader('chrome_relaunch', str(ROOT / 'bin/chrome-relaunch-when-quiet'))
spec = importlib.util.spec_from_loader(loader.name, loader)
relauncher = importlib.util.module_from_spec(spec)
sys.modules[loader.name] = relauncher  # dataclasses look the module up
loader.exec_module(relauncher)


_temp = tempfile.TemporaryDirectory()
relauncher.PENDING = Path(_temp.name) / 'pending.json'  # never the real cache


def tearDownModule():
    _temp.cleanup()


def at(hour, minute=0):
    return dt.datetime(2026, 12, 3, hour, minute).astimezone()


class DecisionTest(unittest.TestCase):
    def test_time_window(self):
        self.assertFalse(relauncher.in_window(at(2, 59)))
        self.assertTrue(relauncher.in_window(at(3, 0)))
        self.assertTrue(relauncher.in_window(at(4, 59)))
        self.assertFalse(relauncher.in_window(at(5, 0)))
        self.assertFalse(relauncher.in_window(at(15, 0)))

    def test_version_comparison(self):
        self.assertTrue(relauncher.is_outdated('Google Chrome 158.0.8127.107 ', '158.0.8127.36'))
        self.assertTrue(relauncher.is_outdated('159.0.1.0', '158.9.9999.99'))
        self.assertFalse(relauncher.is_outdated('158.0.8127.107', '158.0.8127.107'))
        self.assertFalse(relauncher.is_outdated('158.0.8127.36', '158.0.8127.107'))
        self.assertFalse(relauncher.is_outdated(None, '158.0.8127.36'))
        self.assertFalse(relauncher.is_outdated('158.0.8127.107', None))
        self.assertFalse(relauncher.is_outdated('garbage', '158.0.8127.36'))

    def test_marker_freshness(self):
        now = 10_000_000.0
        markers = [('new', now - 60), ('edge', now - 2 * 3600 + 1), ('stale', now - 2 * 3600), ('old', now - 86400)]
        self.assertEqual(relauncher.fresh_markers(markers, now), ['new', 'edge'])
        self.assertEqual(relauncher.fresh_markers([], now), [])

    def test_idle_and_lock(self):
        self.assertEqual(relauncher.away_reason(True, None)[0], True)
        self.assertEqual(relauncher.away_reason(True, 5)[0], True)
        self.assertEqual(relauncher.away_reason(False, None), (False, "can't read idle time"))
        self.assertEqual(relauncher.away_reason(None, None)[0], False)
        self.assertEqual(relauncher.away_reason(False, 29 * 60 + 59)[0], False)
        self.assertEqual(relauncher.away_reason(False, 30 * 60)[0], True)

    def test_claude_chrome_and_apt_patterns(self):
        match = relauncher.CLAUDE_CHROME.search
        self.assertTrue(match('123 python3 /home/u/.claude/skills/claude-chrome/scripts/run_chrome.py --brief b'))
        self.assertTrue(match('456 claude -p --chrome --model claude-sonnet-5-5'))
        self.assertTrue(match('456 /home/u/.local/bin/claude -p --chrome'))
        self.assertFalse(match('789 /home/u/.local/bin/claude remote-control --name x --no-chrome'))
        self.assertFalse(match('790 /opt/google/chrome/chrome --type=renderer'))
        apt = relauncher.APT_RUNNING.search
        self.assertTrue(apt('/usr/bin/dpkg --status-fd 3 --unpack google-chrome.deb'))
        self.assertTrue(apt('/usr/bin/python3 /usr/bin/unattended-upgrade'))
        self.assertTrue(apt('apt-get install -y x'))
        self.assertFalse(apt('/usr/bin/python3 /usr/share/unattended-upgrades/unattended-upgrade-shutdown --wait-for-signal'))
        self.assertFalse(apt('/usr/bin/aptd-helper'))

    def test_outside_window_stops_at_the_first_check(self):
        with mock.patch.object(relauncher, 'find_browser', side_effect=AssertionError('must not probe')):
            decision = relauncher.evaluate(at(12), Path('/nonexistent'), 'linux')
        self.assertFalse(decision.relaunch)
        self.assertEqual([name for name, _, _ in decision.checks], ['window'])
        self.assertIn('window', decision.reason)

    def test_full_check_relaunches_only_when_every_condition_holds(self):
        browser = relauncher.Browser(42, Path('/udd'), '158.0.8127.36', '158.0.8127.107')
        patches = [
            mock.patch.object(relauncher, 'find_browser', return_value=(browser, '')),
            mock.patch.object(relauncher, 'run', return_value=''),
            mock.patch.object(relauncher, 'agents_busy', return_value=None),
            mock.patch.object(relauncher, 'session_env', return_value={'WAYLAND_DISPLAY': 'wayland-0'}),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        with mock.patch.object(relauncher, 'user_away', return_value=(True, 'idle 45 min')):
            self.assertTrue(relauncher.evaluate(at(3, 15), Path('/udd'), 'linux').relaunch)
        with mock.patch.object(relauncher, 'user_away', return_value=(False, 'active 2 min ago')):
            decision = relauncher.evaluate(at(3, 15), Path('/udd'), 'linux', full=True)
        self.assertFalse(decision.relaunch)
        self.assertEqual(decision.reason, 'away: active 2 min ago')
        with mock.patch.object(relauncher, 'agents_busy', return_value='Terra marked Chrome in use: x'), \
                mock.patch.object(relauncher, 'user_away', side_effect=AssertionError('stops at agents')):
            self.assertFalse(relauncher.evaluate(at(3, 15), Path('/udd'), 'linux').relaunch)

    def test_now_skips_only_the_window_check(self):
        browser = relauncher.Browser(42, Path('/udd'), '158.0.8127.36', '158.0.8127.107')
        with mock.patch.object(relauncher, 'find_browser', return_value=(browser, '')), \
                mock.patch.object(relauncher, 'run', return_value=''), \
                mock.patch.object(relauncher, 'session_env', return_value={'WAYLAND_DISPLAY': 'wayland-0'}), \
                mock.patch.object(relauncher, 'agents_busy', return_value=None), \
                mock.patch.object(relauncher, 'user_away', return_value=(True, 'locked')) as away:
            decision = relauncher.evaluate(at(14), Path('/udd'), 'linux', anytime=True)
            self.assertTrue(decision.relaunch)
            self.assertIn('--now', decision.checks[0][2])
            away.return_value = (False, 'active 1 min ago')
            self.assertEqual(relauncher.evaluate(at(14), Path('/udd'), 'linux', anytime=True).reason,
                             'away: active 1 min ago')
            with mock.patch.object(relauncher, 'agents_busy', return_value='Terra marked Chrome in use: x'):
                self.assertFalse(relauncher.evaluate(at(14), Path('/udd'), 'linux', anytime=True).relaunch)
        with mock.patch.object(relauncher, 'evaluate', return_value=relauncher.Decision(True, [], browser)) as evaluate, \
                mock.patch.object(relauncher, 'LOG_FILE', Path(_temp.name) / 'log'), \
                mock.patch.object(relauncher, 'relaunch', side_effect=AssertionError('dry run')):
            self.assertEqual(relauncher.main(['--now', '--dry-run']), 0)
        self.assertTrue(evaluate.call_args.kwargs['anytime'])
        self.assertIn('--now: dry run', (Path(_temp.name) / 'log').read_text())

    def test_up_to_date_chrome_stops_before_the_other_checks(self):
        browser = relauncher.Browser(42, Path('/udd'), '158.0.8127.107', '158.0.8127.107')
        with mock.patch.object(relauncher, 'find_browser', return_value=(browser, '')), \
                mock.patch.object(relauncher, 'run', side_effect=AssertionError('stops at outdated')):
            decision = relauncher.evaluate(at(3, 15), Path('/udd'), 'linux')
        self.assertEqual([name for name, _, _ in decision.checks], ['window', 'outdated'])
        self.assertFalse(decision.relaunch)

    def test_linux_idle_uses_screensaver_start_as_lower_bound(self):
        now = 1_800_000_000.0
        replies = {
            'GetActive': {'type': 'b', 'data': [False]},
            'GetSessionIdleTime': None,  # unsupported on Wayland
            'GetAll': {'type': 'a{sv}', 'data': [{'State': {'type': 's', 'data': 'running'},
                                                  'RunningSince': {'type': 'x', 'data': int(now) - 40 * 60},
                                                  'ScreensaverTimeout': {'type': 'u', 'data': 60}}]},
        }
        busctl = lambda *args: replies[args[4]]
        run = lambda cmd, timeout=10: '2\n' if 'show-user' in cmd else 'LockedHint=no\nIdleHint=no\nIdleSinceHint=0\n'
        with mock.patch.object(relauncher, 'busctl_json', side_effect=busctl), mock.patch.object(relauncher, 'run', side_effect=run):
            locked, idle, _ = relauncher.linux_away(now)
        self.assertEqual((locked, idle), (False, 41 * 60))
        replies['GetAll']['data'][0]['State']['data'] = 'ready'
        with mock.patch.object(relauncher, 'busctl_json', side_effect=busctl), mock.patch.object(relauncher, 'run', side_effect=run):
            self.assertEqual(relauncher.linux_away(now)[:2], (False, None))
        lockrun = lambda cmd, timeout=10: '2\n' if 'show-user' in cmd else 'LockedHint=yes\nIdleHint=yes\nIdleSinceHint=%d\n' % ((now - 600) * 1e6)
        with mock.patch.object(relauncher, 'busctl_json', return_value=None), mock.patch.object(relauncher, 'run', side_effect=lockrun):
            locked, idle, _ = relauncher.linux_away(now)
        self.assertEqual((locked, round(idle)), (True, 600))

    def test_mac_idle_and_lock(self):
        users = plistlib.dumps({'IOConsoleUsers': [{'kCGSSessionUserIDKey': os.getuid(), 'CGSSessionScreenIsLocked': True}]}).decode()
        outputs = {'IOHIDSystem': '  | |   "HIDIdleTime" = 1860000000000\n', 'Root': users}
        run = lambda cmd, timeout=10: outputs['IOHIDSystem' if 'IOHIDSystem' in cmd else 'Root']
        with mock.patch.object(relauncher, 'run', side_effect=run):
            self.assertEqual(relauncher.mac_away()[:2], (True, 1860.0))
        outputs['Root'] = plistlib.dumps({'IOConsoleUsers': [{'kCGSSessionUserIDKey': os.getuid()}]}).decode()
        with mock.patch.object(relauncher, 'run', side_effect=run):
            self.assertEqual(relauncher.mac_away()[:2], (False, 1860.0))


class RelaunchTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        patch = mock.patch.object(relauncher, 'RELAUNCHING', self.dir / 'relaunching')
        patch.start()
        self.addCleanup(patch.stop)
        self.browser = relauncher.Browser(4242, self.dir / 'udd', '158.0.8127.36', '158.0.8127.107',
                                          ['--use-gl=angle'], {'LIBVA_DRIVER_NAME': 'nvidia', 'XDG_ACTIVATION_TOKEN': 't'})
        self.logs, self.events = [], []
        self.clock = 0.0

    def tick(self, seconds):
        self.clock += seconds

    def go(self, alive, **overrides):
        options = dict(platform='linux', quit_=self.quit, alive=alive, launch=self.launch, busy=lambda: None,
                       sleep=self.tick, clock=lambda: self.clock)
        options.update(overrides)
        with mock.patch.object(relauncher, 'session_env', return_value={'WAYLAND_DISPLAY': 'wayland-0'}):
            return relauncher.relaunch(self.browser, self.logs.append, **options)

    def quit(self, pid):
        self.events.append(('quit', pid, relauncher.RELAUNCHING.exists()))
        return 'SIGTERM'

    def launch(self, command):
        self.events.append(('launch', command))
        return True

    def test_never_force_kills_a_chrome_that_will_not_quit(self):
        with mock.patch.object(relauncher.os, 'kill', side_effect=AssertionError('no signals here')):
            self.assertFalse(self.go(alive=lambda pid: True))
        self.assertEqual(self.events, [('quit', 4242, True)])
        self.assertGreaterEqual(self.clock, relauncher.QUIT_TIMEOUT)
        self.assertIn('never force-killed', self.logs[-1])
        record = json.loads(relauncher.PENDING.read_text())
        self.assertEqual((record['pid'], record['user_data_dir'], record['args'], record['env']['LIBVA_DRIVER_NAME']),
                         (4242, str(self.dir / 'udd'), ['--use-gl=angle'], 'nvidia'))
        self.assertEqual(relauncher.PENDING.stat().st_mode & 0o777, 0o600)
        self.assertFalse(relauncher.RELAUNCHING.exists())

    def test_quit_requests_only_sigterm_on_linux_and_mac_fallback(self):
        sent = []
        with mock.patch.object(relauncher.os, 'kill', side_effect=lambda pid, sig: sent.append((pid, sig))):
            self.assertEqual(relauncher.request_quit(7, 'linux'), 'SIGTERM')
            with mock.patch.object(relauncher, 'run', return_value='asked\n') as run:
                self.assertEqual(relauncher.request_quit(8, 'darwin'), 'quit event')
            self.assertIn('runningApplicationWithProcessIdentifier(8)', run.call_args[0][0][-1])
            with mock.patch.object(relauncher, 'run', return_value=None):
                self.assertEqual(relauncher.request_quit(9, 'darwin'), 'SIGTERM')
        self.assertEqual(sent, [(7, signal.SIGTERM), (9, signal.SIGTERM)])

    def test_relaunches_with_restore_and_session_environment(self):
        (self.dir / 'udd').mkdir()
        state = self.dir / 'udd/Local State'
        state.write_text('{"profile": {"last_active_profiles": ["Default", "Profile 1"]}, "was": {"restarted": false}}')
        os.chmod(state, 0o600)
        states = iter([True, True, False])
        lock = iter([4242, None, 5151])
        with mock.patch.object(relauncher, 'lock_pid', side_effect=lambda d: next(lock)), \
                mock.patch.object(relauncher, 'installed_version', return_value='158.0.8127.107'):
            ok = self.go(alive=lambda pid: pid == 5151 or next(states))
        self.assertTrue(ok)
        self.assertEqual(self.events[0], ('quit', 4242, True))
        command = self.events[1][1]
        self.assertEqual(command[:2], ['systemd-run', '--user'])
        launcher_at = command.index('--')
        self.assertIn('--slice=app.slice', command[:launcher_at])
        self.assertIn('--property=ExitType=cgroup', command[:launcher_at])
        self.assertEqual(command[-3:], ['--use-gl=angle', f'--user-data-dir={self.dir}/udd', '--restore-last-session'])
        self.assertIn('--setenv=LIBVA_DRIVER_NAME=nvidia', command)
        self.assertIn('--setenv=WAYLAND_DISPLAY=wayland-0', command)
        self.assertFalse(any('XDG_ACTIVATION_TOKEN' in part for part in command))
        self.assertIn('pid 5151', self.logs[-1])
        self.assertFalse(relauncher.PENDING.exists(), 'a finished relaunch leaves no pending record')
        self.assertEqual(json.loads(state.read_text()), {'profile': {'last_active_profiles': ['Default', 'Profile 1']},
                                                          'was': {'restarted': True}})
        self.assertEqual(state.stat().st_mode & 0o777, 0o600)
        self.assertFalse(relauncher.RELAUNCHING.exists())

    def test_unreadable_local_state_still_relaunches_with_a_warning(self):
        lock = iter([None, 5151])
        with mock.patch.object(relauncher, 'lock_pid', side_effect=lambda d: next(lock)), \
                mock.patch.object(relauncher, 'installed_version', return_value='158.0.8127.107'):
            self.assertTrue(self.go(alive=lambda pid: pid == 5151))
        self.assertTrue(any('profile picker' in line for line in self.logs))

    def test_worker_arriving_after_the_checks_cancels_the_relaunch(self):
        self.assertFalse(self.go(alive=lambda pid: True, busy=lambda: 'Terra marked Chrome in use: x'))
        self.assertEqual(self.events, [])
        self.assertIn('after marking relaunch', self.logs[-1])
        self.assertFalse(relauncher.RELAUNCHING.exists())

    def test_mac_launch_command(self):
        default = relauncher.default_user_data_dir('darwin')
        self.assertEqual(relauncher.mac_launch_command(relauncher.Browser(1, default, None, None)),
                         ['open', '-n', '-a', relauncher.MAC_APP, '--args', '--restore-last-session'])
        self.assertIn('--user-data-dir=/tmp/x', relauncher.mac_launch_command(relauncher.Browser(1, Path('/tmp/x'), None, None)))

    def test_linux_argv_and_user_data_dir_are_kept(self):
        self.assertEqual(relauncher.linux_argv(b'/opt/google/chrome/chrome --user-data-dir=/a b/c --use-gl=angle'),
                         ['/opt/google/chrome/chrome', '--user-data-dir=/a b/c', '--use-gl=angle'])
        self.assertEqual(relauncher.linux_argv(b'/opt/google/chrome/chrome --remote-debugging-port=9 file:///p/A.html https://e.com'),
                         ['/opt/google/chrome/chrome', '--remote-debugging-port=9', 'file:///p/A.html', 'https://e.com'])
        self.assertEqual(relauncher.linux_argv(b'/opt/google/chrome/chrome\0--x=1\0https://e.com\0'),
                         ['/opt/google/chrome/chrome', '--x=1', 'https://e.com'])
        with mock.patch.object(relauncher, 'session_env', return_value={}):
            throwaway = relauncher.Browser(1, Path('/tmp/udd'), None, None, [], {})
            command = relauncher.linux_launch_command(throwaway, 'u')
            self.assertEqual(command[-2:], ['--user-data-dir=/tmp/udd', '--restore-last-session'])
            everyday = relauncher.Browser(1, relauncher.default_user_data_dir('linux'), None, None, ['--use-gl=angle'], {})
            self.assertFalse(any('user-data-dir' in part for part in relauncher.linux_launch_command(everyday, 'u')))

    def test_lock_pid_reads_singleton_lock(self):
        udd = self.dir / 'udd'
        udd.mkdir()
        self.assertIsNone(relauncher.lock_pid(udd))
        (udd / 'SingletonLock').symlink_to('my-host.local-31337')
        self.assertEqual(relauncher.lock_pid(udd), 31337)
        browser, why = relauncher.find_browser(self.dir / 'missing', 'linux')
        self.assertIsNone(browser)
        self.assertEqual(why, 'everyday Chrome is not running')


class PendingTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(relauncher.clear_pending)
        self.udd = Path('/home/u/.config/google-chrome')
        self.browser = relauncher.Browser(77, self.udd, '158.0.8127.36', '158.0.8127.107', ['--use-gl=angle'], {'A': 'b'})

    def test_fresh_stale_and_foreign_records(self):
        now = 1_800_000_000.0
        self.enterContext(mock.patch.object(relauncher, 'pid_alive', return_value=False))  # pid 77 has exited
        relauncher.save_pending(self.browser, now)
        loaded = relauncher.load_pending(self.udd, now + 2 * 3600)
        self.assertTrue(loaded.pending)
        self.assertEqual((loaded.pid, loaded.args, loaded.env), (77, ['--use-gl=angle'], {'A': 'b'}))
        self.assertIsNone(relauncher.load_pending(Path('/other'), now))
        self.assertTrue(relauncher.PENDING.exists(), 'another directory\'s record is left alone')
        self.assertIsNone(relauncher.load_pending(self.udd, now + 3 * 3600, clean=False))
        self.assertTrue(relauncher.PENDING.exists(), '--check never removes it')
        self.assertIsNone(relauncher.load_pending(self.udd, now + 3 * 3600))
        self.assertFalse(relauncher.PENDING.exists(), 'a stale record is cleared')
        relauncher.PENDING.write_text('{broken')
        self.assertIsNone(relauncher.load_pending(self.udd, now))
        self.assertFalse(relauncher.PENDING.exists())

    def evaluate(self, running=None, busy=None, away=True):
        patches = [
            mock.patch.object(relauncher, 'find_browser', return_value=(running, 'everyday Chrome is not running')),
            mock.patch.object(relauncher, 'run', return_value=''),
            mock.patch.object(relauncher, 'agents_busy', return_value=busy),
            mock.patch.object(relauncher, 'user_away', return_value=(away, 'idle 45 min' if away else 'active 1 min ago')),
            mock.patch.object(relauncher, 'session_env', return_value={'WAYLAND_DISPLAY': 'wayland-0'}),
        ]
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            return relauncher.evaluate(at(3, 30), self.udd, 'linux')

    def test_chrome_that_quit_after_a_give_up_is_relaunched_when_quiet(self):
        alive = self.enterContext(mock.patch.object(relauncher, 'pid_alive', return_value=False))  # pid 77 exited
        relauncher.save_pending(self.browser, at(3, 0).timestamp())
        decision = self.evaluate()
        self.assertTrue(decision.relaunch)
        self.assertTrue(decision.browser.pending)
        self.assertIn('relaunch pending', decision.checks[1][2])
        self.assertFalse(self.evaluate(busy='Terra marked Chrome in use: x').relaunch)
        self.assertFalse(self.evaluate(away=False).relaunch)
        # A live process still holding the profile lock (not inspectable as Chrome) blocks it.
        with mock.patch.object(relauncher, 'lock_pid', return_value=4321), \
                mock.patch.object(relauncher, 'pid_alive', side_effect=lambda pid: pid == 4321):
            self.assertFalse(self.evaluate().relaunch)
        # So does the asked process itself still running, even without a lock.
        alive.return_value = True
        self.assertFalse(self.evaluate().relaunch)
        alive.return_value = False
        relauncher.clear_pending()
        self.assertEqual(self.evaluate().checks[1], ('outdated', False, 'everyday Chrome is not running'))

    def test_a_process_asked_once_is_never_asked_again_however_old_the_record(self):
        with mock.patch.object(relauncher, 'process_start', return_value='12345'), \
                mock.patch.object(relauncher, 'pid_alive', return_value=True):
            relauncher.save_pending(self.browser, at(3, 0).timestamp() - 24 * 3600)  # night 1
            decision = self.evaluate(running=self.browser)  # night 2, same process still running
        self.assertFalse(decision.relaunch)
        self.assertIn('already asked pid 77', decision.checks[1][2])
        self.assertTrue(relauncher.PENDING.exists())
        # The same pid reused by a later process: the old record no longer applies.
        with mock.patch.object(relauncher, 'process_start', return_value='99999'), \
                mock.patch.object(relauncher, 'pid_alive', return_value=True):
            self.assertIsNone(relauncher.load_pending(self.udd, at(3, 0).timestamp()))
        self.assertFalse(relauncher.PENDING.exists())

    def test_running_chrome_keeps_or_clears_the_record(self):
        relauncher.save_pending(self.browser, at(3, 0).timestamp())
        decision = self.evaluate(running=self.browser)  # still the same pid, e.g. at a "Leave site?" dialog
        self.assertTrue(relauncher.PENDING.exists())
        self.assertFalse(decision.relaunch, 'Chrome treats a second SIGTERM as a hard kill: never quit it twice')
        self.assertIn('already asked pid 77', decision.checks[1][2])
        self.evaluate(running=relauncher.Browser(99, self.udd, '158.0.8127.107', '158.0.8127.107'))
        self.assertFalse(relauncher.PENDING.exists(), 'Chrome started again: nothing pending')

    def test_pending_relaunch_skips_the_quit_and_clears_the_record(self):
        with tempfile.TemporaryDirectory() as temp:
            udd = Path(temp)
            (udd / 'Local State').write_text('{}')
            browser = relauncher.Browser(77, udd, '158.0.8127.36', '158.0.8127.107', [], {}, pending=True)
            relauncher.save_pending(browser, 0)
            lock = iter([None, 5151])
            launched = []
            with mock.patch.object(relauncher, 'RELAUNCHING', udd / 'relaunching'), \
                    mock.patch.object(relauncher, 'lock_pid', side_effect=lambda d: next(lock)), \
                    mock.patch.object(relauncher, 'installed_version', return_value='158.0.8127.107'), \
                    mock.patch.object(relauncher, 'session_env', return_value={}):
                ok = relauncher.relaunch(browser, lambda line: None, platform='linux',
                                         quit_=lambda pid: self.fail('already quit'), alive=lambda pid: pid == 5151,
                                         launch=lambda cmd: launched.append(cmd) or True, busy=lambda: None,
                                         sleep=lambda s: None, clock=lambda: 0)
            self.assertTrue(ok)
            self.assertEqual(json.loads((udd / 'Local State').read_text()), {'was': {'restarted': True}})
            self.assertEqual(launched[0][-1], '--restore-last-session')
            self.assertFalse(relauncher.PENDING.exists())


class InstallTest(unittest.TestCase):
    def test_install_writes_units_idempotently_without_touching_a_fake_homes_manager(self):
        with tempfile.TemporaryDirectory() as home, \
                mock.patch.object(relauncher, 'HOME', Path(home)), \
                mock.patch.object(relauncher.subprocess, 'run', side_effect=AssertionError('no service manager')), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(relauncher.install('linux'), 0)
            timer = Path(home) / '.config/systemd/user/chrome-relaunch-when-quiet.timer'
            self.assertIn('OnCalendar=*-*-* 03,04:00,15,30,45:00', timer.read_text())
            before = timer.stat().st_mtime_ns
            self.assertEqual(relauncher.install('linux'), 0)
            self.assertEqual(timer.stat().st_mtime_ns, before)
            self.assertEqual(relauncher.install('darwin'), 0)
            plist = plistlib.loads((Path(home) / f'Library/LaunchAgents/{relauncher.MAC_LABEL}.plist').read_bytes())
            self.assertEqual(len(plist['StartCalendarInterval']), 8)
            self.assertEqual(plist['ProgramArguments'], [f'{home}/.local/bin/chrome-relaunch-when-quiet'])


if __name__ == '__main__':
    unittest.main()
