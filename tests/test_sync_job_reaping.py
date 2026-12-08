"""Sync-job reaping (bug: startup marked *live* jobs as interrupted).

`mark_stale_jobs_on_startup()` used to pass `older_than_minutes=0`, producing
`created_at < NOW() - 0`, which matched EVERY job. A redeploy, a second
instance, or `uvicorn --workers 2` marked another process's live job
"interrupted", freed the partial unique index, and allowed a duplicate
concurrent sync for the same group.

Reaping is now ownership-aware: a job is orphaned only when its heartbeat is
cold AND it is not owned by this process instance.

These tests need a real PostgreSQL DATABASE_URL; they skip cleanly without one.
"""
import os
import unittest

_HAS_DB = bool(os.getenv("DATABASE_URL", "").strip())


@unittest.skipUnless(_HAS_DB, "DATABASE_URL not set — PostgreSQL integration test")
class SyncJobReapingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from database import db
        db._migrate()

    def setUp(self):
        from database import db
        c = db.conn.cursor()
        c.execute("DELETE FROM sync_jobs")
        db.conn.commit()

    def _make_running(self, chat_id, owner):
        from database import db
        job_id = db.request_sync_job(str(chat_id), reason="test")["job_id"]
        c = db.conn.cursor()
        c.execute(
            "UPDATE sync_jobs SET status='running', owner_id=%s, heartbeat_at=NOW() WHERE id=%s",
            (owner, job_id),
        )
        db.conn.commit()
        return job_id

    def _status(self, job_id):
        from database import db
        return db.get_sync_job(job_id)["status"]

    def test_live_foreign_job_is_not_reaped(self):
        from database import db
        job = self._make_running(-100777, "another-instance")
        self.assertEqual(db.mark_stale_sync_jobs(older_than_minutes=5), 0)
        self.assertEqual(self._status(job), "running")

    def test_cold_foreign_job_is_reaped(self):
        from database import db
        job = self._make_running(-100778, "another-instance")
        c = db.conn.cursor()
        c.execute("UPDATE sync_jobs SET heartbeat_at=NOW() - INTERVAL '30 minutes' WHERE id=%s", (job,))
        db.conn.commit()
        self.assertEqual(db.mark_stale_sync_jobs(older_than_minutes=5), 1)
        self.assertEqual(self._status(job), "interrupted")

    def test_own_job_is_never_reaped(self):
        from database import db, PROCESS_INSTANCE_ID
        job = self._make_running(-100779, PROCESS_INSTANCE_ID)
        c = db.conn.cursor()
        c.execute("UPDATE sync_jobs SET heartbeat_at=NOW() - INTERVAL '30 minutes' WHERE id=%s", (job,))
        db.conn.commit()
        self.assertEqual(db.mark_stale_sync_jobs(older_than_minutes=5), 0)
        self.assertEqual(self._status(job), "running")


if __name__ == "__main__":
    unittest.main()
