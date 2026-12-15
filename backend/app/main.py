import ipaddress
import os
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
from rq import Queue

from .db import create_job, get_job, init_db

OUTPUT_DIR = Path(os.getenv("OUTPUT_DIR", "/outputs"))
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")
redis_connection = Redis.from_url(REDIS_URL)
queue = Queue("clips", connection=redis_connection, default_timeout=3 * 60 * 60)

app = FastAPI(title="MYCLIP API", version="1.0.0",
              description="Self-hosted link-to-short-form-video processing API.")
origins = [value.strip() for value in os.getenv("CORS_ORIGINS", "*").split(",") if value.strip()]
app.add_middleware(CORSMiddleware, allow_origins=origins or ["*"],
                   allow_credentials=False, allow_methods=["GET", "POST"],
                   allow_headers=["Content-Type"])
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
    try:
        redis_connection.ping()
        redis_ok = True
    except Exception:
        redis_ok = False
    import shutil
    import yt_dlp
    return {
        "ok": redis_ok and bool(shutil.which("ffmpeg")) and bool(shutil.which("ffprobe")),
        "redis": redis_ok, "ffmpeg": bool(shutil.which("ffmpeg")),
        "ffprobe": bool(shutil.which("ffprobe")), "yt_dlp": yt_dlp.version.__version__,
        "hyperframes": bool(shutil.which("hyperframes")), "deno": bool(shutil.which("deno")),
    }


@app.post("/v1/jobs", status_code=202)
def create_render_job(request: CreateJobRequest) -> dict[str, object]:
    if not request.rights_confirmed:
        raise HTTPException(status_code=400, detail="Confirm you own or are licensed to reuse this content.")
    source_url = str(request.source_url)
    validate_public_source(source_url)
    job_id = uuid.uuid4().hex
    options = request.model_dump(exclude={"source_url", "rights_confirmed"})
    create_job(job_id, source_url, options)
    try:
        queue.enqueue("app.pipeline.process_job", job_id, job_timeout=3 * 60 * 60,
                      result_ttl=60 * 60, failure_ttl=24 * 60 * 60)
    except Exception as exc:
        from .db import update_job
        update_job(job_id, status="failed", message="The worker queue is unavailable.", error=str(exc))
        raise HTTPException(status_code=503, detail="The render queue is unavailable. Start Redis and the worker.")
    return {"job_id": job_id, "status": "queued", "progress": 0,
            "message": "Added to the render queue.", "status_url": f"/v1/jobs/{job_id}"}


@app.get("/v1/jobs/{job_id}")
def read_render_job(job_id: str) -> dict[str, object]:
    job = get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Render job not found.")
    return job
