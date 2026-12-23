"""Compute-pool fixture parsing, policy gates and bounded SSH; no real remote calls."""
from contextlib import redirect_stdout, redirect_stderr
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/compute_pool.py'
spec = importlib.util.spec_from_file_location('compute_pool', SCRIPT)
pool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pool)

LINUX_MEMORY = '''MemTotal:       65011712 kB
MemFree:         1048576 kB
MemAvailable:   16777216 kB
SwapTotal:       8388608 kB
SwapFree:        6291456 kB
'''
LINUX_PRESSURE = '''some avg10=1.25 avg60=2.50 avg300=3.00 total=12345
full avg10=0.00 avg60=0.01 avg300=0.02 total=123
'''
MAC_MEMORY = '''Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                              65536.
Pages active:                            20000.
Pages inactive:                         458752.
Pages speculative:                       65536.
Pages occupied by compressor:            40000.
'''
MAC_SWAP = 'vm.swapusage: total = 2048.00M  used = 512.00M  free = 1536.00M (encrypted)'


def reading(**overrides):
    values = dict(reachable=True, system='Linux', cores=32, total_memory_gib=62,
                  available_memory_gib=24, memory_pressure=0, memory_pressure_kind='psi_some_avg60',
                  swap_used_fraction=0.1, load_per_core=0.25, free_disk_gib=100,
                  on_ac_power=None, user_idle_seconds=None, location_mode='auto',
                  location_mode_source='default (fixture file absent)')
    values.update(overrides)
    return values


class ComputePoolTest(unittest.TestCase):
    def setUp(self):
        self.config = {
            'roles': {'dedicated': dict(max_tasks=10, cores_per_task=2, ram_gib_per_task=6),
                      'primary': dict(max_tasks=16, cores_per_task=2, ram_gib_per_task=4),
                      'personal': dict(max_tasks=3, cores_per_task=3, ram_gib_per_task=5)},
            'hosts': [dict(env_label='Development Laptop', ssh='dev-laptop',
                           hostnames=['dev-laptop.local'], role='personal', enabled=True,
                           home_reference='dev-desktop'),
                      dict(env_label='dev-desktop', ssh='dev-primary',
                           hostnames=['dev-desktop'], role='primary', enabled=True)]}
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.home = Path(directory)
        self.enterContext(patch.object(pool.Path, 'home', return_value=self.home))
        self.config_path = self.home / 'pool.json'
        self.config_path.write_text(json.dumps(self.config, ensure_ascii=False))
        self.enterContext(patch.object(pool, 'CONFIG_PATH', self.config_path))
        self.host = dict(env_label='test', ssh='test', role='primary', enabled=True)
        self.mode = 'auto'

    def assess(self, host=None, **overrides):
        overrides.setdefault('location_mode', self.mode)
        return pool.assess(reading(**overrides), host or self.host, self.config['roles'])

    def test_linux_fixtures_use_available_not_free(self):
        self.assertEqual(pool.parse_linux_memory(LINUX_MEMORY), dict(
            available_memory_gib=16, total_memory_gib=62, swap_used_fraction=0.25))
        self.assertEqual(pool.parse_linux_pressure(LINUX_PRESSURE), 2.5)
        self.assertEqual(pool.parse_linux_memory(LINUX_MEMORY.replace('8388608', '0'))[
            'swap_used_fraction'], 0)
        with self.assertRaises(ValueError):
            pool.parse_linux_pressure('full avg60=0.00')

    def test_mac_fixtures_respect_page_size_and_units(self):
        self.assertEqual(pool.parse_macos_memory(MAC_MEMORY), 9)
        self.assertEqual(pool.parse_macos_memory(MAC_MEMORY.replace('16384', '4096')), 2.25)
        self.assertEqual(pool.parse_macos_swap(MAC_SWAP), 0.25)
        self.assertEqual(pool.parse_macos_swap('total = 2.00G used = 512.00M'), 0.25)
        self.assertEqual(pool.parse_macos_swap('total = 0.00M used = 0.00M'), 0)
        self.assertTrue(pool.parse_macos_ac("Now drawing from 'AC Power'\n -InternalBattery-0"))
        self.assertFalse(pool.parse_macos_ac("Now drawing from 'Battery Power'"))
        self.assertEqual(pool.parse_macos_idle(' | "HIDIdleTime" = 900000000000'), 900)
        with self.assertRaises(ValueError):
            pool.parse_macos_ac('unavailable')

    def test_busy_thresholds_and_exact_boundaries(self):
        safe = self.assess(available_memory_gib=8, memory_pressure=5,
                           swap_used_fraction=0.8, load_per_core=1.0, free_disk_gib=15)
        self.assertFalse(safe['busy'])
        self.assertTrue(safe['eligible_for_new_work'])
        for change in (dict(available_memory_gib=7.99), dict(memory_pressure=5.01),
                       dict(swap_used_fraction=0.801), dict(load_per_core=1.01)):
            with self.subTest(change=change):
                result = self.assess(**change)
                self.assertTrue(result['busy'])
                self.assertFalse(result['eligible_for_new_work'])
                self.assertEqual(len(result['busy_reasons']), 1)
        for level in (1, 2, 4):
            result = self.assess(memory_pressure_kind='macos_level', memory_pressure=level)
            self.assertEqual(result['busy'], level >= 2)

    def test_mac_high_dynamic_swap_with_normal_pressure_is_not_busy(self):
        result = self.assess(system='Darwin', total_memory_gib=16, available_memory_gib=6.6,
                             memory_pressure_kind='macos_level', memory_pressure=1,
                             swap_used_fraction=0.88)
        self.assertFalse(result['busy'])
        self.assertTrue(result['eligible_for_new_work'])
        self.assertEqual(result['busy_reasons'], [])
        warned = self.assess(system='Darwin', total_memory_gib=16, available_memory_gib=6.6,
                             memory_pressure_kind='macos_level', memory_pressure=2,
                             swap_used_fraction=0.88)
        self.assertEqual(warned['busy_reasons'], ['macOS pressure >= 2'])

    def test_available_ram_threshold_scales_to_quarter_total_capped_at_eight(self):
        for total, threshold in ((8, 2), (16, 4), (32, 8), (62, 8)):
            with self.subTest(total=total):
                self.assertFalse(self.assess(total_memory_gib=total,
                                              available_memory_gib=threshold)['busy'])
                below = self.assess(total_memory_gib=total, available_memory_gib=threshold - 0.01)
                self.assertTrue(below['busy'])
                self.assertEqual(below['busy_reasons'], ['available RAM < {} GiB'.format(threshold)])

    def test_disk_disabled_unknown_and_unreachable_are_excluded(self):
        disk = self.assess(free_disk_gib=14.99)
        self.assertFalse(disk['busy'])
        self.assertFalse(disk['eligible_for_new_work'])
        self.host['enabled'] = False
        self.assertFalse(self.assess()['eligible_for_new_work'])
        unknown = pool.assess(reading(), None, self.config['roles'])
        self.assertFalse(unknown['eligible_for_new_work'])
        self.assertIn('host is not configured', unknown['eligibility_reasons'])
        unreachable = pool.assess(dict(reachable=False), self.host, self.config['roles'])
        self.assertFalse(unreachable['eligible_for_new_work'])
        self.assertEqual(unreachable['headroom'], 0)
        self.assertEqual(unreachable['task_cap'], 0)
        self.assertIn('host unreachable', unreachable['busy_reasons'][0])
        self.assertIn('no', pool.table([dict(unreachable, target='test')]))

    def test_personal_requires_known_ac_and_idle_even_when_local(self):
        self.host['role'] = 'personal'
        self.mode = 'home'
        for ac, idle, eligible in ((True, 900, True), (True, 899, False),
                                   (False, 900, False), (None, 900, False),
                                   (True, None, False), (None, None, False),
                                   (True, float('nan'), False), (True, '900', False)):
            with self.subTest(ac=ac, idle=idle):
                result = self.assess(on_ac_power=ac, user_idle_seconds=idle)
                self.assertEqual(result['eligible_for_new_work'], eligible)
                self.assertEqual(bool(result['personal_eligibility_reasons']), not eligible)
        self.assertFalse(self.assess(on_ac_power=True, user_idle_seconds=1000,
                                     free_disk_gib=10)['eligible_for_new_work'])
        self.assertFalse(self.assess(on_ac_power=True, user_idle_seconds=1000,
                                     load_per_core=2)['eligible_for_new_work'])

    def test_caps_are_scaled_and_config_driven(self):
        expected = {'dedicated': 10, 'primary': 15, 'personal': 3}
        for role, cap in expected.items():
            self.assertEqual(pool.task_cap(reading(), self.config['roles'][role]), cap)
        self.assertEqual(pool.task_cap(reading(cores=10, total_memory_gib=16),
                                       self.config['roles']['primary']), 4)
        self.assertEqual(pool.task_cap(reading(cores=10, total_memory_gib=16),
                                       self.config['roles']['personal']), 3)
        self.assertEqual(pool.task_cap(reading(cores=64, total_memory_gib=128),
                                       self.config['roles']['primary']), 16)
        limits = dict(max_tasks=20, cores_per_task=4, ram_gib_per_task=8)
        self.assertEqual(pool.task_cap(reading(), limits), 7)
        self.assertEqual(pool.task_cap(reading(cores=1), limits), 0)
        self.assertEqual(self.assess(cores=1)['task_cap'], 0)
        self.assertFalse(self.assess(cores=1)['eligible_for_new_work'])

    def test_headroom_is_comparable_and_decreases_for_reserved_resources(self):
        initial = self.assess()
        self.assertEqual(initial['headroom'], 4)
        reserved = self.assess(available_memory_gib=18, load_per_core=0.25 + 2 / 32)
        self.assertEqual(reserved['headroom'], 3)
        self.assertEqual(self.assess(load_per_core=2)['headroom'], 0)

    def test_remote_source_is_self_contained_and_timeout_is_bounded(self):
        with patch.object(pool.subprocess, 'run', return_value=subprocess.CompletedProcess(
                [], 0, json.dumps(reading()))) as run:
            self.assertTrue(pool.probe('test')['reachable'])
        args, kwargs = run.call_args
        self.assertEqual(args[0][:-1], ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8', 'test'])
        self.assertIn('COMPUTE_POOL_ARP="$(/usr/sbin/arp -an 2>/dev/null)"', args[0][-1])
        self.assertTrue(args[0][-1].endswith('python3 -'))
        self.assertEqual(kwargs['timeout'], 20)
        self.assertNotIn('CONFIG_PATH', kwargs['input'])
        compile(kwargs['input'], '<remote probe>', 'exec')
        with patch.object(pool.subprocess, 'run', side_effect=subprocess.TimeoutExpired('ssh', 20)):
            self.assertFalse(pool.probe('test')['reachable'])
        with patch.object(pool.subprocess, 'run', return_value=subprocess.CompletedProcess(
                [], 0, 'not json')):
            self.assertFalse(pool.probe('test')['reachable'])
        for invalid in ({}, reading(load_per_core=float('nan')), reading(cores=0)):
            with self.subTest(invalid=invalid), patch.object(
                    pool.subprocess, 'run', return_value=subprocess.CompletedProcess(
                        [], 0, json.dumps(invalid))):
                self.assertFalse(pool.probe('test')['reachable'])

    def test_mac_measurement_uses_fixture_commands_and_handles_missing_idle(self):
        pool.write_location_mode('travel')
        responses = {'/usr/bin/vm_stat': MAC_MEMORY, 'hw.memsize': str(16 * pool.GIB),
                     'hw.ncpu': '10', 'kern.memorystatus_vm_pressure_level': '1',
                     'vm.swapusage': MAC_SWAP, '/usr/bin/pmset': "Now drawing from 'AC Power'",
                     '/usr/sbin/ioreg': 'missing idle'}

        def command(*args):
            return responses[args[-1] if args[0] == '/usr/sbin/sysctl' else args[0]]

        with patch.object(pool.platform, 'system', return_value='Darwin'), \
                patch.object(pool, 'command', side_effect=command), \
                patch.object(pool, 'measure_network', return_value={}), \
                patch.object(pool.os, 'getloadavg', return_value=(5, 4, 3)), \
                patch.object(pool.shutil, 'disk_usage', return_value=type('Disk', (), {'free': 20 * pool.GIB})):
            result = pool.measure_host()
        self.assertEqual(result['cores'], 10)
        self.assertEqual(result['load_per_core'], 0.5)
        self.assertEqual(result['available_memory_gib'], 9)
        self.assertEqual(result['total_memory_gib'], 16)
        self.assertEqual(result['free_disk_gib'], 20)
        self.assertTrue(result['on_ac_power'])
        self.assertIsNone(result['user_idle_seconds'])
        self.assertEqual(len(result['personal_reading_errors']), 1)
        self.assertEqual(result['location_mode'], 'travel')
        self.assertEqual(result['location_mode_source'], str(pool.location_mode_path()))

    def test_main_maps_labels_deduplicates_and_identifies_local(self):
        with patch.object(pool.socket, 'gethostname', return_value='dev-primary.local'), \
                patch.object(pool, 'probe', return_value=reading()) as probe, \
                redirect_stdout(io.StringIO()) as out:
            pool.main(['--env-label', 'Development Laptop', '--ssh', 'dev-laptop', '--ssh', 'dev-primary'])
        result = json.loads(out.getvalue())['hosts']
        self.assertEqual(probe.call_count, 2)
        self.assertEqual(result[0]['role'], 'primary')
        self.assertEqual(result[0]['env_label'], 'dev-desktop')
        self.assertTrue(result[0]['local'])
        self.assertEqual(result[1]['target'], 'dev-laptop')
        self.assertEqual(result[1]['role'], 'personal')
        self.assertFalse(result[1]['eligible_for_new_work'])

    def test_main_without_labels_measures_every_enabled_host(self):
        self.config['hosts'].append(dict(env_label='Off', ssh='off', role='dedicated', enabled=False))
        self.config_path.write_text(json.dumps(self.config))
        with patch.object(pool.socket, 'gethostname', return_value='dev-primary'), \
                patch.object(pool, 'probe', return_value=reading()) as probe, \
                redirect_stdout(io.StringIO()):
            pool.main([])
        self.assertEqual([call.args[0] for call in probe.call_args_list], [None, 'dev-laptop'])

    def test_local_host_aliases_match_both_real_os_hostnames(self):
        for hostname, role, ssh in (('dev-desktop', 'primary', 'dev-primary'),
                                    ('dev-laptop.local', 'personal', 'dev-laptop')):
            with self.subTest(hostname=hostname), \
                    patch.object(pool.socket, 'gethostname', return_value=hostname), \
                    patch.object(pool, 'probe', return_value=reading()) as probe, \
                    redirect_stdout(io.StringIO()) as out:
                pool.main(['--ssh', ssh])
                result = json.loads(out.getvalue())['hosts']
                self.assertEqual(probe.call_count, 2 if role == 'personal' else 1)
                self.assertEqual(result[0]['role'], role)
                self.assertEqual(len(result), 2 if role == 'personal' else 1)

    def test_config_rejects_unsafe_targets_and_invalid_roles_caps(self):
        for target in ('-oProxyCommand=bad', 'test;bad', 'test host', '$(bad)'):
            self.assertFalse(pool.valid_ssh_target(target))
        for target in ('test', 'user@host.local', '100.1.2.3'):
            self.assertTrue(pool.valid_ssh_target(target))
        for mutate in (lambda c: c['hosts'][0].update(role='invalid'),
                       lambda c: c['hosts'][0].update(enabled='false'),
                       lambda c: c['hosts'][0].update(home_reference='unknown'),
                       lambda c: c['hosts'][0].update(home_reference='Development Laptop'),
                       lambda c: c['hosts'].append(c['hosts'][0]),
                       lambda c: c['roles']['primary'].update(max_tasks=0)):
            config = copy.deepcopy(self.config)
            mutate(config)
            with patch.object(pool.Path, 'read_text', return_value=json.dumps(config)):
                with self.assertRaises(ValueError):
                    pool.load_config('unused')

    def test_network_probes_normalize_bsd_mac_and_keep_gateway_ips(self):
        with patch.object(pool, 'command', side_effect=[
                ' gateway: 10.10.20.1\n interface: en0\n',
                '? (10.10.20.1) at 2:0:0:0:0:11 on en0 ifscope [ethernet]',
                'en0:\n\tether 02:00:00:00:00:12\n']):
            mac = pool.measure_network('Darwin')
        self.assertEqual(mac, dict(gateway_ip='10.10.20.1', gateway_mac='02:00:00:00:00:11',
                                    interface='en0', interface_macs=['02:00:00:00:00:12']))
        with patch.object(pool, 'command', side_effect=[
                '[{"gateway":"10.10.10.1","dev":"eth0"}]',
                '[{"dst":"10.10.10.1","lladdr":"02:00:00:00:00:11"}]',
                '[{"ifname":"eth0","address":"02:00:00:00:00:12","flags":["UP"]}]']):
            linux = pool.measure_network('Linux')
        self.assertEqual(linux['gateway_ip'], '10.10.10.1')
        self.assertEqual(linux['gateway_mac'], mac['gateway_mac'])
        self.assertEqual(pool.detect_location(reading(network=mac), reading(network=linux))[0], 'home')
        with patch.object(pool, 'command', return_value='[]'):
            with self.assertRaises(ValueError):
                pool.measure_network('Linux')
        with patch.object(pool, 'command', side_effect=[
                ' gateway: 10.10.20.1\n interface: en0\n',
                '? (10.10.20.1) at (incomplete) on en0 ifscope [ethernet]', '']):
            self.assertIsNone(pool.measure_network('Darwin')['gateway_mac'])

    def test_macos_shell_capture_avoids_python_arp_redaction_and_empty_is_unknown(self):
        for capture, expected in (('? (10.10.20.1) at 2:0:0:0:0:11 on en0 ifscope',
                                    '02:00:00:00:00:11'), ('', None)):
            with patch.dict(os.environ, {'COMPUTE_POOL_ARP': capture}), \
                    patch.object(pool, 'command', side_effect=[
                        ' gateway: 10.10.20.1\n interface: en0\n', '']) as command:
                self.assertEqual(pool.measure_network('Darwin')['gateway_mac'], expected)
            self.assertEqual([call.args[0] for call in command.call_args_list],
                             ['/sbin/route', '/sbin/ifconfig'])
        with patch.dict(os.environ):
            os.environ.pop('COMPUTE_POOL_ARP', None)
            with patch.object(pool.platform, 'system', return_value='Darwin'), \
                    patch.object(pool.sys, 'argv', [str(SCRIPT), '--env-label', 'Development Laptop']), \
                    patch.object(pool.os, 'execv', side_effect=RuntimeError('exec intercepted')) as execv:
                with self.assertRaisesRegex(RuntimeError, 'exec intercepted'):
                    runpy.run_path(str(SCRIPT), run_name='__main__')
            executable, args = execv.call_args.args
            self.assertEqual(executable, '/bin/sh')
            self.assertIn('exec "$@"', args[2])
            self.assertEqual(args[-3:], [str(SCRIPT), '--env-label', 'Development Laptop'])

    def test_location_auto_detects_home_away_and_unknown_fail_closed(self):
        self.host.update(role='personal', home_reference='desktop')
        reference = reading(network=dict(gateway_ip='10.10.10.1', gateway_mac='02:00:00:00:00:11',
                                         interface_macs=['02:00:00:00:00:12']))
        for mac, expected in (('2:0:0:0:0:11', 'home'), ('02:00:00:00:00:12', 'home'),
                              ('02:11:22:33:44:55', 'away'), (None, 'unknown'),
                              ('invalid', 'unknown'), ('00:00:00:00:00:00', 'unknown'),
                              ('02:00:00:00:00:00', 'unknown')):
            with self.subTest(mac=mac):
                result = pool.assess(reading(on_ac_power=True, user_idle_seconds=900,
                                             network=dict(gateway_mac=mac)),
                                     self.host, self.config['roles'], reference)
                self.assertEqual(result['location_mode'], 'auto')
                self.assertEqual(result['location'], expected)
                self.assertEqual(result['eligible_for_new_work'], expected == 'home')
                self.assertTrue(result['location_reason'])
        for missing in (None, reading(network={}), dict(reachable=False)):
            result = pool.assess(reading(on_ac_power=True, user_idle_seconds=900,
                                         network=dict(gateway_mac='02:00:00:00:00:11')),
                                 self.host, self.config['roles'], missing)
            self.assertEqual(result['location'], 'unknown')
            self.assertFalse(result['eligible_for_new_work'])

    def test_location_overrides_preserve_other_gates_and_hard_off(self):
        self.host['role'] = 'personal'
        self.mode = 'home'
        self.assertTrue(self.assess(on_ac_power=True, user_idle_seconds=900)['eligible_for_new_work'])
        for change in (dict(on_ac_power=False), dict(user_idle_seconds=899),
                       dict(free_disk_gib=14), dict(memory_pressure_kind='macos_level', memory_pressure=2)):
            values = dict(on_ac_power=True, user_idle_seconds=900)
            values.update(change)
            self.assertFalse(self.assess(**values)['eligible_for_new_work'])
        self.host['enabled'] = False
        self.assertFalse(self.assess(on_ac_power=True, user_idle_seconds=900)['eligible_for_new_work'])
        self.host['enabled'] = True
        result = pool.assess(reading(on_ac_power=True, user_idle_seconds=900, location_mode='travel',
                                     network=dict(gateway_mac='02:00:00:00:00:11')), self.host,
                             self.config['roles'], reading(network=dict(gateway_mac='02:00:00:00:00:11')))
        self.assertEqual(result['detected_location'], 'home')
        self.assertEqual(result['location'], 'away')
        self.assertFalse(result['eligible_for_new_work'])
        self.assertIn('detected=home', pool.table([dict(result, target='personal')]))

    def test_placement_fills_personal_before_primary_up_to_cap(self):
        roles = self.config['roles']
        personal = dict(self.host, role='personal', env_label='personal')
        values = reading(system='Darwin', cores=10, total_memory_gib=16, available_memory_gib=16,
                         memory_pressure_kind='macos_level', memory_pressure=1,
                         load_per_core=0, on_ac_power=True, user_idle_seconds=900, location_mode='home')
        counts = {'personal': 0, 'test': 0}
        choices = []
        for _ in range(4):
            hosts = [dict(pool.assess(values, personal, roles), env_label='personal', local=False),
                     dict(self.assess(), env_label='test', local=True)]
            chosen = pool.placement_order(hosts, counts)[0]['env_label']
            choices.append(chosen)
            counts[chosen] += 1
            if chosen == 'personal':
                values['available_memory_gib'] -= pool.HEADROOM_RAM_GIB_PER_TASK
                values['load_per_core'] += pool.HEADROOM_CORES_PER_TASK / values['cores']
        self.assertEqual(choices, ['personal', 'personal', 'personal', 'test'])
        dedicated = dict(self.assess(), env_label='dedicated', role='dedicated', local=False)
        self.assertEqual(pool.placement_order([hosts[1], dedicated], {'test': 0, 'dedicated': 0})[0], dedicated)
        self.assertEqual(pool.placement_order(hosts, {}), [])  # unknown counts exclude
        values['location_mode'] = 'travel'
        excluded = dict(pool.assess(values, personal, roles), env_label='personal', local=False)
        self.assertEqual(pool.placement_order([excluded, hosts[1]], {'personal': 0, 'test': 0}), [hosts[1]])

    def test_override_file_absent_home_travel_and_invalid_fail_closed(self):
        self.host['role'] = 'personal'
        path = pool.location_mode_path()
        absent = pool.read_location_mode()
        self.assertEqual(absent['location_mode'], 'auto')
        self.assertIn('absent', absent['location_mode_source'])
        path.parent.mkdir(parents=True)
        for text, mode in (('travel\n', 'travel'), ('home\n', 'home'), ('garbage', 'unknown'),
                           ('auto', 'unknown'), ('', 'unknown'), ('home travel', 'unknown'),
                           ('home' + ' ' * 64 + 'garbage', 'unknown')):
            with self.subTest(text=text):
                path.write_text(text)
                override = pool.read_location_mode()
                self.assertEqual(override['location_mode'], mode)
                self.assertEqual(override['location_mode_source'], str(path))
                values = reading(on_ac_power=True, user_idle_seconds=900)
                values.update(override)
                result = pool.assess(values, self.host, self.config['roles'])
                self.assertEqual(result['eligible_for_new_work'], mode == 'home')
                self.assertIn(str(path), pool.table([dict(result, target='personal')]))
                if mode == 'unknown':
                    self.assertIn('cannot read location override', result['location_reason'])
        path.unlink()
        path.mkdir()  # A directory/unreadable file must not silently become auto.
        self.assertEqual(pool.read_location_mode()['location_mode'], 'unknown')
        with patch.object(pool.Path, 'open', side_effect=PermissionError('fixture permission denied')):
            self.assertEqual(pool.read_location_mode()['location_mode'], 'unknown')
        path.rmdir()
        path.write_bytes(b'\xff')
        self.assertEqual(pool.read_location_mode()['location_mode'], 'unknown')
        path.unlink()
        path.symlink_to(path.parent / 'missing')
        self.assertEqual(pool.read_location_mode()['location_mode'], 'unknown')

    def test_set_mode_local_atomic_auto_deletes_and_never_writes_config(self):
        original = self.config_path.read_bytes()
        path = pool.location_mode_path()
        for mode in ('travel', 'home', 'auto', 'auto'):
            with patch.object(pool.socket, 'gethostname', return_value='dev-laptop.local'), \
                    patch.object(pool.subprocess, 'run') as ssh, \
                    patch.object(pool, 'probe') as probe, redirect_stdout(io.StringIO()) as out:
                self.assertEqual(pool.main(['--env-label', 'Development Laptop',
                                            '--set-location-mode', mode]), 0)
            ssh.assert_not_called()
            probe.assert_not_called()
            self.assertEqual(json.loads(out.getvalue())['location_mode'], mode)
            self.assertEqual(self.config_path.read_bytes(), original)
            if mode == 'auto':
                self.assertFalse(path.exists())
            else:
                self.assertEqual(path.read_text(), mode + '\n')
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(list(path.parent.iterdir()), [] if mode == 'auto' else [path])
        pool.write_location_mode('travel')
        with patch.object(pool.os, 'replace', side_effect=OSError('fixture replace failure')):
            with self.assertRaises(OSError):
                pool.write_location_mode('home')
        self.assertEqual(path.read_text(), 'travel\n')
        self.assertEqual(list(path.parent.iterdir()), [path])
        self.assertEqual(self.config_path.read_bytes(), original)

    def test_set_mode_remote_ssh_is_bounded_self_contained_and_never_writes_config(self):
        original = self.config_path.read_bytes()

        def remote_write(args, **kwargs):
            self.assertEqual(args[:-1], ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
                                        'dev-laptop'])
            self.assertIn('export PATH=/opt/homebrew/bin:$PATH; python3 -', args[-1])
            self.assertEqual(kwargs['timeout'], 20)
            self.assertTrue(kwargs['check'])
            self.assertNotIn('CONFIG_PATH', kwargs['input'])
            with redirect_stdout(io.StringIO()) as out:
                exec(compile(kwargs['input'], '<remote setter>', 'exec'), {})
            return subprocess.CompletedProcess(args, 0, out.getvalue())

        for mode in ('travel', 'home', 'auto'):
            with patch.object(pool.socket, 'gethostname', return_value='dev-primary'), \
                    patch.object(pool.subprocess, 'run', side_effect=remote_write) as ssh, \
                    patch.object(pool, 'probe') as probe, redirect_stdout(io.StringIO()) as out:
                self.assertEqual(pool.main(['--set-location-mode', mode, '--env-label', 'Development Laptop']), 0)
            ssh.assert_called_once()
            probe.assert_not_called()
            result = json.loads(out.getvalue())
            self.assertEqual(result['location_mode'], mode)
            self.assertIn(str(pool.location_mode_path()), result['location_mode_source'])
            self.assertEqual(self.config_path.read_bytes(), original)
            self.assertEqual(pool.location_mode_path().exists(), mode != 'auto')
        for failure in (subprocess.TimeoutExpired('ssh', 20),
                        subprocess.CalledProcessError(255, 'ssh')):
            with patch.object(pool.socket, 'gethostname', return_value='dev-primary'), \
                    patch.object(pool.subprocess, 'run', side_effect=failure), \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
                with self.assertRaises(SystemExit) as exc:
                    pool.main(['--set-location-mode', 'travel', '--env-label', 'Development Laptop'])
            self.assertNotEqual(exc.exception.code, 0)
            self.assertIn('cannot set location mode on dev-laptop', err.getvalue())
        for label in ('unknown', 'dev-desktop'):
            with self.assertRaises(ValueError):
                pool.set_location_mode(self.config_path, label, 'home')
        self.assertEqual(self.config_path.read_bytes(), original)

    def test_legacy_config_mode_has_no_effect(self):
        config = copy.deepcopy(self.config)
        config['hosts'][0]['location_mode'] = 'home'
        self.config_path.write_text(json.dumps(config))
        host = pool.load_config(self.config_path)['hosts'][0]
        result = pool.assess(reading(location_mode='travel'), host, self.config['roles'])
        self.assertEqual(result['location_mode'], 'travel')
        self.assertFalse(result['eligible_for_new_work'])

    def test_personal_local_automatically_probes_home_reference(self):
        with patch.object(pool.socket, 'gethostname', return_value='dev-laptop.local'), \
                patch.object(pool, 'probe', return_value=reading()) as probe, \
                redirect_stdout(io.StringIO()) as out:
            pool.main([])
        self.assertEqual([call.args[0] for call in probe.call_args_list], [None, 'dev-primary'])
        self.assertEqual(len(json.loads(out.getvalue())['hosts']), 2)


if __name__ == '__main__':
    unittest.main()
