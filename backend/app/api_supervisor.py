import argparse
import logging
import os
import signal
import subprocess
import time
from urllib.error import URLError
from urllib.request import urlopen

from redis import Redis

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s [myclip-api-supervisor] %(message)s",
)
log = logging.getLogger("myclip.api_supervisor")

REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")
HEARTBEAT_KEY = "myclip:api:supervisor:heartbeat"
HEARTBEAT_TTL = 90
PROBE_URL = "http://127.0.0.1:8000/"
STOP_REQUESTED = False


def _stop(_signum: int, _frame: object) -> None:
    global STOP_REQUESTED
    STOP_REQUESTED = True


def _responsive() -> bool:
    try:
        with urlopen(PROBE_URL, timeout=5) as response:
            return response.status == 200
    except (OSError, URLError, TimeoutError):
        return False


def _terminate(child: subprocess.Popen[bytes] | None) -> None:
    if child is None or child.poll() is not None:
        return
    child.terminate()
    try:
        child.wait(timeout=15)
    except subprocess.TimeoutExpired:
        log.error("Unresponsive API did not stop gracefully; killing child process.")
        child.kill()
        child.wait(timeout=5)


def check_health() -> int:
    try:
        connection = Redis.from_url(REDIS_URL, socket_connect_timeout=3, socket_timeout=3)
        connection.ping()
        return 0 if connection.ttl(HEARTBEAT_KEY) > 0 and _responsive() else 1
    except Exception:
        return 1


def run_forever() -> None:
    global STOP_REQUESTED
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    connection = Redis.from_url(REDIS_URL, socket_connect_timeout=5, socket_timeout=10)
    delay = 3
    log.info("API supervisor started.")

    while not STOP_REQUESTED:
        child: subprocess.Popen[bytes] | None = None
        started_at = time.monotonic()
        failures = 0
        try:
            child = subprocess.Popen(
                [
                    "uvicorn", "app.main:app",
                    "--host", "0.0.0.0",
                    "--port", os.getenv("PORT", "8000"),
                    "--log-level", os.getenv("UVICORN_LOG_LEVEL", "info"),
                ],
                stdin=subprocess.DEVNULL,
            )
            log.info("Started API child pid=%s.", child.pid)

            while not STOP_REQUESTED and child.poll() is None:
                try:
                    connection.set(HEARTBEAT_KEY, str(int(time.time())), ex=HEARTBEAT_TTL)
                except Exception:
                    log.exception("Could not refresh API supervisor heartbeat.")

                lifetime = time.monotonic() - started_at
                if lifetime >= 30:
                    if _responsive():
                        failures = 0
                    else:
                        failures += 1
                        log.error("API liveness probe failed (%s/3).", failures)
                        if failures >= 3:
                            log.critical("API process is unresponsive; restarting it.")
                            _terminate(child)
                            break
                time.sleep(15)

            lifetime = time.monotonic() - started_at
            if STOP_REQUESTED:
                break
            if lifetime >= 60:
                delay = 3
            if child.poll() is not None:
                log.error("API process exited with code %s after %.1fs.", child.returncode, lifetime)
            log.warning("Restarting API process in %ss.", delay)
        except Exception:
            log.exception("API supervisor could not run the API child.")
            lifetime = time.monotonic() - started_at
        finally:
            _terminate(child)

        if not STOP_REQUESTED:
            time.sleep(delay)
            delay = min(90, delay * 2)

    try:
        connection.delete(HEARTBEAT_KEY)
    except Exception:
        pass
    log.info("API supervisor stopped.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--healthcheck", action="store_true")
    args = parser.parse_args()
    if args.healthcheck:
        raise SystemExit(check_health())
    run_forever()
