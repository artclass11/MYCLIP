# MYCLIP

**Paste a link. Get ready-to-publish vertical clips.**

MYCLIP is a minimal, black-theme mobile clip maker for podcasts, sports highlights, music performances and other long-form videos. The app is built with Expo / React Native for Android and iOS. Media processing runs in a separate self-hosted API so large downloads and renders do not run inside the phone.

## Product flow

1. Paste a public source link that you own or have permission to edit and publish.
2. Pick a content type, clip count and target length.
3. MYCLIP downloads the source with `yt-dlp`, transcribes speech locally with Faster-Whisper, and finds candidate moments using transcript hooks plus audio-energy / scene-change signals.
4. FFmpeg creates vertical 1080 × 1920, 60 fps MP4 clips, burns readable captions when speech is available, normalizes audio and checks the output.
5. HyperFrames is used to import/render each edited clip as an editable HTML-to-video project. If its renderer is unavailable, the worker records an explicit FFmpeg fallback rather than losing the job.
6. The app shows job progress and links to the finished clips.

## Stack (free/open-source components)

| Layer | Technology | Purpose |
|---|---|---|
| Mobile app | Expo SDK 58 / React Native | Shared Android and iOS interface |
| Source fetching | yt-dlp + yt-dlp-ejs + Deno | Supported public source URLs, including current YouTube JS extraction |
| Speech understanding | Faster-Whisper | Local transcription; no paid transcription API |
| Highlight detection | Python + NumPy | Hook phrases, speech density, audio energy and scene changes |
| Video finishing | FFmpeg / FFprobe | Cutting, 9:16 layout, captions, audio mastering and QC |
| Motion/render pipeline | HyperFrames CLI | HTML/CSS-to-MP4 render stage |
| API / queue | FastAPI, Redis, RQ | Job creation, progress and worker queue |
| CI | GitHub Actions | Android APK and iOS Simulator build artifacts |

The app does not download or bypass DRM, paywalls, private access controls or platform restrictions. Only process content you own or are licensed to reuse, and check the source platform's terms before downloading or reposting. Music rights and sports-broadcast rights remain with their respective owners.

## Quick start

### 1. Start the processing server

Requirements: Docker Engine and Docker Compose.

```bash
cp backend/.env.example backend/.env
docker compose -f backend/docker-compose.yml up --build
```

The API is available at `http://localhost:8000`. Check `http://localhost:8000/health`.

The first transcription may take longer because Faster-Whisper downloads its selected model. Set `WHISPER_MODEL=tiny` for a faster first run, or `base` / `small` for stronger transcription when the host has enough memory.

### 2. Run the mobile app

Requirements: Node.js 22.19+ and npm.

```bash
cp .env.example .env
# Set EXPO_PUBLIC_API_URL to the reachable URL of your API.
npm install
npx expo start
```

For the Android emulator, `http://10.0.2.2:8000` reaches the host machine. For a physical Android or iPhone, set `EXPO_PUBLIC_API_URL` to the server's LAN or HTTPS URL (for example `http://192.168.1.20:8000` while testing on the same Wi-Fi). A hosted deployment should use HTTPS.

### 3. Build Android APK

The `Android APK` GitHub Actions workflow builds a release APK on pushes to `main` and on manual runs. Download the `myclip-release-apk` artifact from the workflow run.

Set the repository Actions secret `EXPO_PUBLIC_API_URL` to your deployed API URL before building for a real device. Without it, the development default points to the Android emulator host.

You can also build locally:

```bash
npx expo prebuild --platform android
cd android
./gradlew assembleRelease
```

APK: `android/app/build/outputs/apk/release/app-release.apk`.

### 4. Build for iOS

The `iOS Simulator` workflow builds a simulator app artifact on a GitHub-hosted macOS runner. It is useful for testing the UI in the simulator; it is **not** a device-installable IPA.

A signed iPhone IPA / App Store build requires Apple signing credentials and an Apple Developer team. Configure those credentials through your approved signing workflow (or EAS Build) before distributing to real iPhones. No signing credentials are stored in this repository.

## Configuration

### Mobile

| Variable | Default | Description |
|---|---|---|
| `EXPO_PUBLIC_API_URL` | `http://10.0.2.2:8000` | Publicly reachable MYCLIP API base URL |

### Backend

See [backend/.env.example](backend/.env.example).

| Variable | Default | Description |
|---|---|---|
| `REDIS_URL` | `redis://redis:6379/0` | RQ queue connection |
| `DATABASE_PATH` | `/data/myclip.sqlite3` | SQLite job metadata |
| `OUTPUT_DIR` | `/outputs` | Finished clips |
| `WHISPER_MODEL` | `tiny` | Faster-Whisper model |
| `ENABLE_HYPERFRAMES` | `true` | Try HyperFrames CLI before final mastering |
| `MAX_SOURCE_BYTES` | `2147483648` | Maximum source file size (2 GiB) |

**Deployment note:** the included Docker Compose setup is a single-user/self-hosted starter. Before exposing it publicly, put it behind HTTPS and add user authentication, per-user storage, request quotas, retention controls and platform-specific policy checks. Do not expose an unauthenticated render API to the public internet.

## Self-healing and service recovery

The Docker Compose stack now runs three independently restartable services around Redis: an API, an RQ worker supervisor, and a recovery monitor.

- **API and worker supervision:** separate supervisors restart Uvicorn or the RQ worker if the child exits; the API supervisor also restarts Uvicorn after three failed local liveness probes. Both use capped exponential backoff, and Docker restarts their supervisor containers if the supervisor itself exits.
- **Queue recovery:** the monitor checks stale queue/database state, detects RQ jobs that have failed or lost their worker, and requeues interrupted work using a new attempt ID. SQLite claims each retry in a transaction, preventing duplicate retries from concurrent monitor passes.
- **Bounded retries:** each job gets at most three total attempts by default. Exhausted jobs remain visibly failed; MYCLIP does not mark a failed render as completed.
- **Health visibility:** `/health` reports Redis, FFmpeg, FFprobe, yt-dlp, Deno, live queue workers, queue depth, failed jobs, supervisor/monitor heartbeats and free disk space.
- **Capacity protection:** new jobs are rejected when free disk space is below `MIN_FREE_DISK_BYTES`. Redis persists its queue with AOF, and SQLite is mounted on the shared `backend/data` volume.
- **Safe degradation:** HyperFrames remains optional for rendering. If it fails, the pipeline logs the failure and uses the verified FFmpeg fallback. A failed download, failed FFmpeg render or failed final media check is not silently converted into success.

Tune `MAX_JOB_ATTEMPTS`, `STALE_ACTIVE_SECONDS`, `STALE_QUEUED_SECONDS`, `RECOVERY_INTERVAL_SECONDS` and `MIN_FREE_DISK_BYTES` in `backend/.env`. After updating the repo, rebuild the containers with `docker compose -f backend/docker-compose.yml up -d --build`. Self-healing requires the API, worker and recovery services to remain deployed; GitHub Actions alone is not a 24/7 media server.

## Quality gates

A job is marked complete only after every produced file passes FFprobe checks for MP4 readability, 1080 × 1920 portrait dimensions, 60 fps, expected duration and non-zero file size. Identical output hashes are rejected. Failed HyperFrames renders are logged and use the documented FFmpeg fallback; failed downloads, invalid media and failed final QC mark the job as failed.

## Repository layout

```
App.tsx                         Expo mobile interface
app.json                        Android / iOS identifiers and app config
eas.json                        Optional EAS build profiles
backend/app/main.py             FastAPI job API
backend/app/db.py               SQLite job state
backend/app/pipeline.py         yt-dlp → transcript/highlights → HyperFrames → FFmpeg/QC
backend/app/recovery.py         stale-job detection and bounded queue retries
backend/app/supervisor.py       supervised RQ worker with restart backoff
backend/app/api_supervisor.py   API liveness probe and process recovery
backend/tests/                  migration and retry-safety tests
backend/Dockerfile              API + worker image
backend/docker-compose.yml      API, Redis and worker services
.github/workflows/              Android APK, iOS Simulator and quality CI
```

## License

The MYCLIP application code is provided under the MIT License. Third-party tools retain their own licenses and terms: review yt-dlp, FFmpeg, Faster-Whisper and HyperFrames notices before redistribution.
