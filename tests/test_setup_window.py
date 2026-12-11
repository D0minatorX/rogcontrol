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

    def test_demo_cannot_run_installer(self):
        marker = Path(self.tmp.name) / 'changed'
        self.script.write_text(f'touch "{marker}"\n')
        demo = SetupController(self.script, demo=True)
        demo.start()
        self.app.processEvents()
        self.assertFalse(demo.busy)
        self.assertFalse(marker.exists())
        demo.deleteLater()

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
