"""Backend handover uses fake services and a temporary selection file."""
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from rogcontrol import graphics_backend as backend


class BackendSwitchTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.file = Path(self.temp.name) / 'backend'
        self.file.write_text('supergfxctl\n')
        self.patch = patch.object(backend, 'BACKEND_FILE', self.file)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.states = {
            'supergfxctl': {'active': True, 'raw_active': 'active', 'enabled': True, 'raw_enabled': 'enabled', 'has_unit': True},
            'cardwire': {'active': False, 'raw_active': 'inactive', 'enabled': False, 'raw_enabled': 'masked', 'has_unit': True}}
        self.calls = []
        self.fail_start = False
        self.wrong_readback = False
        for name, service in [('supergfxctl', 'supergfxd'), ('cardwire', 'cardwired')]:
            def setter(*, running=True, name=name):
                self.calls.append((name, running))
                if name == 'cardwire' and running and self.fail_start:
                    return False, 'start failed'
                if not (name == 'cardwire' and running and self.wrong_readback):
                    self.states[name].update(active=running, raw_active='active' if running else 'inactive', enabled=running, raw_enabled='enabled' if running else 'masked')
                return True, ''
            p = patch('rogcontrol.hardware.set_' + service + '_running', side_effect=setter)
            p.start()
            self.addCleanup(p.stop)
            p = patch('rogcontrol.hardware.read_' + service + '_state', side_effect=lambda name=name: dict(self.states[name]))
            p.start()
            self.addCleanup(p.stop)
        def restore(action, name, enabled, active, **kwargs):
            self.calls.append(('restore', name))
            self.states[name].update(active=bool(active), raw_active='active' if active else 'inactive',
                                     enabled=enabled.startswith('enabled'), raw_enabled=enabled)
            return True, ''
        p = patch('rogcontrol.hardware.run_helper', side_effect=restore)
        p.start()
        self.addCleanup(p.stop)
        for target, value in [('have_cmd', True), ('cardwire_session_supported', True),
                              ('gpu_mux_is_dgpu', False), ('read_gpu_pending_action', 'none'),
                              ('read_supergfx_mode', 'Hybrid')]:
            p = patch('rogcontrol.hardware.' + target, return_value=value)
            p.start()
            self.addCleanup(p.stop)
        p = patch('rogcontrol.profile_requests.hardware_apply_lock', side_effect=nullcontext)
        p.start()
        self.addCleanup(p.stop)

    def test_switch_commits_only_after_verified_service_handover(self):
        backend.switch_backend('cardwire', expected='supergfxctl')
        self.assertEqual(self.calls, [('supergfxctl', False), ('cardwire', True)])
        self.assertEqual(backend.selected_backend(), 'cardwire')
        backend.switch_backend('supergfxctl', expected='cardwire')
        self.assertEqual(backend.selected_backend(), 'supergfxctl')
        self.assertFalse(self.states['cardwire']['active'])

    def test_start_failure_restores_old_backend(self):
        self.fail_start = True
        with self.assertRaisesRegex(RuntimeError, 'start failed'):
            backend.switch_backend('cardwire', expected='supergfxctl')
        self.assertEqual(backend.selected_backend(), 'supergfxctl')
        self.assertTrue(self.states['supergfxctl']['active'])
        self.assertFalse(self.states['cardwire']['active'])

    def test_wrong_service_readback_rolls_back(self):
        self.wrong_readback = True
        with self.assertRaisesRegex(RuntimeError, 'verified'):
            backend.switch_backend('cardwire')
        self.assertEqual(backend.selected_backend(), 'supergfxctl')
        self.assertTrue(self.states['supergfxctl']['active'])

    def test_selection_write_failure_rolls_back(self):
        with patch.object(backend, '_save_backend', side_effect=OSError('disk full')):
            with self.assertRaisesRegex(RuntimeError, 'disk full'):
                backend.switch_backend('cardwire')
        self.assertTrue(self.states['supergfxctl']['active'])
        self.assertFalse(self.states['cardwire']['active'])
        self.assertEqual(backend.selected_backend(), 'supergfxctl')

    def test_rejects_stale_request_invalid_backend_and_missing_install(self):
        for target, expected in [('bad', None), ('cardwire', 'cardwire')]:
            with self.assertRaises((ValueError, RuntimeError)):
                backend.switch_backend(target, expected=expected)
        with patch('rogcontrol.hardware.have_cmd', return_value=False):
            with self.assertRaisesRegex(RuntimeError, 'install'):
                backend.switch_backend('cardwire')
        self.assertEqual(self.calls, [])

    def test_cardwire_requires_wayland_and_hybrid_without_pending_transition(self):
        for target, value in [('cardwire_session_supported', False), ('gpu_mux_is_dgpu', True),
                              ('read_supergfx_mode', 'Integrated'), ('read_gpu_pending_action', 'reboot'),
                              ('read_gpu_pending_action', None)]:
            with self.subTest(target=target), patch('rogcontrol.hardware.' + target, return_value=value):
                with self.assertRaises(RuntimeError):
                    backend.switch_backend('cardwire')
        self.assertEqual(self.calls, [])

    def test_failed_rollback_does_not_start_two_managers(self):
        self.fail_start = True
        with patch('rogcontrol.hardware.run_helper', return_value=(False, 'cannot stop target')):
            with self.assertRaisesRegex(RuntimeError, 'Recovery needs attention'):
                backend.switch_backend('cardwire')
        self.assertNotIn(('supergfxctl', True), self.calls)
        self.assertEqual(backend.selected_backend(), 'supergfxctl')

    def test_unknown_stop_readback_prevents_starting_target(self):
        with patch('rogcontrol.hardware.read_supergfxd_state', return_value={
                'active': False, 'raw_active': 'inactive', 'enabled': False, 'raw_enabled': '', 'has_unit': True}):
            with self.assertRaisesRegex(RuntimeError, 'verified'):
                backend.switch_backend('cardwire')
        self.assertNotIn(('cardwire', True), self.calls)

    def test_inactive_enabled_service_and_target_mask_restored_exactly(self):
        self.states['supergfxctl'].update(active=False, raw_active='inactive')
        before = {name: dict(state) for name, state in self.states.items()}
        self.fail_start = True
        with self.assertRaises(RuntimeError):
            backend.switch_backend('cardwire')
        self.assertEqual(self.states, before)

    def test_unknown_active_even_with_known_mask_is_not_confirmed_stopped(self):
        def read():
            state = dict(self.states['supergfxctl'])
            if not state['active']:
                state['raw_active'] = ''
            return state
        with patch('rogcontrol.hardware.read_supergfxd_state', side_effect=read):
            with self.assertRaisesRegex(RuntimeError, 'verified'):
                backend.switch_backend('cardwire')
        self.assertNotIn(('cardwire', True), self.calls)

    def test_installer_reconciles_already_selected_backend_and_rolls_back(self):
        before = {name: dict(state) for name, state in self.states.items()}
        with patch.object(backend, '_save_backend', side_effect=OSError('disk full')):
            with self.assertRaises(RuntimeError):
                backend.configure_backend('supergfxctl')
        self.assertEqual(self.states, before)
