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
import time

from PySide6.QtCore import QObject, Property, Signal, Slot, QProcess, QProcessEnvironment, QTimer, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuickControls2 import QQuickStyle

if __package__:
    from .setup_state import SetupState
    from .setup_terminal import schedule_terminal_close
else:
    from setup_state import SetupState
    from setup_terminal import schedule_terminal_close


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


def independent_command(command, wait=False):
    """Leave a service cgroup before its terminal/setup owner can exit."""
    try:
        service_owned = any(line.rstrip().endswith('.service') for line in Path('/proc/self/cgroup').read_text().splitlines())
    except OSError:
        service_owned = False
    if not service_owned:
        return command
    if not shutil.which('systemd-run'):
        raise OSError('Cannot isolate the window from its launching service')
    environment = ['--setenv=' + key + '=' + os.environ[key]
                   for key in ('DISPLAY', 'WAYLAND_DISPLAY', 'XAUTHORITY',
                               'XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS',
                               'XDG_SESSION_TYPE', 'XDG_CURRENT_DESKTOP', 'PATH')
                   if key in os.environ]
    options = ['--wait', '--service-type=exec', '--quiet'] if wait else []
    return ['systemd-run', '--user', '--collect'] + options + environment + ['--'] + command


class SetupController(QObject):
    changed = Signal()
    pendingPromptChanged = Signal()
    closeRequested = Signal()

    def __init__(self, script_path, demo=False, status_path=None, parent=None, update_pid=None):
        super().__init__(parent)
        self.script = Path(script_path).resolve()
        self.demo = demo
        self.update_pid = update_pid
        self._update_ready = not bool(update_pid)
        self._reopened = False
        self.close_timer = QTimer(self)
        self.close_timer.setSingleShot(True)
        self.close_timer.setInterval(500)
        self.close_timer.timeout.connect(self.closeRequested)
        self.quit_timer = QTimer(self)
        self.quit_timer.setInterval(100)
        self.quit_timer.timeout.connect(self._wait_for_app_exit)
        self.quit_process = QProcess(self)
        self.quit_process.errorOccurred.connect(lambda _: self._update_failed("Could not ask ROG Control to close"))
        self.status_path = Path(status_path) if status_path else None
        self.state = SetupState(self.script)
        self._busy = False
        self._stage = 0
        self._buffer = bytearray()
        self.process = QProcess(self)
        self.process.setProgram(sys.executable)
        self.process.setArguments([str(Path(__file__).with_name('setup_runner.py')), str(self.script)])
        if update_pid:
            environment = QProcessEnvironment.systemEnvironment()
            environment.insert('ROGCONTROL_SETUP_UPDATE', '1')
            self.process.setProcessEnvironment(environment)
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
    currentItemIndex = Property(int, lambda s: s.state.current_item_index, notify=changed)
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
    warningMessages = Property('QVariantList', lambda s: s.state.warnings, notify=changed)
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
    def begin_update(self):
        if self.demo or self._update_ready or self._busy:
            return
        if not self.update_pid or self.update_pid <= 1 or self.update_pid == os.getpid():
            self._update_failed('Invalid application process for update')
            return
        self._busy = True
        self.state.status = 'Closing ROG Control before updating…'
        self.changed.emit()
        self._quit_deadline = time.monotonic() + 10
        self.quit_process.start(str(Path.home() / '.local/bin/rogcontrol'), ['--quit'])
        self.quit_timer.start()

    def _update_failed(self, message):
        self.quit_timer.stop()
        self._busy = False
        self.state.feed(message + '\n')
        self.state.finish(1)
        self._status_file('1')
        self.changed.emit()

    def _wait_for_app_exit(self):
        if time.monotonic() >= self._quit_deadline:
            self.quit_process.kill()
            self._update_failed('ROG Control did not close; installation has not started')
            return
        if self.quit_process.state() != QProcess.NotRunning:
            return
        if self.quit_process.exitCode() != 0:
            self._update_failed('ROG Control did not accept the close request; installation has not started')
            return
        try:
            os.kill(self.update_pid, 0)
        except ProcessLookupError:
            self.quit_timer.stop()
            self._busy = False
            self._update_ready = True
            self.start()
        except OSError:
            self._update_failed('Cannot verify that ROG Control closed; installation has not started')

    @Slot()
    def start(self):
        if self.update_pid and not self._update_ready:
            self.begin_update()
            return
        if self._busy or self.demo or (self.state.code == 0 and not self.needsAttention):
            return
        self.close_timer.stop()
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
        if self.update_pid and self.canLaunch and not self._reopened:
            self._reopened = self.launch()
        if not self.demo:
            self._record_result()
        if not self.demo and self.state.status == 'complete' and not self.state.warnings and not self.state.reboot:
            self.close_timer.start()

    def _record_result(self):
        try:
            folder = Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'rogcontrol'
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / 'setup-last-result.json'
            result = dict(installer=str(self.script), status=self.state.status, code=self.state.code,
                          reboot=self.state.reboot, warnings=self.state.warnings, items=self.state.items,
                          log=self.state.log)
            fd = os.open(path, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
            with os.fdopen(fd, 'w') as stream:
                json.dump(result, stream, indent=2)
        except OSError:
            pass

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

    @Slot(result=bool)
    def launch(self):
        if not self.canLaunch:
            return False
        try:
            launcher = Path.home() / '.local/bin/rogcontrol'
            if not launcher.is_file():
                raise OSError('Application launcher is missing')
            command = independent_command([str(launcher), '--show'])
            self._launch_process = subprocess.Popen(command, start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            try:
                result = self._launch_process.wait(timeout=0.3)
                if result:
                    raise OSError('Application launch command failed (exit ' + str(result) + ')')
            except subprocess.TimeoutExpired:
                pass
            return True
        except OSError as error:
            self.state.feed('Warning: Could not launch ROG Control: ' + str(error) + '\n')
            self.state.status = 'complete with warnings'
            self.changed.emit()
            return False


def detach_setup(arguments, timeout=10, terminal_shell_pid=None):
    """Release a dedicated terminal only after the standalone window is ready."""
    with tempfile.TemporaryDirectory(prefix='rogcontrol-setup-ready-') as folder:
        ready = Path(folder) / 'ready'
        with (Path(folder) / 'startup.log').open('w+') as log:
            try:
                command = independent_command([sys.executable, str(Path(__file__).resolve()),
                                               *arguments, '--ready-path', str(ready)], wait=True)
                process = subprocess.Popen(command, start_new_session=True, stdin=subprocess.DEVNULL,
                                           stdout=log, stderr=log)
            except OSError as error:
                print('Could not detach setup: ' + str(error), file=sys.stderr)
                return 1
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if ready.exists() and ready.read_text() == 'ready':
                    if terminal_shell_pid:
                        schedule_terminal_close(terminal_shell_pid, os.getppid())
                    return 0
                if process.poll() is not None:
                    break
                time.sleep(.05)
            else:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            log.seek(0)
            print('Setup window could not open; continuing in the terminal.', file=sys.stderr)
            print(log.read()[-4000:], file=sys.stderr)
            return 1


def main(argv=None):
    parser = argparse.ArgumentParser(description='ROG Control setup')
    parser.add_argument('installer', nargs='?', default=str(Path(__file__).with_name('install.sh')))
    parser.add_argument('--demo', action='store_true', help='Preview only; never runs installation')
    parser.add_argument('--status-path')
    parser.add_argument('--update-app-pid', type=int)
    parser.add_argument('--detach', action='store_true')
    parser.add_argument('--ready-path', help=argparse.SUPPRESS)
    parser.add_argument('--terminal-shell-pid', type=int, help=argparse.SUPPRESS)
    parser.add_argument('--cleanup-staging', action='store_true')
    arguments = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(arguments)
    if args.detach:
        return detach_setup([value for value in arguments if value != '--detach'], terminal_shell_pid=args.terminal_shell_pid)
    script = Path(args.installer).resolve()
    if not script.is_file():
        parser.error('installer does not exist')
    QQuickStyle.setStyle('Basic')
    app = QGuiApplication([sys.argv[0]])
    app.setApplicationName('ROG Control Setup')
    controller = SetupController(script, demo=args.demo, status_path=args.status_path, update_pid=args.update_app_pid)
    engine = QQmlApplicationEngine()
    engine.rootContext().setContextProperty('setup', controller)
    engine.load(QUrl.fromLocalFile(str(Path(__file__).parent / 'qml/Setup.qml')))
    if not engine.rootObjects():
        controller._status_file('1')
        return 1
    controller._status_file('running:' + str(os.getpid()))
    if args.ready_path:
        QTimer.singleShot(0, lambda: Path(args.ready_path).write_text('ready'))
    if args.update_app_pid:
        QTimer.singleShot(0, controller.begin_update)
    result = app.exec()
    if controller.state.code is None:
        controller._status_file('closed')
    # Keep failed/cancelled stages for an app that is still alive to retry.
    if args.cleanup_staging:
        cleanup_completed_stage(script, controller.state)
    return controller.result_code() if controller.state.code is not None else result


if __name__ == '__main__':
    raise SystemExit(main())
