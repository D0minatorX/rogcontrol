"""Exercise the setup boundary with a real, harmless PTY installer."""
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
os.environ.setdefault('QT_QUICK_BACKEND', 'software')
from PySide6.QtCore import QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine
from rogcontrol.setup_window import SetupController, setup_cleanup_root, cleanup_completed_stage


class SetupWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        environment = patch.dict(os.environ, {'XDG_STATE_HOME': self.tmp.name})
        environment.start()
        self.addCleanup(environment.stop)
        self.script = Path(self.tmp.name) / 'install.sh'
        self.script.write_text("printf '@ROGSETUP\\titem\\ttest\\tTest dependency\\tpresent\\tAlready installed\\n'\nexit 0\n")
        self.controller = SetupController(self.script)

    def tearDown(self):
        self.assertFalse(self.controller.busy)
        self.controller.deleteLater()
        self.app.processEvents()
        self.tmp.cleanup()

    def wait_done(self):
        deadline = time.monotonic() + 8
        while self.controller.busy and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.01)
        self.assertFalse(self.controller.busy, self.controller.log)

    def test_real_worker_updates_items_and_completion(self):
        self.controller.start()
        self.assertTrue(self.controller.busy)
        self.wait_done()
        self.assertEqual(self.controller.exitCode, 0)
        self.assertTrue(any(x['key'] == 'test' and x['status'] == 'present'
                            for x in self.controller.items))

    def test_failed_installer_is_not_reported_complete(self):
        self.script.write_text('echo failed\nexit 7\n')
        self.controller.start()
        self.wait_done()
        self.assertEqual(self.controller.exitCode, 7)
        self.assertIn('failed', self.controller.status.lower())

    def test_required_runtime_failure_cannot_launch_and_can_retry(self):
        self.script.write_text("printf '@ROGSETUP\\titem\\tqt\\tQt runtime\\tfailed\\tIncomplete runtime\\n'\nexit 0\n")
        self.controller.start()
        self.wait_done()
        self.assertFalse(self.controller.canLaunch)
        self.assertTrue(self.controller.needsAttention)
        self.controller.start()
        self.assertTrue(self.controller.busy)
        self.wait_done()

    def test_launch_leaves_setup_service(self):
        self.controller.state.finish(0)
        with patch('rogcontrol.setup_window.Path.is_file', return_value=True), \
             patch('rogcontrol.setup_window.Path.read_text', return_value='0::/app.slice/setup.service'), \
             patch('rogcontrol.setup_window.shutil.which', return_value='/usr/bin/systemd-run'), \
             patch.dict(os.environ, {'WAYLAND_DISPLAY': 'gamescope-2'}), \
             patch('rogcontrol.setup_window.subprocess.Popen') as launch:
            self.controller.launch()
        command = launch.call_args.args[0]
        self.assertEqual(command[:3], ['systemd-run', '--user', '--collect'])
        self.assertIn('--show', command)
        self.assertIn('--setenv=WAYLAND_DISPLAY=gamescope-2', command)

    def test_only_clean_completion_requests_close(self):
        for body, closes in [("exit 0\n", True),
                             ("printf '@ROGSETUP\\titem\\tpkg\\tPackage\\twarning\\tMissing\\n\\r@ROGSETUP\\titem\\tpkg\\tPackage\\tinstalled\\tVerified\\n'\n", True),
                             ("printf '@ROGSETUP\\titem\\tx\\tOptional\\twarning\\tMissing\\n'\n", False),
                             ("printf '@ROGSETUP\\treboot\\t1\\n'\n", False),
                             ("exit 2\n", False), ("echo 'error: package operation failed'\nexit 0\n", False)]:
            with self.subTest(body=body):
                controller = SetupController(self.script)
                self.script.write_text(body)
                requested = []
                controller.closeRequested.connect(lambda: requested.append(True))
                controller.start()
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and (controller.busy or not requested):
                    self.app.processEvents()
                    time.sleep(.01)
                self.assertEqual(bool(requested), closes)
                controller.deleteLater()
                self.app.processEvents()

    def test_update_closes_app_before_install_and_reopens_before_close(self):
        import subprocess
        marker = Path(self.tmp.name) / 'quit'
        app_process = subprocess.Popen(['python3', '-c',
            'import time,pathlib; p=pathlib.Path(' + repr(str(marker)) + '); '
            '\nwhile not p.exists(): time.sleep(.01)'])
        self.addCleanup(lambda: app_process.poll() is None and app_process.terminate())
        home = Path(self.tmp.name)
        launcher = home / '.local/bin/rogcontrol'
        launcher.parent.mkdir(parents=True)
        launcher.write_text('#!/bin/sh\ntouch "' + str(marker) + '"\n')
        launcher.chmod(0o755)
        controller = SetupController(self.script, update_pid=app_process.pid)
        self.script.write_text('test -f "' + str(marker) + '" || exit 9\nexit 0\n')
        events = []
        controller.closeRequested.connect(lambda: events.append('closed'))
        def reopen():
            self.assertIsNotNone(app_process.poll())
            self.assertEqual(controller.exitCode, 0)
            events.append('reopened')
            return True
        with patch('rogcontrol.setup_window.Path.home', return_value=home), \
             patch.object(controller, 'launch', side_effect=reopen):
            controller.begin_update()
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline and 'closed' not in events:
                app_process.poll()
                self.app.processEvents()
                time.sleep(.01)
        self.assertEqual(events, ['reopened', 'closed'])
        self.assertFalse(controller.busy)
        controller.deleteLater()
        app_process.wait(timeout=2)

    def test_demo_cannot_run_installer(self):
        marker = Path(self.tmp.name) / 'changed'
        self.script.write_text(f'touch "{marker}"\n')
        demo = SetupController(self.script, demo=True)
        demo.start()
        self.app.processEvents()
        self.assertFalse(demo.busy)
        self.assertFalse(marker.exists())
        demo.deleteLater()

    def test_progress_scrolls_to_active_step_in_real_qml(self):
        from PySide6.QtCore import QObject
        engine = QQmlApplicationEngine()
        engine.rootContext().setContextProperty('setup', self.controller)
        engine.load(QUrl.fromLocalFile(str(Path(__file__).parents[1] / 'rogcontrol/qml/Setup.qml')))
        window = engine.rootObjects()[0]
        window.setProperty('height', 650)
        view = window.findChild(QObject, 'setupItems')
        self.controller._busy = True
        for i in range(35):
            self.controller.state.feed(f'@ROGSETUP\titem\tp{i}\tPackage {i}\tqueued\tWaiting\n')
        def progress(index, status):
            self.controller.state.feed(f'@ROGSETUP\titem\tp{index}\tPackage {index}\t{status}\tChecking dependency\n')
            self.controller.changed.emit()
            deadline = time.monotonic() + .3
            while time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(.005)
        try:
            progress(0, 'checking')
            top = view.property('contentY')
            progress(30, 'installing')
            self.assertGreater(view.property('contentY'), top + 300)
            progress(2, 'checking')
            self.assertLess(view.property('contentY'), top + 300)
        finally:
            self.controller._busy = False
            window.close()
            engine.deleteLater()
            self.app.processEvents()

    def test_qml_loads_with_real_controller(self):
        engine = QQmlApplicationEngine()
        engine.rootContext().setContextProperty('setup', self.controller)
        engine.load(QUrl.fromLocalFile(str(Path(__file__).parents[1] / 'rogcontrol/qml/Setup.qml')))
        self.assertEqual(len(engine.rootObjects()), 1)
        window = engine.rootObjects()[0]
        window.setProperty('visible', True)
        self.app.processEvents()
        # The real view must expose the actions, not just load a background.
        from PySide6.QtCore import QObject
        self.assertIsNotNone(window.findChild(QObject, 'setupStart'))
        self.assertIsNotNone(window.findChild(QObject, 'setupItems'))
        self.assertTrue(int(window.flags()) & 0x800)
        for name in ('setupMinimize', 'setupMaximize', 'setupClose'):
            self.assertIsNotNone(window.findChild(QObject, name))
        window.setProperty('visible', False)
        engine.deleteLater()
        self.app.processEvents()

    def test_cleanup_refuses_arbitrary_directories(self):
        self.assertIsNone(setup_cleanup_root(self.script))
        with tempfile.TemporaryDirectory(prefix='rogcontrol-update-') as staged:
            script = Path(staged) / 'release/rogcontrol/install.sh'
            self.assertEqual(setup_cleanup_root(script), Path(staged))

    def test_reboot_stage_survives_until_resume_is_complete(self):
        with tempfile.TemporaryDirectory(prefix='rogcontrol-update-') as staged:
            script = Path(staged) / 'install.sh'
            script.write_text('exit 0')
            self.controller.state.reboot = True
            self.controller.state.finish(0)
            cleanup_completed_stage(script, self.controller.state)
            self.assertTrue(script.exists())
            self.controller.state.reboot = False
            cleanup_completed_stage(script, self.controller.state)
            self.assertFalse(Path(staged).exists())

    def test_detach_waits_for_window_readiness_and_preserves_cli_on_error(self):
        from rogcontrol.setup_window import detach_setup
        for ready in (True, False):
            commands = []
            def spawn(command, **kwargs):
                commands.append((command, kwargs))
                if ready:
                    Path(command[command.index('--ready-path') + 1]).write_text('ready')
                from types import SimpleNamespace
                return SimpleNamespace(poll=lambda: None if ready else 1)
            with patch('rogcontrol.setup_window.subprocess.Popen', side_effect=spawn):
                result = detach_setup([str(self.script), '--demo'])
            self.assertEqual(result, 0 if ready else 1)
            self.assertTrue(commands[0][1]['start_new_session'])
            self.assertIn('--ready-path', commands[0][0])

    def test_failed_reopen_keeps_setup_open(self):
        home = Path(self.tmp.name)
        launcher = home / '.local/bin/rogcontrol'
        launcher.parent.mkdir(parents=True)
        launcher.write_text('#!/bin/sh\nexit 1\n')
        launcher.chmod(0o755)
        controller = SetupController(self.script, update_pid=999999)
        controller._update_ready = True
        requested = []
        controller.closeRequested.connect(lambda: requested.append(True))
        with patch('rogcontrol.setup_window.Path.home', return_value=home), \
             patch('rogcontrol.setup_window.Path.read_text', return_value='0::/session.scope'):
            controller.start()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(.01)
        self.assertFalse(controller.busy)
        self.assertFalse(requested)
        self.assertIn('Could not launch', controller.log)
        self.assertEqual(controller.status, 'complete with warnings')
        controller.deleteLater()

    def test_unresponsive_app_prevents_installer_start(self):
        home = Path(self.tmp.name)
        marker = home / 'installed'
        self.script.write_text('touch "' + str(marker) + '"\n')
        launcher = home / '.local/bin/rogcontrol'
        launcher.parent.mkdir(parents=True)
        launcher.write_text('#!/bin/sh\nexit 0\n')
        launcher.chmod(0o755)
        controller = SetupController(self.script, update_pid=os.getpid() + 100)
        with patch('rogcontrol.setup_window.Path.home', return_value=home), \
             patch('rogcontrol.setup_window.os.kill', return_value=None):
            controller.begin_update()
            controller._quit_deadline = time.monotonic() - 1
            deadline = time.monotonic() + 2
            while controller.busy and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(.01)
        self.assertFalse(marker.exists())
        self.assertEqual(controller.exitCode, 1)
        self.assertIn('has not started', controller.log)
        controller.quit_process.waitForFinished(1000)
        controller.deleteLater()

    def test_quit_command_uses_ipc_without_initializing_gui(self):
        import hashlib
        import subprocess
        import sys
        from PySide6.QtNetwork import QLocalServer
        display = 'rogcontrol-test-' + Path(self.tmp.name).name
        scope = hashlib.sha256((str(os.getuid()) + display).encode()).hexdigest()[:16]
        server = QLocalServer()
        self.assertTrue(server.listen('rogcontrol-qt-' + scope))
        self.addCleanup(server.close)
        env = dict(os.environ, WAYLAND_DISPLAY=display, QT_QPA_PLATFORM='nonexistent-test-platform')
        for command in ([sys.executable, '-m', 'rogcontrol', '--quit'],
                        [sys.executable, str(Path(__file__).parents[1] / 'rogcontrol/qt/ipc.py'), '--quit']):
            process = subprocess.Popen(command, env=env,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                server.waitForNewConnection(3000)
                self.assertTrue(server.hasPendingConnections())
                peer = server.nextPendingConnection()
                if not peer.bytesAvailable():
                    peer.waitForReadyRead(1000)
                self.assertEqual(bytes(peer.readAll()), b'quit\n')
                output, errors = process.communicate(timeout=5)
                self.assertEqual(process.returncode, 0, errors.decode())
                self.assertNotIn(b'Gtk-WARNING', errors)
                peer.close()
            finally:
                if process.poll() is None:
                    process.kill()
                process.communicate()

    def test_detached_window_is_isolated_from_terminal_service(self):
        from rogcontrol.setup_window import detach_setup
        from types import SimpleNamespace
        commands = []
        def spawn(command, **kwargs):
            commands.append(command)
            Path(command[command.index('--ready-path') + 1]).write_text('ready')
            return SimpleNamespace(poll=lambda: None)
        with patch('rogcontrol.setup_window.Path.read_text', side_effect=lambda *a, **k: '0::/terminal.service' if str(a[0]) == '/proc/self/cgroup' else 'ready', autospec=True), \
             patch('rogcontrol.setup_window.shutil.which', return_value='/usr/bin/systemd-run'), \
             patch('rogcontrol.setup_window.subprocess.Popen', side_effect=spawn), \
             patch.dict(os.environ, {'WAYLAND_DISPLAY': 'wayland-7'}), \
             patch('rogcontrol.setup_window.schedule_terminal_close') as close_terminal:
            self.assertEqual(detach_setup([str(self.script), '--demo'], terminal_shell_pid=123), 0)
            close_terminal.assert_called_once_with(123, os.getppid())
        self.assertEqual(commands[0][:2], ['systemd-run', '--user'])
        self.assertIn('--setenv=WAYLAND_DISPLAY=wayland-7', commands[0])
