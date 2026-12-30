"""Detection, IoU tracking, indexing, telemetry alignment, and rule correlation."""
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from . import db
from .config import SITE_LAT, SITE_LON, YOLO_MODEL
from .rules import analyze_events, parse_iso, raise_telemetry_anomaly_event
from .tracker import IoUTracker

log = logging.getLogger(__name__)
UTC = timezone.utc


def now_iso():
    return datetime.now(UTC).isoformat(timespec="seconds")


def detector_status():
    if not YOLO_MODEL:
        return {
            "available": False,
            "mode": "metadata_only",
            "message": "No YOLO_MODEL configured. Uploads are indexed; detections are not fabricated.",
        }
    try:
        from ultralytics import YOLO  # noqa: F401
        weights = Path(YOLO_MODEL)
        if not weights.is_file():
            return {
                "available": False,
                "mode": "metadata_only",
                "message": f"YOLO weights not found: {weights.name}. Uploads are indexed without detections.",
            }
        import torch
        device = "CUDA" if torch.cuda.is_available() else "CPU"
        return {
            "available": True,
            "mode": "yolo",
            "model": weights.stem,
            "device": device,
            "message": f"Loaded {weights.name} · {device} inference (open-source CPU-ready)",
        }
    except Exception as exc:
        return {
            "available": False,
            "mode": "metadata_only",
            "message": f"YOLO is configured but unavailable: {exc}",
        }


def extract_video(path: Path, session_id: str, sample_seconds: float = 2.0, zone: str | None = None):
    """Sample a real video, track objects via IoUTracker, and sync the FTS5 index."""
    import cv2
    status = detector_status()
    model = None
    if status["available"]:
        from ultralytics import YOLO
        model = YOLO(YOLO_MODEL)
    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise ValueError("Video could not be opened. Check its codec and file integrity.")
    fps = capture.get(cv2.CAP_PROP_FPS) or 1.0
    interval = max(1, int(fps * sample_seconds))
    tracker = IoUTracker()
    frame_no, sampled_idx, detected = 0, 0, 0
    started = datetime.now(UTC)

    with db.connect() as con:
        while True:
            ok, image = capture.read()
            if not ok:
                break
            if frame_no % interval == 0:
                timestamp = (started + timedelta(seconds=frame_no / fps)).isoformat(timespec="seconds")
                frame_id = f"{session_id}-f{frame_no:06d}"
                image_path = path.parent / f"{frame_id}.jpg"
                if not cv2.imwrite(str(image_path), image):
                    raise ValueError(f"Could not save sampled frame {frame_no}")
                desc = (
                    f"Video frame {frame_no}; sampled from uploaded footage. "
                    + ("YOLO inference enabled." if model else "No object model configured; visual objects are not asserted.")
                )
                con.execute(
                    "INSERT INTO frames(id,session_id,frame_no,timestamp,zone,description,source,image_path) VALUES(?,?,?,?,?,?,?,?)",
                    (frame_id, session_id, frame_no, timestamp, zone, desc, "uploaded_video", str(image_path)),
                )
                found = []
                if model:
                    results = model.predict(image, verbose=False)[0]
                    names = results.names
                    dets = []
                    for box in results.boxes:
                        label = names[int(box.cls[0])]
                        confidence = float(box.conf[0])
                        bbox = [round(float(x), 2) for x in box.xyxy[0].tolist()]
                        dets.append({"label": label, "confidence": confidence, "bbox": bbox})
                    track_ids = tracker.update(sampled_idx, dets)
                    for det, track_id in zip(dets, track_ids):
                        con.execute(
                            "INSERT INTO objects(frame_id,label,confidence,track_id,attributes) VALUES(?,?,?,?,?)",
                            (
                                frame_id,
                                det["label"],
                                det["confidence"],
                                track_id,
                                json.dumps({"bbox": det["bbox"]}),
                            ),
                        )
                        detected += 1
                        found.append(f"{det['label']} ({det['confidence']:.0%}, {track_id})")
                if found:
                    con.execute(
                        "UPDATE frames SET description=? WHERE id=?",
                        (
                            f"Video frame {frame_no}; detected: {', '.join(found)}. "
                            "Movement and intent are not asserted by this frame classifier.",
                            frame_id,
                        ),
                    )
                db.sync_frame_fts(con, frame_id)
                sampled_idx += 1
            frame_no += 1
    capture.release()
    return {"sampled_frames": sampled_idx, "objects": detected, "detector": status}


def _find_nearest_frame_id(con, session_id: str, target_ts: str) -> str | None:
    """Attach telemetry to the closest frame by timestamp instead of blindly using the newest."""
    target_dt = parse_iso(target_ts)
    rows = con.execute(
        "SELECT id, timestamp FROM frames WHERE session_id=? ORDER BY timestamp ASC",
        (session_id,),
    ).fetchall()
    if not rows:
        return None
    if target_dt is None:
        return rows[-1]["id"]
    best_id = None
    best_delta = None
    for r in rows:
        fdt = parse_iso(r["timestamp"])
        if fdt is None:
            continue
        delta = abs((fdt - target_dt).total_seconds())
        if best_delta is None or delta < best_delta:
            best_delta = delta
            best_id = r["id"]
    return best_id or rows[-1]["id"]


def add_telemetry(session_id: str, payload: dict, source: str = "simulated") -> dict:
    ts = payload.get("timestamp") or now_iso()
    lat, lon = payload.get("latitude"), payload.get("longitude")
    alt, speed = payload.get("altitude"), payload.get("speed")
    status = payload.get("status", "active")
    zone = payload.get("zone")
    anomalies = []
    if lat is None or lon is None:
        anomalies.append("missing_gps")
    if alt is not None and not 0 <= float(alt) <= 500:
        anomalies.append("altitude_out_of_range")
    if speed is not None and not 0 <= float(speed) <= 40:
        anomalies.append("speed_out_of_range")

    created_events = []
    with db.connect() as con:
        con.execute(
            "INSERT INTO telemetry(session_id,timestamp,latitude,longitude,altitude,speed,status,anomaly,source) VALUES(?,?,?,?,?,?,?,?,?)",
            (session_id, ts, lat, lon, alt, speed, status, ", ".join(anomalies) or None, source),
        )
        nearest_frame_id = _find_nearest_frame_id(con, session_id, ts)
        if nearest_frame_id:
            if zone:
                con.execute(
                    "UPDATE frames SET latitude=?,longitude=?,altitude=?,speed=?,drone_status=?,zone=? WHERE id=?",
                    (lat, lon, alt, speed, status, zone, nearest_frame_id),
                )
            else:
                con.execute(
                    "UPDATE frames SET latitude=?,longitude=?,altitude=?,speed=?,drone_status=? WHERE id=?",
                    (lat, lon, alt, speed, status, nearest_frame_id),
                )
            db.sync_frame_fts(con, nearest_frame_id)
        if anomalies:
            created_events = raise_telemetry_anomaly_event(
                con,
                session_id=session_id,
                timestamp=ts,
                anomalies=anomalies,
                latitude=lat,
                longitude=lon,
                altitude=alt,
                speed=speed,
                frame_id=nearest_frame_id,
            )
    return {
        "timestamp": ts,
        "anomalies": anomalies,
        "linked_frame_id": nearest_frame_id,
        "events_created": created_events,
    }


def seed_demo():
    """Create clearly simulated local demo data once, useful for evaluating workflows."""
    if db.row("SELECT id FROM sessions WHERE id='demo-session'"):
        return
    start = datetime.now(UTC).replace(hour=14, minute=0, second=0, microsecond=0)
    samples = [
        ("Car", 0.93, "track-car-01", "Main Gate"),
        ("Person", 0.88, "track-person-02", "Main Gate"),
        ("Car", 0.91, "track-car-01", "Main Gate"),
        ("Car", 0.90, "track-car-01", "Main Gate"),
        ("Truck", 0.85, "track-truck-03", "Garage"),
    ]
    with db.connect() as con:
        con.execute(
            "INSERT INTO sessions(id,name,source,started_at,status) VALUES(?,?,?,?,?)",
            ("demo-session", "Perimeter patrol · demo", "simulated", start.isoformat(timespec="seconds"), "complete"),
        )
        for i, (label, conf, track, zone) in enumerate(samples):
            frame_id = f"demo-f{i+1:03d}"
            ts = (start + timedelta(minutes=i * 7)).isoformat(timespec="seconds")
            lat = SITE_LAT + (i * 0.00012)
            lon = SITE_LON + (i * 0.00009)
            con.execute(
                "INSERT INTO frames(id,session_id,frame_no,timestamp,latitude,longitude,altitude,speed,drone_status,zone,description,source) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    frame_id,
                    "demo-session",
                    i * 30,
                    ts,
                    lat,
                    lon,
                    38.0,
                    4.5,
                    "active",
                    zone,
                    f"SIMULATED: {label} sighting near {zone}; evidence is sample data for interface evaluation.",
                    "simulated",
                ),
            )
            con.execute(
                "INSERT INTO objects(frame_id,label,confidence,track_id,attributes) VALUES(?,?,?,?,?)",
                (frame_id, label, conf, track, json.dumps({"zone": zone, "simulated": True})),
            )
            con.execute(
                "INSERT INTO telemetry(session_id,timestamp,latitude,longitude,altitude,speed,status,source) VALUES(?,?,?,?,?,?,?,?)",
                ("demo-session", ts, lat, lon, 38.0, 4.5, "active", "simulated"),
            )
            db.sync_frame_fts(con, frame_id)
        eid = uuid.uuid4().hex[:8]
        con.execute(
            """INSERT INTO events(
                id,session_id,kind,severity,title,detail,rule,risk_score,
                created_at,latitude,longitude,incident_id,frame_ids,track_key,source
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                eid,
                "demo-session",
                "repeated_sighting",
                "medium",
                "Repeated Car sightings (track-car-01) near Main Gate",
                "The same simulated track appears in three observations across the patrol. This is a repeated sighting pattern; no intent is inferred.",
                "Repeated track observed in 3+ sampled frames",
                66,
                (start + timedelta(minutes=14)).isoformat(timespec="seconds"),
                SITE_LAT,
                SITE_LON,
                "demo-incident",
                json.dumps(["demo-f001", "demo-f003", "demo-f004"]),
                "car:track-car-01",
                "simulated",
            ),
        )
