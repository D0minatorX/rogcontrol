"""Edit executable profiles without staging changes on the global tuning pages."""
import os
from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import QObject, Property, QSize, Signal, Slot
from PySide6.QtGui import QColor, QIcon
from PySide6.QtQuick import QQuickImageProvider
from PySide6.QtWidgets import QFileDialog

from ... import app_profiles, config, fancurve


class AppIconProvider(QQuickImageProvider):
    """image://appicon/<executable name>: its theme icon, else a generic executable icon."""

    def __init__(self):
        super().__init__(QQuickImageProvider.ImageType.Pixmap)

    def requestPixmap(self, name, size, requested):
        edge = requested.width() if requested.width() > 0 else 48
        from urllib.parse import unquote
        name = unquote(name)
        icon = QIcon(name) if os.path.isabs(name) else QIcon.fromTheme(name)
        if icon.isNull():
            icon = QIcon.fromTheme('application-x-executable')
        size.setWidth(edge)
        size.setHeight(edge)
        if icon.isNull():
            icon = QIcon(str(Path(__file__).resolve().parents[2] / 'qml/components/application.svg'))
        return icon.pixmap(QSize(edge, edge))


class AppProfilesController(QObject):
    changed = Signal()
    picked = Signal()  # new executable chosen; page opens its editor

    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self._path = ""
        self._draft = {}
        self._dialog = None
        self._candidates = []
        self._loading = False
        self._metadata = {}
        if hasattr(app, 'runner'):
            app.runner.finished.connect(self._candidates_done)
        app.configChanged.connect(self.changed.emit)
        keyboard = getattr(app, 'keyboardController', None)
        if keyboard:
            keyboard.stateChanged.connect(self.changed.emit)
        for page in app.tuningPages.values():
            page.stateChanged.connect(self.changed.emit)

    paths = Property('QStringList', lambda s: sorted(app_profiles.entries(s.app.config)), notify=changed)
    apps = Property('QVariantList', lambda s: [dict({'path': p, 'name': app_profiles.app_name(p)},
                            **s.app.config.get('app_profile_apps', {}).get(p, {}))
                            for p in sorted(app_profiles.entries(s.app.config))], notify=changed)
    candidates = Property('QVariantList', lambda s: s._candidates, notify=changed)
    loading = Property(bool, lambda s: s._loading, notify=changed)
    displayName = Property(str, lambda s: s._metadata.get('name', app_profiles.app_name(s._path)), notify=changed)

    @Slot(str)
    def loadCandidates(self, source):
        if self._loading:
            return
        self._loading = True
        self._candidates = []
        self.changed.emit()
        def discover():
            installed = app_profiles.installed_apps()
            if source == 'running':
                metadata = {app['path']: app for app in installed}
                return [metadata.get(app['path'], app) for app in app_profiles.running_apps()]
            return installed
        if hasattr(self.app, 'runner'):
            self.app.runner.submit('app-candidates', discover)
        else:
            self._candidates_done('app-candidates', discover(), None)

    @Slot(str, object, object)
    def _candidates_done(self, job, result, error):
        if job != 'app-candidates':
            return
        self._loading = False
        self._candidates = result or []
        if error:
            self.app.errorOccurred.emit(str(error))
        self.changed.emit()

    @Slot(str)
    def selectCandidate(self, identity):
        app = next((app for app in self._candidates if app['path'] == identity), None)
        if app is None or self.app.busy:
            return
        self.select(identity)
        self._metadata = {key: app[key] for key in ('name', 'icon') if key in app}
        self.changed.emit()
        self.picked.emit()

    path = Property(str, lambda s: s._path, notify=changed)
    rows = Property('QVariantList', lambda s: s._rows(), notify=changed)

    def _rows(self):
        base = app_profiles.effective_profile(self.app.config, [])
        rows = []
        for section, page in self.app.tuningPages.items():
            baseline = base.get(section, {})
            values = self._draft.get(section, {})
            controls = (page.channels if section == 'fans' else page.rows)
            for control in controls:
                key = control['key']
                if key not in app_profiles.FIELDS[section]:
                    continue
                saved = key in values
                inherited = app_profiles.baseline_value(section, key, baseline)
                available = self.app.demo or (inherited is not None and (
                    section != 'cpu' or key != 'max_freq' or baseline.get('boost') is not False))
                if section == 'gpu' and key == 'clock_limit' and inherited == 0:
                    inherited = round(control['max'] * control.get('scale', 1))
                value = values.get(key, inherited if inherited is not None else control.get('points', control.get('default', 0)))
                rows.append(dict(control, section=section, value=value, overridden=saved,
                                 available=available))
        from ... import kbdcolor
        keyboard = base.get('keyboard', {})
        keyboard_page = getattr(self.app, 'keyboardController', None)
        caps = keyboard_page._data.get('caps', {}) if keyboard_page else {}
        for control in [dict(key='brightness', title='Keyboard brightness', kind='number',
                             min=0, max=3, step=1, unit='', default=2),
                        dict(key='rgb', title='Keyboard lighting', kind='lighting',
                             choices=[m for m in kbdcolor.supported_modes(caps)
                                      if m not in (*kbdcolor.LIVE_COLOUR_MODES, 'Ambient')])]:
            key = control['key']
            saved = key in self._draft.get('keyboard', {})
            available = key in keyboard and (self.app.demo or (caps.get('kbd_rgb') if key == 'rgb' else caps.get('kbd_backlight')))
            rows.append(dict(control, section='keyboard', overridden=saved, available=bool(available),
                             value=deepcopy(self._draft.get('keyboard', {}).get(key, keyboard.get(key, {} if key == 'rgb' else 2)))))
        return rows

    @Slot()
    def choose(self):
        if self._dialog is not None or self.app.busy:
            return
        dialog = QFileDialog()
        self._dialog = dialog
        dialog.setWindowTitle('Select an executable, script, or AppImage')
        dialog.setFileMode(QFileDialog.ExistingFile)
        dialog.fileSelected.connect(self.selectExecutable)
        def finished(_):
            self._dialog = None
            dialog.deleteLater()
        dialog.finished.connect(finished)
        dialog.open()

    @Slot(str)
    def selectExecutable(self, filename):
        path = os.path.realpath(filename)
        if not Path(path).is_file() or not os.access(path, os.X_OK):
            self.app.errorOccurred.emit('Select a file with execute permission.')
            return
        identity = 'appimage:' + path if path.lower().endswith('.appimage') else path
        self.select(identity)
        self.picked.emit()

    @Slot(str)
    def select(self, path):
        if self.app.busy:
            return
        self._path = path
        self._metadata = deepcopy(self.app.config.get('app_profile_apps', {}).get(path, {}))
        self._draft = deepcopy(app_profiles.entries(self.app.config).get(path, {}))
        if not isinstance(self._draft, dict):
            self._draft = {}
        self.changed.emit()

    @Slot(str, str, bool)
    def toggle(self, section, key, enabled):
        row = next((row for row in self._rows()
                    if (row['section'], row['key']) == (section, key)), None)
        if not row or self.app.busy:
            return
        values = self._draft.setdefault(section, {})
        if enabled and row['available']:
            values[key] = deepcopy(row['value'])
            if section == 'keyboard' and key == 'rgb' and not app_profiles.valid_value(section, values[key], key):
                values[key]['mode'] = 'Static'
        elif not enabled:
            values.pop(key, None)
        self.changed.emit()

    @Slot(str, str, str)
    def setMode(self, section, key, mode):
        """Boolean override: mode is 'inherit', 'on' or 'off'."""
        row = next((row for row in self._rows()
                    if (row['section'], row['key']) == (section, key)), None)
        if not row or row['kind'] != 'bool' or mode not in ('inherit', 'on', 'off') or self.app.busy:
            return
        values = self._draft.setdefault(section, {})
        if mode == 'inherit':
            values.pop(key, None)
        elif row['available']:
            values[key] = mode == 'on'
        self.changed.emit()

    @Slot(str, str, float)
    def stage(self, section, key, value):
        row = next((row for row in self._rows()
                    if (row['section'], row['key']) == (section, key)), None)
        if not row or not row['overridden'] or not row['available'] or self.app.busy:
            return
        if row['min'] <= value <= row['max']:
            if section == 'cpu' and value and key in ('max_freq', 'min_freq'):
                cpu = self.app.tuningPages['cpu'].caps
                minimum = (cpu['cpu_clock_floor'] if key == 'min_freq' else cpu['cpu_clock'][0])
                if value * row['scale'] < minimum:
                    self.app.errorOccurred.emit(f"Use 0 or a clock of at least {minimum / row['scale']:g} GHz.")
                    return
            self._draft[section][key] = round(value * row.get('scale', 1))
            self.changed.emit()

    @Slot(str, str)
    def setLighting(self, key, value):
        row = next(r for r in self._rows() if r['section'] == 'keyboard' and r['key'] == 'rgb')
        if self.app.busy or not row['available'] or not row['overridden']:
            return
        rgb = deepcopy(row['value'])
        if key == 'mode' and value in row['choices']:
            rgb['mode'] = value
        elif key == 'speed' and value in ('1', '2', '3'):
            rgb['speed'] = int(value)
        elif key in ('color1', 'color2'):
            color = QColor(value)
            if not color.isValid():
                return
            suffix = '2' if key == 'color2' else ''
            rgb.update({channel + suffix: component for channel, component in
                        zip(('r', 'g', 'b'), (color.red(), color.green(), color.blue()))})
        else:
            return
        # A global live mode may seed the draft; choose a firmware mode first.
        if not app_profiles.valid_value('keyboard', rgb, 'rgb'):
            return
        self._draft.setdefault('keyboard', {})['rgb'] = rgb
        self.changed.emit()

    @Slot(str, int, float, float)
    def movePoint(self, key, index, temperature, percent):
        points = self._draft.get('fans', {}).get(key)
        if points and 0 <= index < len(points) and 0 <= temperature <= 100 and 0 <= percent <= 100:
            self._draft['fans'][key] = fancurve.move_point(points, index, temperature, percent)
            self.changed.emit()

    @Slot(str, float, float, result=int)
    def addPoint(self, key, temperature, percent):
        points = self._draft.get('fans', {}).get(key)
        if not points or len(points) >= 8 or not 0 <= temperature <= 100 or not 0 <= percent <= 100:
            return -1
        temperature, percent = round(temperature), round(percent)
        if any(point[0] == temperature for point in points):
            return -1
        index = next((i for i, point in enumerate(points) if point[0] > temperature), len(points))
        low = points[index - 1][1] if index else 0
        high = points[index][1] if index < len(points) else 100
        percent = max(low, min(high, percent))
        points.insert(index, [temperature, percent])
        self.changed.emit()
        return index

    @Slot(str, int)
    def removePoint(self, key, index):
        points = self._draft.get('fans', {}).get(key)
        if points and len(points) > 2 and 0 <= index < len(points):
            points.pop(index)
            self.changed.emit()

    @Slot()
    def save(self):
        self._persist(False)

    @Slot()
    def remove(self):
        self._persist(True)

    def _persist(self, remove):
        path = self._path
        if not path or self.app.busy:
            return
        draft = {section: {key: deepcopy(value) for key, value in values.items()
                           if key in app_profiles.FIELDS[section] and app_profiles.valid_value(section, value, key)}
                 for section, values in self._draft.items()
                 if section in app_profiles.FIELDS and isinstance(values, dict) and values}
        def mutate(cfg):
            profiles = cfg['app_profiles'] = dict(app_profiles.entries(cfg))
            metadata = cfg['app_profile_apps'] = dict(cfg.get('app_profile_apps', {}))
            if remove:
                profiles.pop(path, None)
                metadata.pop(path, None)
            else:
                profiles[path] = draft
                if self._metadata:
                    metadata[path] = deepcopy(self._metadata)

        def done(result, error):
            if error is None:
                self.app.config = result
                self.select('' if remove else path)
                self.app.configChanged.emit()

        if self.app.demo:
            cfg = deepcopy(self.app.config)
            mutate(cfg)
            done(cfg, None)
        else:
            def worker():
                from ...profile_requests import selection_lock
                with selection_lock():
                    return config.update_config(mutate)
            self.app.submitWrite('app-profiles', worker, done)
