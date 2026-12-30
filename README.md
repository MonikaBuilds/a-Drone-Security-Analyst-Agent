# Aegis · Drone Security Analyst

A local-first security monitoring demo built for the FlytBase Agentic AI Engineer assignment. It combines sampled video frames, drone telemetry, a persistent evidence index, transparent rule-based investigation, and a responsive analyst dashboard.

## Run locally

1. Install Python 3.10 or later.
2. In PowerShell run `./run.ps1`. The script creates a virtual environment, installs the listed dependencies, and starts the dashboard at `http://127.0.0.1:8000`.
3. A visibly labelled simulated patrol is created on first launch so the UI and investigation flows can be explored without claiming model detections.

`.env` configures YOLO26n for this workspace. Copy `.env.example` to change model, database, upload folder, upload limit, simulation cadence, or site coordinates.

## Video intelligence

Upload MP4, MOV, AVI, MKV, WebM or M4V footage. OpenCV samples a frame every two seconds, saves the actual frame image, stores its video-relative timestamp, and makes it searchable. This workspace is configured for **Ultralytics YOLO26n** (`models/yolo26n.pt`), pretrained on COCO and running CPU inference. The 5.3 MB checkpoint is local and ignored by Git. On a clean clone, install requirements and obtain weights before inference. Without weights, Aegis indexes the video as unclassified instead of fabricating detections. Lightweight track IDs use coarse image position and class, so they are approximate and should be validated.

YOLO26 and the Ultralytics package are offered under AGPL-3.0 or an Enterprise License. Review their terms before distributing or operating a closed-source commercial deployment.

## API

- `GET /api/health`, `/api/overview`, `/api/frames`, `/api/events`, `/api/telemetry`, `/api/report`
- `POST /api/upload` multipart video
- `POST /api/telemetry` JSON telemetry with optional `session_id`
- `POST /api/simulate` adds a labelled simulated patrol frame
- `POST /api/chat` JSON `{ "question": "..." }`
- `GET /api/frames/{frame_id}/image` returns a stored sampled image when available
- `GET /api/frames/{frame_id}` returns indexed evidence details

Frame filters accept `q`, `object`, `event`, `after`, and `before`. SQLite stores sessions, frames, detections, telemetry, event evidence and source labels. The search is a transparent keyword/metadata retrieval baseline, not embedding-based semantic search. Chat answers are generated from stored records using deterministic retrieval; an external LLM is not configured.

## Investigation and alert policy

The built-in repeated-sighting rule correlates three or more observations sharing a class and approximate track ID. Risk scores are explainable rule outputs, not probabilities. Events describe observations and possible patterns; they do not assert criminality or malicious intent. Human review is required. Duplicate events are suppressed per session/rule/title.

Telemetry ingestion records missing GPS and out-of-range altitude/speed anomalies. Telemetry can be delayed or out of order; timestamps are retained as supplied and values are not silently repaired. The dashboard and demo do not connect to a real aircraft.

## Deployment

Build and run with Docker:

```powershell
docker build -t aegis-security .
docker run --rm -p 8000:8000 -v aegis-data:/srv/aegis/data aegis-security
```

Use persistent storage for `/srv/aegis/data`. Configure authentication, authorization, TLS termination, retention policy, and operational monitoring before exposing this demo outside a trusted network. No API key is needed for the local path.

## Tests

Run checks with `.venv\Scripts\python.exe -m unittest discover -s tests -v`. The API, responsive assets, frame details, and video upload were smoke-tested locally. The YOLO26n wiring was verified on an Ultralytics sample image; this is not a site-accuracy evaluation.
