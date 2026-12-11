"""Bounded installer state independent of the GUI and installed package imports."""
import ast
import os
from pathlib import Path
import re
import subprocess

MARKER = '[ROGCONTROL_PASSWORD]'
LIMIT = 65536


def _read(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return ''


def _version(path):
    try:
        tree = ast.parse(_read(path))
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'APP_VERSION' for t in node.targets):
                return str(ast.literal_eval(node.value))
    except (SyntaxError, ValueError):
        pass
    return ''


def _device(script):
    installed_path = Path.home() / '.local/lib/rogcontrol/__init__.py'
    version = _version(installed_path)
    target = _version(Path(script).parent / '__init__.py')
    cpu = next((s.split(':', 1)[1].strip() for s in _read('/proc/cpuinfo').splitlines() if s.startswith('model name')), '')
    os_info = {}
    for line in _read('/etc/os-release').splitlines():
        if '=' in line:
            key, value = line.split('=', 1)
            os_info[key] = value.strip('"')
    gpu = ''
    try:
        output = subprocess.run(['lspci'], capture_output=True, text=True, timeout=2, check=False).stdout
        gpu = '; '.join(line.split(': ', 1)[-1] for line in output.splitlines() if re.search(r'VGA|3D controller|Display controller', line))
    except (OSError, subprocess.TimeoutExpired):
        pass
    return dict(model=_read('/sys/class/dmi/id/product_name'), cpu=cpu, gpu=gpu,
                os=os_info.get('PRETTY_NAME', ''), session=os.environ.get('XDG_SESSION_TYPE', ''),
                installed=bool(version), version=target, installed_version=version,
                mode=('repair' if target and target == version else 'update') if version else 'install')


class SetupState:
    def __init__(self, script_path):
        self.script_path = str(script_path)
        self.device = _device(script_path)
        self.items = []
        self.phase = ''
        self.status = 'ready'
        self.log = ''
        self._messages = []
        self._item_warnings = {}
        self.pending_prompt = ''
        self.prompt = ''
        self.prompt_question = ''
        self.password_requested = False
        self.reboot = False
        self.code = None
        self._buffer = ''
        self._active = None
        self.current_item_index = -1

    @property
    def warnings(self):
        messages = self._messages + [text for values in self._item_warnings.values() for text in values]
        return list(dict.fromkeys(messages))

    def clear_prompt(self):
        self.pending_prompt = self.prompt = self.prompt_question = ''

    def _line(self, line):
        line = re.sub(r'\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))', '', line)
        marker = line.find('@ROGSETUP\t')
        if marker > 0:
            self._line(line[:marker])
            line = line[marker:]
        if line.startswith('@ROGSETUP\t'):
            fields = line.rstrip('\r').split('\t')
            kind = fields[1] if len(fields) > 1 else ''
            if kind == 'phase' and len(fields) >= 3:
                self.phase = fields[2]
                self.status = 'running'
            elif kind == 'item' and len(fields) >= 6:
                key, label, status, detail = fields[2:6]
                item = next((i for i in self.items if i['key'] == key), None)
                if item is None:
                    item = {}
                    self.items.append(item)
                self.current_item_index = self.items.index(item)
                item.update(key=key, label=label, status=status, detail=detail)
                self._active = item if status in ('working', 'downloading', 'building', 'installing') else None
                if status in ('warning', 'failed'):
                    self._item_warnings.setdefault(key, []).append(detail)
                elif status in ('present', 'installed'):
                    self._item_warnings.pop(key, None)
            elif kind == 'prompt' and len(fields) >= 4:
                self.pending_prompt, self.prompt = fields[2:4]
                self.prompt_question = self.prompt
            elif kind == 'reboot' and len(fields) >= 3:
                self.reboot = fields[2] == '1'
            return
        # Desktop theme CSS diagnostics are not failed installer operations.
        # Keep them in the log; all other errors and structured warnings remain.
        theme_diagnostic = re.search(r'\bGtk-WARNING\b.*Theme parsing error:', line)
        if not theme_diagnostic and re.search(r'\b(?:warn(?:ing)?|error|fatal)\s*:|\bGtk-(?:WARNING|CRITICAL)\b', line, re.I) and line not in self.warnings:
            if self._active is not None:
                self._item_warnings.setdefault(self._active['key'], []).append(line)
            else:
                self._messages.append(line)
        self.log = (self.log + line + '\n')[-LIMIT:]
        if self._active is not None:
            for pattern, status in ((r'\b(downloading|retrieving)\b', 'downloading'),
                                    (r'\b(building|compiling)\b', 'building'),
                                    (r'\b(installing|unpacking|setting up)\b', 'installing')):
                if re.search(pattern, line, re.I):
                    self._active.update(status=status, detail=line[-300:])
                    break

    def feed(self, text):
        self._buffer += text.replace('\r', '\n')
        # Password markers may be split across reads and have no final newline.
        if MARKER in self._buffer:
            self._buffer = self._buffer.replace(MARKER, '')
            self.pending_prompt = 'password'
            self.password_requested = True
        while '\n' in self._buffer:
            line, self._buffer = self._buffer.split('\n', 1)
            self._line(line)
        self._buffer = self._buffer[-LIMIT:]

    def finish(self, code):
        if self._buffer:
            self._line(self._buffer.replace(MARKER, ''))
            self._buffer = ''
        self.code = code
        for item in self.items:
            if item['status'] in ('working', 'downloading', 'building', 'installing', 'queued', 'checking'):
                item['status'] = 'failed' if code else 'warning'
                item['detail'] = 'Setup stopped before this operation was verified'
                if not code:
                    self._item_warnings.setdefault(item['key'], []).append(item['detail'])
        if any(item['key'] == 'qt' and item['status'] == 'failed' for item in self.items):
            self.status = 'required runtime failed'
        elif code:
            self.status = 'failed'
        else:
            self.status = 'complete with warnings' if self.warnings else 'complete'
        self.clear_prompt()
