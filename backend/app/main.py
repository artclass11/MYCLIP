import ipaddress
import os
import shutil
import socket
import uuid
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import AnyHttpUrl, BaseModel, Field
from redis import Redis
from rq import Queue, Worker
from rq.registry import FailedJobRegistry

from .db import create_job, get_job, init_db, update_job

OUTPUT_DIR = Path(os.getenv("OUTPUT_DIR", "/outputs"))
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")
QUEUE_NAME = os.getenv("RQ_QUEUE_NAME", "clips")
MIN_FREE_DISK_BYTES = int(os.getenv("MIN_FREE_DISK_BYTES", "536870912"))
redis_connection = Redis.from_url(REDIS_URL, socket_connect_timeout=3, socket_timeout=5)
queue = Queue(QUEUE_NAME, connection=redis_connection, default_timeout=3 * 60 * 60)

app = FastAPI(
    title="MYCLIP API",
    version="1.1.0",
    description="Self-hosted link-to-short-form-video processing API with recovery monitoring.",
)
origins = [value.strip() for value in os.getenv("CORS_ORIGINS", "*").split(",") if value.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins or ["*"],
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)
app.mount("/media", StaticFiles(directory=str(OUTPUT_DIR)), name="media")


class CreateJobRequest(BaseModel):
    source_url: AnyHttpUrl
    media_type: Literal["podcast", "sports", "music", "other"] = "podcast"
    clip_count: int = Field(default=3, ge=1, le=8)
    clip_duration: int = Field(default=30, ge=15, le=60)
    aspect_ratio: Literal["9:16"] = "9:16"
    captions: bool = True
    rights_confirmed: bool


def validate_public_source(url: str) -> None:
    parsed = urlsplit(url)
    host = parsed.hostname
    if parsed.scheme not in {"http", "https"} or not host or parsed.username or parsed.password:
        raise HTTPException(status_code=400, detail="Use a public http or https video URL.")
    if parsed.port not in (None, 80, 443):
        raise HTTPException(status_code=400, detail="Custom URL ports are not supported.")
    if host.lower() == "localhost" or host.lower().endswith((".localhost", ".local", ".internal")):
        raise HTTPException(status_code=400, detail="Private network URLs are not accepted.")
    try:
        addresses = {record[4][0] for record in socket.getaddrinfo(host, None)}
    except socket.gaierror:
        raise HTTPException(status_code=400, detail="The source hostname could not be resolved.")
    if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
        raise HTTPException(status_code=400, detail="Private or reserved network addresses are not accepted.")


@app.on_event("startup")
def startup() -> None:
    init_db()


@app.get("/")
def root() -> dict[str, str]:
    return {"name": "MYCLIP API", "docs": "/docs", "health": "/health"}


@app.get("/health")
def health() -> dict[str, object]:
    checks: dict[str, object] = {
        "redis": False,
        "ffmpeg": bool(shutil.which("ffmpeg")),
        "ffprobe": bool(shutil.which("ffprobe")),
        "yt_dlp": None,
        "deno": bool(shutil.which("deno")),
        "hyperframes": bool(shutil.which("hyperframes")),
        "queue_workers": 0,
        "queue_length": -1,
        "failed_jobs": -1,
        "recovery_monitor": False,
        "worker_supervisor": False,
        "api_supervisor": False,
        "disk_free_bytes": 0,
    }

    try:
        redis_connection.ping()
        checks["redis"] = True
        workers = Worker.all(connection=redis_connection)
        checks["queue_workers"] = len(workers)
        checks["queue_length"] = queue.count
        checks["failed_jobs"] = FailedJobRegistry(queue=queue, connection=redis_connection).count
        checks["recovery_monitor"] = redis_connection.ttl("myclip:recovery:heartbeat") > 0
        checks["worker_supervisor"] = redis_connection.ttl("myclip:worker:supervisor:heartbeat") > 0
        checks["api_supervisor"] = redis_connection.ttl("myclip:api:supervisor:heartbeat") > 0
    except Exception:
        # Keep the component-level report so operators can see exactly what is unavailable.
        pass

    try:
        import yt_dlp
        checks["yt_dlp"] = yt_dlp.version.__version__
    except Exception:
        checks["yt_dlp"] = False

    try:
        checks["disk_free_bytes"] = shutil.disk_usage(OUTPUT_DIR).free
    except OSError:
        checks["disk_free_bytes"] = 0

    checks["disk_space"] = int(checks["disk_free_bytes"]) >= MIN_FREE_DISK_BYTES
    checks["ok"] = all(
        [
            checks["redis"],
            checks["ffmpeg"],
            checks["ffprobe"],
            checks["yt_dlp"],
            checks["deno"],
            int(checks["queue_workers"]) > 0,
            checks["recovery_monitor"],
            checks["worker_supervisor"],
            checks["api_supervisor"],
            checks["disk_space"],
        ]
    )
    return checks


@app.post("/v1/jobs", status_code=202)
def create_render_job(request: CreateJobRequest) -> dict[str, object]:
    if not request.rights_confirmed:
        raise HTTPException(status_code=400, detail="Confirm you own or are licensed to reuse this content.")
    source_url = str(request.source_url)
    validate_public_source(source_url)

    if shutil.disk_usage(OUTPUT_DIR).free < MIN_FREE_DISK_BYTES:
        raise HTTPException(status_code=503, detail="MYCLIP is low on disk space. Free storage before starting another render.")

    job_id = uuid.uuid4().hex
    options = request.model_dump(exclude={"source_url", "rights_confirmed"})
    queue_job_id = f"myclip-{job_id}-attempt-1"
    create_job(job_id, source_url, options, queue_job_id)
    try:
        queue.enqueue(
            "app.pipeline.process_job",
            job_id,
            job_id=queue_job_id,
            job_timeout=3 * 60 * 60,
            result_ttl=60 * 60,
            failure_ttl=24 * 60 * 60,
        )
    except Exception as exc:
        update_job(
            job_id,
            status="failed",
            message="The worker queue is unavailable. Automatic recovery will retry when Redis is healthy.",
            error=str(exc),
        )
        raise HTTPException(status_code=503, detail="The render queue is unavailable. MYCLIP will attempt recovery; retry shortly.")

    return {
        "job_id": job_id,
        "status": "queued",
        "progress": 0,
        "message": "Added to the render queue.",
        "status_url": f"/v1/jobs/{job_id}",
    }


@app.get("/v1/jobs/{job_id}")
def read_render_job(job_id: str) -> dict[str, object]:
    job = get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Render job not found.")
    return job
