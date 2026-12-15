import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import yt_dlp

from .db import get_job, update_job

OUTPUT_DIR = Path(os.getenv("OUTPUT_DIR", "/outputs"))
WORK_DIR = Path(os.getenv("WORK_DIR", "/tmp/myclip"))
MAX_SOURCE_BYTES = int(os.getenv("MAX_SOURCE_BYTES", "2147483648"))
MAX_SOURCE_SECONDS = int(os.getenv("MAX_SOURCE_SECONDS", "14400"))
HOOK_WORDS = {
    "why", "how", "secret", "mistake", "truth", "never", "always", "insane",
    "incredible", "remember", "important", "because", "actually", "first",
    "wait", "listen", "imagine", "surprising", "unbelievable", "biggest",
}
CATEGORY_HOOKS = {
    "podcast": {"think", "believe", "learn", "story", "advice", "problem"},
    "sports": {"goal", "win", "champion", "final", "shot", "save", "comeback"},
    "music": {"live", "sing", "beat", "drop", "chorus", "performance"},
    "other": {"launch", "show", "build", "create", "design", "reveal"},
}


def _run(command: list[str], *, timeout: int = 900, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command, cwd=str(cwd) if cwd else None, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, check=True,
    )


def _set(job_id: str, status: str, progress: int, message: str, **kwargs: Any) -> None:
    update_job(job_id, status=status, progress=progress, message=message, **kwargs)


def _probe(path: Path) -> dict[str, Any]:
    result = _run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)], timeout=90)
    return json.loads(result.stdout)


def _find_source(directory: Path) -> Path:
    candidates = [
        path for path in directory.glob("source.*")
        if path.is_file() and path.stat().st_size > 0 and path.suffix.lower() not in {".part", ".json"}
    ]
    if not candidates:
        raise RuntimeError("yt-dlp did not produce a readable source file.")
    return max(candidates, key=lambda item: item.stat().st_size)


def _download(source_url: str, directory: Path, job_id: str) -> Path:
    last_bucket = -1

    def progress_hook(data: dict[str, Any]) -> None:
        nonlocal last_bucket
        if data.get("status") == "downloading":
            total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
            downloaded = data.get("downloaded_bytes", 0)
            percent = int(downloaded * 100 / total) if total else 0
            bucket = percent // 10
            if bucket > last_bucket:
                last_bucket = bucket
                _set(job_id, "downloading", min(25, 5 + bucket * 2), f"Downloading source media · {percent}%")
        elif data.get("status") == "finished":
            _set(job_id, "downloading", 26, "Source downloaded. Checking media.")

    options = {
        "format": "bv*[height<=1080]+ba/b[height<=1080]/b",
        "merge_output_format": "mp4",
        "outtmpl": str(directory / "source.%(ext)s"),
        "noplaylist": True, "no_warnings": True, "quiet": True, "overwrites": True,
        "max_filesize": MAX_SOURCE_BYTES, "progress_hooks": [progress_hook],
        "retries": 3, "fragment_retries": 3, "continuedl": True,
    }
    with yt_dlp.YoutubeDL(options) as downloader:
        downloader.extract_info(source_url, download=True)
    path = _find_source(directory)
    if path.stat().st_size > MAX_SOURCE_BYTES:
        raise RuntimeError("The source exceeds the configured 2 GiB size limit.")
    return path


def _duration(probe: dict[str, Any]) -> float:
    value = probe.get("format", {}).get("duration")
    if value is None:
        raise RuntimeError("Could not read source duration.")
    seconds = float(value)
    if seconds < 5:
        raise RuntimeError("The source is too short to create clips.")
    if seconds > MAX_SOURCE_SECONDS:
        raise RuntimeError("The source is longer than the configured processing limit.")
    if not any(stream.get("codec_type") == "video" for stream in probe.get("streams", [])):
        raise RuntimeError("The source does not contain a video stream.")
    return seconds


def _transcribe(path: Path) -> list[dict[str, Any]]:
    if os.getenv("ENABLE_TRANSCRIPTION", "true").lower() not in {"1", "true", "yes"}:
        return []
    from faster_whisper import WhisperModel

    model = WhisperModel(
        os.getenv("WHISPER_MODEL", "tiny"),
        device=os.getenv("WHISPER_DEVICE", "cpu"),
        compute_type="int8",
        download_root=os.getenv("MODEL_CACHE", "/data/models"),
    )
    segments, _info = model.transcribe(str(path), beam_size=3, vad_filter=True, word_timestamps=False)
    output: list[dict[str, Any]] = []
    for segment in segments:
        text = (segment.text or "").strip()
        if text:
            output.append({"start": float(segment.start), "end": float(segment.end), "text": text})
    return output


def _window_text(segments: list[dict[str, Any]], start: float, end: float) -> str:
    return " ".join(
        item["text"] for item in segments
        if float(item["end"]) > start and float(item["start"]) < end
    ).strip()


def _choose_transcript_windows(
    segments: list[dict[str, Any]], duration: float, target: int, count: int, media_type: str
) -> list[dict[str, float]]:
    if not segments:
        return []
    max_start = max(0.0, duration - min(float(target), duration))
    starts = {max(0.0, min(max_start, float(item["start"]) - 1.5)) for item in segments}
    starts.update(float(value) for value in range(0, int(max_start) + 1, max(4, int(target * 0.18))))
    category_words = CATEGORY_HOOKS.get(media_type, CATEGORY_HOOKS["other"])
    ranked: list[tuple[float, float]] = []
    for start in starts:
        end = min(duration, start + target)
        if end - start < min(12, target * 0.6):
            continue
        text = _window_text(segments, start, end)
        tokens = re.findall(r"[a-z']+", text.lower())
        if len(tokens) < 10:
            continue
        hook_count = sum(token in HOOK_WORDS for token in tokens)
        category_count = sum(token in category_words for token in tokens)
        speech_density = min(len(tokens) / max(1.0, end - start) * 60, 180) / 180
        punctuation = 1.2 if text.rstrip().endswith(("?", "!", "…")) else 0.0
        ranked.append((hook_count * 1.8 + category_count * 1.2 + speech_density * 2.0 + punctuation, start))
    ranked.sort(reverse=True)
    chosen: list[dict[str, float]] = []
    for score, start in ranked:
        end = min(duration, start + target)
        if all(end <= item["start"] - 3 or start >= item["end"] + 3 for item in chosen):
            chosen.append({"start": start, "end": end, "score": score})
        if len(chosen) >= count:
            break
    return sorted(chosen, key=lambda item: item["start"])


def _scene_times(path: Path) -> list[float]:
    command = [
        "ffmpeg", "-hide_banner", "-i", str(path), "-vf",
        "select='gt(scene,0.30)',showinfo", "-an", "-f", "null", "-"
    ]
    result = subprocess.run(command, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600)
    return [float(value) for value in re.findall(r"pts_time:([0-9]+(?:\.[0-9]+)?)", result.stderr)]


def _audio_energy(path: Path) -> np.ndarray:
    command = [
        "ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", "4000",
        "-f", "s16le", "pipe:1"
    ]
    result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=900)
    if result.returncode != 0 or not result.stdout:
        return np.array([], dtype=np.float32)
    samples = np.frombuffer(result.stdout, dtype=np.int16).astype(np.float32)
    samples = samples[: (len(samples) // 4000) * 4000]
    if samples.size == 0:
        return np.array([], dtype=np.float32)
    frames = samples.reshape(-1, 4000)
    return np.sqrt(np.mean(np.square(frames), axis=1) + 1e-6)


def _choose_energy_windows(
    path: Path, duration: float, target: int, count: int, media_type: str
) -> list[dict[str, float]]:
    energy = _audio_energy(path)
    scene_times = _scene_times(path) if media_type in {"sports", "music"} else []
    if energy.size == 0:
        return []
    max_start = max(0, int(duration - min(target, duration)))
    candidates: list[tuple[float, int]] = []
    for start in range(0, max_start + 1, 4):
        values = energy[start:min(len(energy), start + target)]
        if values.size == 0:
            continue
        mean, peak, variation = float(np.mean(values)), float(np.percentile(values, 90)), float(np.std(values))
        scene_bonus = sum(start <= point < start + target for point in scene_times) / max(1, target / 10)
        candidates.append((mean + 0.35 * peak + 0.15 * variation + 900 * scene_bonus, start))
    candidates.sort(reverse=True)
    chosen: list[dict[str, float]] = []
    for score, start in candidates:
        end = min(duration, start + target)
        if all(end <= item["start"] - 3 or start >= item["end"] + 3 for item in chosen):
            chosen.append({"start": float(start), "end": float(end), "score": float(score)})
        if len(chosen) >= count:
            break
    return sorted(chosen, key=lambda item: item["start"])


def _even_windows(duration: float, target: int, count: int) -> list[dict[str, float]]:
    length = min(float(target), duration)
    if count == 1 or duration <= length:
        return [{"start": 0.0, "end": length, "score": 0.0}]
    starts = np.linspace(0, max(0.0, duration - length), count)
    return [{"start": float(start), "end": float(start + length), "score": 0.0} for start in starts]


def _write_srt(path: Path, segments: list[dict[str, Any]], start: float, end: float) -> bool:
    rows: list[str] = []
    index = 1

    def stamp(seconds: float) -> str:
        milliseconds = int(max(0, seconds) * 1000)
        hours, milliseconds = divmod(milliseconds, 3_600_000)
        minutes, milliseconds = divmod(milliseconds, 60_000)
        secs, milliseconds = divmod(milliseconds, 1000)
        return f"{hours:02d}:{minutes:02d}:{secs:02d},{milliseconds:03d}"

    for item in segments:
        local_start, local_end = max(float(item["start"]), start), min(float(item["end"]), end)
        text = str(item["text"]).strip()
        if local_end <= local_start or not text:
            continue
        words = text.split()
        lines = [" ".join(words[i:i + 7]) for i in range(0, len(words), 7)]
        caption = "\\N".join(lines[:2]).replace("-->", "→")
        rows.append(f"{index}\n{stamp(local_start - start)} --> {stamp(local_end - start)}\n{caption}\n")
        index += 1
    if not rows:
        return False
    path.write_text("\n".join(rows), encoding="utf-8")
    return True


def _escape_filter_path(path: Path) -> str:
    return path.as_posix().replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def _render_candidate(
    source: Path, output: Path, start: float, end: float, clip_number: int,
    segments: list[dict[str, Any]], captions: bool,
) -> None:
    srt_path = output.parent / f"clip_{clip_number:02d}.srt"
    has_captions = captions and _write_srt(srt_path, segments, start, end)
    graph = (
        "[0:v]split=2[bg][fg];"
        "[bg]scale=1080:1920:force_original_aspect_ratio=increase,"
        "crop=1080:1920,boxblur=24:12,eq=brightness=-0.18:saturation=0.78[bg2];"
        "[fg]scale=1080:1920:force_original_aspect_ratio=decrease[fg2];"
        "[bg2][fg2]overlay=(W-w)/2:(H-h)/2,"
        f"drawtext=fontfile=/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf:"
        f"text='MYCLIP / CLIP {clip_number:02d}':fontcolor=white@0.96:fontsize=30:"
        "x=58:y=76:box=1:boxcolor=black@0.42:boxborderw=17"
    )
    if has_captions:
        style = (
            "FontName=DejaVu Sans,FontSize=56,Bold=1,PrimaryColour=&H00FFFFFF,"
            "OutlineColour=&H99000000,BorderStyle=1,Outline=4,Shadow=2,Alignment=2,MarginV=190"
        )
        graph += f",subtitles='{_escape_filter_path(srt_path)}':force_style='{style}'"
    graph += ",fps=60,setsar=1[v]"
    _run([
        "ffmpeg", "-y", "-ss", f"{start:.3f}", "-i", str(source), "-t", f"{end - start:.3f}",
        "-filter_complex", graph, "-map", "[v]", "-map", "0:a:0?",
        "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p",
        "-r", "60", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(output),
    ], timeout=1200)


def _try_hyperframes(candidate: Path, directory: Path, clip_number: int) -> Path | None:
    if os.getenv("ENABLE_HYPERFRAMES", "true").lower() not in {"1", "true", "yes"}:
        return None
    project = directory / f"hyperframes_{clip_number:02d}"
    rendered = directory / f"hyperframes_{clip_number:02d}.mp4"
    try:
        _run(["hyperframes", "init", project.name, "--skip-skills", "--skip-transcribe", "--non-interactive", "--resolution", "portrait", "--video", str(candidate.resolve())],
             cwd=directory, timeout=900)
        _run(["hyperframes", "render", "--output", str(rendered.resolve()), "--fps", "60", "--quality", "delivery"],
             cwd=project, timeout=1800)
        return rendered if rendered.exists() and rendered.stat().st_size > 100_000 else None
    except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        print(f"HyperFrames render fallback for clip {clip_number}: {exc}", flush=True)
        return None


def _master_and_check(source: Path, output: Path, expected_duration: float) -> dict[str, Any]:
    _run([
        "ffmpeg", "-y", "-i", str(source), "-t", f"{expected_duration:.3f}",
        "-vf", "scale=1080:1920:force_original_aspect_ratio=decrease,"
               "pad=1080:1920:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,fps=60",
        "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
        "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
        "-r", "60", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(output),
    ], timeout=1800)
    if not output.exists() or output.stat().st_size < 100_000:
        raise RuntimeError("Final render is missing or too small.")
    probe = _probe(output)
    video = next((item for item in probe.get("streams", []) if item.get("codec_type") == "video"), None)
    if not video or int(video.get("width", 0)) != 1080 or int(video.get("height", 0)) != 1920:
        raise RuntimeError("Quality check failed: output is not 1080 × 1920 portrait.")
    rate = str(video.get("avg_frame_rate", "0/1")).split("/")
    fps = float(rate[0]) / max(1.0, float(rate[1])) if len(rate) == 2 else 0.0
    if not 59.0 <= fps <= 61.0:
        raise RuntimeError(f"Quality check failed: expected 60 fps, found {fps:.2f}.")
    actual_duration = float(probe.get("format", {}).get("duration", 0))
    if actual_duration < 5 or actual_duration > expected_duration + 2.5:
        raise RuntimeError("Quality check failed: rendered duration is outside the expected range.")
    return {"duration": actual_duration, "width": 1080, "height": 1920, "fps": round(fps, 2)}


def process_job(job_id: str) -> None:
    job = get_job(job_id)
    if not job:
        return
    options = job["options"]
    job_dir = WORK_DIR / job_id
    output_dir = OUTPUT_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        _set(job_id, "downloading", 3, "Connecting to the source and checking media.")
        source = _download(job["source_url"], job_dir, job_id)
        source_duration = _duration(_probe(source))
        _set(job_id, "transcribing", 30, "Listening for strong moments and speech hooks.")
        transcript: list[dict[str, Any]] = []
        try:
            transcript = _transcribe(source)
        except Exception as exc:
            print(f"Transcription unavailable; signal-based selection will be used: {exc}", flush=True)
        count = int(options.get("clip_count", 3))
        target = int(options.get("clip_duration", 30))
        media_type = str(options.get("media_type", "other"))
        windows = _choose_transcript_windows(transcript, source_duration, target, count, media_type)
        if len(windows) < count:
            for candidate in _choose_energy_windows(source, source_duration, target, count, media_type):
                if all(candidate["end"] <= chosen["start"] - 3 or candidate["start"] >= chosen["end"] + 3 for chosen in windows):
                    windows.append(candidate)
                if len(windows) >= count:
                    break
        if len(windows) < count:
            for candidate in _even_windows(source_duration, target, count):
                if all(candidate["end"] <= chosen["start"] - 3 or candidate["start"] >= chosen["end"] + 3 for chosen in windows):
                    windows.append(candidate)
                if len(windows) >= count:
                    break
        windows = sorted(windows[:count], key=lambda item: item["start"])
        if not windows:
            raise RuntimeError("No usable highlight windows were found.")
        _set(job_id, "rendering", 42, f"Selected {len(windows)} distinct moments. Building vertical clips.")
        clips: list[dict[str, Any]] = []
        hashes: set[str] = set()
        for index, window in enumerate(windows, start=1):
            start, end = float(window["start"]), float(window["end"])
            candidate = job_dir / f"candidate_{index:02d}.mp4"
            _render_candidate(source, candidate, start, end, index, transcript, bool(options.get("captions", True)))
            _set(job_id, "rendering", 48 + int(index / len(windows) * 35),
                 f"Rendering clip {index} of {len(windows)} with HyperFrames and FFmpeg mastering.")
            hyperframes_output = _try_hyperframes(candidate, job_dir, index)
            final_path = output_dir / f"clip_{index:02d}.mp4"
            qc = _master_and_check(hyperframes_output or candidate, final_path, end - start)
            digest = hashlib.sha256(final_path.read_bytes()).hexdigest()
            if digest in hashes:
                final_path.unlink(missing_ok=True)
                raise RuntimeError("Duplicate clip output detected; refusing to return repeated footage.")
            hashes.add(digest)
            clips.append({
                "title": f"Highlight {index:02d}", "duration_seconds": qc["duration"],
                "start_seconds": round(start, 2), "width": qc["width"], "height": qc["height"],
                "fps": qc["fps"],
                "render_engine": "HyperFrames + FFmpeg" if hyperframes_output else "FFmpeg fallback",
                "url": f"/media/{job_id}/{final_path.name}",
            })
        shutil.rmtree(job_dir, ignore_errors=True)
        _set(job_id, "completed", 100, f"{len(clips)} clips passed final media checks.", clips=clips)
    except Exception as exc:
        print(f"MYCLIP job {job_id} failed: {exc}", flush=True)
        _set(job_id, "failed", 100, "The render failed. MYCLIP recovery will retry this job when an attempt remains.", error=str(exc))
        shutil.rmtree(job_dir, ignore_errors=True)
        # Let RQ record the failed attempt; the recovery monitor will requeue it with a new attempt ID.
        raise
