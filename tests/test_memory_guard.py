"""Bounded in-memory state (bug: unbounded dict growth on a long-running bot).

`_msg_timestamps`, `_keyword_alert_cooldown`, `_rank_timestamps`,
`_rank_cooldown_until` and the purge trackers were plain dicts/defaultdicts
whose keys were only removed when the same key was touched again — so every
user who ever spoke stayed allocated for the process lifetime.
"""
import threading
import time
import unittest

from memory_guard import BoundDict, BoundedDequeMap


class BoundDictTests(unittest.TestCase):
    def test_hard_cap(self):
        d = BoundDict(max_keys=100, sweep_interval=0)
        for i in range(1000):
            d[i] = i
        self.assertLessEqual(len(d), 100)

    def test_ttl_eviction(self):
        d = BoundDict(max_keys=1000, ttl=0.2, sweep_interval=0)
        for i in range(50):
            d[i] = i
        time.sleep(0.25)
        d[999] = 1                  # triggers the sweep
        self.assertEqual(len(d), 1)
        self.assertIn(999, d)

    def test_dict_semantics(self):
        d = BoundDict(max_keys=10, sweep_interval=0)
        d["a"] = 1
        self.assertEqual(d.get("a"), 1)
        self.assertEqual(d.pop("a"), 1)
        self.assertNotIn("a", d)
        d["b"] = 2
        d.clear()
        self.assertEqual(len(d), 0)

    def test_ttl_expiry_on_read_without_sweep(self):
        # sweep_interval huge -> no write-triggered sweep can run;
        # reads themselves must expire the key after its TTL.
        d = BoundDict(max_keys=100, ttl=0.15, sweep_interval=3600)
        d["k"] = "v"
        self.assertEqual(d.get("k"), "v")
        time.sleep(0.2)
        self.assertIsNone(d.get("k"))
        self.assertNotIn("k", d)
        with self.assertRaises(KeyError):
            d["k"]

    def test_concurrent_access_is_safe(self):
        # Handlers run in telebot's thread pool; concurrent
        # write/read/contains with sweep_interval=0 (sweep on every
        # write) must not raise or exceed the key cap.
        d = BoundDict(max_keys=500, ttl=60, sweep_interval=0)
        errors = []

        def worker(n):
            try:
                for i in range(300):
                    key = (n, i % 97)
                    d[key] = i
                    d.get(key)
                    _ = key in d
            except Exception as e:  # pragma: no cover - failure path
                errors.append(e)

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertLessEqual(len(d), 500)


class BoundedDequeMapTests(unittest.TestCase):
    def test_hard_cap_and_missing_key(self):
        m = BoundedDequeMap(max_keys=100, maxlen=5, idle_seconds=0, sweep_interval=0)
        for i in range(500):
            m[(1, i)].append(i)
        self.assertLessEqual(len(m), 100)

    def test_deque_maxlen(self):
        m = BoundedDequeMap(max_keys=10, maxlen=5, idle_seconds=3600)
        dq = m[(7, 7)]
        for x in range(20):
            dq.append(x)
        self.assertEqual(len(dq), 5)
        self.assertEqual(list(dq), [15, 16, 17, 18, 19])

    def test_new_key_survives_its_own_sweep(self):
        m = BoundedDequeMap(max_keys=10, maxlen=5, idle_seconds=0, sweep_interval=0)
        m[(3, 3)].append(1)
        self.assertIn((3, 3), m)


if __name__ == "__main__":
    unittest.main()
