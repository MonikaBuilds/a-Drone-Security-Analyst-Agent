# Aegis · Technical Report (Free & Open-Source Stack)

## Executive summary

Aegis is a **100% free, zero-API-cost** prototype for monitoring a fixed property through a docked drone's video feed and telemetry. It stores timestamped frames, detections, persistent IoU track IDs, telemetry readings, and derived security/safety alerts in **SQLite (WAL + FTS5)**, exposes a **one-sentence shift summary** and **evidence-grounded Q&A** (with optional local **Ollama** LLM synthesis), and runs on CPU-only free-tier hosting.

## Architecture

```mermaid
flowchart LR
  V[Uploaded video] --> S[OpenCV 2s sampler]
  S --> M{YOLO weights available?}
  M -->|yes| T[YOLO + pure-Python IoUTracker]
  M -->|no| U[Unclassified frame metadata]
  T --> DB[(SQLite WAL + FTS5 index)]
  U --> DB
  TEL[Telemetry API / simulator] --> TA[Nearest-timestamp frame align + range checks]
  TA --> DB
  TA --> RA[Telemetry anomaly events]
  DB --> R[Explainable rules engine]
  R --> EV[Alerts: after-hours, loitering, repeated sighting]
  RA --> EV
  DB --> AI[Optional local Ollama + deterministic grounded analyst]
  EV --> AI
  DB --> W[FastAPI dashboard + /api/summary + /api/report]
```

## What was improved (Key Engineering Upgrades)

1. **Zero-dependency `IoUTracker` (`app/tracker.py`):** Replaced the brittle 80px grid-bin track ID with Intersection-over-Union (IoU) + centroid-distance matching and missed-frame tolerance, preserving object identity across moving frames.
2. **Modular Rules Engine (`app/rules.py`):** Added 5 explainable rules:
   - `after_hours_person` (high severity, e.g., midnight near Main Gate)
   - `after_hours_vehicle` (medium severity)
   - `loitering` (same track across ≥3 frames spanning ≥60s)
   - `repeated_sighting` (fixed deduplication bug by keying on `(session_id, kind, track_key)` so distinct tracks both trigger)
   - `telemetry_anomaly` (missing GPS, altitude outside 0–500 m, speed outside 0–40 m/s now raise reviewable events)
3. **Nearest-timestamp telemetry alignment (`app/engine.py`):** Telemetry now attaches to the closest frame by ISO timestamp rather than blindly overwriting the latest frame.
4. **SQLite FTS5 Search (`app/db.py`):** Added a full-text virtual table (`frames_fts`) indexing descriptions, objects, zones, and sources—zero external vector DB cost.
5. **Free Open-Source AI Layer (`app/ai_providers.py`):** Supports local **Ollama** (`llama3.2:3b`) via `OLLAMA_URL`, plus an accurate deterministic fallback that handles *"What objects were in the video?"*, *"One-sentence summary"*, *"What happened at midnight?"*, telemetry anomalies, and incident summaries—always citing exact `frame_id`s.
6. **Dashboard enhancements (`static/`):** Added a live one-sentence summary strip, one-click **"Test midnight alert"** button, and clickable evidence frame chips directly inside each event row.

## Tool Choices & Trade-offs (Why $0 Open Source)

- **SQLite FTS5 over Chroma/Pinecone:** Zero infrastructure, zero RAM overhead, built into Python's stdlib, and ideal for timestamped/keyword queries on free tiers.
- **Custom IoUTracker over ByteTrack/DeepSORT:** Avoids heavy native C++ build dependencies (`lapx`) that frequently break on free Docker builders while fixing the fixed-grid identity bug.
- **Optional local Ollama over OpenAI/Gemini APIs:** Guarantees zero recurring token cost and full data privacy for property security footage.
- **YOLO (optional CPU) over heavy VLMs:** Runs fast on CPU and never fabricates detections when weights are absent.

## Validation

Run `python -m unittest discover -s tests -v`. The suite covers:
- Seeded demo labeling and duplicate suppression (plus loitering detection)
- Telemetry anomaly flagging, alert event creation, and nearest-timestamp frame alignment
- After-hours person alert firing at `00:15 UTC` and *not* firing at `12:15 UTC`
- Distinct repeated tracks both firing separate alerts
- `IoUTracker` preserving identity across moving bounding boxes
- SQLite FTS5 indexing and match queries
- Grounded chat answering *"What objects were in the video?"* and generating a one-sentence summary

## Free-Tier Deployment & Next Steps

1. Deploy the included `Dockerfile` to **Hugging Face Spaces (Docker, CPU Basic)** or **Render Free**.
2. Record a 5–8 minute narrated walkthrough (80% demo including video upload, midnight alert test, FTS5 search, summary & chat; 20% engineering process).
3. With more time: add semantic clip embeddings (`open_clip` / `sentence-transformers`), polygon geofence zones, async job queue (Redis + Celery), and MinIO object storage.
