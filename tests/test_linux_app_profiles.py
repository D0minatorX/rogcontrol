"""Application identity and lighting transitions without hardware writes."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from rogcontrol import app_profiles


class ApplicationDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def process(self, pid, exe, env=b'', flatpak=None, command=None):
        proc = self.root / str(pid)
        proc.mkdir()
        (proc / 'exe').symlink_to(exe)
        (proc / 'environ').write_bytes(env)
        (proc / 'cmdline').write_bytes(command or os.fsencode(exe) + b'\0')
        (proc / 'stat').write_text(f'{pid} (game worker) S ' + ' '.join(['0'] * 18 + [str(pid)]))
        if flatpak:
            (proc / 'root').mkdir()
            (proc / 'root/.flatpak-info').write_text(f'[Application]\nname={flatpak}\n')
        return proc

    def test_flatpak_matches_id_not_shared_sandbox_executable(self):
        self.process(10, '/app/bin/editor', flatpak='org.example.Editor')
        self.process(20, '/app/bin/editor', flatpak='org.example.Other')
        cfg = {'app_profiles': {'flatpak:org.example.Editor': {}, 'flatpak:org.example.Missing': {}}}
        self.assertEqual(app_profiles.running_paths(cfg, self.root), ['flatpak:org.example.Editor'])

    def test_appimage_matches_original_path_and_stops_after_exit(self):
        proc = self.process(10, '/tmp/.mount_game123/AppRun', b'APPIMAGE=/home/me/My Game.AppImage\0')
        cfg = {'app_profiles': {'appimage:/home/me/My Game.AppImage': {}}}
        self.assertEqual(app_profiles.running_paths(cfg, self.root), ['appimage:/home/me/My Game.AppImage'])
        (proc / 'stat').write_text('10 (game) Z ' + ' '.join(['0'] * 19))
        self.assertEqual(app_profiles.running_paths(cfg, self.root), [])

    def test_script_matches_script_argument_without_matching_arbitrary_argument(self):
        self.process(10, '/usr/bin/python3', command=b'python3\0/home/me/game.py\0')
        self.process(20, '/usr/bin/cat', command=b'cat\0/home/me/unrelated.py\0')
        cfg = {'app_profiles': {'/home/me/game.py': {}, '/home/me/unrelated.py': {}}}
        self.assertEqual(app_profiles.running_paths(cfg, self.root), ['/home/me/game.py'])

    def test_native_paths_keep_newest_precedence(self):
        self.process(20, '/usr/bin/second')
        self.process(10, '/usr/bin/first')
        cfg = {'app_profiles': {'/usr/bin/first': {}, '/usr/bin/second': {}}}
        self.assertEqual(app_profiles.running_paths(cfg, self.root), ['/usr/bin/first', '/usr/bin/second'])

    def test_desktop_entries_include_flatpak_and_native_without_running_launchers(self):
        apps = self.root / 'applications'
        apps.mkdir()
        (apps / 'native.desktop').write_text('[Desktop Entry]\nType=Application\nName=My Editor\nExec=/usr/bin/editor %U\nIcon=editor\n')
        (apps / 'flat.desktop').write_text('[Desktop Entry]\nType=Application\nName=Flat Editor\nExec=flatpak run org.example.Editor\nX-Flatpak=org.example.Editor\nIcon=org.example.Editor\n')
        (apps / 'hidden.desktop').write_text('[Desktop Entry]\nType=Application\nName=Hidden\nExec=/bin/false\nHidden=true\n')
        found = app_profiles.installed_apps([apps])
        self.assertEqual([(a['name'], a['path']) for a in found],
                         [('Flat Editor', 'flatpak:org.example.Editor'), ('My Editor', '/usr/bin/editor')])

    def test_running_picker_preserves_flatpak_and_appimage_identities(self):
        self.process(10, '/app/bin/editor', flatpak='org.example.Editor')
        self.process(20, '/tmp/.mount_game/AppRun', b'APPIMAGE=/home/me/Game.AppImage\0')
        found = app_profiles.running_apps(self.root)
        self.assertEqual({a['path'] for a in found},
                         {'flatpak:org.example.Editor', 'appimage:/home/me/Game.AppImage'})


class LightingOverrideTests(unittest.TestCase):
    def config(self):
        return {'current_profile': 'P', 'profiles': {'P': {'cpu': {'boost': True}}},
                'kbd_brightness': 2, 'kbd_rgb': {'mode': 'Static', 'r': 255, 'g': 0, 'b': 0, 'speed': 2},
                'app_profiles': {'/game': {'keyboard': {'brightness': 0, 'rgb': {'mode': 'Rainbow', 'speed': 3}}}}}

    def test_lighting_applies_and_restores_without_mutating_global_preferences(self):
        cfg = self.config()
        active = app_profiles.effective_profile(cfg, ['/game'])
        self.assertEqual(active['keyboard']['brightness'], 0)
        self.assertEqual(active['keyboard']['rgb']['mode'], 'Rainbow')
        restored = app_profiles.effective_profile(cfg, [])
        self.assertEqual(restored['keyboard']['brightness'], 2)
        self.assertEqual(restored['keyboard']['rgb']['mode'], 'Static')
        self.assertEqual(cfg['kbd_brightness'], 2)
        self.assertEqual(cfg['kbd_rgb']['mode'], 'Static')

    def test_invalid_lighting_is_ignored(self):
        cfg = self.config()
        cfg['app_profiles']['/game']['keyboard'] = {'brightness': 9, 'rgb': {'mode': 'Bogus'}}
        active = app_profiles.effective_profile(cfg, ['/game'])
        self.assertEqual(active['keyboard']['brightness'], 2)
        self.assertEqual(active['keyboard']['rgb']['mode'], 'Static')

    def test_enforcer_writes_override_and_restoration_through_existing_helpers(self):
        spec = importlib.util.spec_from_file_location('enforcer_linux_apps', Path(__file__).resolve().parents[1] / 'rogcontrol/rogcontrol-enforcer.py')
        enforcer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(enforcer)
        cfg = self.config()
        fields = {('keyboard', 'brightness'), ('keyboard', 'rgb')}
        with patch.object(enforcer, 'run_helper', return_value=True) as helper, \
                patch('rogcontrol.keyboard_idle.is_dimmed', return_value=False), \
                patch.object(enforcer.hardware, 'read_fan_boost', return_value=None):
            self.assertEqual(enforcer.apply_app_changes(cfg, app_profiles.effective_profile(cfg, ['/game']), fields), set())
            self.assertEqual(helper.call_args_list[0].args, ('kbd', 0))
            self.assertEqual(helper.call_args_list[1].args, ('kbdrgb', 'rainbow', 3))
            helper.reset_mock()
            self.assertEqual(enforcer.apply_app_changes(cfg, app_profiles.effective_profile(cfg, []), fields), set())
            self.assertEqual(helper.call_args_list[0].args, ('kbd', 2))
            self.assertEqual(helper.call_args_list[1].args, ('kbdrgb', 'single_static', 255, 0, 0))

class ProfileEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtGui import QGuiApplication
        cls.qt = QGuiApplication.instance() or QGuiApplication([])

    def app(self):
        from PySide6.QtCore import QObject, Signal
        class App(QObject):
            configChanged = Signal()
            errorOccurred = Signal(str)
            demo = True
            busy = False
            tuningPages = {}
        app = App()
        app.config = LightingOverrideTests().config()
        return app

    def test_select_installed_app_and_save_friendly_name_and_lighting(self):
        from rogcontrol.qt.controllers.app_profiles import AppProfilesController
        app = self.app()
        editor = AppProfilesController(app)
        with patch.object(app_profiles, 'installed_apps', return_value=[dict(path='flatpak:org.example.Game', name='My Game', icon='game')]):
            editor.loadCandidates('installed')
        editor.selectCandidate('flatpak:org.example.Game')
        editor.toggle('keyboard', 'brightness', True)
        editor.stage('keyboard', 'brightness', 0)
        editor.toggle('keyboard', 'rgb', True)
        editor.setLighting('mode', 'Breathing')
        editor.setLighting('color1', '#123456')
        editor.setLighting('speed', '3')
        editor.save()
        saved = app.config['app_profiles']['flatpak:org.example.Game']['keyboard']
        self.assertEqual(saved['brightness'], 0)
        self.assertEqual(saved['rgb']['mode'], 'Breathing')
        self.assertEqual([saved['rgb'][k] for k in ('r', 'g', 'b')], [18, 52, 86])
        self.assertEqual(saved['rgb']['speed'], 3)
        self.assertEqual(next(a for a in editor.apps if a['path'].startswith('flatpak:'))['name'], 'My Game')
        self.assertEqual(app.config['kbd_brightness'], 2)

    def test_appimage_browse_stores_stable_identity(self):
        from rogcontrol.qt.controllers.app_profiles import AppProfilesController
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'Game.AppImage'
            path.write_bytes(b'')
            path.chmod(0o755)
            editor = AppProfilesController(self.app())
            editor.selectExecutable(str(path))
            self.assertEqual(editor.path, 'appimage:' + str(path))

    def test_rgb_unavailable_when_ambient_cannot_be_restored(self):
        from rogcontrol.qt.controllers.app_profiles import AppProfilesController
        app = self.app()
        app.config['kbd_rgb']['mode'] = 'Ambient'
        editor = AppProfilesController(app)
        row = next(r for r in editor.rows if r['key'] == 'rgb')
        self.assertFalse(row['available'])
        editor.toggle('keyboard', 'rgb', True)
        editor.select('/game')
        self.assertNotEqual(editor.rows[-1]['value'], {})

    def test_picker_and_lighting_controls_render_and_open_from_ui(self):
        from PySide6.QtCore import QObject, QUrl
        from PySide6.QtQuick import QQuickView
        from rogcontrol.qt.controllers.app_profiles import AppProfilesController, AppIconProvider
        app = self.app()
        editor = AppProfilesController(app)
        view = QQuickView()
        self.addCleanup(view.close)
        warnings = []
        view.engine().warnings.connect(lambda errors: warnings.extend(str(e) for e in errors))
        view.engine().rootContext().setContextProperty('appProfilesController', editor)
        # A dynamic property suffices for the readonly busy guard in this fixture.
        app.setProperty('busy', False)
        view.engine().rootContext().setContextProperty('appController', app)
        view.engine().addImageProvider('appicon', AppIconProvider())
        view.setInitialProperties({'colors': {k: '#333333' for k in
            ('text', 'mutedText', 'border', 'panel', 'window', 'hover', 'accent', 'selected', 'sidebar')}})
        view.setSource(QUrl.fromLocalFile(str(Path(__file__).resolve().parents[1] / 'rogcontrol/qml/pages/AppProfilesPage.qml')))
        self.assertEqual(view.errors(), [])
        view.resize(800, 720)
        view.show()
        self.qt.processEvents()
        def find(item, name):
            if item.objectName() == name:
                return item
            return next(filter(None, (find(child, name) for child in item.childItems())), None)
        with patch.object(app_profiles, 'installed_apps', return_value=[dict(path='flatpak:org.example.Game', name='My Game', icon='application-x-executable')]):
            find(view.rootObject(), 'addApplication').clicked.emit()
        self.qt.processEvents()
        picker = view.rootObject().findChild(QObject, 'applicationPicker')
        self.assertTrue(picker.property('visible'))
        self.assertEqual(view.rootObject().findChild(QObject, 'applicationList').property('count'), 1)
        picker.close()
        editor.selectCandidate('flatpak:org.example.Game')
        view.rootObject().setProperty('selectedSetting', 1)
        editor.toggle('keyboard', 'rgb', True)
        self.qt.processEvents()
        self.assertTrue(view.rootObject().findChild(QObject, 'overridesDialog').property('visible'))
        self.assertEqual(warnings, [])
        view.close()
        self.qt.processEvents()


class LightingOwnershipTests(unittest.TestCase):
    def test_profile_color_writer_does_not_replace_an_active_app_effect(self):
        from rogcontrol import hardware
        cfg = LightingOverrideTests().config()
        cfg['kbd_rgb']['mode'] = 'Profile Color'
        with patch.object(app_profiles, 'running_paths', return_value=['/game']), \
                patch.object(hardware, 'run_helper', return_value=(True, '')) as helper:
            self.assertIsNone(hardware.set_profile_kbd_color(cfg))
        helper.assert_not_called()

    def test_effective_lighting_preserves_global_preferences_after_exit(self):
        cfg = LightingOverrideTests().config()
        self.assertEqual(app_profiles.lighting_config(cfg, ['/game'])['kbd_brightness'], 0)
        self.assertEqual(app_profiles.lighting_config(cfg, [])['kbd_rgb']['mode'], 'Static')
        self.assertEqual(cfg['kbd_brightness'], 2)

    def test_old_appimage_path_profiles_keep_working(self):
        fixture = ApplicationDiscoveryTests()
        fixture.setUp()
        try:
            fixture.process(10, '/tmp/.mount_game/AppRun', b'APPIMAGE=/home/me/Game.AppImage\0')
            cfg = {'app_profiles': {'/home/me/Game.AppImage': {}}}
            self.assertEqual(app_profiles.running_paths(cfg, fixture.root), ['/home/me/Game.AppImage'])
        finally:
            fixture.doCleanups()

class ReconciliationLifecycleTests(unittest.TestCase):
    def test_running_app_applies_then_exit_restores_and_clears_journal(self):
        import json
        fixture = ApplicationDiscoveryTests()
        fixture.setUp()
        try:
            proc = fixture.process(10, '/game')
            cfg = LightingOverrideTests().config()
            config_file = fixture.root / 'config.json'
            config_file.write_text(json.dumps(cfg))
            spec = importlib.util.spec_from_file_location('enforcer_app_lifecycle', Path(__file__).resolve().parents[1] / 'rogcontrol/rogcontrol-enforcer.py')
            enforcer = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(enforcer)
            class Stop:
                count = 0
                def is_set(self):
                    return self.count >= 2
                def wait(self, _):
                    self.count += 1
                    (proc / 'stat').write_text('10 (game) Z ' + ' '.join(['0'] * 19))
            real_running_paths = app_profiles.running_paths
            with patch.object(enforcer, 'CONFIG_PATH', str(config_file)), \
                    patch.object(enforcer.profile_requests, 'directory', return_value=fixture.root), \
                    patch.object(app_profiles, 'running_paths', side_effect=lambda cfg: real_running_paths(cfg, fixture.root)), \
                    patch('rogcontrol.keyboard_idle.is_dimmed', return_value=False), \
                    patch.object(enforcer, 'run_helper', return_value=True) as helper, \
                    patch.object(enforcer.hardware, 'read_fan_boost', return_value=None):
                enforcer.reconcile_app_profiles(Stop())
            self.assertEqual([call.args for call in helper.call_args_list], [
                ('kbd', 0), ('kbdrgb', 'rainbow', 3), ('kbd', 2), ('kbdrgb', 'single_static', 255, 0, 0)])
            self.assertFalse((fixture.root / 'app-profile-fields.json').exists())
        finally:
            fixture.doCleanups()

class BrightnessOwnershipTests(unittest.TestCase):
    def test_journal_keeps_brightness_owned_until_exit_restoration_finishes(self):
        from rogcontrol import profile_requests
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(profile_requests, 'directory', return_value=Path(tmp)):
            cfg = LightingOverrideTests().config()
            journal = Path(tmp) / 'app-profile-fields.json'
            journal.write_text('[["keyboard", "brightness"]]')
            with patch.object(app_profiles, 'running_paths', return_value=[]):
                self.assertTrue(app_profiles.brightness_owned(cfg))
                journal.unlink()
                self.assertFalse(app_profiles.brightness_owned(cfg))
