"""Concurrent config writers must not lose each other's changes."""
import fcntl
import multiprocessing
import os
import signal
import tempfile
import time
import unittest
from pathlib import Path

from rogcontrol import config


def _writer(path, prefix, count):
    for i in range(count):
        config.update_config(lambda c: c.update({f"{prefix}{i}": i}), path)


class ConfigLockTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = str(Path(temp.name) / "config.json")
        config.save_config({}, self.path)

    def test_concurrent_processes_keep_every_key(self):
        context = multiprocessing.get_context("fork")
        workers = [context.Process(target=_writer, args=(self.path, p, 30))
                   for p in "abcd"]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(60)
            self.assertEqual(worker.exitcode, 0)
        saved = config.load_config(self.path)
        for p in "abcd":
            for i in range(30):
                self.assertEqual(saved[f"{p}{i}"], i)

    def test_signal_during_locked_update_does_not_deadlock(self):
        def handler(_signum, _frame):
            config.mark_clean_shutdown(self.path, timeout=0.2)
            raise SystemExit(0)

        old = signal.signal(signal.SIGUSR1, handler)
        self.addCleanup(signal.signal, signal.SIGUSR1, old)
        config.update_config(lambda c: c.update(clean_shutdown=False), self.path)

        def interrupted(cfg):
            cfg["never_written"] = True
            os.kill(os.getpid(), signal.SIGUSR1)
            time.sleep(1)

        started = time.monotonic()
        with self.assertRaises(SystemExit):
            config.update_config(interrupted, self.path)
        self.assertLess(time.monotonic() - started, 5)
        saved = config.load_config(self.path)
        self.assertTrue(saved["clean_shutdown"])
        self.assertNotIn("never_written", saved)
        # The lock was released on the way out.
        with open(self.path + ".lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises if held

    def test_save_deferred_keeps_other_writers_changes(self):
        config.save_config({"profiles": {"A": {}}, "current_profile": "A"}, self.path)
        stale = config.load_config(self.path)
        config.update_config(lambda c: c.update(charge_limit=60), self.path)
        self.assertIsNone(config.save_deferred(
            stale, "A", "cpu", {"boost": False}, "CPU", path=self.path))
        saved = config.load_config(self.path)
        self.assertEqual(saved["charge_limit"], 60)
        self.assertFalse(saved["profiles"]["A"]["cpu"]["boost"])
        self.assertEqual(stale["charge_limit"], 60)


if __name__ == "__main__":
    unittest.main()
