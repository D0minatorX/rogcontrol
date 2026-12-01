"""CPU limit release regressions; all hardware calls are substituted."""
import unittest
from unittest.mock import patch
from PySide6.QtCore import QCoreApplication
from test_qt_controllers import App
from rogcontrol.qt.controllers.cpu import CpuController
from rogcontrol import hardware

class CpuReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QCoreApplication.instance() or QCoreApplication([])

    def setUp(self):
        self.cpu = CpuController(App())
        self.addCleanup(self.cpu.close)

    def test_failed_release_stays_enabled_and_retry_releases(self):
        caps = {'ryzenadj': True, 'fw_power_reset': True}
        with patch('rogcontrol.config.load_config', return_value={}), patch.object(hardware, 'run_helper', return_value=(False, 'denied')):
            saved, errors = self.cpu.write({'limits_enabled': False}, {'limits_enabled': True}, caps)
        self.assertNotIn('limits_enabled', saved)
        self.assertTrue(errors)
        with patch('rogcontrol.config.load_config', return_value={}), patch.object(hardware, 'run_helper', return_value=(True, '')) as helper:
            saved, errors = self.cpu.write({'limits_enabled': False}, {'limits_enabled': True}, caps)
        self.assertEqual(saved, {'limits_enabled': False})
        self.assertEqual(errors, [])
        self.assertIn(unittest.mock.call('cpucoreset'), helper.call_args_list)
        self.assertIn(unittest.mock.call('cpufwlimits'), helper.call_args_list)

    def test_release_without_firmware_reset_reports_failure(self):
        with patch('rogcontrol.config.load_config', return_value={}), patch.object(hardware, 'run_helper') as helper:
            saved, errors = self.cpu.write({'limits_enabled': False}, {'limits_enabled': True}, {'ryzenadj': True})
        self.assertNotIn('limits_enabled', saved)
        self.assertTrue(errors)
        helper.assert_not_called()

    def test_failed_enabling_limits_does_not_save_enabled(self):
        values = dict(limits_enabled=True, stapm=55000, fast=65000, slow=55000, temp=90, coall=-15)
        with patch('rogcontrol.config.load_config', return_value={}), patch.object(hardware, 'run_helper', return_value=(False, 'SMU failed')):
            saved, errors = self.cpu.write(values, {'limits_enabled': False}, {'ryzenadj': True})
        self.assertNotIn('limits_enabled', saved)
        self.assertTrue(errors)

    def test_explicit_release_resets_co_but_idle_off_plan_does_not(self):
        caps = {'ryzenadj': True, 'fw_power_reset': True}
        self.assertEqual(hardware.cpu_apply_plan({'limits_enabled': False}, caps), [])
        self.assertEqual(hardware.cpu_apply_plan({'limits_enabled': False, 'reset_to_firmware': True}, caps),
                         [('costock', ('cpucoreset',)), ('fwreset', ('cpufwlimits',))])

    def test_full_ui_profile_releases_limits_and_restores_matching_fans(self):
        from rogcontrol.qt.controllers.tuning import apply_saved_profile
        cfg = {'current_profile': 'Custom', 'profiles': {'Custom': {'cpu': {'limits_enabled': False}, 'fans': {'1': [[50, 20], [90, 100]]}}}}
        with patch.object(hardware, 'set_power_mode_for_profile', return_value=None), patch.object(hardware, 'set_profile_kbd_color', return_value=None), patch.object(hardware, 'read_fan_boost', return_value=None), patch.object(hardware, 'fan_boost_active', return_value=False), patch.object(hardware, 'read_fan_curve_points', return_value=[[50, 20], [90, 100]]), patch.object(hardware, 'read_fan_curve_enabled', return_value={'1': True}), patch.object(hardware, 'FAN_CHANNELS', ('1',)), patch('rogcontrol.fancurve.curve_needs_write', return_value=False), patch.object(hardware, 'run_helper', return_value=(True, '')) as helper:
            errors = apply_saved_profile(cfg, {'ryzenadj': True, 'fw_power_reset': True, 'fan_curve': True})
        self.assertEqual(errors, [])
        self.assertEqual([c.args[0] for c in helper.call_args_list], ['cpucoreset', 'cpufwlimits', 'fan'])


class CpuStockHelperTests(unittest.TestCase):
    def run_action(self, extra=(), fail=False):
        import os
        from pathlib import Path
        import subprocess
        import tempfile
        source = Path('rogcontrol/rogcontrol-helper').read_text()
        action = source.split('    cpucoreset)\n', 1)[1].split('    cpuboost)', 1)[0]
        no_args = source.split('no_args() {', 1)[1].split('\n}', 1)[0]
        with tempfile.TemporaryDirectory() as directory:
            trace = Path(directory) / 'trace'
            program = ('set -e\nno_args() {' + no_args + '\n}\n'
                       'take_smu_lock() { echo lock >> "$TRACE"; }\n'
                       'ryzenadj_fake() { echo "$*" >> "$TRACE"; return "$RESULT"; }\n'
                       'RYZENADJ=ryzenadj_fake\ncase "$1" in\n cpucoreset)\n' + action + 'esac\n')
            # A function cannot be exec'd on the final retry; use a real fake binary.
            fake = Path(directory) / 'ryzenadj'
            fake.write_text('#!/bin/bash\necho "$*" >> "$TRACE"\nexit "$RESULT"\n')
            fake.chmod(0o755)
            program = program.replace('RYZENADJ=ryzenadj_fake', 'RYZENADJ="$FAKE"')
            result = subprocess.run(['bash', '-c', program, 'test', 'cpucoreset', *extra],
                env=dict(os.environ, TRACE=str(trace), FAKE=str(fake), RESULT='1' if fail else '0'),
                capture_output=True, text=True, timeout=5)
            return result, trace.read_text().splitlines() if trace.exists() else []

    def test_stock_reset_sends_only_zero_under_lock(self):
        result, trace = self.run_action()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(trace, ['lock', '--set-coall=0'])

    def test_stock_reset_refuses_extra_arguments_without_writing(self):
        result, trace = self.run_action(('-20',))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(trace, [])

    def test_stock_reset_failure_retries_once_and_propagates(self):
        result, trace = self.run_action(fail=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(trace, ['lock', '--set-coall=0', '--set-coall=0'])
