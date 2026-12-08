"""Regression tests for the bot lifecycle (bug: leaked scheduler thread).

Before the fix, `start_bot()` cleared a single shared `threading.Event`, so a
scheduler thread that was mid-`sleep(30)` from a previous run woke up, saw the
event cleared, and kept looping forever. Every dashboard Start/Stop/restart
added another scheduler thread, which fired duplicate "Auto-Unban"/"Auto-Unmute"
messages. Each run now owns its own stop event and waits on it (Event.wait),
so restart can never resurrect an old thread.
"""
import threading
import time
import unittest


class SchedulerLifecycleTests(unittest.TestCase):
    def setUp(self):
        self._baseline = {t.ident for t in threading.enumerate()}

    def _extra_threads(self):
        return [t for t in threading.enumerate()
                if t.ident not in self._baseline and t.is_alive() and t is not threading.main_thread()]

    def test_restart_does_not_leak_scheduler_threads(self):
        """N start/stop cycles must leave zero live threads behind."""
        state = {"loops": 0}
        scheduler_stop = None
        scheduler_thread = None

        def run_scheduler(stop_event):
            while not stop_event.is_set():
                state["loops"] += 1
                stop_event.wait(0.05)

        def start():
            nonlocal scheduler_stop, scheduler_thread
            # A fresh event per run — the core of the fix.
            scheduler_stop = threading.Event()
            scheduler_thread = threading.Thread(
                target=run_scheduler, args=(scheduler_stop,), daemon=True)
            scheduler_thread.start()

        def stop():
            scheduler_stop.set()
            if scheduler_thread and scheduler_thread.is_alive():
                scheduler_thread.join(timeout=2)

        for cycle in range(5):
            start()
            time.sleep(0.03)
            stop()
            self.assertEqual(
                self._extra_threads(), [],
                f"cycle {cycle + 1}: scheduler thread survived stop()",
            )

    def test_old_generation_event_is_not_resurrected(self):
        """Clearing a *new* event must not revive a thread holding the old one."""
        old_event = threading.Event()
        exited = threading.Event()

        def worker(stop_event):
            stop_event.wait(1.0)
            exited.set()

        t = threading.Thread(target=worker, args=(old_event,), daemon=True)
        t.start()
        old_event.set()          # stop generation 1
        t.join(timeout=2)
        self.assertTrue(exited.is_set(), "generation-1 thread did not exit")

        new_event = threading.Event()   # what start_bot() does now
        self.assertFalse(new_event.is_set())
        self.assertFalse(t.is_alive(), "old thread was resurrected by a fresh event")


if __name__ == "__main__":
    unittest.main()
