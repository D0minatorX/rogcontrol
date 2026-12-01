"""Safe diagnostic tests: fake backend, never access hardware."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

SCRIPT = Path(__file__).parents[1] / 'scripts/verify_cpu_limits_live.py'

class DiagnosticTests(unittest.TestCase):
    def load(self):
        spec = importlib.util.spec_from_file_location('cpu_live_check', SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_ryzenadj_table_parser_and_conservative_limits(self):
        m = self.load()
        info = '| STAPM LIMIT | 45.000 |\n| PPT LIMIT FAST | 65.000 |\n| PPT LIMIT SLOW | 54.000 |'
        self.assertEqual(m.power_limits(info), {'stapm': 45000, 'fast': 65000, 'slow': 54000})
        self.assertEqual(m.test_limits(m.power_limits(info)), {'stapm': 25000, 'fast': 35000, 'slow': 25000})
        with self.assertRaises(ValueError):
            m.test_limits({'stapm': 15000, 'fast': 15000, 'slow': 15000})

    def test_failed_apply_always_restores_before_restart(self):
        m = self.load()
        events = []
        class Fake:
            def prepare(self): events.append('prepare')
            def pause(self): events.append('pause')
            def exercise(self):
                events.append('apply')
                raise RuntimeError('injected apply failure')
            def restore(self): events.append('restore')
            def resume(self): events.append('resume')
        with tempfile.TemporaryDirectory() as folder:
            report = m.run_check(Fake(), Path(folder))
        self.assertFalse(report['passed'])
        self.assertEqual(events, ['prepare', 'pause', 'apply', 'restore', 'resume'])
        self.assertTrue(report['restored'])

    def test_failed_preflight_never_pauses_or_restores(self):
        m = self.load()
        class Fake:
            def prepare(self): raise RuntimeError('cannot read firmware')
            def pause(self): raise AssertionError('must not pause')
            def restore(self): raise AssertionError('must not write')
            def resume(self): raise AssertionError('must not touch service')
        with tempfile.TemporaryDirectory() as folder:
            report = m.run_check(Fake(), Path(folder))
        self.assertFalse(report['passed'])
        self.assertFalse(report['changes_started'])

    def test_failed_restore_is_reported_and_service_still_resumed(self):
        m = self.load()
        events = []
        class Fake:
            def prepare(self): pass
            def pause(self): pass
            def exercise(self): return {'backend_passed': True}
            def restore(self): raise RuntimeError('injected restore failure')
            def resume(self): events.append('resume')
        with tempfile.TemporaryDirectory() as folder:
            report = m.run_check(Fake(), Path(folder))
        self.assertFalse(report['passed'])
        self.assertFalse(report['restored'])
        self.assertEqual(events, ['resume'])

    def test_partial_pause_failure_still_resumes_without_hardware_restore(self):
        m = self.load()
        events = []
        class Fake:
            def prepare(self): pass
            def pause(self):
                events.append('stopped')
                raise RuntimeError('lock unavailable')
            def restore(self): raise AssertionError('exercise never ran')
            def resume(self): events.append('resume')
        with tempfile.TemporaryDirectory() as folder:
            report = m.run_check(Fake(), Path(folder))
        self.assertFalse(report['passed'])
        self.assertEqual(events, ['stopped', 'resume'])

    def test_temperature_parser_and_bookkeeping_exclusion(self):
        m = self.load()
        self.assertEqual(m.temperature_limit('| THM LIMIT CORE | 95.000 |'), 95)
        with self.assertRaises(ValueError):
            m.temperature_limit('| THM LIMIT CORE | 59.000 |')
        self.assertEqual(m.settings_digest('{"clean_shutdown":false,"cpu":1}'),
                         m.settings_digest('{"clean_shutdown":true,"cpu":1}'))
        self.assertNotEqual(m.settings_digest('{"cpu":1}'), m.settings_digest('{"cpu":2}'))

    def test_interrupt_restores_and_resumes(self):
        m = self.load()
        events = []
        class Fake:
            def prepare(self): pass
            def pause(self): pass
            def exercise(self): raise KeyboardInterrupt('simulated SIGINT')
            def restore(self): events.append('restore')
            def resume(self): events.append('resume')
        with tempfile.TemporaryDirectory() as folder:
            report = m.run_check(Fake(), Path(folder))
        self.assertFalse(report['passed'])
        self.assertTrue(report['restored'])
        self.assertEqual(events, ['restore', 'resume'])

    def test_live_exercise_sends_stock_values_and_checks_apply_unapply_readbacks(self):
        from unittest.mock import patch
        m = self.load()
        baseline = {'stapm': 45000, 'fast': 65000, 'slow': 54000}
        target = {'stapm': 25000, 'fast': 35000, 'slow': 25000}
        backend = m.LiveBackend.__new__(m.LiveBackend)
        backend.original_temperature = 95
        calls = []
        backend.helper = lambda *a: calls.append(a)
        reads = iter([baseline, target, target, baseline, baseline])
        backend.info = lambda label: next(reads)
        def write(values, previous):
            calls.append(('controller', values.copy(), previous.copy()))
            return {'limits_enabled': values['limits_enabled']}, []
        backend.write = write
        with patch.object(m.time, 'sleep'):
            results = backend.exercise()
        self.assertTrue(results['backend_passed'])
        self.assertFalse(results['co_effect_verified'])
        self.assertEqual(calls[:2], [('cpucoreset',), ('cpufwlimits',)])
        self.assertEqual(calls[2][1], dict(target, temp=95, coall=0, limits_enabled=True))
        self.assertEqual(calls[3][1], {'limits_enabled': False})
