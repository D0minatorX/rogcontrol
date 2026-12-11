"""The staged setup is isolated before the app can stop its tray service."""
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from rogcontrol import updater


class UpdateSetupTests(unittest.TestCase):
    def test_staged_setup_gets_status_and_cleanup_without_quitting_app(self):
        with tempfile.TemporaryDirectory(prefix='rogcontrol-update-') as staged:
            folder = Path(staged) / 'rogcontrol'
            folder.mkdir()
            (folder / 'install.sh').write_text('exit 0')
            (folder / 'setup_window.py').write_text('')
            started = []
            class Process:
                def __init__(self, argv, **kwargs):
                    started.append((argv, kwargs))
                def wait(self, timeout):
                    raise subprocess.TimeoutExpired('setup', timeout)
            with patch.object(updater.subprocess, 'Popen', Process), \
                 patch.object(updater, '_service_owned', return_value=False):
                ok, error = updater.launch_update_setup(str(folder / 'install.sh'), '/tmp/result',
                                                       app_pid=999999, cleanup_staging=True)
            self.assertTrue(ok, error)
            command, kwargs = started[0]
            self.assertEqual(command[1:3], [str(folder / 'setup_window.py'), str(folder / 'install.sh')])
            self.assertIn('--status-path', command)
            self.assertIn('--cleanup-staging', command)
            self.assertIn('--update-app-pid', command)
            self.assertEqual(command[command.index('--update-app-pid') + 1], '999999')
            self.assertTrue(kwargs['start_new_session'])
            self.assertNotIn('--quit', command)

    def test_service_owned_launch_requires_isolation(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)
            (source / 'setup_window.py').touch()
            with patch.object(updater, '_service_owned', return_value=True), \
                 patch.object(updater.shutil, 'which', return_value=None):
                ok, error = updater.launch_update_setup(str(source / 'install.sh'))
            self.assertFalse(ok)
            self.assertIn('isolate', error.lower())

    def test_untrusted_cleanup_path_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'setup_window.py').touch()
            ok, error = updater.launch_update_setup(str(Path(folder) / 'install.sh'), cleanup_staging=True)
            self.assertFalse(ok)
            self.assertIn('private', error)

    def test_old_release_without_setup_uses_terminal_fallback(self):
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(updater, 'launch_update_terminal', return_value=(True, None)) as launch:
            self.assertEqual(updater.launch_update_setup(str(Path(folder) / 'install.sh')), (True, None))
            self.assertEqual(launch.call_args.args[0], str(Path(folder) / 'install.sh'))

    def test_service_setup_runs_outside_app_cgroup_with_session_environment(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)
            (source / 'setup_window.py').touch()
            with patch.object(updater, '_service_owned', return_value=True), \
                 patch.object(updater.shutil, 'which', return_value='/usr/bin/systemd-run'), \
                 patch.dict(updater.os.environ, {'WAYLAND_DISPLAY': 'wayland-7'}), \
                 patch.object(updater.subprocess, 'Popen') as launch:
                launch.return_value.wait.side_effect = subprocess.TimeoutExpired('setup', 0.3)
                ok, error = updater.launch_update_setup(str(source / 'install.sh'))
            self.assertTrue(ok, error)
            argv = launch.call_args.args[0]
            self.assertEqual(argv[:2], ['systemd-run', '--user'])
            self.assertIn('--service-type=exec', argv)
            self.assertIn('--setenv=WAYLAND_DISPLAY=wayland-7', argv)
            self.assertNotIn('--scope', argv)

    def test_present_but_broken_window_does_not_fall_back_to_terminal(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)
            (source / 'setup_window.py').touch()
            with patch.object(updater, '_service_owned', return_value=False), \
                 patch.object(updater.subprocess, 'Popen') as process, \
                 patch.object(updater, 'launch_update_terminal') as terminal:
                process.return_value.wait.return_value = 1
                ok, error = updater.launch_update_setup(str(source / 'install.sh'))
            self.assertFalse(ok)
            self.assertIn('exit 1', error)
            terminal.assert_not_called()
