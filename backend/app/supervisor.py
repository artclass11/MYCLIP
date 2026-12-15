import argparse
import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from redis import Redis

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s [myclip-worker-supervisor] %(message)s",
)
log = logging.getLogger("myclip.supervisor")

REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")
QUEUE_NAME = os.getenv("RQ_QUEUE_NAME", "clips")
PID_FILE = Path(os.getenv("WORKER_PID_FILE", "/tmp/myclip-rq-worker.pid"))
HEARTBEAT_KEY = "myclip:worker:supervisor:heartbeat"
STOP_REQUESTED = False


def _stop(_signum: int, _frame: object) -> None:
    global STOP_REQUESTED
    STOP_REQUESTED = True


def _read_pid() -> int | None:
    try:
        return int(PID_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def check_health() -> int:
    try:
        pid = _read_pid()
        if not pid:
            return 1
        os.kill(pid, 0)
        connection = Redis.from_url(REDIS_URL, socket_connect_timeout=3, socket_timeout=3)
        connection.ping()
        return 0 if connection.ttl(HEARTBEAT_KEY) > 0 else 1
    except (OSError, ValueError, Exception):
        return 1


def _terminate(child: subprocess.Popen[bytes] | None) -> None:
    if child is None or child.poll() is not None:
        return
    child.terminate()
    try:
        child.wait(timeout=15)
    except subprocess.TimeoutExpired:
        log.warning("RQ worker did not stop gracefully; killing child process.")
        child.kill()
        child.wait(timeout=5)


def run_forever() -> None:
    global STOP_REQUESTED
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    connection = Redis.from_url(REDIS_URL, socket_connect_timeout=5, socket_timeout=10)
    delay = 3
    child: subprocess.Popen[bytes] | None = None
    child_started_at = 0.0
    log.info("Worker supervisor started for queue '%s'.", QUEUE_NAME)

    while not STOP_REQUESTED:
        if child is None or child.poll() is not None:
            if child is not None:
                lifetime = time.monotonic() - child_started_at
                if lifetime >= 60:
                    delay = 3
                log.error("RQ worker exited with code %s after %.1fs; restarting in %ss.", child.returncode, lifetime, delay)
                if STOP_REQUESTED:
                    break
                time.sleep(delay)
                delay = min(90, delay * 2)
            try:
                child = subprocess.Popen(
                    ["rq", "worker", "--url", REDIS_URL, QUEUE_NAME],
                    stdin=subprocess.DEVNULL,
                )
                PID_FILE.write_text(str(child.pid), encoding="utf-8")
                child_started_at = time.monotonic()
                log.info("Started RQ worker child pid=%s.", child.pid)
            except Exception:
                log.exception("Could not start the RQ worker; retrying in %ss.", delay)
                time.sleep(delay)
                delay = min(90, delay * 2)
                child = None
                continue

        try:
            connection.set(HEARTBEAT_KEY, str(int(time.time())), ex=90)
        except Exception:
            log.exception("Redis heartbeat failed; the RQ worker will continue and supervisor will retry.")
        time.sleep(15)

    _terminate(child)
    PID_FILE.unlink(missing_ok=True)
    try:
        connection.delete(HEARTBEAT_KEY)
    except Exception:
        pass
    log.info("Worker supervisor stopped.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--healthcheck", action="store_true")
    args = parser.parse_args()
    if args.healthcheck:
        raise SystemExit(check_health())
    run_forever()
