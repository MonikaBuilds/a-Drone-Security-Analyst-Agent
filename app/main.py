import asyncio
import json
import logging
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from fastapi import BackgroundTasks, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from . import db
from .agent import run_analyst_agent
from .ai_providers import generate_one_sentence_summary, ollama_status
from .config import MAX_UPLOAD_MB, ROOT, SITE_LAT, SITE_LON, UPLOAD_DIR
from .engine import add_telemetry, analyze_events, detector_status, extract_video, now_iso, seed_demo

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("security-analyst")
app = FastAPI(title="Aegis · Drone Security Analyst", version="2.1.0")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")

# Lightweight in-process SSE broadcast hub (zero external broker required)
_subscribers: set[asyncio.Queue] = set()


def _broadcast(event_type: str, payload: dict | None = None):
    msg = json.dumps({"type": event_type, "data": payload or {}, "at": now_iso()})
    for q in list(_subscribers):
        try:
            q.put_nowait(msg)
        except asyncio.QueueFull:
            pass


@app.get("/api/stream")
async def event_stream(request: Request):
    """Server-Sent Events stream pushing live telemetry, alert, and job updates."""
    queue: asyncio.Queue = asyncio.Queue(maxsize=64)
    _subscribers.add(queue)

    async def generator():
        try:
            yield f"data: {json.dumps({'type': 'connected', 'at': now_iso()})}\n\n"
            while not await request.is_disconnected():
                try:
                    data = await asyncio.wait_for(queue.get(), timeout=20.0)
                    yield f"data: {data}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            _subscribers.discard(queue)

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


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


def _frames_with_objects(session_id: str = ""):
    if session_id:
        return db.rows(
            "SELECT f.*, GROUP_CONCAT(o.label, ', ') objects FROM frames f "
            "LEFT JOIN objects o ON o.frame_id=f.id WHERE f.session_id=? GROUP BY f.id ORDER BY f.timestamp",
            (session_id,),
        )
    return db.rows(
        "SELECT f.*, GROUP_CONCAT(o.label, ', ') objects FROM frames f "
        "LEFT JOIN objects o ON o.frame_id=f.id GROUP BY f.id ORDER BY f.timestamp"
    )


def _label_counts(session_id: str = ""):
    if session_id:
        return db.rows(
            "SELECT o.label, COUNT(*) count FROM objects o JOIN frames f ON f.id=o.frame_id "
            "WHERE f.session_id=? GROUP BY o.label ORDER BY count DESC",
            (session_id,),
        )
    return db.rows("SELECT label, COUNT(*) count FROM objects GROUP BY label ORDER BY count DESC")


def _all_events(session_id: str = "", status: str = ""):
    sql = "SELECT * FROM events WHERE 1=1"
    params = []
    if session_id:
        sql += " AND session_id=?"
        params.append(session_id)
    if status:
        sql += " AND COALESCE(status, 'open')=?"
        params.append(status)
    sql += " ORDER BY created_at DESC"
    result = db.rows(sql, params)
    # Attach human-readable evidence metadata (no cryptic ID-only chips in UI)
    frame_lookup = {
        r["id"]: r
        for r in db.rows(
            "SELECT f.id, f.timestamp, f.zone, GROUP_CONCAT(o.label, ', ') objects "
            "FROM frames f LEFT JOIN objects o ON o.frame_id=f.id GROUP BY f.id"
        )
    }
    for ev in result:
        fids = json.loads(ev["frame_ids"] or "[]")
        ev["frame_ids"] = fids
        ev["status"] = ev.get("status") or "open"
        ev["evidence_frames"] = [
            {
                "frame_id": fid,
                "timestamp": frame_lookup[fid]["timestamp"],
                "zone": frame_lookup[fid]["zone"] or "Perimeter",
                "objects": frame_lookup[fid]["objects"] or "Unclassified",
            }
            for fid in fids
            if fid in frame_lookup
        ]
    return result


@app.get("/api/sessions/{session_id}")
def session_detail(session_id: str):
    item = db.row("SELECT * FROM sessions WHERE id=?", (session_id,))
    if not item:
        raise HTTPException(404, "Session not found")
    frame_count = db.row("SELECT COUNT(*) n FROM frames WHERE session_id=?", (session_id,))["n"]
    event_count = db.row("SELECT COUNT(*) n FROM events WHERE session_id=?", (session_id,))["n"]
    has_video = any((UPLOAD_DIR / f"{session_id}{ext}").is_file() for ext in (".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v"))
    return {**item, "frames": frame_count, "events": event_count, "has_video": has_video}


@app.get("/api/sessions/{session_id}/video")
def session_video(session_id: str):
    for ext in (".mp4", ".webm", ".mov", ".m4v", ".avi", ".mkv"):
        p = (UPLOAD_DIR / f"{session_id}{ext}").resolve()
        if UPLOAD_DIR.resolve() in p.parents and p.is_file():
            media = "video/mp4" if ext in (".mp4", ".m4v") else "video/webm" if ext == ".webm" else "application/octet-stream"
            return FileResponse(p, media_type=media)
    raise HTTPException(404, "No video file stored for this session")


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
        raise HTTPException(404, "No stored image for this frame.")
    raw = str(item["image_path"])
    # Cross-platform resolve: Windows DB paths work seamlessly on Linux Render
    fname = raw.replace("\\", "/").split("/")[-1]
    path = (UPLOAD_DIR / fname).resolve()
    if UPLOAD_DIR.resolve() not in path.parents or not path.is_file():
        path = Path(raw).resolve()
    if not path.is_file():
        raise HTTPException(404, "Frame image unavailable")
    return FileResponse(path, media_type="image/jpeg")


@app.get("/api/overview")
def overview(session_id: str = ""):
    sessions = db.rows("SELECT * FROM sessions ORDER BY started_at DESC")
    frames_list = _frames_with_objects(session_id)
    labels = _label_counts(session_id)
    events_list = _all_events(session_id)
    if session_id:
        telemetry_rows = db.rows(
            "SELECT * FROM telemetry WHERE session_id=? ORDER BY timestamp DESC LIMIT 1",
            (session_id,),
        )
    else:
        telemetry_rows = db.rows("SELECT * FROM telemetry ORDER BY timestamp DESC LIMIT 1")
    summary_data = generate_one_sentence_summary(frames_list, labels, events_list)
    return {
        "site": {"name": "North Perimeter", "lat": SITE_LAT, "lon": SITE_LON},
        "sessions": sessions,
        "active_session": session_id,
        "frames": len(frames_list),
        "objects": sum(c["count"] for c in labels),
        "open_events": sum(1 for e in events_list if e["status"] == "open"),
        "events": events_list,
        "telemetry": telemetry_rows[0] if telemetry_rows else None,
        "labels": labels,
        "summary": summary_data["summary"],
        "assistant": ollama_status(),
        "detector": detector_status(),
    }


@app.get("/api/summary")
def summary(session_id: str = ""):
    return generate_one_sentence_summary(
        _frames_with_objects(session_id),
        _label_counts(session_id),
        _all_events(session_id),
    )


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
                    "OR LOWER(COALESCE(f.zone,'')) LIKE ?)"
                )
                params.extend([f"%{t}%"] * 3)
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
    note: str | None = Field(default=None, max_length=500)


class TelemetryPayload(BaseModel):
    session_id: str | None = None
    timestamp: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    altitude: float | None = None
    speed: float | None = None
    status: str = "active"
    zone: str | None = None


@app.get("/api/events")
def events(session_id: str = "", status: str = ""):
    return _all_events(session_id, status)


@app.get("/api/events/{event_id}/audit")
def event_audit(event_id: str):
    if not db.row("SELECT id FROM events WHERE id=?", (event_id,)):
        raise HTTPException(404, "Event not found")
    return db.rows("SELECT * FROM event_audit WHERE event_id=? ORDER BY id DESC", (event_id,))


@app.patch("/api/events/{event_id}")
def update_event_status(event_id: str, body: EventStatusUpdate):
    existing = db.row("SELECT id, COALESCE(status, 'open') AS status FROM events WHERE id=?", (event_id,))
    if not existing:
        raise HTTPException(404, "Event not found")
    updated = now_iso()
    with db.connect() as con:
        con.execute("UPDATE events SET status=?, updated_at=? WHERE id=?", (body.status, updated, event_id))
        con.execute(
            "INSERT INTO event_audit(event_id, old_status, new_status, note, changed_at) VALUES(?,?,?,?,?)",
            (event_id, existing["status"], body.status, body.note, updated),
        )
    _broadcast("alert_updated", {"event_id": event_id, "status": body.status})
    return {"ok": True, "id": event_id, "status": body.status, "updated_at": updated}


@app.get("/api/telemetry")
def telemetry(session_id: str = ""):
    if session_id:
        return db.rows("SELECT * FROM telemetry WHERE session_id=? ORDER BY timestamp ASC LIMIT 100", (session_id,))
    return db.rows("SELECT * FROM telemetry ORDER BY timestamp ASC LIMIT 100")


@app.post("/api/telemetry")
def telemetry_ingest(data: TelemetryPayload):
    sid = data.session_id or "demo-session"
    if not db.row("SELECT id FROM sessions WHERE id=?", (sid,)):
        raise HTTPException(404, "Unknown session")
    try:
        result = add_telemetry(sid, data.model_dump(), "live")
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc))
    _broadcast("telemetry", {"session_id": sid, **result})
    return {"ok": True, **result}


@app.post("/api/simulate")
def simulate(
    background_tasks: BackgroundTasks,
    scenario: str = Query(default="video_patrol", pattern="^(video_patrol|patrol|midnight_person|telemetry_fault)$"),
    session_id: str = Query(default=""),
):
    samples_dir = ROOT / "static" / "samples"

    # Real end-to-end YOLO11n video processing on the bundled surveillance clip (idempotent single session)
    if scenario == "video_patrol":
        src_video = samples_dir / "sample_patrol.mp4"
        if not src_video.is_file():
            raise HTTPException(404, "Bundled sample_patrol.mp4 not found")
        sid = "mixed-patrol-yolo"
        target = UPLOAD_DIR / f"{sid}.mp4"
        target.write_bytes(src_video.read_bytes())
        with db.connect() as con:
            old_fids = [r[0] for r in con.execute("SELECT id FROM frames WHERE session_id=?", (sid,)).fetchall()]
            if old_fids:
                ph = ",".join("?" for _ in old_fids)
                con.execute(f"DELETE FROM objects WHERE frame_id IN ({ph})", old_fids)
                try:
                    con.execute(f"DELETE FROM frames_fts WHERE frame_id IN ({ph})", old_fids)
                except Exception:
                    pass
            con.execute("DELETE FROM event_audit WHERE event_id IN (SELECT id FROM events WHERE session_id=?)", (sid,))
            con.execute("DELETE FROM events WHERE session_id=?", (sid,))
            con.execute("DELETE FROM telemetry WHERE session_id=?", (sid,))
            con.execute("DELETE FROM frames WHERE session_id=?", (sid,))
            con.execute("DELETE FROM sessions WHERE id=?", (sid,))
            con.execute(
                "INSERT INTO sessions(id,name,source,started_at,status) VALUES(?,?,?,?,?)",
                (sid, "VisDrone Aerial · Moving Drone", "uploaded_video", now_iso(), "processing"),
            )
        background_tasks.add_task(_process_uploaded_video_with_telemetry, target, sid)
        return {"session_id": sid, "scenario": scenario, "status": "processing", "source": "uploaded_video"}

    # Stay inside the user's currently active session instead of unexpectedly jumping back to demo-session!
    sid = session_id if (session_id and db.row("SELECT id FROM sessions WHERE id=?", (session_id,))) else "demo-session"
    if not db.row("SELECT id FROM sessions WHERE id=?", (sid,)):
        seed_demo()
    latest = db.row("SELECT COUNT(*) n FROM frames WHERE session_id=?", (sid,))["n"]
    i = latest + 1
    lat = SITE_LAT + (i % 6) * 0.00022
    lon = SITE_LON + (i % 5) * 0.00018

    if scenario == "telemetry_fault":
        ts = now_iso()
        result = add_telemetry(
            sid,
            {"timestamp": ts, "latitude": SITE_LAT + 0.0003, "longitude": SITE_LON - 0.0002, "altitude": 620, "speed": 48, "status": "fault", "zone": "Perimeter"},
            source="simulated",
        )
        _broadcast("simulation", {"scenario": scenario, "session_id": sid, **result})
        return {"scenario": scenario, "session_id": sid, "frame_id": result.get("linked_frame_id"), "source": "simulated", **result}

    if scenario == "midnight_person":
        midnight_dt = datetime.now(timezone.utc).replace(hour=0, minute=15, second=min(59, i % 60), microsecond=0)
        ts = midnight_dt.isoformat(timespec="seconds")
        frame_id = f"demo-mid-{uuid.uuid4().hex[:6]}"
        label, zone = "Person", "Night Lot"
        desc = "After-hours person alert triggered near Night Lot."
        src_img = samples_dir / "demo-f007.jpg"
        bbox = [520, 210, 760, 390]
    else:
        ts = now_iso()
        frame_id = f"demo-live-{uuid.uuid4().hex[:6]}"
        label, zone = "Car", "Main Gate"
        desc = "Vehicle moving along Main Gate perimeter."
        src_img = samples_dir / "demo-f003.jpg"
        bbox = [365, 268, 595, 380]

    img_path = None
    if src_img.is_file():
        dst_img = UPLOAD_DIR / f"{frame_id}.jpg"
        dst_img.write_bytes(src_img.read_bytes())
        img_path = str(dst_img)

    with db.connect() as con:
        con.execute(
            "INSERT INTO frames(id,session_id,frame_no,timestamp,latitude,longitude,altitude,speed,drone_status,zone,description,source,image_path) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (frame_id, sid, i * 30, ts, lat, lon, 38.0, 4.4, "active", zone, desc, "simulated", img_path),
        )
        con.execute(
            "INSERT INTO objects(frame_id,label,confidence,track_id,attributes) VALUES(?,?,?,?,?)",
            (frame_id, label, 0.91, f"track-{label.lower()}-01", json.dumps({"zone": zone, "bbox": bbox, "simulated": True})),
        )
        db.sync_frame_fts(con, frame_id)

    add_telemetry(sid, {"timestamp": ts, "latitude": lat, "longitude": lon, "altitude": 38.0, "speed": 4.4, "status": "active", "zone": zone})
    created = analyze_events(sid)
    _broadcast("simulation", {"scenario": scenario, "session_id": sid, "frame_id": frame_id, "events_created": created})
    return {"frame_id": frame_id, "session_id": sid, "scenario": scenario, "events_created": created, "source": "simulated"}


def _process_uploaded_video_with_telemetry(target: Path, sid: str):
    """Run real YOLO11n inference and attach simulated flight telemetry to each sampled frame."""
    try:
        extract_video(target, sid, sample_seconds=0.8, zone="North Access")
        frames = db.rows("SELECT id, timestamp FROM frames WHERE session_id=? ORDER BY timestamp ASC", (sid,))
        for idx, f in enumerate(frames):
            lat = SITE_LAT + (idx % 6) * 0.00025
            lon = SITE_LON + (idx % 5) * 0.00020
            alt = round(34.0 + (idx % 4) * 2.5, 1)
            spd = round(4.0 + (idx % 3) * 0.9, 1)
            add_telemetry(
                sid,
                {"timestamp": f["timestamp"], "latitude": lat, "longitude": lon, "altitude": alt, "speed": spd, "status": "active", "zone": "North Access"},
                source="live_video",
            )
        with db.connect() as con:
            con.execute("UPDATE sessions SET status='complete' WHERE id=?", (sid,))
        created = analyze_events(sid)
        _broadcast("upload_complete", {"session_id": sid, "events_created": created})
    except Exception:
        log.exception("Background YOLO video processing failed for session %s", sid)
        with db.connect() as con:
            con.execute("UPDATE sessions SET status='failed' WHERE id=?", (sid,))
        _broadcast("upload_failed", {"session_id": sid})


def _process_uploaded_video(target: Path, sid: str):
    try:
        extract_video(target, sid)
        with db.connect() as con:
            con.execute("UPDATE sessions SET status='complete' WHERE id=?", (sid,))
        created = analyze_events(sid)
        _broadcast("upload_complete", {"session_id": sid, "events_created": created})
    except Exception:
        log.exception("Background video processing failed for session %s", sid)
        with db.connect() as con:
            con.execute("UPDATE sessions SET status='failed' WHERE id=?", (sid,))
        _broadcast("upload_failed", {"session_id": sid})


@app.post("/api/upload", status_code=202)
async def upload_video(background_tasks: BackgroundTasks, file: UploadFile = File(...)):
    suffix = Path(file.filename or "video.mp4").suffix.lower()
    if suffix not in {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v"}:
        raise HTTPException(415, "Upload an MP4, MOV, AVI, MKV or WebM video.")
    sid = "upload-" + uuid.uuid4().hex[:10]
    target = UPLOAD_DIR / (sid + suffix)
    size = 0
    with target.open("wb") as out:
        while chunk := await file.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_UPLOAD_MB * 1024 * 1024:
                out.close()
                target.unlink(missing_ok=True)
                raise HTTPException(413, f"Video exceeds {MAX_UPLOAD_MB} MB limit.")
            out.write(chunk)
    with db.connect() as con:
        con.execute(
            "INSERT INTO sessions(id,name,source,started_at,status) VALUES(?,?,?,?,?)",
            (sid, file.filename or sid, "uploaded_video", now_iso(), "processing"),
        )
    background_tasks.add_task(_process_uploaded_video, target, sid)
    return {"session_id": sid, "filename": file.filename, "bytes": size, "status": "processing"}


class ChatRequest(BaseModel):
    question: str = Field(min_length=2, max_length=1000)
    session_id: str = ""


@app.post("/api/chat")
def chat(request: ChatRequest):
    return run_analyst_agent(request.question, session_id=request.session_id)


@app.get("/api/report")
def report(session_id: str = ""):
    ov = overview(session_id)
    ev = ov["events"]
    return {
        "generated_at": now_iso(),
        "session_id": session_id or "all",
        "session_count": len(ov["sessions"]),
        "frames": ov["frames"],
        "objects": ov["objects"],
        "open_events": ov["open_events"],
        "acknowledged_events": sum(1 for e in ev if e["status"] == "acknowledged"),
        "dismissed_events": sum(1 for e in ev if e["status"] == "dismissed"),
        "object_counts": ov["labels"],
        "events": ev,
        "one_sentence_summary": ov["summary"],
        "recommendations": [
            "Review open high-severity alerts against their supporting frames.",
            "Confirm patrol coverage during after-hours windows (22:00–06:00 UTC).",
            "Upload site-specific drone footage to calibrate detection thresholds.",
        ],
    }
