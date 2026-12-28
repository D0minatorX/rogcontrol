"""Opt-in input access, verified downloads and uninstall coverage. No real system."""
import copy
import hashlib
import io
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from rogcontrol import config, hardware, hotkeys, startup, updater
from rogcontrol.qt.controllers.keyboard import KeyboardController
from test_helper_fixes import HELPER, ORIGINAL, HelperTestCase

ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / 'rogcontrol/install.sh').read_text()


class InputAccessHelperTests(HelperTestCase):
    def setUp(self):
        super().setUp()
        for tool in ('mkdir',):
            import shutil
            (self.bin / tool).symlink_to(shutil.which(tool))
        self.fake('udevadm', 'exit 0\n')
        self.fake('modprobe', 'exit 0\n')
        self.etc = self.root / 'etc'
        self.helper = self.root / 'helper'
        self.helper.write_text(HELPER.read_text().replace(
            '=/etc/udev/', f'={self.etc}/udev/').replace(
            '=/etc/modules-load.d/', f'={self.etc}/modules-load.d/'))
        self.rule = self.etc / 'udev/rules.d/70-rogcontrol-input.rules'

    def test_install_matches_repo_rule_and_removal(self):
        result = self.run_helper(self.helper, 'inputaccess', '1')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.rule.read_text(),
                         (ROOT / 'rogcontrol/70-rogcontrol-input.rules').read_text())
        self.assertEqual(self.run_helper(self.helper, 'inputaccess', '0').returncode, 0)
        self.assertFalse(self.rule.exists())

    def test_rejects_other_arguments(self):
        self.assertNotEqual(self.run_helper(self.helper, 'inputaccess', '2').returncode, 0)


class PsrSymlinkTests(HelperTestCase):
    def check(self, enroll):
        target = self.root / 'real-limine'
        target.write_text(ORIGINAL)
        link = self.root / 'limine'
        link.symlink_to(target)
        helper = self.root / 'helper'
        helper.write_text(HELPER.read_text().replace('/etc/default/limine', str(link)))
        self.fake('limine-update', 'exit 0\n')
        self.fake('limine-enroll-config', f'exit {enroll}\n')
        result = self.run_helper(helper, 'psr', '0')
        self.assertTrue(link.is_symlink())
        return result, target.read_text()

    def test_writes_through_the_link(self):
        result, text = self.check(0)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('dcdebugmask=0x610', text)

    def test_rollback_keeps_the_link(self):
        result, text = self.check(1)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(text, ORIGINAL)


class UpgradeOptInTests(unittest.TestCase):
    def detect(self, content):
        script = INSTALL.split("<<'PYINPUT'\n", 1)[1].split('\nPYINPUT\n', 1)[0]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'cfg.json'
            if content is not None:
                path.write_text(content)
            return subprocess.run([sys.executable, '-c', script, str(path)],
                                  capture_output=True, text=True).stdout.strip()

    def test_existing_users_keep_access(self):
        for content, expected in (
                ('{"key_bindings": {"enabled": true}}', '1'),
                ('{"fn_lock": {"enabled": true}}', '1'),
                ('{"key_bindings": {"enabled": false}, "fn_lock": null}', '0'),
                (None, '0'), ('{broken', 'unknown')):
            self.assertEqual(self.detect(content), expected, content)


class EnableBindingTests(unittest.TestCase):
    def toggle(self, cfg, section, value, ok=True):
        fake = SimpleNamespace(app=SimpleNamespace(demo=False), _data={})
        def physical(operation, mutate):
            result = operation()
            if result is None or result[0]:
                mutate(cfg)
        fake.physical = physical
        with patch.object(config, 'load_config', side_effect=lambda: copy.deepcopy(cfg)), \
                patch.object(hardware, 'run_helper_logged', return_value=(ok, '')) as helper:
            KeyboardController.setBinding(fake, section, 'enabled', value)
        return [c.args for c in helper.call_args_list]

    def test_enable_and_failure(self):
        cfg = {}
        self.assertEqual(self.toggle(cfg, 'fn_lock', True, ok=False), [('inputaccess', 1)])
        self.assertEqual(cfg, {})
        self.assertEqual(self.toggle(cfg, 'fn_lock', True), [('inputaccess', 1)])
        self.assertTrue(cfg['fn_lock']['enabled'])

    def test_disable_removes_only_when_both_are_off(self):
        cfg = {'fn_lock': {'enabled': True}, 'key_bindings': {'enabled': True}}
        self.assertEqual(self.toggle(cfg, 'fn_lock', False), [])
        self.assertEqual(self.toggle(cfg, 'key_bindings', False, ok=False), [('inputaccess', 0)])
        self.assertFalse(cfg['key_bindings']['enabled'])


class SupportStatusTests(unittest.TestCase):
    def test_switches_stay_usable_before_access_is_granted(self):
        with patch.dict('sys.modules', evdev=object()), \
                patch.object(hotkeys, 'discover', return_value=[('/x', 'N-KEY', True)]), \
                patch.object(hotkeys.os, 'access', return_value=False), \
                patch.object(hotkeys.os.path, 'exists', return_value=False):
            self.assertEqual(hotkeys.support_status()[:2], (True, True))


class UpdateDigestTests(unittest.TestCase):
    def stage(self, **kwargs):
        data = io.BytesIO()
        with zipfile.ZipFile(data, 'w') as archive:
            archive.writestr(zipfile.ZipInfo('release/install.sh'), 'exit 0\n')
        self.payload = data.getvalue()

        class Response(io.BytesIO):
            headers = {}
        with patch.object(updater.urllib.request, 'urlopen',
                          return_value=Response(self.payload)):
            path = updater.download_and_stage_update('https://example.test/u.zip', **kwargs)
        import shutil
        shutil.rmtree(Path(path).parents[1])
        return path

    def test_mismatch_is_refused_before_extraction(self):
        with patch.object(zipfile.ZipFile, 'extract') as extract, \
                self.assertRaisesRegex(ValueError, 'checksum'):
            self.stage(sha256='0' * 64)
        extract.assert_not_called()

    def test_match_and_missing_digest_are_accepted(self):
        self.stage()
        # A fixed timestamp keeps the archive bytes, so the digest is real.
        self.stage(sha256=hashlib.sha256(self.payload).hexdigest().upper())

    def test_foreign_checksum_url_is_refused(self):
        with self.assertRaises(ValueError):
            self.stage(sha256_url='https://example.test/u.zip.sha256')


class ScriptTests(unittest.TestCase):
    def test_no_unverified_bootstrap(self):
        self.assertNotIn('--nogpgcheck', INSTALL)
        self.assertNotIn('releases/latest', INSTALL)
        self.assertEqual(len(re.findall(r'"(?:amd|arm)64": "[0-9a-f]{64}"', INSTALL)), 2)

    def test_uninstaller_covers_root_owned_files(self):
        text = (ROOT / 'rogcontrol/uninstall.sh').read_text()
        for wanted in ('nvidia_api.py', 'rmdir /usr/local/lib/rogcontrol',
                       'rogcontrol-nvidia-power.conf', 'rogcontrol-helper psr 1',
                       '70-rogcontrol-input.rules'):
            self.assertIn(wanted, text)
        self.assertLess(text.index('rogcontrol-helper psr 1'),
                        text.index('sudo rm -f /usr/local/bin/rogcontrol-helper'))


class PackagingCoverageTests(unittest.TestCase):
    PKGBUILD = (ROOT / 'packaging/PKGBUILD').read_text()
    HOOKS = (ROOT / 'packaging/rogcontrol.install').read_text()

    def modules(self):
        found = set(re.findall(r'/usr/local/lib/rogcontrol/(\w+)\.py',
                               HELPER.read_text()))
        self.assertTrue(found)
        return found

    def test_every_helper_module_is_packaged_and_installed(self):
        packaged = re.search(r'for mod in ([\w ]+); do', self.PKGBUILD)[1].split()
        hooked = re.search(r'helper_modules="([\w ]+)"', self.HOOKS)[1].split()
        self.assertLessEqual(self.modules(), set(packaged))
        self.assertLessEqual(self.modules(), set(hooked))

    def test_every_startup_unit_is_packaged(self):
        units = re.search(r'for svc in ([\w -]+); do', self.PKGBUILD)[1].split()
        self.assertEqual({unit + '.service' for unit in units},
                         set(startup.SERVICES))


class UnsupportedFedoraTests(unittest.TestCase):
    def test_unverified_terra_skips_cardwire_without_aborting(self):
        block = INSTALL[INSTALL.index('CARDWIRE_SKIPPED=0'):
                        INSTALL.index('# Record the choice only after')]
        script = (
            'set -euo pipefail\n'
            'setup_event() { :; }; step() { :; }; warn() { echo "warn: $*"; }\n'
            'die() { echo "die: $*"; exit 1; }\n'
            'sudo() { return 1; }; add_terra_repo() { return 1; }\n'
            'command() { [ "$2" != cardwire ]; }\n'
            'PM_HOST=dnf; PENDING_REBOOT=0\n' + block + 'echo "done $CARDWIRE_SKIPPED"\n')
        result = subprocess.run(['bash', '-c', script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('Skipping Cardwire', result.stdout)
        self.assertIn('done 1', result.stdout)


if __name__ == '__main__':
    unittest.main()
