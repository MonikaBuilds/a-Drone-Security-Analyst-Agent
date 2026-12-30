import json
import logging
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from . import db
from .ai_providers import answer_question, generate_one_sentence_summary, ollama_status
from .config import MAX_UPLOAD_MB, ROOT, SITE_LAT, SITE_LON, UPLOAD_DIR
from .engine import add_telemetry, analyze_events, detector_status, extract_video, now_iso, seed_demo

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("security-analyst")
app = FastAPI(title="Aegis · Drone Security Analyst", version="1.1.0")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


@app.on_event("startup")
def startup():
    db.init_db()
    seed_demo()


@app.get("/")
def index():
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "detector": detector_status(),
        "assistant": ollama_status(),
        "search_backend": "sqlite_fts5",
    }


@app.get("/api/sessions/{session_id}")
def session_detail(session_id: str):
    item = db.row("SELECT * FROM sessions WHERE id=?", (session_id,))
    if not item:
        raise HTTPException(404, "Session not found")
    frame_count = db.row("SELECT COUNT(*) n FROM frames WHERE session_id=?", (session_id,))["n"]
    event_count = db.row("SELECT COUNT(*) n FROM events WHERE session_id=?", (session_id,))["n"]
    return {**item, "frames": frame_count, "events": event_count}


@app.get("/api/frames/{frame_id}")
def frame_detail(frame_id: str):
    item = db.row(
        "SELECT f.*, GROUP_CONCAT(o.label, ', ') objects FROM frames f "
        "LEFT JOIN objects o ON o.frame_id=f.id WHERE f.id=? GROUP BY f.id",
        (frame_id,),
    )
    if not item:
        raise HTTPException(404, "Frame not found")
    item["has_image"] = bool(item.get("image_path"))
    item.pop("image_path", None)
    obj_rows = db.rows("SELECT label, confidence, track_id, attributes FROM objects WHERE frame_id=?", (frame_id,))
    item["objects_detail"] = [
        {
            "label": o["label"],
            "confidence": round(float(o["confidence"]), 3),
            "track_id": o["track_id"],
            "bbox": (json.loads(o["attributes"] or "{}")).get("bbox"),
        }
        for o in obj_rows
    ]
    return item


@app.get("/api/frames/{frame_id}/image")
def frame_image(frame_id: str):
    item = db.row("SELECT image_path FROM frames WHERE id=?", (frame_id,))
    if not item or not item["image_path"]:
        raise HTTPException(404, "No stored image for this frame (demo observations do not include media).")
    path = Path(item["image_path"]).resolve()
    if UPLOAD_DIR.resolve() not in path.parents or not path.is_file():
        raise HTTPException(404, "Frame image unavailable")
    return FileResponse(path, media_type="image/jpeg")


def _all_frames_with_objects():
    return db.rows(
        "SELECT f.*, GROUP_CONCAT(o.label, ', ') objects FROM frames f "
        "LEFT JOIN objects o ON o.frame_id=f.id GROUP BY f.id ORDER BY f.timestamp"
    )


def _all_events(session_id: str = ""):
    if session_id:
        result = db.rows("SELECT * FROM events WHERE session_id=? ORDER BY created_at DESC", (session_id,))
    else:
        result = db.rows("SELECT * FROM events ORDER BY created_at DESC")
    for x in result:
        x["frame_ids"] = json.loads(x["frame_ids"])
        x["status"] = x.get("status") or "open"
    return result


@app.get("/api/overview")
def overview(session_id: str = ""):
    sessions = db.rows("SELECT * FROM sessions ORDER BY started_at DESC")
    active = session_id or (sessions[0]["id"] if sessions else None)
    if session_id:
        frame_count = db.row("SELECT COUNT(*) n FROM frames WHERE session_id=?", (session_id,))["n"]
        object_count = db.row(
            "SELECT COUNT(*) n FROM objects o JOIN frames f ON f.id=o.frame_id WHERE f.session_id=?",
            (session_id,),
        )["n"]
        telemetry_rows = db.rows("SELECT * FROM telemetry WHERE session_id=? ORDER BY timestamp DESC LIMIT 1", (session_id,))
        labels = db.rows(
            "SELECT o.label, COUNT(*) count FROM objects o JOIN frames f ON f.id=o.frame_id "
            "WHERE f.session_id=? GROUP BY o.label ORDER BY count DESC",
            (session_id,),
        )
        frames_for_summary = db.rows(
            "SELECT f.*, GROUP_CONCAT(o.label, ', ') objects FROM frames f "
            "LEFT JOIN objects o ON o.frame_id=f.id WHERE f.session_id=? GROUP BY f.id ORDER BY f.timestamp",
            (session_id,),
        )
    else:
        frame_count = db.row("SELECT COUNT(*) n FROM frames")["n"]
        object_count = db.row("SELECT COUNT(*) n FROM objects")["n"]
        telemetry_rows = db.rows("SELECT * FROM telemetry ORDER BY timestamp DESC LIMIT 1")
        labels = db.rows("SELECT label, COUNT(*) count FROM objects GROUP BY label ORDER BY count DESC")
        frames_for_summary = _all_frames_with_objects()
    events_list = _all_events(session_id)
    summary_data = generate_one_sentence_summary(frames_for_summary, labels, events_list)
    return {
        "sessions": sessions,
        "active_session": active,
        "frames": frame_count,
        "objects": object_count,
        "events": events_list[:15],
        "telemetry": telemetry_rows[0] if telemetry_rows else None,
        "labels": labels,
        "summary": summary_data["summary"],
        "assistant": ollama_status(),
        "detector": detector_status(),
    }


@app.get("/api/summary")
def summary():
    """One-sentence AI summary grounded in stored frame observations."""
    labels = db.rows("SELECT label, COUNT(*) count FROM objects GROUP BY label ORDER BY count DESC")
    return generate_one_sentence_summary(_all_frames_with_objects(), labels, _all_events())


def _fts_matching_ids(query: str) -> list[str] | None:
    terms = [
        x.lower()
        for x in re.findall(r"[\w]+", query)
        if x.lower() not in {"find", "show", "all", "frames", "where", "appeared", "near", "the", "a", "of", "during"}
    ]
    if not terms:
        return None
    fts_query = " AND ".join(f'"{t}"*' for t in terms)
    try:
        hits = db.rows(
            "SELECT frame_id FROM frames_fts WHERE frames_fts MATCH ? ORDER BY rank LIMIT 250",
            (fts_query,),
        )
        return [h["frame_id"] for h in hits]
    except Exception:
        return None


@app.get("/api/frames")
def frames(q: str = "", object: str = "", event: str = "", after: str = "", before: str = "", session_id: str = "", limit: int = 100):
    sql = "SELECT f.*, GROUP_CONCAT(o.label, ', ') objects FROM frames f LEFT JOIN objects o ON o.frame_id=f.id WHERE 1=1"
    params = []
    if session_id:
        sql += " AND f.session_id=?"
        params.append(session_id)
    if q:
        fts_ids = _fts_matching_ids(q)
        if fts_ids is not None:
            if not fts_ids:
                # Also allow matching event titles when query names an alert rule
                event_hits = db.rows(
                    "SELECT frame_ids FROM events WHERE LOWER(title || ' ' || kind) LIKE ?",
                    (f"%{q.lower()}%",),
                )
                extra_ids = [fid for e in event_hits for fid in json.loads(e["frame_ids"] or "[]")]
                if not extra_ids:
                    return []
                fts_ids = extra_ids
            placeholders = ",".join("?" for _ in fts_ids)
            sql += f" AND f.id IN ({placeholders})"
            params.extend(fts_ids)
        else:
            terms = [
                x.lower()
                for x in re.findall(r"[\w-]+", q)
                if x.lower() not in {"find", "show", "all", "frames", "where", "appeared", "near", "the", "a", "of", "during"}
            ]
            for t in terms:
                sql += (
                    " AND (LOWER(f.description) LIKE ? OR LOWER(COALESCE(o.label,'')) LIKE ? "
                    "OR LOWER(COALESCE(f.zone,'')) LIKE ? OR EXISTS ("
                    "SELECT 1 FROM events e WHERE e.session_id=f.session_id "
                    "AND instr(e.frame_ids, f.id)>0 AND LOWER(e.title) LIKE ?))"
                )
                params.extend([f"%{t}%"] * 4)
    if object:
        sql += " AND LOWER(COALESCE(o.label,'')) LIKE ?"
        params.append(f"%{object.lower()}%")
    if event:
        sql += (
            " AND EXISTS (SELECT 1 FROM events e WHERE e.session_id=f.session_id "
            "AND instr(e.frame_ids, f.id)>0 AND LOWER(e.kind || ' ' || e.title) LIKE ?)"
        )
        params.append(f"%{event.lower()}%")
    if after:
        sql += " AND f.timestamp>=?"
        params.append(after)
    if before:
        sql += " AND f.timestamp<=?"
        params.append(before)
    sql += " GROUP BY f.id ORDER BY f.timestamp DESC LIMIT ?"
    params.append(max(1, min(limit, 500)))
    result = db.rows(sql, params)
    for item in result:
        item["image_path"] = bool(item.get("image_path"))
    return result


class EventStatusUpdate(BaseModel):
    status: str = Field(pattern="^(open|acknowledged|dismissed)$")


@app.get("/api/events")
def events(session_id: str = ""):
    return _all_events(session_id)


@app.patch("/api/events/{event_id}")
def update_event_status(event_id: str, body: EventStatusUpdate):
    existing = db.row("SELECT id FROM events WHERE id=?", (event_id,))
    if not existing:
        raise HTTPException(404, "Event not found")
    with db.connect() as con:
        con.execute("UPDATE events SET status=? WHERE id=?", (body.status, event_id))
    return {"ok": True, "id": event_id, "status": body.status}


@app.get("/api/telemetry")
def telemetry(session_id: str = ""):
    if session_id:
        return db.rows("SELECT * FROM telemetry WHERE session_id=? ORDER BY timestamp ASC LIMIT 100", (session_id,))
    return db.rows("SELECT * FROM telemetry ORDER BY timestamp ASC LIMIT 100")


@app.post("/api/telemetry")
def telemetry_ingest(data: dict):
    sid = data.get("session_id") or "demo-session"
    if not db.row("SELECT id FROM sessions WHERE id=?", (sid,)):
        raise HTTPException(404, "Unknown session")
    try:
        result = add_telemetry(sid, data, "live")
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc))
    return {"ok": True, **result}


@app.post("/api/simulate")
def simulate(scenario: str = Query(default="patrol", pattern="^(patrol|midnight_person|telemetry_fault)$")):
    """Advance a clearly labelled simulated patrol observation or test scenario."""
    sid = "demo-session"
    latest = db.row("SELECT COUNT(*) n FROM frames WHERE session_id=?", (sid,))["n"]
    i = latest + 1
    lat = SITE_LAT + i * 0.00008
    lon = SITE_LON + i * 0.00005

    if scenario == "telemetry_fault":
        ts = now_iso()
        result = add_telemetry(
            sid,
            {"timestamp": ts, "latitude": None, "longitude": None, "altitude": 620, "speed": 48, "status": "fault", "zone": "Perimeter"},
            source="simulated",
        )
        return {"scenario": scenario, "source": "simulated", **result}

    if scenario == "midnight_person":
        midnight_dt = datetime.now(timezone.utc).replace(hour=0, minute=15, second=min(59, i % 60), microsecond=0)
        ts = midnight_dt.isoformat(timespec="seconds")
        frame_id = f"demo-mid-{uuid.uuid4().hex[:6]}"
        label, zone = "Person", "Main Gate"
        desc = "SIMULATED: Person spotted near Main Gate at midnight (00:15 UTC); test scenario for after-hours rule."
    else:
        ts = now_iso()
        frame_id = f"demo-live-{uuid.uuid4().hex[:6]}"
        label, zone = "Car", "Main Gate"
        desc = "SIMULATED patrol frame; sample observation generated locally."

    with db.connect() as con:
        con.execute(
            "INSERT INTO frames(id,session_id,frame_no,timestamp,latitude,longitude,altitude,speed,drone_status,zone,description,source) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (frame_id, sid, i * 30, ts, lat, lon, 38.0, 4.2, "active", zone, desc, "simulated"),
        )
        con.execute(
            "INSERT INTO objects(frame_id,label,confidence,track_id,attributes) VALUES(?,?,?,?,?)",
            (frame_id, label, 0.91, f"track-{label.lower()}-01", json.dumps({"zone": zone, "simulated": True})),
        )
        db.sync_frame_fts(con, frame_id)

    add_telemetry(sid, {"timestamp": ts, "latitude": lat, "longitude": lon, "altitude": 38.0, "speed": 4.2, "status": "active", "zone": zone})
    created = analyze_events(sid)
    return {"frame_id": frame_id, "scenario": scenario, "events_created": created, "source": "simulated"}


@app.post("/api/upload")
async def upload_video(file: UploadFile = File(...)):
    suffix = Path(file.filename or "video.mp4").suffix.lower()
    if suffix not in {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v"}:
        raise HTTPException(415, "Upload an MP4, MOV, AVI, MKV or WebM video.")
    sid = "upload-" + uuid.uuid4().hex[:10]
    target = UPLOAD_DIR / (sid + suffix)
    size = 0
    try:
        with target.open("wb") as out:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_UPLOAD_MB * 1024 * 1024:
                    raise HTTPException(413, f"Video exceeds {MAX_UPLOAD_MB} MB limit.")
                out.write(chunk)
        with db.connect() as con:
            con.execute(
                "INSERT INTO sessions(id,name,source,started_at,status) VALUES(?,?,?,?,?)",
                (sid, file.filename or sid, "uploaded_video", now_iso(), "processing"),
            )
        stats = extract_video(target, sid)
        with db.connect() as con:
            con.execute("UPDATE sessions SET status='complete' WHERE id=?", (sid,))
        created = analyze_events(sid)
        return {"session_id": sid, "filename": file.filename, "bytes": size, "events_created": created, **stats}
    except HTTPException:
        raise
    except Exception as exc:
        log.exception("Video processing failed")
        if db.row("SELECT id FROM sessions WHERE id=?", (sid,)):
            with db.connect() as con:
                con.execute("UPDATE sessions SET status='failed' WHERE id=?", (sid,))
        raise HTTPException(422, f"Video processing failed: {exc}")


class ChatRequest(BaseModel):
    question: str = Field(min_length=2, max_length=1000)


@app.post("/api/chat")
def chat(request: ChatRequest):
    all_frames = _all_frames_with_objects()
    all_events = _all_events()
    counts = db.rows("SELECT label, COUNT(*) count FROM objects GROUP BY label ORDER BY count DESC")
    return answer_question(request.question, all_frames, all_events, counts)


@app.get("/api/report")
def report():
    overview_data = overview()
    events_data = _all_events()
    return {
        "generated_at": now_iso(),
        "session_count": len(overview_data["sessions"]),
        "frames": overview_data["frames"],
        "objects": overview_data["objects"],
        "object_counts": overview_data["labels"],
        "events": events_data,
        "one_sentence_summary": overview_data["summary"],
        "summary": (
            f"{overview_data['frames']} indexed frames and {len(events_data)} review event(s). "
            "Findings are grounded in stored frame observations; simulated data is labelled at source."
        ),
        "recommendations": [
            "Review each high or medium severity event against its linked evidence frames.",
            "Set YOLO_MODEL to local weights for object detection on uploaded videos (CPU-ready, zero API cost).",
            "Optionally set OLLAMA_URL for local open-source LLM synthesis with no cloud cost.",
        ],
    }
