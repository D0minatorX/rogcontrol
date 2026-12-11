"""Send a scoped quit request without initializing GUI or desktop themes."""
import hashlib
import os
import sys

def instance_name():
    scope = hashlib.sha256((str(os.getuid()) + os.environ.get('WAYLAND_DISPLAY', os.environ.get('DISPLAY', ''))).encode()).hexdigest()[:16]
    return 'rogcontrol-qt-' + scope


def quit_existing():
    # A quit request is IPC only. Creating QApplication here initializes GTK
    # platform themes and can emit unrelated CSS errors during installation.
    try:
        from PySide6.QtCore import QCoreApplication
        from PySide6.QtNetwork import QLocalSocket
    except ImportError as exc:
        print(f'ROG Control Qt requires PySide6: {exc}', file=sys.stderr)
        return 1
    application = QCoreApplication.instance() or QCoreApplication(['rogcontrol-quit'])
    socket = QLocalSocket(application)
    socket.connectToServer(instance_name())
    if socket.waitForConnected(300):
        socket.write(b'quit\n')
        socket.flush()
        socket.waitForBytesWritten(500)
    return 0


if __name__ == '__main__':
    if sys.argv[1:] != ['--quit']:
        raise SystemExit('Usage: ipc.py --quit')
    raise SystemExit(quit_existing())
