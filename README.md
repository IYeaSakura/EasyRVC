<div align="center">

<img src="docs/logo.png" width="96" alt="EasyRVC">

# EasyRVC

**A local RVC voice workbench** — voice conversion, vocal separation, song fetching and TTS,
plus an optional public API and a lightweight public relay.

[![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110%2B-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![PyTorch](https://img.shields.io/badge/PyTorch-2.7%2B-EE4C2C?logo=pytorch&logoColor=white)](https://pytorch.org/)
[![License](https://img.shields.io/badge/License-MIT-3DA639)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20Linux-4B5563)](#install)
[![No build step](https://img.shields.io/badge/WebUI-zero%20build-8A2BE2)](web/)

English · [简体中文](README_zh.md)

[GitHub](https://github.com/IYeaSakura/EasyRVC) · [Gitee mirror](https://gitee.com/IYeaSakura/ez-rvc) · [Author](https://sakurain.net)

</div>

![EasyRVC light UI](docs/ui.png)

Dark theme is one click away, and the choice is remembered per browser:

![EasyRVC dark UI](docs/ui-dark.png)

## Contents

- [Features](#features)
- [Two ways to expose it](#two-ways-to-expose-it)
- [Install](#install)
- [Start](#start)
- [Models](#models)
- [Import your own model](#import-your-own-model)
- [Using the WebUI](#using-the-webui)
- [Option A: public EasyRVC](#option-a-public-easyrvc)
- [Option B: local node + public relay](#option-b-local-node--public-relay)
- [Compute-node mode](#compute-node-mode)
- [HTTP API](#http-api)
- [Logs and research data](#logs-and-research-data)
- [Configuration](#configuration)
- [Security checklist](#security-checklist)
- [FAQ](#faq)
- [Tests](#tests)
- [Project layout](#project-layout)
- [Models and licensing](#models-and-licensing)

## Features

| Mode | Input | What happens |
|---|---|---|
| **Voice conversion · dry vocal** | clean vocal | RVC → WAV |
| **Voice conversion · song** | song with background music | Demucs split → per-segment RVC → mix back with the instrumental |
| **Vocal separation** | any song | vocals WAV + instrumental WAV, no RVC model loaded |
| **Get song** | title / artist / URL | search Bilibili, NetEase Cloud, QQ Music, Kugou → ffmpeg extract 44.1 kHz stereo WAV |
| **TTS** | text | Edge TTS / Windows SAPI → RVC timbre conversion |

Also:

- GPU / CPU switch, with F0 on a separate device;
- long audio is split into **60 s segments and merged** by default, segment files optional;
- per-model recommended parameters, remembered per model once you tweak them;
- A/B preview, WAV/MP3 download, per-segment download;
- duration, RTF, F0/inference breakdown, peak VRAM and structured logs per job;
- one click from a fetched song to a cover conversion — no re-upload;
- automatic source fallback when a stream fails (e.g. a VIP track on NetEase → the same song on Bilibili);
- per-source login cookies, editable in the WebUI, for member-only tracks;
- light / dark theme;
- optional login + API keys for public deployments;
- optional public relay so a home GPU box never opens an inbound port.

> **Realtime voice conversion is back.** It now uses a windowed streaming pipeline
> (large left context + only the middle chunk emitted + SOLA seam alignment), not the old
> “raw 400 ms block through the offline pipeline” path that produced noise. See
> [Learning](web/learning.html#realtime) for the algorithm and latency model.

## Two ways to expose it

```text
Option A — deploy EasyRVC itself on the public host

  API client / browser
          │ HTTPS + login / API key
          ▼
  public EasyRVC (the GPU machine)
  login page + /api + models + audio devices


Option B — local compute node behind a public relay (recommended)

  API client
      │ HTTPS + relay API key
      ▼
  public relay (tiny, no models)
      ▲
      │ the local agent long-polls outbound over HTTPS
      │
  local EasyRVC (GPU machine, 127.0.0.1)

  no inbound port on the local side.
```

| | A · public EasyRVC | B · local + relay |
|---|---|---|
| GPU / models live on | the public host | your own machine |
| Public surface | the whole app | a small relay |
| Inbound port on the GPU box | required | not required |
| Auth | built-in login + API keys | relay API keys |
| Good for | a cloud GPU box | a home or office GPU |

---

## Install

### Requirements

- Python 3.12
- PyTorch 2.7 – 2.11
- Windows 10/11 or Linux
- a GPU is optional — CPU works, just slower

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .\.venv\Scripts\Activate.ps1

# pick the CUDA build that matches your driver; cu128 as an example
pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu128

pip install -r requirements.txt
```

If you already have a working PyTorch environment:

```bash
python -m venv --system-site-packages .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Sanity check:

```bash
python -c "import torch; print(torch.__version__, torch.cuda.is_available(), torch.cuda.get_device_name(0))"
```

## Start

```bash
python main.py
```

That serves the WebUI **and** the `/api` routes from one process on <http://127.0.0.1:7860>.

| Flag | Purpose |
|---|---|
| `--host 0.0.0.0` | listen on all interfaces |
| `--port 8000` | change the port |
| `--no-open` | do not open a browser (servers, remote shells) |
| `--reload` | restart when `app/`, `web/` or `relay/` changes (development) |
| `--public --password <secret>` | public mode: login page + API keys |
| `--data-dir <path>` | put SQLite, jobs and logs somewhere else |

`scripts/run.ps1` and `scripts/run.bat` still exist, but they only locate an interpreter and
call `main.py` — all start-up logic lives in one place.

## Models

```bash
# base assets + Feiyu + Demucs
python scripts/download_models.py --all
python scripts/download_models.py --check

# 7 anime female voices at 48 kHz (optional)
python scripts/download_anime_models.py --all

# 40 kHz models that ship their own presets (optional)
python scripts/download_extra_models.py --all
```

Weights are never committed to git. Once downloaded they show up under `models/` and in the
**voice model** dropdown after a refresh.

## Import your own model

Open **About → Model import**:

| Field | Notes |
|---|---|
| Model ID | 2–32 chars, lowercase letters, digits, `-`, `_`, e.g. `my-voice` |
| Display name | what the conversion and TTS dropdowns show |
| RVC weights `.pth` | required; v1 and v2 both work, sample rate is read on import |
| Index `.index` | optional, FAISS 256/768 dims |
| Description / license | shown locally, kept for your own records |

Files land in:

```text
models/imported/<model-id>/model.pth
models/imported/<model-id>/model.index
models/imported/<model-id>/model.json
```

Defaults are `index 0.30 / protect 0.33 / RMS 1.00`, adjustable and remembered per model.

Same thing over HTTP:

```http
POST /api/models/import
Content-Type: multipart/form-data

pth=@model.pth
index=@model.index        # optional
model_id=my-voice
name=My voice
description=local import
license=personal non-commercial
```

In public mode this endpoint requires the `admin` scope.

## Using the WebUI

### Voice conversion

1. Pick a model, GPU/CPU and the F0 device;
2. **Dry vocal** for acapella, **Song · keep instrumental** for a full track;
3. long audio defaults to **60 s segments / merge into one file**;
4. parameters start from the model's `recommended` values and are remembered per model;
5. start it, then watch the structured log and preview the result in place.

### Realtime voice conversion

Pick a microphone and an ear-back output, choose a model and a latency preset, then press
**开始变声**. Wear headphones: the output is live and speaker feedback will howl instantly.
The streaming path keeps 0.6–1.6 s of past audio as context, emits only a 200–384 ms middle
chunk, aligns seams with SOLA, and drops stale chunks instead of growing the queue.
The default preset is tuned for stability: 320 ms chunks, 160 ms look-ahead, 48 ms
cross-fade and a 0.02 offset penalty. The microphone chain uses a stateful high-pass
instead of the offline zero-phase filter (no transient at block edges), plus
broadcast-style loudness control, F0 range clamping with octave protection and
time-smoothed FAISS retrieval. The monitor path adds an optional chain
(70 Hz high-pass, glue compressor, sibilance softening, tanh ceiling), the gate
tracks the noise floor and opens relative to it, and per-frame protection keeps
breath and whisper frames from being fully re-timbreed. FCPE is available as an
optional pitch backend once `torchfcpe` and its weights are installed. The status
panel reports the noise floor, the gate threshold and the SOLA seam correlation.
None of these enhancements is hard-wired: the beginner profile uses the full
recommended set, the expert profile can switch every item off for A/B
comparison, and the single source of truth for the recommendation is
`GET /api/realtime/recommended`.
A silence gate keeps room noise out of the model. The device picker collapses Windows
API duplicates (WASAPI / MME / DirectSound / WDM-KS) into one physical device per name.
The microphone and ear-back device do not need a shared sample rate: a single duplex
stream is used when both ends agree (and share a host API); otherwise the session opens
two streams and resamples the monitor path to the output rate. Status shows both rates,
input/output level, inference
time, queue depth, underruns and SOLA offset in real time.

Windows exposes every headset through WASAPI / MME / DirectSound / WDM-KS, and the raw
WDM-KS interface often fails with `PaErrorCode -9999`. The session then retries the same
hardware through the remaining interfaces (WASAPI → MME → DirectSound → WDM-KS), then
falls back to the system default devices (flagged in the status panel), and finally
reports which combination failed, so you can pick another device or release the
program that is holding the microphone.

For others to hear the result, route the ear-back device into a virtual microphone
(VB-Cable / VoiceMeeter). Set `EASYRVC_ENABLE_REALTIME=0` to remove the tab and `404` all
`/api/realtime/*` endpoints on deployments without audio hardware.

### Vocal separation

![Vocal separation](docs/separation.png)

Drop a song, pick GPU/CPU, and download **vocals WAV** and **instrumental WAV** when it finishes.
No RVC model is loaded — this only runs Demucs.

### Get song

![Get song](docs/get-song.png)

1. Open **Get song**;
2. type a title / artist, or paste a link, then press Enter;
3. tick the sources you want (Bilibili / NetEase / QQ Music / Kugou / any link);
4. optionally set **clip start** and **clip length** in seconds (`0` = from the start / whole track);
5. click a result — the node downloads it and extracts audio with ffmpeg;
6. preview, download WAV/MP3, or hit **Use for cover** to queue a conversion.

Notes:

- fetching runs on the **compute node**; in relay mode the relay only forwards the task to the agent;
- results are ranked by title similarity — covers, instrumentals, sheet-music videos and
  "AI restored" uploads are pushed down;
- a failed stream falls back to the next source (up to 4 candidates), all recorded in the job log;
- output is always 44.1 kHz stereo WAV (what RVC wants) plus an MP3;
- NetEase / QQ VIP tracks may not expose a direct URL — the fetch retries on Bilibili;
- get-song jobs never show up in the record page stats or CSV, only in **Get song → recent**.

#### Login credentials (member-only tracks)

**Login credentials** next to the search bar jumps to **Settings → song sources**, where a plain
form lets you give each platform its own cookie:

| Source | What it fixes |
|---|---|
| Bilibili | 412 risk-control, login-only high bitrate streams |
| QQ Music | VIP / digital-album tracks without a direct URL |
| NetEase | member bitrate; stale `MUSIC_U` degrades normal tracks too |
| Kugou | some member-only tracks |
| Fetch proxy | route the whole fetch pipeline through a proxy |

Two ways to provide it — either is fine:

- paste the `k=v; k2=v2` string copied from the browser devtools;
- give the path to a `cookies.txt` exported by a browser extension.

Every row has a **test** button: it asks the platform itself (Bilibili
`/x/web-interface/nav`, NetEase `/api/nuser/account/get`; QQ and Kugou get one real search plus a
cookie-field check) and answers in a second or two with *logged in / cookie expired / missing
qm_keyst / proxy unreachable*. **A test never saves** — verify first, then hit save. **Test all**
runs the whole list one by one.

Credentials are stored in `data/song_credentials.json`, local only, never uploaded. Saving takes
effect immediately — no restart. Each row can be cleared individually, or wipe everything to fall
back to environment variables.

The same knobs exist as environment variables for containers / headless setups:
`EASYRVC_BILI_COOKIES`, `EASYRVC_QQ_COOKIES`, `EASYRVC_NETEASE_COOKIES`,
`EASYRVC_KUGOU_COOKIES`, `EASYRVC_SONG_PROXY`. **Values saved in the WebUI win.**

### TTS

![TTS](docs/tts.png)

Edge TTS needs network access, Windows SAPI is fully offline. The generated speech is then
converted with the selected RVC model.

### Records and history

The record page lists every finished job. Clicking one opens a detail dialog that starts with a
**preview block**: the original input and the converted output side by side, each with its own
player, plus the WAV / MP3 buttons there — so you can listen before scrolling into the metrics
(duration, RTF, F0/inference breakdown, peak VRAM, parameters and the full structured log).

Rows have a checkbox and a per-row delete action, so cleaning up is either **select → delete** or
**clean up now** with the retention limits from **Settings → Storage**. Deleting removes the record,
the job folder and the loose files; jobs that are still queued or running are skipped rather than
silently killed.

### Theme

The sun / moon button in the top bar switches light and dark. It follows the system on first
visit and remembers your choice afterwards.

### Settings and interface level

![Settings](docs/settings.png)

Everything configurable now lives in **Settings**, with a section nav on the left:

| Section | What is in it |
|---|---|
| Start | Interface level, live overview (models / device / separation / sources), three-step guide |
| Voice models | Scan results for `models/`, import `.pth` + optional `.index`, **recommended components** downloader |
| Song sources | Per-platform status plus the cookie / proxy form with per-row **test** |
| Relay | Relay URL, agent token, start / stop / test |
| Runtime | GPU, CUDA, PyTorch, FAISS, API keys |
| Storage | Retention by days / size, current usage, clean up now |
| Tools | FFmpeg / yt-dlp: custom path, test button, one-click install |
| API & debug | Endpoint list and debug log (expert level only) |
| About | Version, repository links, model licensing |

The **新手 / 专业** switch in the top bar controls how much of the UI you see:

- **新手 (beginner)** — the conversion page keeps only pitch and index rate; everything else stays
  at the model's recommended values. F0 method, segmentation, protect and RMS mix are folded away,
  and the API/debug section is hidden from Settings.
- **专业 (expert)** — every parameter is visible and the advanced block is expanded by default.

The level and the last settings section you visited are remembered in `localStorage`, so a refresh
keeps you where you were.

### Recommended components

![Recommended components](docs/settings.png)

**Settings → Voice models → recommended components** lists the five files this project actually
uses, with size and install state:

| Id | What it is | Size |
|---|---|---|
| `pth` | FeiyuVoice RVC v2 weights | 52.6 MB |
| `index` | FeiyuVoice retrieval index | 30.5 MB |
| `contentvec` | ContentVec encoder (voice conversion without it is impossible) | 180.4 MB |
| `rmvpe` | RMVPE pitch estimator (best F0 method) | 172.8 MB |
| `separator` | Demucs `htdemucs` weights for vocal separation | 80.2 MB |

One **download all missing** button starts a single background thread: files resume from where
they stopped, mirrors are tried in order (`hf-mirror.com` first, then ModelScope; set
`EASYRVC_HF_ENDPOINT=https://huggingface.co` to go direct), and each SHA-256 is checked before a
file counts as installed. Progress, speed and the current mirror are polled from
`GET /api/models/assets` while the WebUI is open; closing the tab does not stop the download, and
the same manifest backs `python scripts/download_models.py`.

### Storage and cleanup

**Settings → Storage** keeps the history folder from growing without bound:

- **max age** (default **7 days**) and **max size** (default **1 GB**); whichever limit is hit
  first triggers cleanup, oldest records first;
- `0` disables one of the two limits;
- a sweep runs every 10 minutes in the background and right after each job, and **clean up now**
  forces one;
- running or queued jobs are never touched, only finished records and their folders.

### External tools

FFmpeg and yt-dlp are not hardcoded paths any more. **Settings → External tools** shows, per
dependency, whether it was found, which version, and where it came from, and lets you either paste a
path or press **install**:

| Tool | Used by | Auto-install |
|---|---|---|
| FFmpeg | audio decoding fallback, get-song extraction + MP3, Demucs | Windows/macOS: zip from gyan.dev; Linux: static tar.xz from johnvansickle |
| yt-dlp | Bilibili and any-link sources | `pip install -U yt-dlp` in the running environment |

Resolution order, first one that actually runs (`-version` exits 0) wins:

1. the path you saved in the WebUI (`data/tools.json`);
2. `EASYRVC_FFMPEG` (or the equivalent env var) for containers;
3. `data/tools/bin/` — where the auto-install puts `ffmpeg` + `ffprobe`;
4. `./bin/` next to the project;
5. `PATH`;
6. known locations: WinGet / Chocolatey / Scoop / `C://ffmpeg//bin`, the Bilibili client's bundled
   ffmpeg, `/usr/bin`, `/usr/local/bin`, `/opt/homebrew/bin`.

**Test** probes a path before you save it, so a wrong entry never breaks a running job. Installation
runs in a background thread with resume + progress, only touches `data/tools/bin`, and the directory
is prepended to `PATH` at start-up so Demucs and yt-dlp subprocesses find it too.

---

## Option A: public EasyRVC

For a cloud GPU box where API clients call EasyRVC directly.

### 1. Start in public mode

```bash
EASYRVC_PUBLIC=1 EASYRVC_ADMIN_PASSWORD='a-long-random-password' python main.py
```

- with `EASYRVC_PUBLIC=1` and no admin password the service refuses to start;
- `EASYRVC_COOKIE_SECURE=auto` (the default) enables Secure cookies behind HTTPS;
- keep it bound to `127.0.0.1` and let Caddy/Nginx terminate TLS.

### 2. Login and API keys

Opening the page shows a login screen. After logging in: **About → API keys → create**.

A key is shown once, in the form `ezrvc_xxxxxxxxx`. Or from the CLI:

```bash
python scripts/create_api_key.py --name my-script --scopes read,convert
```

| Scope | Allows |
|---|---|
| `read` | status, models, jobs, history, downloads |
| `convert` | conversion, TTS, separation, cancel |
| `admin` | key management; implies everything |

### 3. Authenticate

```http
Authorization: Bearer ezrvc_xxxxxxxxx
```

or:

```http
X-API-Key: ezrvc_xxxxxxxxx
```

Browsers use an HttpOnly session cookie; scripts should use an API key.

### 4. Examples

```bash
export EASYRVC_KEY="ezrvc_xxx"

curl -H "Authorization: Bearer $EASYRVC_KEY" https://voice.example.com/api/system

curl -H "Authorization: Bearer $EASYRVC_KEY" \
  -F "file=@song.mp3" -F "model_id=feiyu" -F "device=gpu" -F "keep_accompaniment=true" \
  https://voice.example.com/api/convert

curl -H "Authorization: Bearer $EASYRVC_KEY" https://voice.example.com/api/jobs/JOB_ID
curl -H "Authorization: Bearer $EASYRVC_KEY" -o result.wav https://voice.example.com/api/jobs/JOB_ID/audio
```

### 5. Reverse proxy

```caddyfile
voice.example.com {
    reverse_proxy 127.0.0.1:7860
}
```

```nginx
server {
    listen 443 ssl http2;
    server_name voice.example.com;
    client_max_body_size 100m;

    location / {
        proxy_pass http://127.0.0.1:7860;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Real-IP $remote_addr;
    }
}
```

If your proxy does not send `X-Forwarded-Proto`, set `EASYRVC_COOKIE_SECURE=1` explicitly.

## Option B: local node + public relay

The recommended personal setup: only a small relay is exposed, the GPU and models stay home.

```bash
# relay host
git clone https://github.com/IYeaSakura/EasyRVC.git && cd EasyRVC
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements-relay.txt

python scripts/relay_keys.py          # prints RELAY_API_KEYS / RELAY_AGENT_TOKEN

RELAY_API_KEYS=relay_xxx RELAY_AGENT_TOKEN=agent_xxx \
RELAY_PUBLIC_URL=https://relay.example.com \
python -m uvicorn relay.server:app --host 0.0.0.0 --port 8080
```

Docker instead of Python:

```bash
cp docker-compose.relay.yml docker-compose.yml   # then edit the two keys
docker compose up -d --build
```

Relay data lives in `RELAY_DATA`:

```text
data/relay/relay.db
data/relay/jobs/<job-id>/input.*
data/relay/jobs/<job-id>/output.wav
data/relay/jobs/<job-id>/output.mp3
data/relay/jobs/<job-id>/stem-*.wav
```

systemd unit (`/etc/systemd/system/easyrvc-relay.service`):

```ini
[Unit]
Description=EasyRVC Relay
After=network.target

[Service]
User=easyrvc
WorkingDirectory=/opt/EasyRVC
Environment=RELAY_API_KEYS=relay_xxx
Environment=RELAY_AGENT_TOKEN=agent_xxx
Environment=RELAY_PUBLIC_URL=https://relay.example.com
Environment=RELAY_DATA=/opt/EasyRVC/data/relay
ExecStart=/opt/EasyRVC/.venv/bin/python -m uvicorn relay.server:app --host 127.0.0.1 --port 8080
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```

Only `443` is opened publicly; `8080` stays on localhost or the private network.

### Connect the local node

Install EasyRVC as usual, then either

```bash
RELAY_URL=https://relay.example.com RELAY_AGENT_TOKEN=agent_xxx \
EASYRVC_URL=http://127.0.0.1:7860 python -m relay.agent
```

or, more comfortably, fill in **About → Relay node** in the WebUI:

| Field | Example | Notes |
|---|---|---|
| Relay URL | `https://relay.example.com` | host or IP:port, no `/api` |
| Agent token | `agent_xxx` | the relay's `RELAY_AGENT_TOKEN` |
| Agent ID | `local-gpu` | unique per compute node |
| Display name | `local 3060` | shown in relay status |
| Local EasyRVC URL | `http://127.0.0.1:7860` | “use current page” fills it in |
| Local API key | `ezrvc_xxx` | only when the local app is also public |
| Auto-start agent | checkbox | the agent comes back on next launch |
| Compute-node mode | checkbox | locks manual use, shows only node status |

Buttons: **Save** (writes `data/relay_node.json`), **Test connection** (health check + one
registration, reports latency and model count), **Start / Stop** (controls the agent
subprocess). The agent is a child process of EasyRVC and only makes outbound HTTPS calls.

### Relay protocol

Agent → relay:

```text
POST /agent/register
GET  /agent/poll?wait=20
GET  /agent/jobs/{id}/input
POST /agent/jobs/{id}/heartbeat
POST /agent/jobs/{id}/progress
POST /agent/jobs/{id}/result      # JSON answers, used by song_search
POST /agent/jobs/{id}/complete
POST /agent/jobs/{id}/fail
```

```http
X-Agent-Token: agent_xxx
X-Agent-Id: local-gpu
```

Client → relay:

```text
POST /api/convert
POST /api/separate
POST /api/tts
POST /api/jobs/{id}/convert
GET  /api/jobs/{id}
GET  /api/jobs/{id}/audio
GET  /api/jobs/{id}/segments/{index}/audio
GET  /api/jobs/{id}/stems/{name}
POST /api/jobs/{id}/cancel
GET  /api/songs/sources
POST /api/songs/search
GET  /api/songs/search/{id}
POST /api/songs/fetch
GET  /api/songs/history
GET  /api/system
GET  /api/system/songs
GET  /api/models
GET  /api/history
GET  /api/stats
```

```http
Authorization: Bearer relay_xxx
```

Get-song over the relay uses the same queue as conversions, with two job kinds:

| Kind | Runs on | Result channel |
|---|---|---|
| `song_search` | the compute node queries the platforms | `POST /agent/jobs/{id}/result` (JSON) |
| `song_fetch` | the compute node downloads + runs ffmpeg | `POST /agent/jobs/{id}/complete` (files) |

A public request cannot hang forever, so search is two-phase: `POST /api/songs/search` waits at most
`RELAY_SEARCH_WAIT_S` (15 s) for an agent, otherwise it returns `{"search":{"id":"…","status":"pending"}}`
and the client polls `GET /api/songs/search/{id}`. Search answers are transient and purged after
`RELAY_SEARCH_TTL_S` (1800 s). `song_*` jobs are excluded from `/api/history`, `/api/stats` and the CSV.

### Disconnects and cancellation

- the agent sends a heartbeat every **20 s**, including while downloading input, running inference and uploading;
- after `RELAY_AGENT_STALE_S` (default **120 s**) without a heartbeat, `claimed` and `running` jobs go back to `queued`;
- once a job is reassigned, the old agent's progress/complete calls get HTTP 409 and its local job is cancelled;
- after a client cancels, the agent's completion is rejected the same way;
- `POST /agent/jobs/{id}/complete` is capped by `RELAY_MAX_RESULT_MB`; over the cap returns 413 and deletes the partial file;
- migrating a relay means copying `RELAY_DATA`.

## Compute-node mode

![Compute node](docs/node.png)

Tick **compute-node mode** in the settings page and the WebUI becomes a dedicated node panel:

- conversion, TTS, separation and history are hidden;
- it shows relay connectivity, agent heartbeat, queue, the current remote job with progress, logs and recent jobs;
- recent jobs can be previewed and downloaded;
- manual calls to conversion/TTS/separation/model-import are rejected with HTTP 423 — only the
  built-in agent, carrying an internal token, may run them;
- “leave node mode” restores the normal UI.

Handy when the machine is handed over to remote scheduling and you do not want accidents.

## HTTP API

### Conversion

```http
POST /api/convert
Content-Type: multipart/form-data

file=@input.mp3
device=gpu|cpu
f0_device=cpu|gpu
pitch=0
index_rate=0.3
protect=0.33
rms_mix=1.0
f0_method=rmvpe|yin
keep_accompaniment=true|false
segment_seconds=0|30|60|90|120
segment_action=merge|separate
vocal_gain_db=0
accompaniment_gain_db=0
model_id=feiyu
```

Default is **60 s / merge**. `merge` writes one file; `separate` also writes per-segment files
(`metrics.segment_files`, `GET /api/jobs/{id}/segments/{index}/audio`).

### Vocal separation

```http
POST /api/separate
Content-Type: multipart/form-data

file=@song.mp3
device=gpu|cpu
```

Then `job.stems` exposes `/api/jobs/{id}/stems/vocals` and `/api/jobs/{id}/stems/accompaniment`.

### TTS

```http
POST /api/tts
Content-Type: multipart/form-data

text=hello
device=gpu
f0_device=cpu
pitch=0
tts_engine=auto|edge|sapi
voice=zh-CN-XiaoxiaoNeural
model_id=feiyu
```

### Relay settings

```text
GET  /api/relay/status
GET  /api/relay/config
PUT  /api/relay/config
POST /api/relay/start
POST /api/relay/stop
POST /api/relay/test
```

In public mode `GET` needs `read`; changing, starting and testing need `admin`.

### Models

```text
GET  /api/models
POST /api/models/import
GET  /api/models/assets
POST /api/models/assets/download
POST /api/models/assets/cancel
```

`GET /api/models/assets` returns the recommended-component manifest with `installed` flags and live
download progress; `POST /api/models/assets/download` takes `{"ids":["contentvec","rmvpe"]}` (empty
list = everything missing) and starts the background downloader; `cancel` stops it. All three need
`admin` scope in public mode.

### Jobs and history

```text
GET  /api/jobs/{id}
GET  /api/jobs/{id}/input
GET  /api/jobs/{id}/audio
GET  /api/jobs/{id}/audio?format=mp3
GET  /api/jobs/{id}/segments/{index}/audio
GET  /api/jobs/{id}/stems/{name}
GET  /api/jobs/{id}/logs
POST /api/jobs/{id}/cancel
POST /api/jobs/{id}/convert
GET  /api/history
GET  /api/stats
GET  /api/history.csv
DELETE /api/history/{job_id}
POST /api/history/delete
POST /api/history/cleanup
GET  /api/settings/retention
PUT  /api/settings/retention
```

`POST /api/jobs/{id}/convert` takes any finished job (a fetched song, a separation result) as the
input of a new conversion — no re-upload. The form fields are the same as `/api/convert`.

History maintenance:

```bash
# one record plus its folder
curl -X DELETE http://127.0.0.1:7860/api/history/3f2a91c0
# -> {"ok":true,"id":"3f2a91c0","freed_bytes":1823421}

# a batch; unknown or still-running ids are skipped, not fatal
curl -X POST http://127.0.0.1:7860/api/history/delete \
  -H "Content-Type: application/json" -d '{"ids":["3f2a91c0","8b71d4e2"]}'
# -> {"ok":true,"removed":2,"skipped":0,"freed_bytes":3646842}

# current limits + disk usage
curl http://127.0.0.1:7860/api/settings/retention
# -> {"ok":true,"days":7.0,"max_mb":1024.0,"jobs":42,"bytes":334178304}

# retention: whichever limit is hit first wins, 0 disables a limit; sweeps right away
curl -X PUT http://127.0.0.1:7860/api/settings/retention \
  -H "Content-Type: application/json" -d '{"days":7,"max_mb":1024}'
# -> {"ok":true,"days":7.0,"max_mb":1024.0,"jobs":12,"bytes":98765432,
#     "sweep":{"removed":30,"freed_bytes":235412872,"kept":12,...}}

# force a sweep now (same rules as the background one)
curl -X POST http://127.0.0.1:7860/api/history/cleanup
```

### Get song

```text
GET  /api/songs/sources
POST /api/songs/search
POST /api/songs/fetch
GET  /api/songs/history
GET  /api/songs/credentials
PUT  /api/songs/credentials
DELETE /api/songs/credentials
POST /api/songs/credentials/test
```

```bash
curl -X POST http://127.0.0.1:7860/api/songs/search \
  -H "Content-Type: application/json" \
  -d '{"query":"blue bird","sources":["netease","bilibili"],"limit":8}'
```

`{"ok":true,"search":{"id":"…","status":"done","results":[…],"errors":{…}}}`

```bash
curl -X POST http://127.0.0.1:7860/api/songs/fetch \
  -H "Content-Type: application/json" \
  -d '{"url":"https://music.163.com/song?id=1330348068","platform":"netease",
       "title":"…","query":"…","start":0,"duration":60}'
```

`start` / `duration` are seconds, `0` means the whole track; `fallback` defaults to `true`.

Credentials — only masks are returned, never plaintext; `admin` scope in public mode:

```bash
curl -X PUT http://127.0.0.1:7860/api/songs/credentials \
  -H "Content-Type: application/json" \
  -d '{"qq":"uin=123456; qm_keyst=xxx"}'

# an empty string clears the field and falls back to the env var
curl -X PUT http://127.0.0.1:7860/api/songs/credentials \
  -H "Content-Type: application/json" -d '{"qq":""}'

# test without saving; omit value to test whatever is in effect
curl -X POST http://127.0.0.1:7860/api/songs/credentials/test \
  -H "Content-Type: application/json" -d '{"id":"netease","value":"MUSIC_U=xxx"}'
# -> {"ok":true,"result":{"ok":true,"level":"vip","message":"...","elapsed_ms":475}}
```

### Realtime

```text
GET  /api/realtime/presets
GET  /api/realtime/devices
GET  /api/realtime/status
GET  /api/realtime/engine
POST /api/realtime/start
POST /api/realtime/stop
```

`POST /api/realtime/start` takes a JSON body (`model_id`, `device`, `f0_device`,
`input_device`, `output_device`, `preset`, and optional per-window overrides). In public mode
both write endpoints need `admin`; in node mode they are locked unless called by the agent.
`GET /api/realtime/devices` reports the actual PortAudio device list and never opens a stream.

### External tools

```text
GET  /api/tools
PUT  /api/tools
POST /api/tools/test
POST /api/tools/install
POST /api/tools/cancel
```

```bash
# status of every dependency
curl http://127.0.0.1:7860/api/tools

# probe a candidate path without saving it
curl -X POST http://127.0.0.1:7860/api/tools/test \
  -H "Content-Type: application/json" -d '{"id":"ffmpeg","path":"D:/ffmpeg/bin/ffmpeg.exe"}'

# save an override (empty string clears it)
curl -X PUT http://127.0.0.1:7860/api/tools \
  -H "Content-Type: application/json" -d '{"paths":{"ffmpeg":"D:/ffmpeg/bin/ffmpeg.exe"}}'

# download + unpack ffmpeg in the background, or pip install yt-dlp
curl -X POST http://127.0.0.1:7860/api/tools/install \
  -H "Content-Type: application/json" -d '{"id":"ffmpeg"}'
```

`GET /api/tools` reports `status` (path / version / source) and live `install` progress per tool.
In public mode everything but `GET` needs `admin`.

## Logs and research data

Every job carries a structured log:

```json
{
  "t": "2026-12-03T19:07:06.123+00:00",
  "elapsed_s": 12.3456,
  "stage": "inference",
  "level": "info",
  "message": "第 1/2 段 · 声码器推理 57%"
}
```

Progress lines carry a percentage: `Demucs 分离人声 / 伴奏 · 42%`, `第 1/2 段 · 提取音高并转换…`.

Read it in the WebUI (under the progress bar, or job detail → run log), via
`GET /api/jobs/{id}/logs`, or from the CSV `log_count` / `last_log` columns.

SQLite lives in `data/easyrvc.db`; one job is one CSV row.

### Debug logging

```bash
EASYRVC_LOG_LEVEL=DEBUG python main.py
```

`data/easyrvc.log` (rotated, 3 files) records:

- HTTP method, path, status, duration, client IP;
- job creation, stage changes, parameters, model load, segmentation, failure stacks;
- the Demucs command line and separation flow;
- model imports, relay config and agent start/stop.

Read it in **About → Debug log** (refresh / download), or `GET /api/debug/logs?lines=400` and
`GET /api/debug/logs/download`. In public mode these need admin.

The relay uses `RELAY_LOG_LEVEL=DEBUG` and writes `RELAY_DATA/relay.log`.

## Configuration

### EasyRVC

| Variable | Default | Meaning |
|---|---|---|
| `EASYRVC_PUBLIC` | `0` | `1` enables login + API keys |
| `EASYRVC_ADMIN_PASSWORD` | empty | required in public mode |
| `EASYRVC_COOKIE_SECURE` | `auto` | `auto` / `1` / `0` |
| `EASYRVC_SESSION_HOURS` | `24` | browser session lifetime |
| `EASYRVC_DATA` | `./data` | data directory |
| `EASYRVC_MODELS` | `./models` | model directory |
| `EASYRVC_MAX_UPLOAD_MB` | `80` | upload cap |
| `EASYRVC_MAX_DURATION` | `600` | audio duration cap (s) |
| `EASYRVC_ENABLE_REALTIME` | `1` | `0` hides the realtime tab and returns 404 for `/api/realtime/*` |
| `EASYRVC_SONG_FETCH` | `1` | `0` disables get-song |
| `EASYRVC_SONG_SOURCES` | `bilibili,netease,qq,kugou` | enabled sources |
| `EASYRVC_SONG_DOWNLOAD_MB` | `200` | per-fetch download budget |
| `EASYRVC_SONG_PROXY` | empty | proxy for fetching, e.g. `http://127.0.0.1:7890` |
| `EASYRVC_BILI_COOKIES` | empty | Bilibili cookie (`cookies.txt` path or `SESSDATA=…`) |
| `EASYRVC_QQ_COOKIES` | empty | QQ Music cookie, needed for VIP tracks |
| `EASYRVC_NETEASE_COOKIES` | empty | NetEase cookie (`MUSIC_U` …), member bitrate |
| `EASYRVC_KUGOU_COOKIES` | empty | Kugou cookie, some member tracks |
| `EASYRVC_LOG_LEVEL` | `INFO` | `DEBUG` for verbose troubleshooting |
| `EASYRVC_RETENTION_DAYS` | `7` | initial history retention in days; `0` = no age limit |
| `EASYRVC_RETENTION_MB` | `1024` | initial history size cap in MB; `0` = no size limit |
| `EASYRVC_FFMPEG` | empty | ffmpeg override; the WebUI's Tools page wins |
| `EASYRVC_HF_ENDPOINT` | `https://hf-mirror.com` | mirror root for the component downloader |
| `TORCH_HOME` | `./.cache/torch` | Demucs cache |

The two retention values are only the *initial* policy; once you save them in **Settings → Storage**
the JSON at `data/retention.json` wins. The five song entries can also be edited in
**Settings → song sources**; what the WebUI saves in `data/song_credentials.json` takes precedence
over the environment.

### Relay

| Variable | Meaning |
|---|---|
| `RELAY_API_KEYS` | client keys, comma separated |
| `RELAY_AGENT_TOKEN` | registration / claim token |

A filled-in template for a public deployment lives in
[`docs/remote.env.example`](docs/remote.env.example).
| `RELAY_PUBLIC_URL` | the public URL |
| `RELAY_DATA` | SQLite + job files |
| `RELAY_MAX_UPLOAD_MB` | client upload cap |
| `RELAY_MAX_RESULT_MB` | agent result cap (default 400; a 10-minute stereo WAV is ~106 MB) |
| `RELAY_AGENT_STALE_S` | heartbeat timeout before requeue (default 120) |
| `RELAY_SEARCH_WAIT_S` | how long a search waits before returning `pending` (default 15) |
| `RELAY_SEARCH_TTL_S` | how long search answers are kept (default 1800) |
| `RELAY_MAX_CLIP_S` | clip length guard for fetching (default 600) |
| `RELAY_LOG_LEVEL` | `INFO` / `DEBUG` |
| `RELAY_CORS_ORIGINS` | optional, comma separated |

### Local agent

| Variable / field | Meaning |
|---|---|
| `RELAY_URL` / Relay URL | host or IP:port |
| `RELAY_AGENT_TOKEN` / Agent token | relay token |
| `RELAY_AGENT_ID` / Agent ID | unique node id |
| `EASYRVC_URL` / local address | default `http://127.0.0.1:7860` |
| `EASYRVC_API_KEY` / local API key | only when the local app is public too |

## Security checklist

- HTTPS in front of anything public;
- a long random `EASYRVC_ADMIN_PASSWORD`, never a default;
- API keys only in server-side environment, never in frontend code;
- never commit `RELAY_AGENT_TOKEN` or `RELAY_API_KEYS`;
- keep the local EasyRVC on `127.0.0.1`, do not port-forward it;
- expose only 443 on the relay, keep 8080 on localhost;
- pass `X-Forwarded-Proto` from the reverse proxy;
- rotate keys and revoke old ones;
- realtime `start` / `stop` are admin-only and locked in compute-node mode; keep the WebUI on
  localhost and use a virtual audio cable rather than opening a remote microphone;
- `data/song_credentials.json` holds login cookies — treat it like a password file;
- models and generated audio may involve voice/character rights — non-commercial personal use only.

## FAQ

### Still 401 after logging in

- check HTTPS; with `EASYRVC_COOKIE_SECURE=1` cookies are not sent over plain HTTP;
- for local HTTP testing set `EASYRVC_COOKIE_SECURE=0`;
- if the proxy drops `X-Forwarded-Proto`, set `EASYRVC_COOKIE_SECURE=1` manually;
- scripts should use `Authorization: Bearer ezrvc_…`, not cookies.

### The relay answers 401

Send `Authorization: Bearer relay_xxx` and make sure that value is in `RELAY_API_KEYS`
(no stray spaces).

### “Test connection” fails

- the relay URL must not include `/api`;
- check DNS, port and firewall;
- the agent token must match `RELAY_AGENT_TOKEN`;
- self-signed certificates must be trusted by the client.

### The agent runs but the relay sees no models

- is the local EasyRVC reachable at the configured address?
- if the local app is public, fill in the local API key;
- check the agent log under **Relay node**;
- wait for the next heartbeat (up to ~30 s).

### A job stays queued

- is the agent online?
- any poll errors in the agent log?
- is `data/relay/jobs` writable?

### A job stays claimed / running

The agent heartbeats every 20 s; after `RELAY_AGENT_STALE_S` (120 s default) the job is requeued.
If it still hangs, check the agent log, the local conversion queue and the relay clock.

### CUDA OOM

- move F0 to CPU;
- use 60 s segments on long songs;
- close other VRAM consumers;
- fall back to CPU if needed.

### Demucs is slow or fails

- make sure `python scripts/download_models.py --separator` ran;
- the first load is always slow;
- `HF_HUB_OFFLINE=1` is set by the code so it will not retry over the network.

### A member-only track still fails

Open **Settings → song sources** (or the *login credentials* button on the get-song tab) and fill the cookie for that platform. VIP tracks on
NetEase/QQ often have no direct URL for anonymous clients — with a logged-in cookie most of them
do, and otherwise the fetch falls back to Bilibili automatically.

---

## Tests

`tests/` covers audio I/O, segmentation planning, the relay queue state machine (including stale
heartbeat recovery), song ranking and source fallback, relay song forwarding (search / result
channel / history isolation / purge), credential precedence and masking, and conversion parameter
validation. No GPU, model weights or network required:

```bash
python -m pytest tests -q
```

## Project layout

```text
main.py              single entry point: python main.py serves WebUI + API
app/                 FastAPI backend
  main.py            wiring: lifespan / middleware / static files (~200 lines)
  api/               HTTP layer, one module per concern
    deps.py          AppState container, auth, error mapping
    auth_routes.py   login / API keys
    system_routes.py health, system info, debug log
    model_routes.py  model listing and import
    relay_routes.py  relay node control
    realtime_routes.py streaming voice changer endpoints
    convert_routes.py convert / separate / TTS / convert-an-existing-job
    song_routes.py   song search, fetch, history, credentials, probe
    job_routes.py    job lookup, downloads, records, stats, retention
    tool_routes.py   external tool status / override / probe / install
  services/          business layer
    conversion.py    ConversionSettings: the single validation entry point
    uploads.py       UploadService: streaming save + duration check
    errors.py        ServiceError with an HTTP status
  jobs/              job queue
    base.py          TaskRunner ABC + TaskContext
    tasks.py         ConvertTask / SeparateTask / FetchTask
    manager.py       JobManager: default (GPU) and io lanes
  songfetch/         get-song, compute node only
    base.py          Source ABC, Candidate, title ranking
    registry.py      SourceRegistry: a new platform = one subclass + one register
    bilibili.py netease.py qq.py kugou.py link.py
    media.py         ffmpeg: 44.1k WAV / clipping / MP3
    http.py ytdlp.py HTTP, cookie and download helpers
    credentials.py   per-source cookie / proxy, editable from the WebUI
    probe.py         "does this cookie still work?" — backs the test button
    service.py       SongService: ranking, download, fallback, transcode
  auth.py            login / API keys
  relay_node.py      relay config + agent subprocess
  tools.py           external tools: discovery / override / probe / install
  engine.py          RVC / separation / segmentation / mixing
  realtime/          streaming voice changer (OOP layers)
    config.py        validated immutable knobs + latency presets
    dsp.py           ring buffer, silence gate, SOLA joiner, resampler, limiter
    devices.py       PortAudio discovery + duplex stream factory
    converter.py     reusable model / FAISS adapter for one window
    session.py       audio callback + inference worker + telemetry
    manager.py       lifecycle owner used by the HTTP layer
web/                 WebUI: plain HTML/CSS/JS, no build step, ES modules
  js/main.js         entry: binds features, decides the first screen
  js/nav.js          tab routing and enter hooks
  js/core/           dom / format / api / toast / state / waveform / logs
  js/features/       theme auth system models controls prefs level convert
                     separate songs tts realtime relay research settings
                     credentials assets tools
learning.html        algorithm notes with diagrams (linked from the footer)
  theme.css          light / dark theme layer
relay/               public relay and local agent
  server.py          relay wiring (middleware / lifespan)
  api/               client / job / song / agent routers + deps
  store.py           relay SQLite (result + capability columns, kind filters)
  agent.py           polling agent (orchestration: claim → handle → upload)
  handlers.py        TaskHandler ABC, one handler per job kind
  local_api.py       HTTP client for the local node
  uploader.py        result upload (wav / mp3 / stems / segments)
vendor/rvc/          Applio RVC inference core
scripts/             model / launcher / key scripts
models/              weights and model.json
assets/base/         ContentVec, RMVPE
docs/                screenshots and example env files
tests/               pytest suite (no GPU needed)
data/                SQLite, jobs, logs (created at runtime)
```

## Roadmap

- **Timbre training** — a `TrainingJob` task runner is reserved for dataset QA, hubert/F0 feature
  caching, trainer subprocesses, checkpoint export and quality gates (SECS / CER / F0CORR).
  Nothing is wired into the UI yet; see [Learning](web/learning.html#training) for the design.
- **Faster F0** — FCPE can replace RMVPE behind the same `F0Backend` interface once its weights are
  shipped as a downloadable asset.
- **Alternative engines** — `ChunkConverter` is the seam for plugging in a zero-shot engine such as
  Seed-VC without changing the session / DSP layer.
- **Better separation** — a BS-RoFormer backend can be added behind `SeparationBackend`.

## Models and licensing

EasyRVC is a small local RVC lab. It is **not affiliated with** the FeiyuVoice model authors, the
RVC Project or Applio, and it grants no rights beyond the ones below.

### Voices

Bundled / downloadable:

- FeiyuVoice (大肥鱼)
- Furina, Nahida, Sparkle, Elysia, March 7th
- Hu Tao, Yae Miko
- Mao Bailing, Shimeng, Liang Zhiro, Yangyang

Weights are **not** committed to git — they are downloaded by
`python scripts/download_models.py` or the Settings page. Licensing:

- **FeiyuVoice-RVC v2 (W61)** by Esmerubphire and FeiyuVoice contributors
  ([Hugging Face](https://huggingface.co/Esmerubphire/FeiyuVoice-RVC),
  [ModelScope](https://modelscope.cn/models/Esmerubphire/FeiyuVoice-RVC)): the model repository's
  own `NOTICE.md` states that **no blanket open-source or commercial licence is granted** for the
  weights, the retrieval index, the character identity, the source recordings or locally authored
  material. Treat it as **personal, non-commercial use only**. The original voice source is Bilibili
  creator **星落落_oi** (<https://space.bilibili.com/30584746/>); their authorisation covers the
  model training, as documented in the model package's `COPYRIGHT.md`. The downloaded files live in
  `models/feiyu/` next to the upstream `NOTICE.md`, `COPYRIGHT.md` and `README.md`;
- anime models: CC-BY-NC 4.0, character / voice rights belong to their owners;
- Richopera models: personal non-commercial, no redistribution, credit the model card when
  publishing;
- Demucs `htdemucs` weights follow the upstream research / non-commercial terms.

### Code and pretrained components

- **EasyRVC application code**: MIT, see [LICENSE](LICENSE);
- **Applio** RVC inference code: MIT, <https://github.com/IAHispano/Applio>. A trimmed copy lives in
  `vendor/rvc/`, the upstream licence in `vendor/LICENSE-Applio.txt`;
- **RVC Project**: <https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI>;
- **ContentVec** encoder: <https://github.com/auspicious3000/contentvec>;
- **RMVPE** pitch estimator: <https://github.com/yxlllc/RMVPE>;
- **FAISS**, **PyTorch**, **Transformers**, **FastAPI**, **miniaudio**, **lameenc**,
  **yt-dlp**: their own licences apply;
- **Demucs** separation code is MIT; the `htdemucs` weights are distributed by Meta for
  research / non-commercial use — check the upstream terms before commercial use;
- **Edge TTS** is a client for Microsoft's online speech service; **Windows SAPI** uses locally
  installed voices. Their service / voice terms apply on top of this project's licence.

Weights and code licences are separate: an MIT runtime does not make the voice models MIT.

Per-model details: `models/feiyu/NOTICE.md`, `models/anime/NOTICE.md`, `models/extra/*/NOTICE.md`.

### No warranty

A research and experimentation tool. Output quality depends on the input recording, the model,
pitch settings and hardware. **Do not use it to impersonate people or to create deceptive audio.**
You are responsible for obtaining consent from the voice owner and for complying with applicable
law.
