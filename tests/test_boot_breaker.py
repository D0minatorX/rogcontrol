"""Crash-loop breaker across boots and enforcer restarts; no hardware."""
import importlib.util
import json
import os
import signal
import stat
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from rogcontrol import config

ROOT = Path(__file__).resolve().parents[1] / "rogcontrol"


def load(name):
    spec = importlib.util.spec_from_file_location(
        name.replace("-", "_") + "_breaker", ROOT / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BootBreakerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = str(Path(temp.name) / "config.json")
        config.save_config({"profiles": {"A": {}}, "current_profile": "A"}, self.path)
        self.enforcer = load("rogcontrol-enforcer")
        self.boot = "boot-1"
        for p in (patch.object(config, "current_boot_id", side_effect=lambda: self.boot),
                  patch.object(config, "CONFIG_PATH", self.path),
                  patch.object(self.enforcer, "CONFIG_PATH", self.path)):
            p.start()
            self.addCleanup(p.stop)

    def saved(self):
        return json.loads(Path(self.path).read_text())

    def apply(self):
        config.update_config(config.record_boot_attempt)

    def restart_enforcer(self):
        with self.assertRaises(SystemExit):
            self.enforcer._on_terminate(None, None)
        self.assertTrue(self.saved()["clean_shutdown"])
        self.enforcer.record_boot_start()

    def test_freeze_after_enforcer_restart_counts_and_trips(self):
        for number in (1, 2, 3):
            self.boot = f"boot-{number}"
            self.apply()
            self.enforcer.record_boot_start()
            self.restart_enforcer()
            self.assertFalse(self.saved()["clean_shutdown"])
        self.assertEqual(self.saved()["boot_fail_count"], 2)
        self.assertTrue(self.saved()["safety_tripped"])

    def test_login_apply_passes_the_trip_after_saving_the_count(self):
        login = load("rogcontrol-apply")
        seen = []

        def applied(cfg, **kw):
            seen.append((kw["force_stock_undervolt"],
                         self.saved()["boot_fail_count"]))

        with patch.object(login, "CONFIG_PATH", self.path), \
                patch.object(login, "RETRIES", 1), \
                patch.object(login.gamescope, "has_saved_profile", return_value=False), \
                patch.object(login, "apply_once", side_effect=applied):
            for number in (1, 2, 3):
                self.boot = f"boot-{number}"
                login.main([])
        self.assertEqual(seen, [(False, 0), (False, 1), (True, 2)])

    def test_same_boot_is_counted_once(self):
        self.apply()
        self.boot = "boot-2"
        for _ in range(3):
            self.apply()
            self.enforcer.record_boot_start()
        self.assertEqual(self.saved()["boot_fail_count"], 1)
        self.assertFalse(self.saved().get("safety_tripped", False))

    def test_proven_boot_is_not_counted_even_after_restart(self):
        self.apply()
        with patch.object(config, "BOOT_SURVIVAL_SECONDS", 0):
            self.enforcer.boot_survival_thread(threading.Event())
        self.restart_enforcer()
        self.assertTrue(self.saved()["clean_shutdown"])
        self.boot = "boot-2"
        self.apply()
        self.assertEqual(self.saved()["boot_fail_count"], 0)

    def test_deadline_runs_from_first_attempt(self):
        with patch.object(config.time, "monotonic", return_value=100.0):
            self.apply()
        with patch.object(config.time, "monotonic", return_value=700.0):
            self.enforcer.record_boot_start()
            self.assertEqual(config.boot_survival_delay(self.saved()),
                             config.BOOT_SURVIVAL_SECONDS - 600)

    def test_stopped_enforcer_does_not_prove_or_count(self):
        self.apply()
        stop = threading.Event()
        stop.set()
        self.enforcer.boot_survival_thread(stop)
        self.assertNotIn("boot_proven_id", self.saved())
        with self.assertRaises(SystemExit):
            self.enforcer._on_terminate(None, None)
        self.boot = "boot-2"
        self.apply()
        self.assertEqual(self.saved()["boot_fail_count"], 0)

    def test_enforcer_marks_clean_before_joining(self):
        seen = []

        class Worker:
            def join(inner, timeout=None):
                seen.append((self.saved()["clean_shutdown"], timeout))

        self.apply()
        with patch.object(self.enforcer, "_automation_threads", [Worker()]):
            with self.assertRaises(SystemExit):
                self.enforcer._on_terminate(None, None)
        self.assertEqual(seen, [(True, 1)])

    def run_apply(self, argv):
        login = load("rogcontrol-apply")
        with patch.object(login, "CONFIG_PATH", self.path), \
                patch.object(login, "RETRIES", 1), \
                patch.object(login.gamescope, "has_saved_profile", return_value=False), \
                patch.object(login, "apply_once"), \
                patch.object(login.signal, "signal") as install:
            login.main(argv)
        return login, install

    def test_apply_handler_marks_clean_and_exits(self):
        login, install = self.run_apply([])
        install.assert_called_once_with(signal.SIGTERM, login._on_terminate)
        self.assertFalse(self.saved()["clean_shutdown"])
        with self.assertRaises(SystemExit) as caught:
            login._on_terminate(signal.SIGTERM, None)
        self.assertEqual(caught.exception.code, 0)
        self.assertTrue(self.saved()["clean_shutdown"])

    def test_profile_only_installs_no_handler(self):
        _login, install = self.run_apply(["--profile-only"])
        install.assert_not_called()


class DirectorySyncTests(unittest.TestCase):
    def write(self, fsync, fail=False):
        synced = []
        real = os.fsync

        def recorded(fd):
            is_dir = stat.S_ISDIR(os.fstat(fd).st_mode)
            synced.append(is_dir)
            if is_dir and fail:
                raise OSError("unsupported")
            real(fd)

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "x.json"
            with patch.object(config.os, "fsync", side_effect=recorded):
                config.write_json_atomic(str(path), {"a": 1}, fsync=fsync)
            self.assertEqual(json.loads(path.read_text()), {"a": 1})
        return synced

    def test_directory_synced_only_with_fsync(self):
        self.assertEqual(self.write(True), [False, True])
        self.assertEqual(self.write(False), [])

    def test_directory_sync_failure_is_ignored(self):
        self.assertEqual(self.write(True, fail=True), [False, True])


if __name__ == "__main__":
    unittest.main()
