---
title: Aegis Drone Security Analyst
emoji: 🛸
colorFrom: gray
colorTo: blue
sdk: docker
app_port: 7860
pinned: false
---

# Aegis · Drone Security Analyst (100% Free & Open-Source Stack)

A zero-cost, local-first drone security monitoring prototype built for the FlytBase Agentic AI Engineer assignment. It combines OpenCV video frame sampling, optional local YOLO object detection, pure-Python IoU tracking, nearest-timestamp telemetry alignment, SQLite **FTS5** full-text indexing, explainable security & safety alert rules, optional local **Ollama** LLM synthesis, and a responsive dashboard—with **zero paid APIs or cloud dependencies**.

## Zero-Cost Open-Source Tech Stack

| Layer | Choice | License / Cost | Why |
| :--- | :--- | :--- | :--- |
| **API & Backend** | FastAPI + Uvicorn + Pydantic | MIT / BSD · $0 | Fast, typed, async-ready Python API |
| **Database & Search** | SQLite (WAL) + **FTS5** | Public Domain · $0 | Zero-setup frame-by-frame timestamp + full-text index |
| **Video Sampling** | OpenCV (`opencv-python-headless`) | Apache-2.0 · $0 | Lightweight CPU frame extraction |
| **Object Detection** | Ultralytics YOLO (optional, CPU-ready) | AGPL-3.0 · $0 | Fast local detection; no fabricated detections if absent |
| **Multi-Object Tracking** | Custom `IoUTracker` (`app/tracker.py`) | MIT (in-repo) · $0 | Pure Python IoU + centroid fallback; no native build bloat |
| **Alert Engine** | Custom `app/rules.py` | MIT (in-repo) · $0 | Deterministic rules: after-hours person/vehicle, loitering, repeated sightings, telemetry anomalies |
| **AI Summary & Q&A** | Optional **Ollama** (`llama3.2:3b`) + deterministic grounded fallback | MIT · $0 | Zero API keys; always cites exact `frame_id` & timestamps |
| **Frontend** | Vanilla HTML/CSS/JS | MIT · $0 | Zero Node build step, fast load on free-tier hosts |

## Run Locally

1. Install Python 3.10+.
2. In PowerShell run `./run.ps1` (or `pip install -r requirements.txt` and `uvicorn app.main:app --reload`).
3. Open `http://127.0.0.1:8000`. A clearly labelled `simulated` patrol is seeded automatically on first launch.

Copy `.env.example` to `.env` to configure `YOLO_MODEL`, rule windows (`AFTER_HOURS_START`, `LOITERING_MIN_SECONDS`), or an optional local `OLLAMA_URL`.

## Key API Endpoints

- `GET /api/health` — detector, assistant (`ollama` vs `deterministic_grounded`), and search backend (`sqlite_fts5`)
- `GET /api/overview` — metrics, telemetry, events, object mix, and one-sentence summary
- `GET /api/summary` — one-sentence AI summary grounded in stored records
- `GET /api/frames?q=&object=&event=&after=&before=` — FTS5-backed search by text, object, event, or time
- `GET /api/frames/{frame_id}` and `/api/frames/{frame_id}/image`
- `GET /api/events` and `GET /api/telemetry`
- `GET /api/sessions/{session_id}`
- `POST /api/upload` — upload MP4/MOV/AVI/MKV/WebM/M4V
- `POST /api/telemetry` — ingest telemetry (aligns to nearest frame timestamp and raises safety alert events)
- `POST /api/simulate?scenario=patrol|midnight_person|telemetry_fault` — test live rules with one click
- `POST /api/chat` — evidence-grounded Q&A (`"What objects were in the video?"`, `"One-sentence summary"`, `"What happened at midnight?"`)
- `GET /api/report` — shift briefing with object counts, events, and recommendations

## Free Deployment (Docker)

Deploy for **$0** on any Docker-compatible free tier (e.g., **Hugging Face Spaces — Docker CPU Basic** or **Render Free**):

```powershell
docker build -t aegis-security .
docker run --rm -p 8000:8000 -v aegis-data:/srv/aegis/data aegis-security
```

## Tests

```powershell
python -m unittest discover -s tests -v
```
