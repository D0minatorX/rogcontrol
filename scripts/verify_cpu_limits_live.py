#!/usr/bin/env python3
"""One-shot installed CPU backend verification. Run as your normal desktop user.

Never saves user settings. Service stop may update clean_shutdown metadata.
Uses stock CO during the test; restores saved effective CPU
settings and captured cpufreq state. CO has no readable getter, so its physical
value cannot be independently verified. SIGKILL/power loss cannot run cleanup.
"""
import contextlib
from datetime import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

SERVICE = 'rogcontrol-enforcer.service'


def power_limits(output):
    found = {}
    for key, label in [('stapm', 'STAPM LIMIT'), ('fast', 'PPT LIMIT FAST'), ('slow', 'PPT LIMIT SLOW')]:
        match = re.search(r'\|\s*' + label + r'\s*\|\s*([0-9.]+)\s*\|', output)
        if not match:
            raise ValueError('RyzenAdj did not expose ' + label)
        found[key] = round(float(match.group(1)) * 1000)
    return found


def temperature_limit(output):
    match = re.search(r'\|\s*THM LIMIT CORE\s*\|\s*([0-9.]+)\s*\|', output)
    if not match or not 60 <= float(match.group(1)) <= 100:
        raise ValueError('Missing/unsupported THM LIMIT CORE for exact target restoration')
    value = float(match.group(1))
    if value != int(value):
        raise ValueError('Fractional temperature target cannot be exactly restored')
    return int(value)


def test_limits(baseline):
    targets = {key: min(cap, value - 5000) // 1000 * 1000
               for key, value, cap in [('stapm', baseline['stapm'], 25000),
                                       ('fast', baseline['fast'], 35000),
                                       ('slow', baseline['slow'], 25000)]}
    if any(value < 15000 for value in targets.values()):
        raise ValueError('Firmware limits too low for a distinct conservative test (minimum 15 W)')
    return targets


def close_enough(actual, wanted):
    return all(abs(actual[key] - value) <= 1000 for key, value in wanted.items())


def settings_digest(data):
    value = json.loads(data)
    # The enforcer's normal stop and boot-tracking bookkeeping.
    for key in ('clean_shutdown', 'boot_id', 'boot_started', 'boot_proven_id',
                'boot_fail_count', 'safety_tripped'):
        value.pop(key, None)
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def save(folder, report):
    folder.mkdir(parents=True, exist_ok=True)
    temp = folder / 'report.tmp'
    temp.write_text(json.dumps(report, indent=2, default=str) + '\n')
    temp.replace(folder / 'report.json')


def run_check(backend, folder):
    report = {'passed': False, 'restored': False, 'changes_started': False,
              'scope': 'Installed CPUController.write and CPU hardware; no user settings saved (service may update clean_shutdown metadata)',
              'co_readback': 'Unsupported: no Curve Optimizer getter; no negative offset is tested',
              'errors': []}
    save(folder, report)
    paused = False
    try:
        backend.prepare()
        # Set before pause: even a partially failing service stop must be undone.
        paused = True
        backend.pause()
        report['changes_started'] = True
        save(folder, report)
        report['checks'] = backend.exercise()
        report['passed'] = report['checks']['backend_passed']
    except BaseException as error:
        report['errors'].append(type(error).__name__ + ': ' + str(error))
    finally:
        handlers = {}
        if paused:
            for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                handlers[sig] = signal.signal(sig, signal.SIG_IGN)
            try:
                # prepare captured everything required for restoration; pause itself
                # makes no hardware writes, so only restore after exercise starts.
                if report['changes_started']:
                    backend.restore()
                    report['restored'] = True
            except BaseException as error:
                report['passed'] = False
                report['errors'].append('RESTORE FAILED: ' + str(error))
            finally:
                try:
                    backend.resume()
                except BaseException as error:
                    report['passed'] = False
                    report['errors'].append('SERVICE/LOCK RESTORE FAILED: ' + str(error))
                for sig, handler in handlers.items():
                    signal.signal(sig, handler)
        report['passed'] = bool(report['passed'] and report['restored'] and not report['errors'])
        save(folder, report)
    return report


class LiveBackend:
    def __init__(self, folder):
        self.folder = folder
        self.events = []
        self.lock = None
        self.was_active = False
        self.snapshot = {}

    def command(self, args, timeout=30, check=True):
        result = subprocess.run([str(x) for x in args], capture_output=True, text=True, timeout=timeout)
        event = {'command': [str(x) for x in args], 'returncode': result.returncode,
                 'stdout': result.stdout, 'stderr': result.stderr}
        self.events.append(event)
        (self.folder / 'commands.json').write_text(json.dumps(self.events, indent=2) + '\n')
        if check and result.returncode:
            raise RuntimeError('Command failed: ' + ' '.join(map(str, args)) + '\n' + result.stderr.strip())
        return result

    def helper(self, *args):
        self.command(['sudo', '-n', self.helper_path, *args])

    def info(self, label):
        result = self.command(['sudo', '-n', 'flock', '-w', '10', '/run/rogcontrol-helper.lock', self.ryzenadj, '--info'])
        (self.folder / (label + '.txt')).write_text(result.stdout + result.stderr)
        self.last_temperature = temperature_limit(result.stdout)
        return power_limits(result.stdout)

    def prepare(self):
        if os.geteuid() == 0:
            raise RuntimeError('Run as the desktop user, without sudo before python3')
        if re.search(r'^NoNewPrivs:\s+1$', Path('/proc/self/status').read_text(), re.M):
            raise RuntimeError('NoNewPrivs blocks sudo here. Run this command in your normal desktop terminal.')
        install = Path.home() / '.local/lib/rogcontrol'
        if not (install / 'cpu_plan.py').is_file():
            raise RuntimeError('Installed ROG Control package was not found')
        sys.path.insert(0, str(install.parent))
        from rogcontrol import hardware, config, app_profiles, profile_requests, fancurve
        from rogcontrol.qt.controllers.cpu import CpuController
        self.h, self.cfgmod, self.apps, self.requests, self.fancurve = hardware, config, app_profiles, profile_requests, fancurve
        if Path(hardware.__file__).resolve().parent != install.resolve():
            raise RuntimeError('Wrong package imported; run from a fresh Python process')
        self.helper_path = '/usr/local/bin/rogcontrol-helper'
        self.ryzenadj = shutil.which('ryzenadj')
        if not self.ryzenadj or not Path(self.helper_path).is_file() or not hardware.cpu_is_amd():
            raise RuntimeError('This bounded check requires AMD, RyzenAdj and the installed helper')
        # Authentication is interactive only here, before services/settings change.
        subprocess.run(['sudo', '-v'], check=True)
        self.original_power = self.info('original-power')
        self.original_temperature = self.last_temperature
        self.config_path = Path(config.CONFIG_PATH)
        self.config_bytes = self.config_path.read_bytes()
        self.cfg = config.load_config()
        self.name = self.cfg['current_profile']
        self.cpu = dict(self.cfg['profiles'][self.name].get('cpu', {}))
        self.fans = self.cfg['profiles'][self.name].get('fans', {})
        if self.cpu.get('limits_enabled') is not False or self.cpu.get('coall') != 0:
            raise RuntimeError('This check requires the current profile limits disabled and CO 0; no settings changed')
        if self.cfg.get('safety_tripped'):
            raise RuntimeError('Boot safety safeguard is active; aborting before changes')
        if hardware.fan_boost_active(hardware.read_fan_boost()):
            raise RuntimeError('Temporary fan boost active; retry after it expires')
        if app_profiles.running_paths(self.cfg):
            raise RuntimeError('Application override active; close configured applications first')
        self.request_dir = profile_requests.directory()
        for name in ('pending.json', 'app-profile-fields.json'):
            path = self.request_dir / name
            if path.exists() and path.read_text().strip() not in ('', '[]', '{}'):
                raise RuntimeError('Pending profile reconciliation: ' + str(path))
        self.caps = hardware.detect_capabilities(probe_gpu=False)
        if not self.caps.get('ryzenadj') or not self.caps.get('fw_power_reset'):
            raise RuntimeError('CPU apply/reset capabilities unavailable')
        if not all(key in self.cpu for key in ('stapm', 'fast', 'slow', 'temp', 'coall')):
            raise RuntimeError('Saved CPU restoration data is incomplete')
        # Validate saved values against helper ranges before any possible write.
        bounds = {'stapm': (15000, 150000), 'fast': (15000, 165000), 'slow': (15000, 150000), 'temp': (60, 100), 'coall': (-30, 0)}
        if any(type(self.cpu[k]) is not int or not low <= self.cpu[k] <= high for k, (low, high) in bounds.items()):
            raise RuntimeError('Saved CPU settings are outside helper restoration ranges')
        self.policy_path = Path(hardware.THROTTLE_POLICY_PATH)
        if not self.policy_path.exists():
            raise RuntimeError('This bounded restore requires the ASUS thermal-policy control')
        self.thermal = int(self.policy_path.read_text())
        if self.thermal not in (0, 1, 2):
            raise RuntimeError('Unsupported original ASUS thermal policy')
        paths = sorted(Path('/sys/devices/system/cpu/cpufreq').glob('policy*'))
        self.policies = {}
        for path in paths:
            self.policies[str(path)] = {name: (path / name).read_text().strip() for name in
                ('scaling_min_freq', 'scaling_max_freq', 'scaling_governor', 'energy_performance_preference')}
        if not self.policies or len({json.dumps(v, sort_keys=True) for v in self.policies.values()}) != 1:
            raise RuntimeError('Missing/heterogeneous policy state cannot be restored by bounded helper commands')
        self.freq = next(iter(self.policies.values()))
        if self.freq['scaling_governor'] != 'powersave' or self.freq['energy_performance_preference'] == 'custom':
            raise RuntimeError('Unsupported governor/EPP restoration state')
        self.boost = Path('/sys/devices/system/cpu/cpufreq/boost').read_text().strip()
        if self.boost not in ('0', '1'):
            raise RuntimeError('Unsupported boost restoration state')
        if not self.fans or any(ch not in hardware.FAN_CHANNELS or len(points) < 2 for ch, points in self.fans.items()):
            raise RuntimeError('Saved fan curves are missing or invalid')
        self.fan_enabled = hardware.read_fan_curve_enabled()
        self.fan_actual = {ch: hardware.read_fan_curve_points(ch) for ch in hardware.FAN_CHANNELS}
        if any(ch not in self.fans and self.fan_enabled.get(ch) for ch in hardware.FAN_CHANNELS):
            raise RuntimeError('An enabled fan has no saved restoration curve')
        if any(not self.fan_enabled.get(ch) or not fancurve.curve_matches_hardware(points, self.fan_actual.get(ch))
               for ch, points in self.fans.items()):
            raise RuntimeError('Live fan state differs from saved profile; cannot guarantee restoration')
        # No QObject or GUI instantiated; call the installed real write method.
        self.controller = SimpleNamespace(app=SimpleNamespace(config=self.cfg))
        self.controller.build_rows = lambda caps: CpuController.build_rows(self.controller, caps)
        self.write = lambda values, baseline: CpuController.write(self.controller, values, baseline, self.caps)
        self.snapshot = {'profile': self.name, 'cpu': self.cpu, 'fans': self.fans,
                         'cpufreq': self.policies, 'boost': self.boost, 'thermal': self.thermal,
                         'original_power_mw': self.original_power, 'original_temperature': self.original_temperature,
                         'fan_actual': self.fan_actual, 'fan_enabled': self.fan_enabled,
                         'config_sha256': hashlib.sha256(self.config_bytes).hexdigest(),
                         'installed_files': {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in
                            [install / 'cpu_plan.py', install / 'qt/controllers/cpu.py', Path(self.helper_path)]}}
        (self.folder / 'before.json').write_text(json.dumps(self.snapshot, indent=2) + '\n')
        print('Preflight complete. Temporarily testing stock-CO CPU power limits; config will not be saved.', flush=True)

    def pause(self):
        state = self.command(['systemctl', '--user', 'is-active', SERVICE], check=False)
        self.was_active = state.stdout.strip() == 'active'
        if state.stdout.strip() not in ('active', 'inactive', 'failed'):
            raise RuntimeError('Cannot safely determine enforcer service state')
        self.snapshot['service_was_active'] = self.was_active
        (self.folder / 'before.json').write_text(json.dumps(self.snapshot, indent=2) + '\n')
        if self.was_active:
            self.command(['systemctl', '--user', 'stop', SERVICE])
        self.lock = (self.request_dir / 'worker.lock').open('a')
        deadline = time.monotonic() + 15
        while True:
            try:
                fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise RuntimeError('Timed out waiting for another hardware operation')
                time.sleep(.2)
        if settings_digest(self.config_path.read_bytes()) != settings_digest(self.config_bytes) or self.apps.running_paths(self.cfg):
            raise RuntimeError('Profile changed during preflight; retry')
        for directory, values in self.policies.items():
            if any((Path(directory) / key).read_text().strip() != value for key, value in values.items()):
                raise RuntimeError('Live CPU policy changed during preflight; retry')
        if not close_enough(self.info('locked-before-power'), self.original_power):
            raise RuntimeError('Live CPU power changed during preflight; retry')

    def exercise(self):
        self.helper('cpucoreset')
        self.helper('cpufwlimits')
        baseline = self.info('firmware-baseline')
        targets = test_limits(baseline)
        values = dict(targets, temp=self.original_temperature, coall=0, limits_enabled=True)
        saved, errors = self.write(values, {'limits_enabled': False})
        if errors or saved.get('limits_enabled') is not True:
            raise RuntimeError('Installed controller apply failed: ' + repr((saved, errors)))
        applied = self.info('applied-immediate')
        time.sleep(4)
        held = self.info('applied-after-4s')
        saved_off, errors = self.write({'limits_enabled': False}, {'limits_enabled': True})
        if errors or saved_off.get('limits_enabled') is not False:
            raise RuntimeError('Installed controller unapply failed: ' + repr((saved_off, errors)))
        released = self.info('unapplied-immediate')
        time.sleep(4)
        released_held = self.info('unapplied-after-4s')
        checks = {'baseline_mw': baseline, 'target_mw': targets, 'applied_mw': applied,
                  'applied_4s_mw': held, 'unapplied_mw': released, 'unapplied_4s_mw': released_held,
                  'controller_enabled_saved': saved.get('limits_enabled'),
                  'controller_disabled_saved': saved_off.get('limits_enabled'),
                  'co_tested': 0, 'co_effect_verified': False,
                  'apply_passed': close_enough(applied, targets) and close_enough(held, targets),
                  'unapply_passed': close_enough(released, baseline) and close_enough(released_held, baseline)}
        checks['backend_passed'] = checks['apply_passed'] and checks['unapply_passed']
        return checks

    def restore(self):
        print('Restoring original saved CPU settings, fan curves and captured clock/EPP state…', flush=True)
        errors = []
        def attempt(*args):
            try:
                self.helper(*args)
            except Exception as error:
                errors.append(str(error))
        attempt('cpupolicy', self.thermal)
        attempt('cpucoreset')
        attempt('cpufwlimits')
        try:
            self.command(['sudo', '-n', 'flock', '-w', '10', '/run/rogcontrol-helper.lock', self.ryzenadj, '--tctl-temp=' + str(self.original_temperature)])
        except Exception as error:
            errors.append(str(error))
        # Restore actual cpufreq values rather than config maxima ignored with boost off.
        attempt('cpuboost', self.boost)
        attempt('cpuepp', self.freq['energy_performance_preference'])
        attempt('cpuclock', self.freq['scaling_max_freq'])
        attempt('cpuminclock', self.freq['scaling_min_freq'])
        for index, (channel, points) in enumerate(self.fans.items()):
            if index:
                time.sleep(self.fancurve.CHANNEL_GAP_S)
            attempt('fan', channel, *self.fancurve.curve_to_flat(points))
        for directory, wanted in self.policies.items():
            for key, value in wanted.items():
                if (Path(directory) / key).read_text().strip() != value:
                    errors.append('cpufreq readback differs: ' + directory + '/' + key)
        if settings_digest(self.config_path.read_bytes()) != settings_digest(self.config_bytes):
            errors.append('User settings changed externally during the test; this script never saves user settings')
        try:
            actual = self.info('restored-power')
            if not close_enough(actual, self.original_power):
                errors.append('Restored power limits differ from original readback')
            if self.last_temperature != self.original_temperature:
                errors.append('Restored temperature target differs from original readback')
            enabled = self.h.read_fan_curve_enabled()
            for ch, points in self.fans.items():
                if not enabled.get(ch) or not self.fancurve.curve_matches_hardware(points, self.h.read_fan_curve_points(ch)):
                    errors.append('Fan restoration readback differs: ' + ch)
        except Exception as error:
            errors.append(str(error))
        if errors:
            raise RuntimeError('; '.join(errors))

    def resume(self):
        if self.lock is not None:
            self.lock.close()
            self.lock = None
        if self.was_active:
            self.command(['systemctl', '--user', 'start', SERVICE])


def main():
    folder = Path(__file__).resolve().parents[1] / 'results' / ('cpu-hardware-check-' + datetime.now().strftime('%Y%m%d-%H%M%S'))
    folder.mkdir(parents=True)
    print('Results:', folder, flush=True)
    print('Automatic cleanup covers normal errors and INT/TERM/HUP; SIGKILL or power loss cannot run cleanup.', flush=True)
    def interrupt(sig, frame):
        raise KeyboardInterrupt('signal ' + str(sig))
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, interrupt)
    backend = LiveBackend(folder)
    with (folder / 'console.log').open('w') as console:
        class Tee:
            def write(self, text):
                sys.__stdout__.write(text)
                console.write(text)
            def flush(self):
                sys.__stdout__.flush()
                console.flush()
        with contextlib.redirect_stdout(Tee()):
            report = run_check(backend, folder)
            print(json.dumps(report, indent=2), flush=True)
    print('Results:', folder / 'report.json', flush=True)
    if report['changes_started'] and not report['restored']:
        print('If restoration failed, use the ROG Control app to re-apply your original profile; recovery snapshot: ' + str(folder / 'before.json'), flush=True)
    if backend.was_active and any('SERVICE/LOCK RESTORE FAILED' in error for error in report['errors']):
        print('Restore the original service state with: systemctl --user start ' + SERVICE, flush=True)
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
