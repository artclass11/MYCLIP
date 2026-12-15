import json
import os
import sqlite3
from datetime import datetime, timezone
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
                updated_at TEXT NOT NULL
            )
            """
        )
        connection.execute("CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at)")


def create_job(job_id: str, source_url: str, options: dict[str, Any]) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with _connect() as connection:
        connection.execute(
            """
            INSERT INTO jobs
              (job_id, source_url, options_json, status, progress, message, clips_json, created_at, updated_at)
            VALUES (?, ?, ?, 'queued', 0, 'Waiting for a worker.', '[]', ?, ?)
            """,
            (job_id, source_url, json.dumps(options), now, now),
        )


def update_job(
    job_id: str, *, status: str | None = None, progress: int | None = None,
    message: str | None = None, clips: list[dict[str, Any]] | None = None, error: str | None = None,
) -> None:
    fields: list[str] = []
    values: list[Any] = []
    for key, value in (("status", status), ("progress", progress), ("message", message), ("clips", clips), ("error", error)):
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
    return {
        "job_id": row["job_id"], "source_url": row["source_url"],
        "options": json.loads(row["options_json"]), "status": row["status"],
        "progress": row["progress"], "message": row["message"],
        "clips": json.loads(row["clips_json"]), "error": row["error"],
        "created_at": row["created_at"], "updated_at": row["updated_at"],
    }
