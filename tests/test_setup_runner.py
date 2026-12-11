import json

from pathlib import Path

import subprocess

import sys

RUNNER = Path(__file__).resolve().parents[1] / 'rogcontrol/setup_runner.py'

def run_script(tmp_path, body, answers=''):
    script = tmp_path / 'install.sh'
    script.write_text(body)
    proc = subprocess.run([sys.executable, str(RUNNER), str(script)], input=answers,
                          capture_output=True, text=True, timeout=8)
    return [json.loads(line) for line in proc.stdout.splitlines()]

import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

class SetupRunnerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp_path = Path(directory.name)
        self.home_patch = patch.dict("os.environ", {"HOME": directory.name})
        self.addCleanup(self.home_patch.stop)

    def test_controlling_terminal_environment_cwd_and_exit(self):
        tmp_path = self.tmp_path
        events = run_script(tmp_path, 'test -t 0 && test -t 1 || exit 99\n'
                            'test "$ROGCONTROL_SETUP_CHILD" = 1 || exit 98\n'
                            'test "$SUDO_PROMPT" = "[ROGCONTROL_PASSWORD]" || exit 97\n'
                            'pwd\nexit 7\n')
        assert str(tmp_path) in ''.join(e.get('text', '') for e in events)
        assert events[-1] == {'type': 'exit', 'code': 7}

    def test_secret_input_is_not_echoed_and_only_one_line_is_sent(self):
        tmp_path = self.tmp_path
        events = run_script(tmp_path, 'read -r answer\n[ "$answer" = swordfish ] || exit 9\necho accepted\n',
                            json.dumps({'input': 'swordfish\ninjected', 'secret': True}) + '\n')
        output = ''.join(e.get('text', '') for e in events)
        assert 'swordfish' not in output
        assert 'injected' not in output
        assert 'accepted' in output
        assert events[-1]['code'] == 0

    def test_stdin_eof_does_not_stop_installer_and_signal_status(self):
        tmp_path = self.tmp_path
        events = run_script(tmp_path, 'sleep 0.1\necho survived\nkill -TERM $$\n')
        assert 'survived' in ''.join(e.get('text', '') for e in events)
        assert events[-1]['code'] == 143

    def test_secret_reply_disables_echo_even_if_installer_enabled_it(self):
        tmp_path = self.tmp_path
        script = tmp_path / 'install.sh'
        script.write_text('stty echo\necho ready\nread -r answer\necho done\n')
        proc = subprocess.Popen([sys.executable, str(RUNNER), str(script)], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, text=True)
        while True:
            event = json.loads(proc.stdout.readline())
            if 'ready' in event.get('text', ''):
                break
        proc.stdin.write(json.dumps({'input': 'private-answer', 'secret': True}) + '\n')
        proc.stdin.flush()
        output, _ = proc.communicate(timeout=5)
        assert 'private-answer' not in output

    def test_shell_exit_does_not_wait_for_background_terminal_holder(self):
        import time
        before = time.monotonic()
        events = run_script(self.tmp_path, '(trap "" HUP; sleep 3) &\necho finished\nexit 0\n')
        self.assertLess(time.monotonic() - before, 2)
        self.assertEqual(events[-1], {'type': 'exit', 'code': 0})
