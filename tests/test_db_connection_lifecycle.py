"""Connection lifecycle regressions (bug: pool exhaustion + pinned conns).

The old `Database.conn` checked a connection out of the pool per thread and
never returned it, and `_check_conn()` borrowed another connection and ran
SELECT 1 under the global lock on *every* DB call. Short-lived threads
(sync jobs, telebot handlers) therefore leaked pooled connections forever,
and no more than 12 threads could ever touch the DB.

These tests use a fake pool so they run without PostgreSQL, exercising the
real `Database` borrow/release code paths.
"""
import threading
import time
import unittest

from database import Database, _OperationLock


class _FakeCursor:
    def execute(self, sql, params=None):
        pass

    def fetchone(self):
        return {"ok": 1}


class _FakeRaw:
    def __init__(self, ident):
        self.ident = ident
        self.closed = 0
        self.autocommit = True
        self.rollbacks = 0
        self.commits = 0

    def cursor(self):
        return _FakeCursor()

    def rollback(self):
        self.rollbacks += 1

    def commit(self):
        self.commits += 1

    def close(self):
        self.closed = 1


class _FakePool:
    def __init__(self, fail_first=0):
        self.fail_first = fail_first
        self.getconn_calls = 0
        self.returned = []
        self.closed_all = False
        self._next = 0

    def getconn(self):
        self.getconn_calls += 1
        if self.fail_first > 0:
            self.fail_first -= 1
            raise Exception("connection pool exhausted")
        self._next += 1
        return _FakeRaw(self._next)

    def putconn(self, raw):
        self.returned.append(raw)

    def closeall(self):
        self.closed_all = True


def _fake_db(pool):
    db = Database.__new__(Database)
    db._local = threading.local()
    db._pool = pool
    db._pool_lock = threading.Lock()
    db._checked_out = {}
    db._checked_out_lock = threading.Lock()
    db._last_conn_check = 0.0
    db._initialized = True   # fake simulates a post-init instance (lazy init)
    db._init_lock = threading.Lock()
    db.lock = _OperationLock(on_outermost_exit=db._release_local_conn)
    return db


class BorrowReleaseTests(unittest.TestCase):
    def test_connection_returned_at_outermost_lock_exit(self):
        pool = _FakePool()
        db = _fake_db(pool)
        with db.lock:
            first = db.conn
            with db.lock:                       # nested DB-method call
                self.assertIs(db.conn, first)   # same checkout/transaction
            self.assertEqual(len(db._checked_out), 1, "inner exit must not release")
            self.assertEqual(pool.returned, [])
        self.assertEqual(db._checked_out, {}, "conn not returned at operation end")
        self.assertEqual(pool.returned, [first.raw])
        self.assertGreaterEqual(first.raw.rollbacks, 1)

    def test_sequential_operations_borrow_fresh_connections(self):
        pool = _FakePool()
        db = _fake_db(pool)
        raws = []
        for _ in range(5):
            with db.lock:
                raws.append(db.conn.raw)
        self.assertEqual(len(pool.returned), 5)
        self.assertEqual(len({id(r) for r in raws}), 5)

    def test_dead_thread_connection_is_pruned_and_returned(self):
        pool = _FakePool()
        db = _fake_db(pool)
        borrowed = []

        def worker():
            borrowed.append(db.conn.raw)        # never released (thread exits)

        t = threading.Thread(target=worker)
        t.start()
        t.join(timeout=5)
        self.assertFalse(t.is_alive())

        with db.lock:                            # next borrow prunes the dead one
            mine = db.conn
            self.assertIsNot(mine.raw, borrowed[0])
        self.assertIn(borrowed[0], pool.returned,
                      "dead thread's connection was not returned to the pool")

    def test_borrow_retries_when_pool_momentarily_exhausted(self):
        pool = _FakePool(fail_first=3)
        db = _fake_db(pool)
        t0 = time.time()
        with db.lock:
            conn = db.conn
        self.assertIsNotNone(conn.raw)
        self.assertLess(time.time() - t0, 5)

    def test_read_guard_without_borrow_does_not_borrow(self):
        pool = _FakePool()
        db = _fake_db(pool)
        with db._read_guard():
            pass
        self.assertEqual(pool.getconn_calls, 0,
                         "_read_guard borrowed a connection just to roll it back")

    def test_read_guard_releases_borrowed_connection(self):
        pool = _FakePool()
        db = _fake_db(pool)
        with db._read_guard():
            raw = db.conn.raw
        self.assertEqual(db._checked_out, {})
        self.assertIn(raw, pool.returned)

    def test_close_all_clears_registry_and_pool(self):
        pool = _FakePool()
        db = _fake_db(pool)
        with db.lock:
            db.conn
            self.assertEqual(len(db._checked_out), 1)
            db.close_all()
            self.assertEqual(db._checked_out, {})
        self.assertTrue(pool.closed_all)
        self.assertIsNone(db._pool)


class CheckConnThrottleTests(unittest.TestCase):
    def test_recent_check_is_trusted_without_borrowing(self):
        pool = _FakePool()
        db = _fake_db(pool)
        db._last_conn_check = time.time()
        self.assertTrue(db._check_conn())
        self.assertEqual(pool.getconn_calls, 0,
                         "_check_conn borrowed a connection for SELECT 1")

    def test_stale_check_reverified_once(self):
        pool = _FakePool()
        db = _fake_db(pool)
        db._last_conn_check = 0.0
        self.assertTrue(db._check_conn())
        self.assertEqual(pool.getconn_calls, 1)          # SELECT 1 borrow
        self.assertEqual(len(pool.returned), 1)          # ... and returned
        self.assertTrue(db._check_conn())                # now throttled
        self.assertEqual(pool.getconn_calls, 1)


class SilentFailureTests(unittest.TestCase):
    """A failed commit must not look like success; failures must be logged."""

    def test_commit_failure_raises_and_logs(self):
        from database import _Conn

        class BadRaw(_FakeRaw):
            def commit(self):
                raise RuntimeError("serialization failure")

        with self.assertLogs("database", level="ERROR") as cm:
            with self.assertRaises(RuntimeError):
                _Conn(BadRaw(1)).commit()
        self.assertTrue(any("commit failed" in m for m in cm.output))

    def test_rollback_failure_logs_without_raising(self):
        from database import _Conn

        class BadRaw(_FakeRaw):
            def rollback(self):
                raise RuntimeError("connection dead")

        with self.assertLogs("database", level="ERROR"):
            _Conn(BadRaw(1)).rollback()  # must not mask the original error

    def test_broken_cursor_logs_error_with_traceback(self):
        import database as dbmod

        class ExplodingRaw(_FakeRaw):
            def cursor(self, cursor_factory=None):
                raise RuntimeError("cursor boom")

        class ExplodingPool(_FakePool):
            def getconn(self):
                self.getconn_calls += 1
                return ExplodingRaw(99)

        dbmod._config_cache.clear()
        db = _fake_db(ExplodingPool())
        db._last_conn_check = time.time()  # _check_conn fast path trusts pool
        with self.assertLogs("database", level="ERROR") as cm:
            result = db.get_config()
        self.assertEqual(result, {}, "fallback contract for callers is preserved")
        self.assertTrue(any("get_config" in m and "cursor boom" in str(cm.records[i].exc_info[1])
                            for i, m in enumerate(cm.output)))


if __name__ == "__main__":
    unittest.main()
