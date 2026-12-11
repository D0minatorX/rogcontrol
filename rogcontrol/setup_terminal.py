"""Best-effort native closure of an idle, single-tab Ptyxis setup terminal.

No shell signals, input injection, profile changes, or emulator-wide termination.
Other terminals and windows containing other work are deliberately left open.
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import time


def process_table():
    result = {}
    for path in Path('/proc').iterdir():
        if not path.name.isdecimal():
            continue
        try:
            if path.stat().st_uid != os.getuid():
                continue
            fields = (path / 'stat').read_text().rsplit(')', 1)[1].split()
            result[int(path.name)] = dict(
                pid=int(path.name), ppid=int(fields[1]), group=int(fields[2]),
                session=int(fields[3]), tty=int(fields[4]), foreground=int(fields[5]),
                start=fields[19], executable=str((path / 'exe').resolve(strict=True)),
                argv=[v.decode(errors='replace') for v in
                      (path / 'cmdline').read_bytes().split(b'\0') if v])
        except (OSError, ValueError, IndexError):
            continue
    return result


def interactive_shell(info):
    if not info or not info['tty'] or not info['argv']:
        return False
    if Path(info['argv'][0].lstrip('-')).name not in ('bash', 'zsh', 'fish', 'sh', 'dash'):
        return False
    arguments = iter(info['argv'][1:])
    for argument in arguments:
        if argument in ('--rcfile', '--init-file'):
            if not next(arguments, ''):
                return False
        elif argument in ('--noprofile', '--norc', '--login', '--interactive', '--private'):
            continue
        elif not (argument.startswith('-') and argument[1:] and set(argument[1:]) <= set('il')):
            return False
    return True


def owner(table, shell_pid, installer_pid=None):
    shell = table.get(shell_pid)
    if not interactive_shell(shell):
        return None
    agent = table.get(shell['ppid'])
    app = table.get(agent['ppid']) if agent else None
    if not agent or not app or Path(agent['executable']).name != 'ptyxis-agent' or Path(app['executable']).name != 'ptyxis':
        return None
    # The agent owns every tab's command, including tabs in other windows.
    if {p['pid'] for p in table.values() if p['ppid'] == agent['pid']} != {shell_pid}:
        return None
    allowed_groups = {shell['group']}
    if installer_pid is not None:
        installer = table.get(installer_pid)
        if not installer or installer['ppid'] != shell_pid or installer['tty'] != shell['tty'] or installer['session'] != shell['session']:
            return None
        allowed_groups.add(installer['group'])
        if shell['foreground'] != installer['group']:
            return None
    else:
        if shell['foreground'] != shell['group']:
            return None
        # No remaining jobs, including jobs in the shell's process group.
        if any(p['tty'] == shell['tty'] and p['pid'] != shell_pid for p in table.values()):
            return None
    if any(p['tty'] == shell['tty'] and p['group'] not in allowed_groups for p in table.values()):
        return None
    return app['pid']


def close_window(app_pid):
    """Use the same GTK action as the window's close control."""
    import gi
    gi.require_version('Atspi', '2.0')
    from gi.repository import Atspi
    Atspi.set_timeout(500, 1000)
    desktop = Atspi.get_desktop(0)
    for index in range(desktop.get_child_count()):
        app = desktop.get_child_at_index(index)
        if app.get_process_id() != app_pid:
            continue
        frames = [app.get_child_at_index(i) for i in range(app.get_child_count())]
        if len(frames) != 1 or frames[0].get_role() != Atspi.Role.FRAME:
            return False
        frame = frames[0]
        pending, terminals, visited = [(frame, 0)], 0, 0
        while pending:
            node, depth = pending.pop()
            visited += 1
            if depth > 32 or visited > 1000:
                return False
            terminals += node.get_role() == Atspi.Role.TERMINAL
            pending.extend((node.get_child_at_index(i), depth + 1)
                           for i in range(node.get_child_count()))
        if terminals != 1:
            return False
        actions = frame.get_action_iface()
        if actions:
            for i in range(actions.get_n_actions()):
                if actions.get_action_name(i) == 'window.close':
                    # Recheck the process tree immediately before the action.
                    table = process_table()
                    shells = [p for p in table.values() if interactive_shell(p) and owner(table, p['pid']) == app_pid]
                    if len(shells) != 1:
                        return False
                    return bool(actions.do_action(i))
    return False


def close_after_return(shell_pid, installer_pid, shell_start, installer_start, app_pid, app_start):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        table = process_table()
        shell, app = table.get(shell_pid), table.get(app_pid)
        if not shell or shell['start'] != shell_start or not app or app['start'] != app_start:
            return False
        installer = table.get(installer_pid)
        if installer and installer['start'] == installer_start:
            time.sleep(.05)
            continue
        if owner(table, shell_pid) == app_pid:
            return close_window(app_pid)
        # Allow the shell a moment to reclaim its tty, but never close a new job.
        if shell['foreground'] not in (shell['group'], installer_pid):
            return False
        time.sleep(.05)
    return False


def schedule_terminal_close(shell_pid, installer_pid):
    try:
        table = process_table()
        app_pid = owner(table, shell_pid, installer_pid)
        if app_pid is None:
            return False
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()),
                          str(shell_pid), str(installer_pid), table[shell_pid]['start'],
                          table[installer_pid]['start'], str(app_pid), table[app_pid]['start']],
                         start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except (OSError, ValueError):
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('shell_pid', type=int)
    parser.add_argument('installer_pid', type=int)
    parser.add_argument('shell_start')
    parser.add_argument('installer_start')
    parser.add_argument('app_pid', type=int)
    parser.add_argument('app_start')
    args = parser.parse_args()
    try:
        close_after_return(**vars(args))
    except Exception:
        # Accessibility may be unavailable; that must not affect installation.
        pass


if __name__ == '__main__':
    main()
