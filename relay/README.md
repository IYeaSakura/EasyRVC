# EasyRVC Relay

Minimal public forwarding service. It does **not** contain the EasyRVC WebUI,
PyTorch, RVC models, Demucs, or audio devices.

## What it does

```text
API client ── HTTPS + Relay API Key ──► Relay
                                         ▲
                                         │ agent long-poll (outbound)
                                         │
                                  local EasyRVC + GPU
```

- accepts convert / separate / TTS jobs;
- stores input and result files;
- lets a local agent claim jobs and report progress;
- serves results through a small authenticated API.

## Run with Docker (recommended)

```bash
cp docker-compose.relay.yml docker-compose.yml
# edit RELAY_API_KEYS / RELAY_AGENT_TOKEN
docker compose up -d --build
```

Or directly:

```bash
docker build -f Dockerfile.relay -t easyrvc-relay .
docker run -d --name easyrvc-relay \
  -p 127.0.0.1:8080:8080 \
  -v easyrvc-relay-data:/data \
  -e RELAY_API_KEYS=relay_xxx \
  -e RELAY_AGENT_TOKEN=agent_xxx \
  easyrvc-relay
```

Put Caddy/Nginx with HTTPS in front; expose only 443 publicly.

## Run without Docker

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-relay.txt

export RELAY_API_KEYS=relay_xxx
export RELAY_AGENT_TOKEN=agent_xxx
export RELAY_DATA=./data/relay
python -m uvicorn relay.server:app --host 127.0.0.1 --port 8080
```

## Endpoints

Client (Bearer `relay_xxx`):

```text
POST /api/convert
POST /api/separate
POST /api/tts
GET  /api/jobs/{id}
GET  /api/jobs/{id}/audio
GET  /api/jobs/{id}/segments/{index}
GET  /api/jobs/{id}/stems/{name}
POST /api/jobs/{id}/cancel
GET  /api/system
GET  /api/models
GET  /api/history
GET  /api/stats
```

Agent (`X-Agent-Token: agent_xxx`):

```text
POST /agent/register
GET  /agent/poll?wait=20
GET  /agent/jobs/{id}/input
POST /agent/jobs/{id}/progress
POST /agent/jobs/{id}/complete
POST /agent/jobs/{id}/fail
```

`/api/health` is public.

## Notes

- Only SQLite + local files; no Redis requirement.
- `data/relay` should be on persistent storage.
- `RELAY_API_KEYS` is a comma-separated list.
- Jobs claimed by an agent are requeued after 5 minutes without progress.
- For multi-tenant quotas, put an API gateway in front or extend the store.
- `RELAY_LOG_LEVEL=DEBUG` writes detailed request/task traces to `RELAY_DATA/relay.log`.
