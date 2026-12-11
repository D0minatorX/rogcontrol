"""Standard-library controlling-terminal bridge. No application or Qt imports."""
import codecs
import errno
import json
import os
from pathlib import Path
import pty
import selectors
import sys
import termios


def run(script):
    script = Path(script).resolve()
    pid, master = pty.fork()
    if pid == 0:
        os.chdir(script.parent)
        os.environ.update(ROGCONTROL_SETUP_CHILD='1', SUDO_PROMPT='[ROGCONTROL_PASSWORD]')
        os.execv('/bin/bash', ['bash', str(script)])
    # Disable terminal echo before accepting any UI input, including early queued replies.
    attrs = termios.tcgetattr(master)
    attrs[3] &= ~(termios.ECHO | termios.ECHONL)
    termios.tcsetattr(master, termios.TCSANOW, attrs)
    selector = selectors.PollSelector()
    selector.register(master, selectors.EVENT_READ)
    selector.register(sys.stdin.fileno(), selectors.EVENT_READ)
    pending = b''
    decoder = codecs.getincrementaldecoder('utf-8')('replace')
    connected = True

    def emit(event):
        nonlocal connected
        if connected:
            try:
                print(json.dumps(event), flush=True)
            except BrokenPipeError:
                connected = False

    status = None
    while True:
        ended = False
        ready = selector.select(0.1)
        for key, _ in ready:
            if key.fd == master:
                try:
                    data = os.read(master, 8192)
                except OSError as exc:
                    if exc.errno != errno.EIO:
                        raise
                    data = b''
                if not data:
                    ended = True
                    break
                emit({'type': 'output', 'text': decoder.decode(data)})
            else:
                data = os.read(key.fd, 8192)
                if not data:
                    selector.unregister(key.fd)
                    continue
                pending += data
                while b'\n' in pending:
                    line, pending = pending.split(b'\n', 1)
                    try:
                        answer = json.loads(line)
                        value = answer['input']
                        if not isinstance(value, str):
                            continue
                        value = value.split('\n', 1)[0].split('\r', 1)[0]
                        if answer.get('secret', False):
                            attrs = termios.tcgetattr(master)
                            attrs[3] &= ~(termios.ECHO | termios.ECHONL)
                            termios.tcsetattr(master, termios.TCSANOW, attrs)
                        os.write(master, (value[:4096] + '\n').encode())
                    except (ValueError, KeyError, TypeError):
                        continue
                pending = pending[-65536:]
        if status is None:
            done, child_status = os.waitpid(pid, os.WNOHANG)
            if done:
                status = child_status
        # Drain buffered shell output, but do not wait for unrelated descendants
        # that inherited the terminal after the owning installer has exited.
        if ended or (status is not None and not ready):
            break
    os.close(master)
    selector.close()
    if status is None:
        _, status = os.waitpid(pid, 0)
    code = os.waitstatus_to_exitcode(status)
    emit({'type': 'exit', 'code': code if code >= 0 else 128 - code})
    return code


if __name__ == '__main__':
    run(sys.argv[1])
