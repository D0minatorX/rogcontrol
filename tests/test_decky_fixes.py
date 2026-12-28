import copy
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from contextlib import nullcontext
from unittest import mock

from rogcontrol import decky, decky_install, hardware, profile_requests


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent.parent / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = temp.name
        self.patch(mock.patch.dict(os.environ, {'XDG_RUNTIME_DIR': temp.name}))

    def patch(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value


class CpuApplyTests(Base):
    def setUp(self):
        super().setUp()
        self.cfg = {'current_profile': 'Quiet', 'safety_tripped': True,
                    'profiles': {'Quiet': {'cpu': {'coall': -20, 'boost': True}}}}
        self.patch(mock.patch.object(decky.profile_requests, 'hardware_apply_lock', return_value=nullcontext()))
        self.patch(mock.patch.object(decky.config, 'load_config', side_effect=lambda: copy.deepcopy(self.cfg)))
        self.update = self.patch(mock.patch.object(decky.config, 'update_config', side_effect=lambda fn: fn(self.cfg)))
        self.patch(mock.patch.object(hardware, 'detect_capabilities', return_value={'cpu_boost': True}))
        self.patch(mock.patch.object(decky, 'get_state', return_value={}))

    def test_tripped_sends_stock_but_keeps_saved_value(self):
        with mock.patch.object(decky, '_apply_cpu_profile') as apply:
            decky.set_cpu_value('boost', False)
        self.assertEqual(apply.call_args.args[0]['coall'], 0)
        self.assertEqual(self.cfg['profiles']['Quiet']['cpu'], {'coall': -20, 'boost': False})

    def test_failed_apply_saves_nothing(self):
        with mock.patch.object(hardware, 'run_helper_logged', return_value=(False, 'nope')):
            with self.assertRaisesRegex(RuntimeError, 'nope'):
                decky.set_cpu_value('boost', False)
        self.update.assert_not_called()


class GpuStateTests(Base):
    def test_state_never_writes_and_follows_cached_result(self):
        for name, value in (('have_cmd', True), ('nvidia_access_error', None),
                            ('dgpu_is_suspended', False), ('detect_gpu_max_clock', 2400)):
            self.patch(mock.patch.object(hardware, name, return_value=value))
        helper = self.patch(mock.patch.object(hardware, 'run_helper'))
        logged = self.patch(mock.patch.object(hardware, 'run_helper_logged'))
        def span():
            return decky.get_state({}, {'nvidia': True})['capabilities']['gpu_clock_range_mhz']
        self.assertEqual(span(), [hardware.CLOCK_LIMIT_MIN, 2400])
        helper.assert_not_called()
        logged.assert_not_called()
        helper.return_value = (False, '')
        hardware.gpu_clock_limit_supported(1500)
        self.assertIsNone(span())
        helper.return_value = (True, '')
        hardware.gpu_clock_limit_supported(1500)
        self.assertIsNotNone(span())


class PathTests(Base):
    def test_unset_runtime_dir_uses_run_user(self):
        with mock.patch.dict(os.environ, {}), mock.patch.object(Path, 'is_dir', return_value=True), mock.patch.object(Path, 'mkdir'):
            del os.environ['XDG_RUNTIME_DIR']
            self.assertEqual(profile_requests.directory(),
                             Path(f'/run/user/{os.getuid()}/rogcontrol-profile-requests'))

    def test_writable_follows_parent(self):
        self.assertTrue(decky_install.can_install(Path(self.tmp) / 'ROG-Control'))
        with mock.patch.object(decky_install.os, 'access', return_value=False):
            self.assertFalse(decky_install.can_install(Path(self.tmp) / 'ROG-Control'))


class BridgeTests(Base):
    def test_non_root_gets_session_environment(self):
        launcher = Path(self.tmp) / '.local/bin/rogcontrol'
        launcher.parent.mkdir(parents=True)
        launcher.write_text('')
        stub = types.SimpleNamespace(DECKY_USER_HOME=self.tmp)
        with mock.patch.dict(sys.modules, {'decky': stub}):
            module = load('decky_fix_main', 'decky/main.py')
        done = types.SimpleNamespace(stdout='{"ok":true}', stderr='', returncode=0)
        with mock.patch.dict(os.environ, {}), \
                mock.patch.object(module.os, 'geteuid', return_value=1000), \
                mock.patch.object(Path, 'is_dir', return_value=True), \
                mock.patch.object(Path, 'exists', return_value=True), \
                mock.patch.object(module.subprocess, 'run', return_value=done) as run:
            del os.environ['XDG_RUNTIME_DIR']
            module.Plugin()._command(['state'], 30)
        runtime = f'/run/user/{os.getuid()}'
        env = run.call_args.kwargs['env']
        self.assertEqual(env['XDG_RUNTIME_DIR'], runtime)
        self.assertEqual(env['DBUS_SESSION_BUS_ADDRESS'], f'unix:path={runtime}/bus')
        self.assertEqual(run.call_args.args[0][0], str(launcher))


class TelemetryTests(Base):
    def test_gpu_query_is_reused_then_dropped_on_suspend(self):
        telemetry = load('decky_fix_telemetry', 'decky/telemetry.py')
        fake = mock.Mock()
        fake.dgpu_is_suspended.return_value = False
        fake.read_nvidia_query.return_value = (50, 10, 900, 5)
        for name in ('read_cpu_power_w', 'read_cpu_temp', 'read_peak_core_clock_mhz'):
            getattr(fake, name).return_value = 1
        fake.read_fan_rpms.return_value = {}
        with mock.patch.object(telemetry.time, 'sleep'):
            telemetry.collect(fake, {})
            self.assertEqual(telemetry.collect(fake, {})['gpu_temp'], 50)
            self.assertEqual(fake.read_nvidia_query.call_count, 1)
            fake.dgpu_is_suspended.return_value = True
            self.assertEqual(telemetry.collect(fake, {})['gpu_status'], 'sleeping')
            fake.dgpu_is_suspended.return_value = False
            telemetry.collect(fake, {})
        self.assertEqual(fake.read_nvidia_query.call_count, 2)


if __name__ == '__main__':
    unittest.main()
