#!/usr/bin/env python3
"""Linux/macOS compute-pool telemetry; JSON by default, --table for people.

Measures this machine and every enabled host; --env-label or --ssh narrows that.
Config lives beside the repo's other config (resolved through installed symlinks).
Unknown hosts can be measured with --ssh but cannot receive work until configured.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import ipaddress
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile

GIB = 1024 ** 3


def location_mode_path():
    return Path.home() / '.config/agents/compute-pool-location'


def read_location_mode():
    path = location_mode_path()
    result = {'location_mode': 'unknown', 'location_mode_source': str(path)}
    try:
        with path.open(encoding='utf-8') as stream:
            mode = stream.read(64)
        if len(mode) == 64:
            raise ValueError('location override exceeds 63 characters')
        mode = mode.strip()
        if mode not in ('home', 'travel'):
            raise ValueError('expected one word: home or travel')
        result['location_mode'] = mode
    except FileNotFoundError:
        if path.is_symlink():
            result['location_mode_error'] = 'location override is a dangling symlink'
        else:
            result.update(location_mode='auto', location_mode_source='default ({} absent)'.format(path))
    except (OSError, ValueError) as exc:
        result['location_mode_error'] = 'cannot read location override: {}'.format(exc)
    return result


def write_location_mode(mode):
    path = location_mode_path()
    if mode == 'auto':
        path.unlink(missing_ok=True)
    else:
        if mode not in ('home', 'travel'):
            raise ValueError('invalid location mode')
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                             prefix='.' + path.name + '.', delete=False) as stream:
                temp = stream.name
                stream.write(mode + '\n')
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, path)
        finally:
            if temp and os.path.exists(temp):
                os.unlink(temp)
    return read_location_mode()


def parse_linux_memory(text):
    values = {key: int(value) * 1024 for key, value in
              re.findall(r"^(\w+):\s+(\d+) kB", text, re.M)}
    total_swap = values['SwapTotal']
    return {'available_memory_gib': values['MemAvailable'] / GIB,
            'total_memory_gib': values['MemTotal'] / GIB,
            'swap_used_fraction': ((total_swap - values['SwapFree']) / total_swap
                                   if total_swap else 0.0)}


def parse_linux_pressure(text):
    match = re.search(r'^some\s+.*?\bavg60=([\d.]+)', text, re.M)
    if not match:
        raise ValueError('missing memory PSI some avg60')
    return float(match[1])


def parse_macos_memory(text):
    page_size = int(re.search(r'page size of (\d+) bytes', text)[1])
    pages = dict(re.findall(r'^Pages (free|inactive|speculative):\s+(\d+)\.', text, re.M))
    return sum(int(pages[key]) for key in ('free', 'inactive', 'speculative')) * page_size / GIB


def parse_macos_swap(text):
    sizes = {name: float(value) * (1024 ** 'BKMGTP'.index(unit.upper()))
             for name, value, unit in re.findall(
                 r'\b(total|used)\s*=\s*([\d.]+)([BKMGTP])', text, re.I)}
    return sizes['used'] / sizes['total'] if sizes['total'] else 0.0


def parse_macos_ac(text):
    match = re.search(r"Now drawing from '(AC Power|Battery Power)'", text)
    if not match:
        raise ValueError('missing power source')
    return match[1] == 'AC Power'


def parse_macos_idle(text):
    return int(re.search(r'"HIDIdleTime"\s*=\s*(\d+)', text)[1]) / 1_000_000_000


def command(*args):
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=3).stdout


def normalize_mac(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9a-fA-F]{1,2}(?::[0-9a-fA-F]{1,2}){5}', value):
        return None
    octets = [int(part, 16) for part in value.split(':')]
    if not any(octets) or octets[0] & 1 or octets == [2, 0, 0, 0, 0, 0]:
        return None
    return ':'.join('{:02x}'.format(part) for part in octets)


def measure_network(system):
    if system == 'Linux':
        ip = shutil.which('ip') or '/usr/sbin/ip'
        routes = json.loads(command(ip, '-j', '-4', 'route', 'show', 'default'))
        routes = [route for route in routes if route.get('gateway') and route.get('dev')]
        # Ambiguous routes fail closed rather than guessing which LAN is home.
        if len(routes) != 1:
            raise ValueError('missing or ambiguous default gateway')
        gateway, interface = routes[0]['gateway'], routes[0]['dev']
        neighbors = json.loads(command(ip, '-j', 'neigh', 'show', 'to', gateway, 'dev', interface))
        mac = next((item.get('lladdr') for item in neighbors if item.get('dst') == gateway), None)
        links = json.loads(command(ip, '-j', 'link', 'show'))
        interfaces = [item.get('address') for item in links if 'UP' in item.get('flags', [])
                      and (item.get('ifname') == interface
                           or Path('/sys/class/net', item['ifname'], 'device').exists())]
    elif system == 'Darwin':
        route = command('/sbin/route', '-n', 'get', 'default')
        gateway = re.search(r'^\s*gateway:\s*(\S+)', route, re.M)[1]
        interface = re.search(r'^\s*interface:\s*(\S+)', route, re.M)[1]
        # macOS hides ARP entries from Python descendants on some installations.
        # The CLI/SSH shell captures them before Python starts; an empty capture fails closed.
        arp = os.environ.get('COMPUTE_POOL_ARP')
        if arp is None:
            arp = command('/usr/sbin/arp', '-an')
        match = re.search(r'\(' + re.escape(gateway) + r'\) at (\S+) on '
                          + re.escape(interface) + r'(?:\s|$)', arp)
        mac = match[1] if match else None
        interfaces = re.findall(r'^\s*ether\s+(\S+)', command('/sbin/ifconfig'), re.M)
    else:
        raise ValueError('unsupported network OS')
    ipaddress.IPv4Address(gateway)
    return {'gateway_ip': gateway, 'gateway_mac': normalize_mac(mac), 'interface': interface,
            'interface_macs': sorted({value for item in interfaces
                                      if (value := normalize_mac(item))})}


def measure_host():
    system = platform.system()
    result = {'hostname': socket.gethostname(), 'system': system,
              'on_ac_power': None, 'user_idle_seconds': None, 'personal_reading_errors': []}
    result.update(read_location_mode())
    if system == 'Linux':
        result.update(parse_linux_memory(Path('/proc/meminfo').read_text()))
        result['memory_pressure'] = parse_linux_pressure(Path('/proc/pressure/memory').read_text())
        result['memory_pressure_kind'] = 'psi_some_avg60'
        result['cores'] = os.cpu_count()
    elif system == 'Darwin':
        result['available_memory_gib'] = parse_macos_memory(command('/usr/bin/vm_stat'))
        result['total_memory_gib'] = int(command('/usr/sbin/sysctl', '-n', 'hw.memsize')) / GIB
        result['cores'] = int(command('/usr/sbin/sysctl', '-n', 'hw.ncpu'))
        result['memory_pressure'] = int(command('/usr/sbin/sysctl', '-n',
                                               'kern.memorystatus_vm_pressure_level'))
        result['memory_pressure_kind'] = 'macos_level'
        result['swap_used_fraction'] = parse_macos_swap(command('/usr/sbin/sysctl', 'vm.swapusage'))
        for key, parser, args in (
                ('on_ac_power', parse_macos_ac, ('/usr/bin/pmset', '-g', 'batt')),
                ('user_idle_seconds', parse_macos_idle, ('/usr/sbin/ioreg', '-c', 'IOHIDSystem'))):
            try:
                result[key] = parser(command(*args))
            except (OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
                result['personal_reading_errors'].append('{}: {}'.format(key, exc))
    else:
        raise ValueError('unsupported OS: ' + system)
    # The 5-minute average too: a full host dips for a minute between bursts.
    result['load_per_core'] = max(os.getloadavg()[:2]) / result['cores']
    result['free_disk_gib'] = shutil.disk_usage(Path.home()).free / GIB
    try:
        result['network'] = measure_network(system)
    except (OSError, ValueError, KeyError, IndexError, TypeError, subprocess.SubprocessError) as exc:
        result['network'] = {'error': str(exc)}
    return result

# END PROBE

MAX_AVAILABLE_THRESHOLD_GIB = 8
MIN_AVAILABLE_RAM_FRACTION = 0.25
MAX_PSI_AVG60 = 5
MACOS_WARN_PRESSURE = 2
MAX_SWAP_FRACTION = 0.8
MAX_LOAD_PER_CORE = 1.0
MIN_DISK_GIB = 15
MIN_PERSONAL_IDLE_SECONDS = 15 * 60
SSH_TIMEOUT_SECONDS = 20
HEADROOM_RAM_GIB_PER_TASK = 6
HEADROOM_CORES_PER_TASK = 2
CONFIG_PATH = Path(__file__).resolve().parents[3] / 'config/compute-pool.json'


def load_config(path):
    config = json.loads(Path(path).read_text())
    if set(config['roles']) != {'dedicated', 'primary', 'personal'}:
        raise ValueError('roles must be dedicated, primary and personal')
    for limits in config['roles'].values():
        if set(limits) != {'max_tasks', 'cores_per_task', 'ram_gib_per_task'}:
            raise ValueError('invalid role cap fields')
        if not all(type(value) in (int, float) and math.isfinite(value) and value > 0
                   for value in limits.values()) or type(limits['max_tasks']) is not int:
            raise ValueError('role caps must be positive; max_tasks must be an integer')
    labels, targets = set(), set()
    for host in config['hosts']:
        if (host['role'] not in config['roles'] or type(host['enabled']) is not bool
                or not isinstance(host['env_label'], str) or not host['env_label']
                or not isinstance(host['ssh'], str) or not valid_ssh_target(host['ssh'])
                or not isinstance(host.get('hostnames', []), list)
                or not all(isinstance(name, str) and name for name in host.get('hostnames', []))):
            raise ValueError('invalid host entry')
        if host['env_label'] in labels or host['ssh'] in targets:
            raise ValueError('duplicate environment label or SSH target')
        labels.add(host['env_label'])
        targets.add(host['ssh'])
    for host in config['hosts']:
        if 'home_reference' in host and (not isinstance(host['home_reference'], str)
                                        or host['home_reference'] not in labels
                                        or host['home_reference'] == host['env_label']):
            raise ValueError('home_reference must name another configured environment')
    return config


def valid_ssh_target(target):
    # SSH aliases or user@host only; never allow options, shell syntax or whitespace.
    return bool(re.fullmatch(r'(?:[\w.-]+@)?[\w][\w.-]*', target, re.ASCII))


def matches_local(host, hostname):
    names = [host['ssh'].split('@')[-1]] + host.get('hostnames', [])
    return any(name.casefold().split('.')[0] == hostname.casefold().split('.')[0]
               for name in names)


def task_cap(readings, limits):
    return max(0, min(limits['max_tasks'], int(readings['cores'] / limits['cores_per_task']),
                      int(readings['total_memory_gib'] / limits['ram_gib_per_task'])))


def detect_location(readings, reference):
    network = readings.get('network', {})
    home = (reference or {}).get('network', {})
    mac = normalize_mac(network.get('gateway_mac'))
    home_mac = normalize_mac(home.get('gateway_mac'))
    interfaces = {normalize_mac(value) for value in home.get('interface_macs', [])} - {None}
    if not readings.get('reachable') or not (reference or {}).get('reachable') or not mac:
        return 'unknown', 'gateway or home-reference reading unavailable'
    if mac in interfaces:
        return 'home', 'gateway MAC matches home-reference interface'
    if not home_mac:
        return 'unknown', 'home-reference gateway MAC unavailable'
    if mac == home_mac:
        return 'home', 'gateway MAC matches home-reference gateway (IPs may differ)'
    return 'away', 'gateway MAC differs from home-reference gateway and interfaces'


def assess(readings, host, roles, reference=None):
    result = dict(readings, role=host['role'] if host else None,
                  enabled=host['enabled'] if host else False)
    busy_reasons = []
    reasons = []
    if not readings.get('reachable'):
        busy_reasons.append('host unreachable or measurement failed')
    else:
        minimum_available = min(MAX_AVAILABLE_THRESHOLD_GIB,
                                readings['total_memory_gib'] * MIN_AVAILABLE_RAM_FRACTION)
        for condition, reason in (
                (readings['available_memory_gib'] < minimum_available,
                 'available RAM < {:g} GiB'.format(minimum_available)),
                (readings['memory_pressure_kind'] == 'psi_some_avg60'
                 and readings['memory_pressure'] > MAX_PSI_AVG60, 'memory PSI avg60 > 5'),
                (readings['memory_pressure_kind'] == 'macos_level'
                 and readings['memory_pressure'] >= MACOS_WARN_PRESSURE, 'macOS pressure >= 2'),
                (readings['memory_pressure_kind'] == 'psi_some_avg60'
                 and readings['swap_used_fraction'] > MAX_SWAP_FRACTION, 'swap used > 80%'),
                (readings['load_per_core'] > MAX_LOAD_PER_CORE, 'load/core > 1.0')):
            if condition:
                busy_reasons.append(reason)
        if readings['free_disk_gib'] < MIN_DISK_GIB:
            reasons.append('free home-volume disk < 15 GiB')
    if not host:
        reasons.append('host is not configured')
    elif not host['enabled']:
        reasons.append('host disabled in config')
    personal_reasons = []
    if result['role'] == 'personal':
        mode = readings.get('location_mode', 'unknown')
        detected, reason = detect_location(readings, reference)
        location = {'auto': detected, 'home': 'home', 'travel': 'away'}.get(mode, 'unknown')
        location_reason = (reason if mode == 'auto' else 'manual {} override'.format(mode))
        if mode not in ('auto', 'home', 'travel') or readings.get('location_mode_error'):
            location = 'unknown'
            location_reason = readings.get('location_mode_error', 'location override reading unavailable')
        result.update(location_mode=mode, detected_location=detected, location=location,
                      location_mode_source=readings.get('location_mode_source', 'unavailable'),
                      location_reason=location_reason,
                      detection_reason=reason, home_reference=host.get('home_reference'),
                      home_reference_network=(reference or {}).get('network'))
        if location != 'home':
            personal_reasons.append('location {}: {}'.format(location, result['location_reason']))
        if readings.get('on_ac_power') is not True:
            personal_reasons.append('AC power unavailable or not connected')
        idle = readings.get('user_idle_seconds')
        if (type(idle) not in (int, float) or not math.isfinite(idle)
                or idle < MIN_PERSONAL_IDLE_SECONDS):
            personal_reasons.append('user idle unavailable or < 900 seconds')
    cap = task_cap(readings, roles[host['role']]) if host and readings.get('reachable') else 0
    if cap == 0:
        reasons.append('task cap is zero')
    reasons += busy_reasons + personal_reasons
    # Worker-equivalent spare RAM/CPU; eligibility separately gates pressure/swap/disk.
    headroom = (min(readings['available_memory_gib'] / HEADROOM_RAM_GIB_PER_TASK,
                    max(0, readings['cores'] * (1 - readings['load_per_core'])) /
                    HEADROOM_CORES_PER_TASK) if readings.get('reachable') else 0.0)
    result.update(busy=bool(busy_reasons), busy_reasons=busy_reasons,
                  eligible_for_new_work=not reasons, eligibility_reasons=reasons,
                  personal_eligibility_reasons=personal_reasons, task_cap=cap,
                  headroom=round(headroom, 3))
    return result


def placement_order(hosts, counts):
    """Eligible portable-task choices; callers reserve resources and reassess after each choice."""
    tier = {'dedicated': 0, 'personal': 1, 'primary': 2}
    return sorted((host for host in hosts if host['eligible_for_new_work']
                   and host['env_label'] in counts
                   and counts[host['env_label']] < host['task_cap']),
                  key=lambda host: (tier[host['role']], -host['headroom'], not host['local']))


def set_location_mode(path, label, mode):
    config = load_config(path)
    host = next((host for host in config['hosts'] if host['env_label'] == label), None)
    if host is None:
        raise ValueError('unmapped environment label {!r}'.format(label))
    if host['role'] != 'personal':
        raise ValueError('location overrides require a personal host')
    if mode not in ('auto', 'home', 'travel'):
        raise ValueError('invalid location mode')
    try:
        if matches_local(host, socket.gethostname()):
            result = write_location_mode(mode)
        else:
            source = Path(__file__).read_text().split('\n# END PROBE\n', 1)[0]
            completed = subprocess.run(
                ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8', host['ssh'],
                 'export PATH=/opt/homebrew/bin:$PATH; python3 -'],
                input=source + '\nprint(json.dumps(write_location_mode(' + repr(mode) + ')))\n',
                text=True, capture_output=True, check=True, timeout=SSH_TIMEOUT_SECONDS)
            result = json.loads(completed.stdout)
        if result.get('location_mode') != mode or result.get('location_mode_error'):
            raise ValueError('override verification failed')
        return result
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise ValueError('cannot set location mode on {}: {}'.format(host['ssh'], exc)) from exc


def validate_readings(readings):
    for key in ('cores', 'total_memory_gib', 'available_memory_gib', 'memory_pressure',
                'swap_used_fraction', 'load_per_core', 'free_disk_gib'):
        value = readings[key]
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError('invalid reading: ' + key)
    if (readings['cores'] <= 0 or readings['total_memory_gib'] <= 0
            or readings['swap_used_fraction'] > 1
            or readings['memory_pressure_kind'] not in ('psi_some_avg60', 'macos_level')):
        raise ValueError('invalid measurement range or pressure kind')
    return dict(readings, reachable=True)


def probe(target=None):
    try:
        if target is None:
            return validate_readings(measure_host())
        source = Path(__file__).read_text().split('\n# END PROBE\n', 1)[0]
        completed = subprocess.run(
            ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8', target,
             'COMPUTE_POOL_ARP="$(/usr/sbin/arp -an 2>/dev/null)"; '
             'export COMPUTE_POOL_ARP; export PATH=/opt/homebrew/bin:$PATH; python3 -'],
            input=source + '\nprint(json.dumps(measure_host()))\n', text=True,
            capture_output=True, check=True, timeout=SSH_TIMEOUT_SECONDS)
        return validate_readings(json.loads(completed.stdout))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        return {'reachable': False, 'error': str(exc)}


def table(hosts):
    rows = [['HOST', 'ROLE', 'ON', 'RAM avail/total GiB', 'CORES', 'PRESSURE', 'SWAP',
             'LOAD/C', 'DISK GiB', 'AC', 'IDLE s', 'BUSY', 'ELIGIBLE', 'CAP', 'HEADROOM']]
    for host in hosts:
        if not host['reachable']:
            rows.append([host['target'], host['role'] or '?', str(host['enabled']),
                         *(['-'] * 8), 'yes', 'no', '0', '0'])
            continue
        rows.append([host['target'], host['role'] or '?', str(host['enabled']),
                     '{:.1f}/{:.1f}'.format(host['available_memory_gib'], host['total_memory_gib']),
                     str(host['cores']), '{}:{}'.format(host['memory_pressure_kind'], host['memory_pressure']),
                     '{:.0%}'.format(host['swap_used_fraction']), '{:.2f}'.format(host['load_per_core']),
                     '{:.1f}'.format(host['free_disk_gib']), str(host['on_ac_power']),
                     '-' if host['user_idle_seconds'] is None else '{:.0f}'.format(host['user_idle_seconds']),
                     str(host['busy']), str(host['eligible_for_new_work']), str(host['task_cap']),
                     str(host['headroom'])])
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    lines = ['  '.join(cell.ljust(width) for cell, width in zip(row, widths)) for row in rows]
    for host in hosts:
        if host.get('role') == 'personal':
            lines.append('{}: mode={} source={} location={} detected={}; {}'.format(
                host['target'], host['location_mode'], host['location_mode_source'],
                host['location'], host['detected_location'], host['location_reason']))
            if host['location_mode'] != 'auto':
                lines.append('{}: detection: {}'.format(host['target'], host['detection_reason']))
        if host['eligibility_reasons']:
            lines.append('{}: {}'.format(host['target'], '; '.join(host['eligibility_reasons'])))
        if host.get('error'):
            lines.append('{}: {}'.format(host['target'], host['error']))
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=CONFIG_PATH)
    parser.add_argument('--env-label', action='append', default=[])
    parser.add_argument('--ssh', action='append', default=[])
    parser.add_argument('--table', action='store_true')
    parser.add_argument('--set-location-mode', choices=('auto', 'home', 'travel'),
                        help='set the override file on one personal --env-label host, then exit')
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        labels = {host['env_label']: host for host in config['hosts']}
        targets = {host['ssh']: host for host in config['hosts']}
        if args.set_location_mode:
            if len(args.env_label) != 1 or args.ssh:
                parser.error('--set-location-mode requires exactly one --env-label and no --ssh')
            result = set_location_mode(args.config, args.env_label[0], args.set_location_mode)
            print(json.dumps(dict(result, env_label=args.env_label[0]), ensure_ascii=False))
            return 0
        remote = list(args.ssh)
        for label in args.env_label:
            if label not in labels:
                parser.error('unmapped environment label {!r}; add it to {}'.format(label, args.config))
            remote.append(labels[label]['ssh'])
        if not remote:
            remote = [host['ssh'] for host in config['hosts'] if host['enabled']]
        if not all(valid_ssh_target(target) for target in remote):
            parser.error('invalid SSH target')
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    local_host = next((host for host in config['hosts']
                       if matches_local(host, socket.gethostname())), None)
    requests = [(None, local_host)]
    for target in dict.fromkeys(remote):
        if not (local_host and target == local_host['ssh']) and not matches_local(
                {'ssh': target}, socket.gethostname()):
            requests.append((target, targets.get(target)))
    # A personal orchestrator must measure its home reference even when not explicitly selected.
    for _, host in list(requests):
        reference = labels.get(host.get('home_reference')) if host else None
        if reference and not any(item and item['env_label'] == reference['env_label']
                                 for _, item in requests):
            requests.append((reference['ssh'], reference))
    with ThreadPoolExecutor(max_workers=min(32, len(requests))) as executor:
        readings = list(executor.map(probe, (target for target, _ in requests)))
    hosts = []
    by_label = {host['env_label']: reading for (_, host), reading in zip(requests, readings) if host}
    for (target, host), reading in zip(requests, readings):
        reference = by_label.get(host.get('home_reference')) if host else None
        result = assess(reading, host, config['roles'], reference)
        result.update(target=target or socket.gethostname(), local=target is None,
                      env_label=host['env_label'] if host else None)
        hosts.append(result)
    print(table(hosts) if args.table else json.dumps({'hosts': hosts}, indent=2))
    return 0


if __name__ == '__main__':
    if (platform.system() == 'Darwin' and 'COMPUTE_POOL_ARP' not in os.environ
            and not any(arg.startswith('--set-location-mode') for arg in sys.argv[1:])):
        # exec, rather than spawning a shell from Python, also works for Mac-local runs.
        os.execv('/bin/sh', ['sh', '-c',
                            'COMPUTE_POOL_ARP="$(/usr/sbin/arp -an 2>/dev/null)"; '
                            'export COMPUTE_POOL_ARP; exec "$@"',
                            'sh', sys.executable, str(Path(__file__).resolve()), *sys.argv[1:]])
    raise SystemExit(main())
