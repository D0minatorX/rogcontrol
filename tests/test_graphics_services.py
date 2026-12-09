"""Exercise graphics service actions with a fake systemctl, never the host."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from rogcontrol import hardware


class GraphicsServiceTests(unittest.TestCase):
    def test_service_readers_keep_nonzero_stdout_and_query_order(self):
        for daemon, client in (('asusd', 'asusctl'), ('supergfxd', 'supergfxctl'),
                               ('cardwired', 'cardwire')):
            with self.subTest(daemon=daemon):
                unit = daemon + '.service'
                answers = [subprocess.CompletedProcess([], 0, unit + ' enabled'),
                           subprocess.CompletedProcess([], 3, 'inactive\n'),
                           subprocess.CompletedProcess([], 1, 'disabled\n')]
                with patch.object(hardware.subprocess, 'run', side_effect=answers) as run, \
                     patch.object(hardware, 'have_cmd', return_value=True) as have:
                    state = getattr(hardware, 'read_' + daemon + '_state')(timeout=7)
                self.assertTrue(state['installed'])
                self.assertFalse(state['active'])
                self.assertFalse(state['enabled'])
                self.assertEqual(state['raw_active'], 'inactive')
                self.assertEqual([call.args[0] for call in run.call_args_list],
                                 [['systemctl', command, unit] for command in
                                  ('list-unit-files', 'is-active', 'is-enabled')])
                self.assertTrue(all(call.kwargs['timeout'] == 7 for call in run.call_args_list))
                have.assert_called_once_with(daemon)

    def test_failed_service_queries_still_detect_client_only_install(self):
        for daemon, client in (('asusd', 'asusctl'), ('supergfxd', 'supergfxctl'),
                               ('cardwired', 'cardwire')):
            with self.subTest(daemon=daemon), \
                 patch.object(hardware.subprocess, 'run', side_effect=OSError('unavailable')), \
                 patch.object(hardware, 'have_cmd', side_effect=[False, True]) as have:
                state = getattr(hardware, 'read_' + daemon + '_state')()
                self.assertTrue(state['installed'])
                self.assertFalse(state['has_unit'])
                self.assertIsNone(state['enabled'])
                self.assertEqual([call.args[0] for call in have.call_args_list], [daemon, client])

    def test_hardware_routes_enable_and_disable_for_each_backend(self):
        for name in ('supergfxd', 'cardwired'):
            setter = getattr(hardware, 'set_' + name + '_running')
            with patch.object(hardware, 'run_helper', return_value=(True, '')) as helper:
                setter()
                helper.assert_called_with(name + '_enable', timeout=30)
                setter(running=False)
                helper.assert_called_with(name + '_disable', timeout=30)

    def test_helper_runs_only_fixed_unit_actions_and_propagates_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            log = root / 'calls'
            systemctl = root / 'systemctl'
            systemctl.write_text('#!/bin/bash\nprintf "%s\\n" "$*" >> "$GRAPHICS_TEST_LOG"\nexit "${GRAPHICS_TEST_EXIT:-0}"\n')
            systemctl.chmod(0o755)
            env = dict(os.environ, PATH=str(root) + ':' + os.environ['PATH'], GRAPHICS_TEST_LOG=str(log))
            for service in ('supergfxd', 'cardwired'):
                for action, commands in (
                    ('enable', ['unmask', 'enable --now']),
                    ('disable', ['disable --now', 'mask --now']),
                ):
                    with self.subTest(service=service, action=action):
                        log.write_text('')
                        argv = ['bash', 'rogcontrol/rogcontrol-helper', service + '_' + action]
                        result = subprocess.run(argv, env=env, capture_output=True, timeout=5)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(log.read_text().splitlines(), [cmd + ' ' + service + '.service' for cmd in commands])
                        log.write_text('')
                        result = subprocess.run(argv + ['other.service'], env=env, capture_output=True, timeout=5)
                        self.assertNotEqual(result.returncode, 0)
                        self.assertEqual(log.read_text(), '')
                        result = subprocess.run(argv, env=dict(env, GRAPHICS_TEST_EXIT='1'), capture_output=True, timeout=5)
                        self.assertNotEqual(result.returncode, 0)
                        self.assertEqual(len(log.read_text().splitlines()), 1)

    def test_restore_helper_validates_fixed_services_and_restores_boot_and_runtime_separately(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            log = root / 'calls'
            command = root / 'systemctl'
            command.write_text('#!/bin/bash\nprintf "%s\\n" "$*" >> "$GRAPHICS_TEST_LOG"\n')
            command.chmod(0o755)
            env = dict(os.environ, PATH=str(root) + ':' + os.environ['PATH'], GRAPHICS_TEST_LOG=str(log))
            for backend, unit in [('supergfxctl', 'supergfxd.service'), ('cardwire', 'cardwired.service')]:
                for enabled in ['enabled', 'enabled-runtime', 'disabled', 'masked', 'masked-runtime']:
                    for active in ['0', '1']:
                        log.write_text('')
                        result = subprocess.run(['bash', 'rogcontrol/rogcontrol-helper', 'graphics_restore', backend, enabled, active], env=env, capture_output=True)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        commands = ['unmask --runtime', 'unmask', 'disable --runtime --now', 'disable --now']
                        if enabled.startswith('enabled'):
                            commands.append('enable --runtime' if enabled.endswith('-runtime') else 'enable')
                        if active == '1':
                            commands.append('start')
                        if enabled.startswith('masked'):
                            commands.append('mask --runtime' if enabled.endswith('-runtime') else 'mask')
                        self.assertEqual(log.read_text().splitlines(), [value + ' ' + unit for value in commands])
            for args in [('other.service', 'enabled', '1'), ('cardwire', 'bad', '0'), ('cardwire', 'masked', 'oops')]:
                log.write_text('')
                result = subprocess.run(['bash', 'rogcontrol/rogcontrol-helper', 'graphics_restore', *args], env=env, capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(log.read_text(), '')
