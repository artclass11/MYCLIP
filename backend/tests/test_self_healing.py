import sqlite3
import tempfile
import unittest
from pathlib import Path

from app import db


class SelfHealingDatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_path = db.DB_PATH
        db.DB_PATH = Path(self.temp_dir.name) / "myclip.sqlite3"
        db.init_db()

    def tearDown(self) -> None:
        db.DB_PATH = self.original_path
        self.temp_dir.cleanup()

    def _create_failed_job(self, job_id: str = "job-1") -> None:
        db.create_job(
            job_id,
            "https://example.com/source.mp4",
            {"media_type": "podcast", "clip_count": 3},
            f"myclip-{job_id}-attempt-1",
        )
        db.update_job(job_id, status="failed", message="Failed for test.", error="test failure")

    def test_retry_claim_is_single_winner_and_increments_attempt(self) -> None:
        self._create_failed_job()
        retry = db.claim_retry("job-1", max_attempts=3)

        self.assertIsNotNone(retry)
        assert retry is not None
        self.assertEqual(retry["attempts"], 2)
        self.assertEqual(retry["queue_job_id"], "myclip-job-1-attempt-2")
        self.assertIsNone(db.claim_retry("job-1", max_attempts=3))

        saved = db.get_job("job-1")
        assert saved is not None
        self.assertEqual(saved["status"], "queued")
        self.assertEqual(saved["attempts"], 2)
        self.assertIsNone(saved["error"])

    def test_retry_limit_leaves_job_failed(self) -> None:
        self._create_failed_job()
        retry = db.claim_retry("job-1", max_attempts=2)
        self.assertIsNotNone(retry)

        db.update_job("job-1", status="failed", message="Second failure.", error="still failing")
        self.assertIsNone(db.claim_retry("job-1", max_attempts=2))

        saved = db.get_job("job-1")
        assert saved is not None
        self.assertEqual(saved["status"], "failed")
        self.assertEqual(saved["attempts"], 2)
        self.assertIn("retry limit", saved["message"].lower())

    def test_old_database_is_migrated_without_losing_jobs(self) -> None:
        legacy_path = Path(self.temp_dir.name) / "legacy.sqlite3"
        with sqlite3.connect(legacy_path) as connection:
            connection.execute(
                """
                CREATE TABLE jobs (
                    job_id TEXT PRIMARY KEY,
                    source_url TEXT NOT NULL,
                    options_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    progress INTEGER NOT NULL DEFAULT 0,
                    message TEXT NOT NULL DEFAULT '',
                    clips_json TEXT NOT NULL DEFAULT '[]',
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                INSERT INTO jobs
                  (job_id, source_url, options_json, status, created_at, updated_at)
                VALUES ('legacy-1', 'https://example.com/video', '{}', 'failed', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')
                """
            )

        db.DB_PATH = legacy_path
        db.init_db()
        saved = db.get_job("legacy-1")
        assert saved is not None
        self.assertEqual(saved["attempts"], 1)
        self.assertIsNone(saved["queue_job_id"])


if __name__ == "__main__":
    unittest.main()
