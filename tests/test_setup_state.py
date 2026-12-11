from rogcontrol.setup_state import SetupState

import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

class SetupStateTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp_path = Path(directory.name)
        self.home_patch = patch.dict("os.environ", {"HOME": directory.name})
        self.addCleanup(self.home_patch.stop)

    def test_fragmented_events_password_and_completion(self):
        tmp_path = self.tmp_path
        state = SetupState(tmp_path / 'install.sh')
        state.feed('@ROGSETUP\tpha')
        state.feed('se\tDependencies\n@ROGSETUP\titem\tqt\tQt runtime\tworking\tPreparing\n')
        assert state.phase == 'Dependencies'
        assert state.items == [dict(key='qt', label='Qt runtime', status='working', detail='Preparing')]
        state.feed('[ROGCONTROL_')
        state.feed('PASSWORD]')
        assert state.pending_prompt == 'password'
        assert state.password_requested
        assert 'ROGCONTROL_PASSWORD' not in state.log
        state.clear_prompt()
        state.feed('@ROGSETUP\tprompt\ttray\tInstall tray?\n@ROGSETUP\treboot\t1\n')
        assert state.pending_prompt == 'tray'
        assert state.reboot
        state.feed('@ROGSETUP\titem\tqt\tQt runtime\tpresent\tVerified\n')
        state.finish(0)
        assert state.code == 0
        assert state.status == 'complete'

    def test_package_output_refines_only_active_item_and_warnings(self):
        tmp_path = self.tmp_path
        state = SetupState(tmp_path / 'install.sh')
        state.feed('Downloading packages\n')
        assert state.items == []
        state.feed('@ROGSETUP\titem\tqt\tQt\tworking\t\nDownloading packages\n')
        assert state.items[0]['status'] == 'downloading'
        state.feed('@ROGSETUP\titem\ttray\tTray\twarning\tUnavailable\n')
        assert state.warnings
        state.finish(4)
        assert state.status == 'required runtime failed'

    def test_log_and_partial_line_are_bounded_and_device_shape(self):
        tmp_path = self.tmp_path
        state = SetupState(tmp_path / 'install.sh')
        state.feed('x' * 300000)
        state.finish(0)
        assert len(state.log) <= 65536
        assert set(state.device) == {'model', 'cpu', 'gpu', 'os', 'session', 'installed', 'version', 'installed_version', 'mode'}

    def test_prompt_question_and_literal_installed_version(self):
        tmp_path = self.tmp_path
        self.home_patch.start()
        installed = tmp_path / '.local/lib/rogcontrol/__init__.py'
        installed.parent.mkdir(parents=True)
        installed.write_text('APP_VERSION = "9.2"\nraise RuntimeError("must not import")\n')
        state = SetupState(tmp_path / 'install.sh')
        assert state.device['installed'] is True
        assert state.device['installed_version'] == '9.2'
        assert state.device['mode'] == 'update'
        state.feed('@ROGSETUP\tprompt\tryzenadj\tRemove ryzenadj?\n')
        assert state.prompt_question == 'Remove ryzenadj?'
        state.clear_prompt()
        assert state.prompt_question == ''

    def test_target_version_repair_and_ansi_fragmented_event(self):
        tmp_path = self.tmp_path
        self.home_patch.start()
        installed = tmp_path / '.local/lib/rogcontrol/__init__.py'
        installed.parent.mkdir(parents=True)
        installed.write_text('APP_VERSION = "9.2"')
        (tmp_path / '__init__.py').write_text('APP_VERSION = "9.2"')
        state = SetupState(tmp_path / 'install.sh')
        assert state.device['version'] == '9.2'
        assert state.device['mode'] == 'repair'
        state.feed('\x1b[')
        state.feed('32m@ROGSETUP\tphase\tDependencies\x1b[0m\n')
        assert state.phase == 'Dependencies'
        state.feed('WARNING: feature unavailable\n')
        assert state.warnings


    def test_logical_qt_failure_keeps_shell_status(self):
        state = SetupState(self.tmp_path / 'install.sh')
        state.feed('@ROGSETUP\titem\tqt\tQt\tfailed\tRuntime incomplete\n')
        state.finish(0)
        self.assertEqual(state.code, 0)
        self.assertEqual(state.status, 'required runtime failed')

    def test_warning_completion_and_unfinished_failure(self):
        state = SetupState(self.tmp_path / 'install.sh')
        state.feed('@ROGSETUP\titem\ttray\tTray\twarning\tUnavailable\n')
        state.finish(0)
        self.assertEqual(state.status, 'complete with warnings')
        failed = SetupState(self.tmp_path / 'install.sh')
        failed.feed('@ROGSETUP\titem\tpackages\tPackages\tworking\tPreparing\n')
        failed.finish(2)
        self.assertEqual(failed.items[0]['status'], 'failed')

    def test_resolved_item_warning_does_not_block_clean_finish(self):
        state = SetupState(self.tmp_path / 'install.sh')
        state.feed('@ROGSETUP\titem\tpkg\tDependency\twarning\tMissing\n')
        state.feed('@ROGSETUP\titem\tpkg\tDependency\tinstalled\tVerified\n')
        state.finish(0)
        self.assertEqual(state.status, 'complete')
        self.assertEqual(state.warnings, [])

    def test_terminal_carriage_return_does_not_hide_final_dependency_status(self):
        state = SetupState(self.tmp_path / 'install.sh')
        state.feed('@ROGSETUP\titem\tpkg\tDependency\tworking\t\r\n')
        state.feed('Package progress 100%\r@ROGSETUP\titem\tpkg\tDependency\tinstalled\tVerified\r\n')
        state.finish(0)
        self.assertEqual(state.status, 'complete')
        self.assertEqual(state.items[0]['status'], 'installed')

    def test_gtk_theme_diagnostics_are_logged_without_blocking_success(self):
        lines = [f"(python3:1231330): Gtk-WARNING **: 22:10:10.547: Theme parsing error: gtk.css:{line}:16: '{prop}' is not a valid property name"
                 for line, prop in [(1959, 'border-spacing'), (3272, '-gtk-icon-size'), (3286, '-gtk-icon-size')]]
        state = SetupState(self.tmp_path / 'install.sh')
        state.feed('\n'.join(lines) + '\n')
        state.finish(0)
        self.assertEqual(state.status, 'complete')
        self.assertEqual(state.warnings, [])
        self.assertTrue(all(line in state.log for line in lines))

    def test_theme_filter_preserves_real_gtk_errors_and_installer_warnings(self):
        state = SetupState(self.tmp_path / 'install.sh')
        state.feed('(python3:12): Gtk-WARNING **: Cannot open display\n')
        state.feed('error: package operation failed\n')
        state.feed('@ROGSETUP\titem\tinstaller\tInstaller\twarning\tTheme parsing error: failed component\n')
        state.finish(0)
        self.assertEqual(len(state.warnings), 3)
        self.assertEqual(state.status, 'complete with warnings')
