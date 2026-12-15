import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DB_PATH = Path(os.getenv("DATABASE_PATH", "/data/myclip.sqlite3"))


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA busy_timeout=30000")
    return connection


def init_db() -> None:
    with _connect() as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS jobs (
                job_id TEXT PRIMARY KEY,
                source_url TEXT NOT NULL,
                options_json TEXT NOT NULL,
                status TEXT NOT NULL,
                progress INTEGER NOT NULL DEFAULT 0,
                message TEXT NOT NULL DEFAULT '',
                clips_json TEXT NOT NULL DEFAULT '[]',
                error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 1,
                queue_job_id TEXT
            )
            """
        )
        # Safe, additive migration for databases created by earlier MYCLIP releases.
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(jobs)")}
        if "attempts" not in columns:
            connection.execute("ALTER TABLE jobs ADD COLUMN attempts INTEGER NOT NULL DEFAULT 1")
        if "queue_job_id" not in columns:
            connection.execute("ALTER TABLE jobs ADD COLUMN queue_job_id TEXT")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at)")
        connection.execute("CREATE INDEX IF NOT EXISTS idx_jobs_recovery ON jobs(status, updated_at)")


def create_job(
    job_id: str, source_url: str, options: dict[str, Any], queue_job_id: str
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with _connect() as connection:
        connection.execute(
            """
            INSERT INTO jobs
              (job_id, source_url, options_json, status, progress, message,
               clips_json, created_at, updated_at, attempts, queue_job_id)
            VALUES (?, ?, ?, 'queued', 0, 'Waiting for a worker.', '[]', ?, ?, 1, ?)
            """,
            (job_id, source_url, json.dumps(options), now, now, queue_job_id),
        )


def update_job(
    job_id: str,
    *,
    status: str | None = None,
    progress: int | None = None,
    message: str | None = None,
    clips: list[dict[str, Any]] | None = None,
    error: str | None = None,
    clear_error: bool = False,
) -> None:
    fields: list[str] = []
    values: list[Any] = []
    for key, value in (
        ("status", status), ("progress", progress), ("message", message),
        ("clips", clips), ("error", error),
    ):
        if value is None:
            continue
        column = "clips_json" if key == "clips" else key
        fields.append(f"{column} = ?")
        if key == "clips":
            values.append(json.dumps(value))
        elif key == "progress":
            values.append(max(0, min(100, int(value))))
        else:
            values.append(str(value)[:2000])
    if clear_error:
        fields.append("error = NULL")
    if not fields:
        return
    fields.append("updated_at = ?")
    values.extend([datetime.now(timezone.utc).isoformat(), job_id])
    with _connect() as connection:
        connection.execute(f"UPDATE jobs SET {', '.join(fields)} WHERE job_id = ?", values)


def get_job(job_id: str) -> dict[str, Any] | None:
    with _connect() as connection:
        row = connection.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
    if row is None:
        return None
    return _row_to_dict(row)


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "job_id": row["job_id"],
        "source_url": row["source_url"],
        "options": json.loads(row["options_json"]),
        "status": row["status"],
        "progress": row["progress"],
        "message": row["message"],
        "clips": json.loads(row["clips_json"]),
        "error": row["error"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "attempts": row["attempts"],
        "queue_job_id": row["queue_job_id"],
    }


def get_recovery_candidates(
    *,
    stale_active_seconds: int,
    stale_queued_seconds: int,
) -> list[dict[str, Any]]:
    now = datetime.now(timezone.utc)
    active_cutoff = (now - timedelta(seconds=stale_active_seconds)).isoformat()
    queued_cutoff = (now - timedelta(seconds=stale_queued_seconds)).isoformat()
    with _connect() as connection:
        rows = connection.execute(
            """
            SELECT * FROM jobs
            WHERE status = 'failed'
               OR (status = 'queued' AND updated_at < ?)
               OR (status IN ('downloading', 'transcribing', 'rendering') AND updated_at < ?)
            ORDER BY created_at ASC
            LIMIT 100
            """,
            (queued_cutoff, active_cutoff),
        ).fetchall()
    return [_row_to_dict(row) for row in rows]


def mark_job_failed(job_id: str, reason: str) -> None:
    update_job(
        job_id,
        status="failed",
        progress=100,
        message="A worker or queue interruption was detected. Checking recovery options.",
        error=reason,
    )


def claim_retry(job_id: str, *, max_attempts: int) -> dict[str, Any] | None:
    """Atomically claim one retry so multiple monitor loops cannot enqueue duplicates."""
    with _connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT job_id, source_url, options_json, status, attempts FROM jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        if row is None or row["status"] != "failed":
            connection.commit()
            return None
        attempts = int(row["attempts"])
        if attempts >= max_attempts:
            connection.execute(
                """
                UPDATE jobs
                SET status = 'failed',
                    progress = 100,
                    message = 'Automatic recovery stopped after the retry limit. Review the error and retry manually.',
                    updated_at = ?
                WHERE job_id = ? AND status = 'failed'
                """,
                (datetime.now(timezone.utc).isoformat(), job_id),
            )
            connection.commit()
            return None

        next_attempt = attempts + 1
        queue_job_id = f"myclip-{job_id}-attempt-{next_attempt}"
        now = datetime.now(timezone.utc).isoformat()
        connection.execute(
            """
            UPDATE jobs
            SET status = 'queued',
                progress = 0,
                message = ?,
                error = NULL,
                attempts = ?,
                queue_job_id = ?,
                clips_json = '[]',
                updated_at = ?
            WHERE job_id = ? AND status = 'failed'
            """,
            (f"Self-healing retry {next_attempt} of {max_attempts} queued.", next_attempt, queue_job_id, now, job_id),
        )
        connection.commit()
    return {
        "job_id": job_id,
        "source_url": row["source_url"],
        "options": json.loads(row["options_json"]),
        "attempts": next_attempt,
        "queue_job_id": queue_job_id,
    }
