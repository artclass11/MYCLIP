import argparse
import logging
import os
import time
from typing import Any

from redis import Redis
from rq import Queue, Worker
from rq.job import Job
from rq.exceptions import NoSuchJobError

from .db import claim_retry, get_recovery_candidates, mark_job_failed, update_job

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s [myclip-recovery] %(message)s",
)
log = logging.getLogger("myclip.recovery")

REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")
QUEUE_NAME = os.getenv("RQ_QUEUE_NAME", "clips")
HEARTBEAT_KEY = "myclip:recovery:heartbeat"
HEARTBEAT_TTL = 120
INTERVAL = max(10, int(os.getenv("RECOVERY_INTERVAL_SECONDS", "30")))
STALE_ACTIVE = max(120, int(os.getenv("STALE_ACTIVE_SECONDS", "600")))
STALE_QUEUED = max(60, int(os.getenv("STALE_QUEUED_SECONDS", "300")))
MAX_ATTEMPTS = max(1, int(os.getenv("MAX_JOB_ATTEMPTS", "3")))


def _status(job: Job | None) -> str | None:
    if job is None:
        return None
    value = job.get_status(refresh=True)
    return str(getattr(value, "value", value)).split(".")[-1].lower()


def _active_job_ids(connection: Redis) -> set[str]:
    active: set[str] = set()
    for worker in Worker.all(connection=connection):
        try:
            getter = getattr(worker, "get_current_job_id", None)
            current = getter() if callable(getter) else getattr(worker, "current_job_id", None)
            if current:
                active.add(str(current))
        except Exception:
            log.exception("Could not inspect an RQ worker heartbeat.")
    return active


def _enqueue_retry(queue: Queue, item: dict[str, Any]) -> None:
    try:
        queue.enqueue(
            "app.pipeline.process_job",
            item["job_id"],
            job_id=item["queue_job_id"],
            job_timeout=3 * 60 * 60,
            result_ttl=60 * 60,
            failure_ttl=24 * 60 * 60,
        )
        log.warning(
            "Re-queued job %s as attempt %s/%s",
            item["job_id"], item["attempts"], MAX_ATTEMPTS,
        )
    except Exception as exc:
        update_job(
            item["job_id"],
            status="failed",
            message="Automatic retry could not reach the queue. The recovery monitor will try again.",
            error=f"Retry enqueue failed: {exc}",
        )
        log.exception("Could not enqueue recovery retry for job %s", item["job_id"])


def recover_once(connection: Redis, queue: Queue) -> dict[str, int]:
    active_ids = _active_job_ids(connection)
    candidates = get_recovery_candidates(
        stale_active_seconds=STALE_ACTIVE,
        stale_queued_seconds=STALE_QUEUED,
    )
    counts = {"checked": 0, "retried": 0, "still_active": 0, "exhausted": 0}

    for row in candidates:
        counts["checked"] += 1
        queue_job_id = row.get("queue_job_id")
        rq_job: Job | None = None
        try:
            if queue_job_id:
                rq_job = Job.fetch(queue_job_id, connection=connection)
        except NoSuchJobError:
            rq_job = None
        except Exception:
            log.exception("Could not inspect queue state for job %s", row["job_id"])
            continue

        rq_status = _status(rq_job)
        if rq_status == "queued":
            counts["still_active"] += 1
            continue
        if rq_status == "started" and queue_job_id in active_ids:
            counts["still_active"] += 1
            continue

        if row["status"] != "failed":
            reason = (
                f"Queue job state is {rq_status or 'missing'} and no live worker owns it. "
                "The recovery monitor marked this attempt interrupted."
            )
            mark_job_failed(row["job_id"], reason)

        retry = claim_retry(row["job_id"], max_attempts=MAX_ATTEMPTS)
        if retry is None:
            counts["exhausted"] += 1
            log.error("Job %s remains failed; retry limit reached or another monitor claimed it.", row["job_id"])
            continue

        _enqueue_retry(queue, retry)
        counts["retried"] += 1

    return counts


def check_health() -> int:
    try:
        connection = Redis.from_url(REDIS_URL, socket_connect_timeout=3, socket_timeout=3)
        connection.ping()
        ttl = connection.ttl(HEARTBEAT_KEY)
        return 0 if ttl > 0 else 1
    except Exception:
        return 1


def run_forever() -> None:
    connection = Redis.from_url(REDIS_URL, socket_connect_timeout=5, socket_timeout=10)
    queue = Queue(QUEUE_NAME, connection=connection, default_timeout=3 * 60 * 60)
    consecutive_errors = 0
    log.info("Recovery monitor started; poll interval=%ss max attempts=%s", INTERVAL, MAX_ATTEMPTS)

    while True:
        try:
            connection.ping()
            counts = recover_once(connection, queue)
            connection.set(HEARTBEAT_KEY, str(int(time.time())), ex=HEARTBEAT_TTL)
            consecutive_errors = 0
            if counts["checked"]:
                log.info("Recovery pass: %s", counts)
        except Exception:
            consecutive_errors += 1
            log.exception("Recovery monitor pass failed (%s/5).", consecutive_errors)
            if consecutive_errors >= 5:
                log.critical("Redis/recovery is unavailable after five consecutive checks; exiting for container restart.")
                raise SystemExit(1)
        time.sleep(INTERVAL)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--healthcheck", action="store_true")
    args = parser.parse_args()
    if args.healthcheck:
        raise SystemExit(check_health())
    run_forever()
