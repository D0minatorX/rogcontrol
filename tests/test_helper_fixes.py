"""rogcontrol-helper failure paths, run against fake tools and temp files only."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HELPER = Path(__file__).resolve().parents[1] / 'rogcontrol/rogcontrol-helper'
ORIGINAL = 'KERNEL_CMDLINE[default]+="quiet"\n'
TOOLS = ('id', 'grep', 'head', 'cat', 'cp', 'mv', 'rm', 'mktemp', 'chmod',
         'chown', 'readlink', 'awk', 'sed', 'flock', 'sleep')


class HelperTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        # PATH holds only this directory, so no real limine or rogauracore
        # can be reached.
        for tool in TOOLS:
            (self.bin / tool).symlink_to(shutil.which(tool))

    def fake(self, name, body):
        path = self.bin / name
        path.write_text('#!/bin/bash\n' + body)
        path.chmod(0o755)

    def run_helper(self, helper, *args):
        return subprocess.run(
            ['/bin/bash', str(helper), *args], capture_output=True, text=True,
            env={'PATH': str(self.bin), 'ROGCONTROL_HELPER_LOCK_DIR': str(self.root)})

    def calls(self, name):
        path = self.root / name
        return len(path.read_text().splitlines()) if path.exists() else 0


class RogauracoreRetryTests(HelperTestCase):
    def rogauracore(self, fail_times, message='LIBUSB_ERROR_BUSY'):
        self.fake('rogauracore', f'''echo x >> "{self.root}/aura"
if [ "$(grep -c x "{self.root}/aura")" -le {fail_times} ]; then
    echo "{message}" >&2; exit 7
fi
echo applied
''')
        return self.run_helper(HELPER, 'kbdrgb', 'single_static', '1', '2', '3')

    def test_busy_once_is_retried(self):
        result = self.rogauracore(1)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('applied', result.stdout)
        self.assertEqual(self.calls('aura'), 2)

    def test_persistent_busy_keeps_exit_code_and_output(self):
        result = self.rogauracore(9)
        self.assertEqual(result.returncode, 7)
        self.assertIn('LIBUSB_ERROR_BUSY', result.stderr)
        self.assertEqual(self.calls('aura'), 2)

    def test_other_failure_is_not_retried(self):
        result = self.rogauracore(9, 'no such device')
        self.assertEqual(result.returncode, 7)
        self.assertIn('no such device', result.stderr)
        self.assertEqual(self.calls('aura'), 1)


class FanCurveTests(HelperTestCase):
    def setUp(self):
        super().setUp()
        self.hwmon = self.root / 'hwmon'
        self.hwmon.mkdir()
        # Test a copy pointed at temp files; never the real hwmon node.
        source = HELPER.read_text()
        line = 'FAN_HWMON=$(find_hwmon_by_name asus_custom_fan_curve)'
        self.assertEqual(source.count(line), 1)
        self.helper = self.root / 'helper'
        self.helper.write_text(source.replace(line, f'FAN_HWMON=$(echo "{self.hwmon}")'))

    def fan(self, pwms):
        values = [str(v) for i, pwm in enumerate(pwms) for v in (30 + i * 5, pwm)]
        return self.run_helper(self.helper, 'fan', '2', *values)

    def test_falling_curve_writes_nothing(self):
        result = self.fan([10, 20, 30, 40, 50, 45, 60, 70])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('decreases at point 6', result.stderr)
        self.assertEqual(list(self.hwmon.iterdir()), [])

    def test_valid_curve_writes_all_points_and_enables(self):
        result = self.fan([10, 20, 30, 40, 40, 50, 60, 70])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(list(self.hwmon.glob('pwm2_auto_point*'))), 16)
        self.assertEqual((self.hwmon / 'pwm2_enable').read_text().strip(), '1')


class PsrRollbackTests(HelperTestCase):
    def setUp(self):
        super().setUp()
        self.config = self.root / 'limine'
        self.config.write_text(ORIGINAL)
        self.config.chmod(0o640)
        # The config path is deliberately not overridable in the real helper
        # (it runs as root), so test a copy with the path rewritten.
        source = HELPER.read_text()
        line = 'LIMINE_DEFAULT=/etc/default/limine\n'
        self.assertEqual(source.count(line), 1)
        self.helper = self.root / 'helper'
        self.helper.write_text(source.replace(line, f'LIMINE_DEFAULT="{self.config}"\n'))

    def limine(self, update_status, enroll_status):
        for name, status in (('limine-update', update_status),
                             ('limine-enroll-config', enroll_status)):
            self.fake(name, f'echo x >> "{self.root}/{name}.log"\necho {name}-output\nexit {status}\n')
        return self.run_helper(self.helper, 'psr', '0')

    def assert_restored(self):
        self.assertEqual(self.config.read_text(), ORIGINAL)
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o640)
        self.assertEqual(sorted(p.name for p in self.root.glob('limine.rogcontrol.*')),
                         ['limine.rogcontrol.bak'])

    def test_success_replaces_file_and_keeps_mode(self):
        result = self.limine(0, 0)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('amdgpu.dcdebugmask=0x610', self.config.read_text())
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o640)

    def test_failed_recovery_update_still_enrolls_and_reports(self):
        result = self.limine(1, 0)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.calls('limine-enroll-config.log'), 1)
        self.assertIn('ROLLBACK ALSO FAILED (limine-update)', result.stderr)
        self.assertIn(f'{self.config}.rogcontrol.bak', result.stderr)
        self.assert_restored()

    def test_failed_enrolment_twice_is_reported(self):
        result = self.limine(0, 1)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.calls('limine-enroll-config.log'), 2)
        self.assertIn('ROLLBACK ALSO FAILED (limine-enroll-config)', result.stderr)
        self.assert_restored()

    def test_clean_rollback(self):
        self.fake('limine-update', 'exit 0\n')
        self.fake('limine-enroll-config', f'''if [ ! -e "{self.root}/once" ]; then
    : > "{self.root}/once"; echo refused; exit 1
fi
''')
        result = self.run_helper(self.helper, 'psr', '0')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('was put back: refused', result.stderr)
        self.assertNotIn('ROLLBACK', result.stderr)
        self.assert_restored()


if __name__ == '__main__':
    unittest.main()
