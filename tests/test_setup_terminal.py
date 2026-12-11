"""Terminal handoff must never kill a shell or close unrelated work."""
import unittest
from unittest.mock import patch
from rogcontrol import setup_terminal as terminal


def process(pid, ppid, tty=0, group=None, foreground=30, argv=None):
    return dict(pid=pid, ppid=ppid, tty=tty, group=group or pid,
                foreground=foreground, session=20, start=str(pid),
                argv=argv or ['bash', '-i'], executable='')


class SetupTerminalTests(unittest.TestCase):
    def setUp(self):
        self.table={10:process(10,1,argv=['ptyxis']),
                    11:process(11,10,argv=['ptyxis-agent']),
                    20:process(20,11,tty=7),
                    30:process(30,20,tty=7,argv=['bash','install.sh'])}
        self.table[10]['executable']='/usr/bin/ptyxis'
        self.table[11]['executable']='/usr/lib/ptyxis-agent'

    def test_only_direct_interactive_ptyxis_shell_is_eligible(self):
        self.assertEqual(terminal.owner(self.table,20,30),10)
        self.table[20]['argv']=['bash','-c','some script']
        self.assertIsNone(terminal.owner(self.table,20,30))

    def test_other_tab_or_job_prevents_closure(self):
        for extra in [process(40,11,tty=8),process(40,20,tty=7)]:
            with self.subTest(extra=extra):
                table=dict(self.table);table[40]=extra
                self.assertIsNone(terminal.owner(table,20,30))

    def test_closer_waits_for_installer_and_rechecks_identity(self):
        idle=dict(self.table);idle.pop(30);idle[20]=dict(idle[20],foreground=20)
        with patch.object(terminal,'process_table',side_effect=[self.table,idle,idle]), \
             patch.object(terminal.time,'sleep'), \
             patch.object(terminal,'close_window',return_value=True) as close:
            self.assertTrue(terminal.close_after_return(20,30,'20','30',10,'10'))
            close.assert_called_once_with(10)
        idle[20]['start']='reused-pid'
        with patch.object(terminal,'process_table',return_value=idle), \
             patch.object(terminal,'close_window') as close:
            self.assertFalse(terminal.close_after_return(20,30,'20','30',10,'10'))
            close.assert_not_called()

    def test_new_command_after_handoff_is_preserved(self):
        idle=dict(self.table);idle.pop(30);idle[20]=dict(idle[20],foreground=40)
        idle[40]=process(40,20,tty=7)
        with patch.object(terminal,'process_table',return_value=idle), \
             patch.object(terminal,'close_window') as close:
            self.assertFalse(terminal.close_after_return(20,30,'20','30',10,'10'))
            close.assert_not_called()
