"""Independent graphical front end for the release's existing Bash installer.

Run directly from a release checkout, never through the live package being
replaced. The PTY worker owns authentication and installer process lifetime.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from PySide6.QtCore import QObject, Property, Signal, Slot, QProcess, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuickControls2 import QQuickStyle

if __package__:
    from .setup_state import SetupState
else:
    from setup_state import SetupState


def setup_cleanup_root(script_path):
    """Only a private, direct child of the system temp directory is removable."""
    temporary = Path(tempfile.gettempdir()).resolve()
    for parent in Path(script_path).resolve().parents:
        if parent.parent == temporary and parent.name.startswith('rogcontrol-update-'):
            try:
                info = parent.stat()
                if info.st_uid == os.getuid() and not info.st_mode & 0o022:
                    return parent
            except OSError:
                pass
    return None


def cleanup_completed_stage(script, state):
    if state.code == 0 and not state.reboot and state.status in ('complete', 'complete with warnings'):
        cleanup = setup_cleanup_root(script)
        if cleanup:
            shutil.rmtree(cleanup, ignore_errors=True)


class SetupController(QObject):
    changed = Signal()
    pendingPromptChanged = Signal()

    def __init__(self, script_path, demo=False, status_path=None, parent=None):
        super().__init__(parent)
        self.script = Path(script_path).resolve()
        self.demo = demo
        self.status_path = Path(status_path) if status_path else None
        self.state = SetupState(self.script)
        self._busy = False
        self._stage = 0
        self._buffer = bytearray()
        self.process = QProcess(self)
        self.process.setProgram(sys.executable)
        self.process.setArguments([str(Path(__file__).with_name('setup_runner.py')), str(self.script)])
        self.process.setWorkingDirectory(str(self.script.parent))
        self.process.readyReadStandardOutput.connect(self._output)
        self.process.readyReadStandardError.connect(self._error_output)
        self.process.finished.connect(self._finished)
        self.process.errorOccurred.connect(self._process_error)
        if demo:
            self.state.feed('@ROGSETUP\tphase\tDependencies\n'
                            '@ROGSETUP\titem\tqt\tPySide6 and Qt Quick\tpresent\tExisting Qt runtime\n'
                            '@ROGSETUP\titem\trgb\tKeyboard RGB controller\tdownloading\trogauracore sources (preview)\n')
            self.state.status = 'Preview only — no installation is running'

    installerPath = Property(str, lambda s: str(s.script), constant=True)
    device = Property('QVariantMap', lambda s: dict(s.state.device), notify=changed)
    items = Property('QVariantList', lambda s: list(s.state.items), notify=changed)
    phase = Property(str, lambda s: s.state.phase or 'Review', notify=changed)
    status = Property(str, lambda s: s.state.status or 'Ready to install', notify=changed)
    log = Property(str, lambda s: s.state.log, notify=changed)
    busy = Property(bool, lambda s: s._busy, notify=changed)
    demoMode = Property(bool, lambda s: s.demo, constant=True)
    exitCode = Property(int, lambda s: s.state.code if s.state.code is not None else -1, notify=changed)
    pendingPrompt = Property(str, lambda s: s.state.pending_prompt or '', notify=pendingPromptChanged)
    promptQuestion = Property(str, lambda s: getattr(s.state, 'prompt_question', ''), notify=pendingPromptChanged)
    reboot = Property(bool, lambda s: bool(s.state.reboot), notify=changed)
    needsAttention = Property(bool, lambda s: s.state.status in ('failed', 'required runtime failed'), notify=changed)
    canLaunch = Property(bool, lambda s: s.state.code == 0 and not s.state.reboot and not s.needsAttention, notify=changed)
    stage = Property(int, lambda s: s._stage, notify=changed)

    def result_code(self):
        return 1 if self.needsAttention else self.state.code

    def _update_stage(self):
        phase = self.state.phase.lower()
        stage = 3 if 'verifying' in phase or 'tray icon' in phase else 2 if any(
            word in phase for word in ('privileged helper', 'keyboard input', 'application', 'services')) else 1 if any(
            word in phase for word in ('dependencies', 'packages', 'rogauracore', 'supergfxctl', 'cardwire', 'keyboard rgb')) else 0
        self._stage = max(self._stage, stage)

    def _status_file(self, value):
        if self.status_path:
            try:
                self.status_path.write_text(value + '\n')
            except OSError:
                pass

    @Slot()
    def start(self):
        if self._busy or self.demo or (self.state.code == 0 and not self.needsAttention):
            return
        self.state = SetupState(self.script)
        self.state.status = 'Starting installer…'
        self._stage = 0
        self._busy = True
        self._buffer.clear()
        self._status_file('running:' + str(os.getpid()))
        self.changed.emit()
        self.process.start()

    def _output(self):
        self._buffer.extend(bytes(self.process.readAllStandardOutput()))
        while b'\n' in self._buffer:
            line, _, self._buffer = self._buffer.partition(b'\n')
            try:
                event = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            if event.get('type') == 'output':
                previous = self.state.pending_prompt
                self.state.feed(event.get('text', ''))
                self._update_stage()
                if previous != self.state.pending_prompt:
                    self.pendingPromptChanged.emit()
            elif event.get('type') == 'exit':
                self.state.finish(int(event['code']))
                self._status_file(str(self.result_code()))
            self.changed.emit()

    def _error_output(self):
        text = bytes(self.process.readAllStandardError()).decode('utf-8', 'replace')
        self.state.feed(text)
        self.changed.emit()

    def _finished(self, code, exit_status):
        self._output()
        self._error_output()
        if self.state.code is None:
            self.state.finish(code if code else 1)
        self._busy = False
        self.state.clear_prompt()
        self._status_file(str(self.result_code()))
        self.pendingPromptChanged.emit()
        self.changed.emit()

    def _process_error(self, error):
        if error == QProcess.FailedToStart:
            self.state.feed('Could not start installer worker: ' + self.process.errorString() + '\n')
            self.state.finish(1)
            self._busy = False
            self._status_file('1')
            self.changed.emit()

    @Slot(str)
    def answer(self, text):
        if not self._busy or not self.state.pending_prompt:
            return
        secret = self.state.pending_prompt == 'password'
        # A reply is always data to the existing terminal reader, not a command.
        text = text.replace('\r', '').replace('\n', '')
        self.process.write((json.dumps({'input': text, 'secret': secret}) + '\n').encode())
        self.state.clear_prompt()
        self.pendingPromptChanged.emit()

    @Slot()
    def launch(self):
        if self.canLaunch:
            launcher = Path.home() / '.local/bin/rogcontrol'
            if launcher.is_file():
                try:
                    command = [str(launcher), '--show']
                    try:
                        service_owned = any(line.rstrip().endswith('.service') for line in Path('/proc/self/cgroup').read_text().splitlines())
                    except OSError:
                        service_owned = False
                    if service_owned:
                        if not shutil.which('systemd-run'):
                            raise OSError('Cannot isolate the app from the setup service')
                        environment = ['--setenv=' + key + '=' + os.environ[key]
                                       for key in ('DISPLAY', 'WAYLAND_DISPLAY', 'XAUTHORITY',
                                                   'XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS',
                                                   'XDG_SESSION_TYPE', 'XDG_CURRENT_DESKTOP', 'PATH')
                                       if key in os.environ]
                        command = ['systemd-run', '--user', '--collect'] + environment + ['--'] + command
                    subprocess.Popen(command, start_new_session=True,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
                except OSError as error:
                    self.state.feed('Could not launch ROG Control: ' + str(error) + '\n')
                    self.changed.emit()


def main(argv=None):
    parser = argparse.ArgumentParser(description='ROG Control setup')
    parser.add_argument('installer', nargs='?', default=str(Path(__file__).with_name('install.sh')))
    parser.add_argument('--demo', action='store_true', help='Preview only; never runs installation')
    parser.add_argument('--status-path')
    parser.add_argument('--cleanup-staging', action='store_true')
    args = parser.parse_args(argv)
    script = Path(args.installer).resolve()
    if not script.is_file():
        parser.error('installer does not exist')
    QQuickStyle.setStyle('Basic')
    app = QGuiApplication([sys.argv[0]])
    app.setApplicationName('ROG Control Setup')
    controller = SetupController(script, demo=args.demo, status_path=args.status_path)
    engine = QQmlApplicationEngine()
    engine.rootContext().setContextProperty('setup', controller)
    engine.load(QUrl.fromLocalFile(str(Path(__file__).parent / 'qml/Setup.qml')))
    if not engine.rootObjects():
        controller._status_file('1')
        return 1
    controller._status_file('running:' + str(os.getpid()))
    result = app.exec()
    if controller.state.code is None:
        controller._status_file('closed')
    # Keep failed/cancelled stages for an app that is still alive to retry.
    if args.cleanup_staging:
        cleanup_completed_stage(script, controller.state)
    return controller.result_code() if controller.state.code is not None else result


if __name__ == '__main__':
    raise SystemExit(main())
