# MYCLIP

**Paste a link. Get ready-to-publish vertical clips.**

## Download MYCLIP for Android

<a href="https://github.com/artclass11/MYCLIP/releases/latest/download/MYCLIP.apk">Download the latest Android APK</a>

[View all APK releases](https://github.com/artclass11/MYCLIP/releases) · [Open the MYCLIP homepage](https://artclass11.github.io/MYCLIP/)

The Android workflow validates the APK archive, package ID and signing certificate before publishing the download. Each build includes a SHA-256 checksum. The first APK release is created automatically after the updated Android workflow completes successfully.

**Important:** MYCLIP is a mobile client backed by a separate self-hosted rendering server. Set the GitHub Actions secret `EXPO_PUBLIC_API_URL` to your reachable HTTPS API endpoint before building for a physical device. If it is not set, the APK uses the Android-emulator-only default `http://10.0.2.2:8000`. GitHub Pages hosts only this website; it does not run video rendering.

**Direct APK distribution note:** CI verifies the APK signature, but a dedicated persistent release keystore is still required for reliable in-place upgrades and Play Store distribution. Until that is configured, Android may require uninstalling an earlier build before installing a newly signed build.

## Website

The minimal download homepage lives in `docs/index.html`. To publish it, open **Repository Settings → Pages** and set **Build and deployment → Source** to **GitHub Actions** once. The `Deploy MYCLIP website` workflow publishes updates to:

https://artclass11.github.io/MYCLIP/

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
| CI | GitHub Actions | Android APK, iOS Simulator and quality CI |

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

The `Android APK` GitHub Actions workflow builds a release APK on pushes to `main` and on manual runs. It validates the APK archive, signature and package ID, uploads a 30-day Actions artifact, then publishes `MYCLIP.apk` and its SHA-256 checksum to a permanent GitHub Release.

- [Download latest APK](https://github.com/artclass11/MYCLIP/releases/latest/download/MYCLIP.apk)
- [Browse previous builds](https://github.com/artclass11/MYCLIP/releases)
- [Open Android build workflow](https://github.com/artclass11/MYCLIP/actions/workflows/android-apk.yml)

Set the repository Actions secret `EXPO_PUBLIC_API_URL` to a reachable HTTPS API URL before building for a real device. Without it, the generated app targets the Android emulator host and will not connect from a physical phone.

The workflow derives Android `versionCode` from the unique GitHub Actions run number. Direct APK builds are for testing and direct install; production/Play Store distribution and seamless upgrades require a dedicated, persistent Android signing keystore.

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
backend/app/pipeline.py          yt-dlp → transcript/highlights → HyperFrames → FFmpeg/QC
backend/app/recovery.py          stale-job detection and bounded queue retries
backend/app/supervisor.py        supervised RQ worker with restart backoff
backend/app/api_supervisor.py    API liveness probe and process recovery
backend/tests/                  migration and retry-safety tests
backend/Dockerfile              API + worker image
backend/docker-compose.yml      API, Redis and worker services
.github/workflows/              Android APK, iOS Simulator, Pages and quality CI
docs/index.html                 Minimal product homepage and APK download
```

## License

The MYCLIP application code is provided under the MIT License. Third-party tools retain their own licenses and terms: review yt-dlp, FFmpeg, Faster-Whisper and HyperFrames notices before redistribution.
