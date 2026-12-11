"""Execute installer fragments with controlled commands; never install on host."""
from pathlib import Path
import subprocess
import unittest
import tempfile

ROOT = Path(__file__).parents[1]
INSTALLER = ROOT / 'rogcontrol/install.sh'
EVENTS = ROOT / 'rogcontrol/setup_events.sh'

class SetupEventsTests(unittest.TestCase):
    def run_shell(self, script):
        return subprocess.run(['bash', '-c', f'set -eu\nsource "{EVENTS}"\n' + script], text=True, capture_output=True)

    def test_events_are_child_only_and_cannot_inject_records(self):
        result = self.run_shell("setup_event phase hidden\nROGCONTROL_SETUP_CHILD=1\nsetup_event item pkg $'Label\\twith\\nlines' present ''\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, '@ROGSETUP\titem\tpkg\tLabel with lines\tpresent\t\n')

    def test_optional_dependency_success_and_failure_are_actual_results(self):
        source = INSTALLER.read_text()
        function = source.split('install_optional_packages() {', 1)[1].split('\n}\n', 1)[0]
        for manager in ('pacman', 'apt', 'dnf'):
            result = self.run_shell('ROGCONTROL_SETUP_CHILD=1\nwarn() { :; }; say() { :; }\nsudo() { case "$*" in *bad*) return 1;; esac; }\n' +
                'install_optional_packages() {' + function + '\n}\n' + f'PM={manager}\ninstall_optional_packages bad good\n')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('@ROGSETUP\titem\tgood\tgood\tworking\t', result.stdout)
            self.assertIn('@ROGSETUP\titem\tgood\tgood\tinstalled\t', result.stdout)
            self.assertIn('@ROGSETUP\titem\tbad\tbad\twarning\t', result.stdout)
            self.assertNotIn('\tbad\tbad\tinstalled\t', result.stdout)

    def test_graphical_handoff_respects_cli_child_display_and_reboot(self):
        source = INSTALLER.read_text()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        (Path(directory.name) / 'setup_window.py').touch()
        function = source.split('maybe_setup_window() {', 1)[1].split('\n}\n', 1)[0]
        for cli, child, display, reboot, wanted in [(0,0,':1',0,True), (1,0,':1',0,False), (0,1,':1',0,False), (0,0,'',0,False), (0,0,':1',1,False)]:
            script = 'maybe_setup_window() {' + function + '\n}\n'
            script += f'SETUP_CLI={cli}; ROGCONTROL_SETUP_CHILD={child}; DISPLAY="{display}"; WAYLAND_DISPLAY=""; PENDING_REBOOT={reboot}; SCRIPT_DIR="{directory.name}"\n'
            script += 'check_qt_runtime() { return 0; }; python3() { echo "HANDOFF $*"; }; maybe_setup_window\n'
            result = self.run_shell(script)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual('HANDOFF' in result.stdout, wanted)

    def test_dependency_checks_report_present_and_queue_missing(self):
        source = INSTALLER.read_text()
        section = source.split('missing_pkgs=(); missing_names=()', 1)[1].split('# rogauracore is the one dependency', 1)[0]
        result = self.run_shell("ROGCONTROL_SETUP_CHILD=1; PM=apt\nDEPS=('Available|true|a|a|a' 'Missing|false|b|b|b')\nmissing_pkgs=(); missing_names=()\n" + section)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('@ROGSETUP\titem\ta\tAvailable\tpresent\t', result.stdout)
        self.assertIn('@ROGSETUP\titem\tb\tMissing\tqueued\t', result.stdout)

    def test_graphics_events_distinguish_present_installed_and_reboot(self):
        source = INSTALLER.read_text()
        section = source.split('# Ensure both graphics backends are available.', 1)[1].split('# Record the choice', 1)[0]
        for present, atomic in ((True, False), (False, False), (False, True)):
            script = 'ROGCONTROL_SETUP_CHILD=1; PENDING_REBOOT=0\nstep() { :; }; die() { exit 1; }; sudo() { :; }; pacman() { :; }; ensure_asus_linux_copr() { :; }\n'
            script += 'HAVE="' + ('supergfxctl cardwire' if present else '') + '"\ncommand() { [[ " $HAVE " == *" $2 "* ]]; }; sudo() { HAVE="$HAVE ${@: -1}"; }\n'
            script += 'PM_HOST=' + ('none' if atomic else 'pacman') + '\n' + section
            result = self.run_shell(script)
            self.assertEqual(result.returncode, 0, result.stderr)
            status = 'present' if present else ('reboot' if atomic else 'installed')
            for key, label in [('supergfxctl', 'supergfxctl'), ('cardwire', 'Cardwire')]:
                self.assertIn(f'@ROGSETUP\titem\t{key}\t{label}\t{status}\t', result.stdout)

    def test_aur_results_check_tool_availability(self):
        source = INSTALLER.read_text()
        marker = '# Report AUR outcomes from the tools now available, not helper launch.'
        self.assertIn(marker, source)
        section = source.split(marker, 1)[1].split('# Last resort,', 1)[0]
        for available in (True, False):
            result = self.run_shell('ROGCONTROL_SETUP_CHILD=1; PM=pacman; aur_want=(rogauracore-git ryzenadj)\ncommand() { return ' + ('0' if available else '1') + '; }\n' + section)
            self.assertEqual(result.returncode, 0, result.stderr)
            for key in ('rogauracore', 'ryzenadj'):
                self.assertIn(f'@ROGSETUP\titem\t{key}\t{key}\t' + ('installed' if available else 'warning') + '\t', result.stdout)

    def test_failed_aur_helper_settles_missing_ryzenadj(self):
        source = INSTALLER.read_text()
        section = 'for tool in rogauracore ryzenadj; do' + source.split('for tool in rogauracore ryzenadj; do', 1)[1].split('# Last resort,', 1)[0]
        result = self.run_shell('ROGCONTROL_SETUP_CHILD=1; PM=pacman; CPU_IS_AMD=1\ncommand() { return 1; }; ensure_aur_helper() { return 1; }; step() { :; }; warn() { :; }\n' + section)
        self.assertEqual(result.returncode, 0, result.stderr)
        events = [line.split('\t') for line in result.stdout.splitlines() if '\titem\tryzenadj\t' in line]
        self.assertEqual([event[4] for event in events], ['checking', 'queued', 'warning'])
        self.assertNotIn('installed', result.stdout)

    def test_failed_window_start_returns_to_cli(self):
        function = INSTALLER.read_text().split('maybe_setup_window() {', 1)[1].split('\n}\n', 1)[0]
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'setup_window.py').touch()
            result = self.run_shell('maybe_setup_window() {' + function + '\n}\n' +
                'SCRIPT_DIR="' + folder + '"; DISPLAY=:1; WAYLAND_DISPLAY=""; SETUP_CLI=0; PENDING_REBOOT=0; ROGCONTROL_SETUP_CHILD=0\n' +
                'check_qt_runtime() { return 0; }; python3() { return 1; }; maybe_setup_window; echo CLI_AVAILABLE\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('CLI_AVAILABLE', result.stdout)
