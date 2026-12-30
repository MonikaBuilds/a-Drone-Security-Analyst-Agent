"""Detection, IoU tracking, indexing, telemetry alignment, and rule correlation."""
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from . import db
from .config import SITE_LAT, SITE_LON, UPLOAD_DIR, YOLO_MODEL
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
                    results = model.predict(image, conf=0.12, imgsz=960, verbose=False)[0]
                    names = results.names
                    dets = []
                    # Filter to security-relevant COCO classes to reduce nadir domain-shift false positives
                    security_classes = {"person", "car", "truck", "bus", "motorcycle", "bicycle"}
                    for box in results.boxes:
                        label = names[int(box.cls[0])]
                        if label.lower() not in security_classes:
                            continue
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


def _generate_sample_frame_image(frame_id: str, label: str, zone: str, ts_label: str, alt: float, speed: float, bbox: list[int], is_night: bool = False) -> str | None:
    """Create a clean, realistic sample aerial JPEG thumbnail with HUD overlay for demos."""
    try:
        import cv2
        import numpy as np

        w, h = 640, 360
        bg_color = (26, 30, 38) if is_night else (58, 72, 62)
        img = np.full((h, w, 3), bg_color, dtype=np.uint8)

        # Subtle asphalt road / perimeter lane
        road_color = (42, 46, 54) if is_night else (82, 86, 92)
        cv2.rectangle(img, (0, 145), (w, 255), road_color, -1)
        # Dashed lane markings
        for x in range(10, w, 48):
            cv2.rectangle(img, (x, 198), (x + 26, 202), (170, 175, 180) if not is_night else (95, 100, 110), -1)

        # Subtle gate / structure outline
        struct_color = (52, 58, 70) if is_night else (102, 112, 106)
        cv2.rectangle(img, (38, 46), (190, 128), struct_color, -1)
        cv2.rectangle(img, (38, 46), (190, 128), (130, 140, 145), 1)
        cv2.putText(img, zone.upper(), (50, 92), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (215, 225, 225), 1, cv2.LINE_AA)

        # Draw stylized object silhouette inside bbox
        x1, y1, x2, y2 = bbox
        obj_fill = (180, 110, 65) if label.lower() in {"car", "truck", "motorcycle"} else (185, 190, 200)
        if label.lower() == "person":
            cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
            cv2.circle(img, (cx, y1 + 14), 10, obj_fill, -1)
            cv2.rectangle(img, (cx - 12, y1 + 26), (cx + 12, y2 - 6), obj_fill, -1)
        else:
            cv2.rectangle(img, (x1 + 6, y1 + 8), (x2 - 6, y2 - 8), obj_fill, -1)
            cv2.rectangle(img, (x1 + 14, y1 + 14), (x2 - 14, y2 - 14), (60, 70, 85), 1)

        # Top HUD bar
        cv2.rectangle(img, (0, 0), (w, 30), (16, 22, 30), -1)
        hud_left = f"AEGIS SAMPLE CAM  |  {zone.upper()}  |  {ts_label}"
        hud_right = f"ALT {alt:.0f}m  SPD {speed:.1f}m/s"
        cv2.putText(img, hud_left, (12, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.44, (220, 232, 240), 1, cv2.LINE_AA)
        cv2.putText(img, hud_right, (w - 165, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.44, (120, 220, 185), 1, cv2.LINE_AA)

        out_path = UPLOAD_DIR / f"{frame_id}.jpg"
        if cv2.imwrite(str(out_path), img, [int(cv2.IMWRITE_JPEG_QUALITY), 88]):
            return str(out_path)
    except Exception:
        log.debug("Sample image generation skipped for %s", frame_id)
    return None


def seed_demo():
    """Create rich, realistic sample data using real aerial photographs so no view is blank."""
    if db.row("SELECT id FROM sessions WHERE id='demo-session'"):
        return
    base = datetime.now(UTC).replace(hour=14, minute=0, second=0, microsecond=0)
    samples_dir = Path(__file__).resolve().parent.parent / "static" / "samples"
    # Note: image_path points to real downloaded CC/Pexels/Unsplash aerial photos copied into UPLOAD_DIR
    samples = [
        ("demo-f001", "Car", 0.94, "track-car-01", "North Lot", 0, 0.00000, 0.00000, 38.0, 4.4, [375, 290, 465, 330], False, "Overhead sweep of North Lot showing active vehicle parking."),
        ("demo-f002", "Vehicle", 0.89, "track-veh-02", "East Access", 6, 0.00045, 0.00030, 35.0, 5.1, [810, 470, 945, 535], False, "East Access perimeter road and industrial fence line."),
        ("demo-f003", "Car", 0.97, "track-car-01", "Main Gate", 12, 0.00090, 0.00080, 34.0, 4.2, [365, 268, 595, 380], False, "White coupe stationary in Main Gate lane during perimeter sweep."),
        ("demo-f004", "Person", 0.93, "track-person-02", "Garage", 18, 0.00120, 0.00035, 36.5, 4.8, [295, 360, 345, 410], False, "Person observed near parked vehicles in Garage courtyard."),
        ("demo-f005", "Car", 0.92, "track-car-01", "West Deck", 24, 0.00070, -0.00045, 42.0, 6.1, [680, 290, 790, 380], False, "High-altitude sweep of West Deck exit lanes; normal vehicle flow."),
        ("demo-f006", "Van", 0.91, "track-van-03", "South Bay", 30, -0.00020, -0.00025, 39.0, 5.4, [590, 82, 690, 162], False, "White utility van angled across bay; sedan passing center lane."),
        ("demo-f007", "Car", 0.95, "track-car-04", "Night Lot", -825, 0.00018, 0.00014, 32.0, 3.6, [520, 210, 760, 390], True, "After-hours vehicle presence detected under floodlights at 00:15 UTC."),
    ]
    with db.connect() as con:
        con.execute(
            "INSERT INTO sessions(id,name,source,started_at,status) VALUES(?,?,?,?,?)",
            ("demo-session", "North Perimeter · Demo", "simulated", base.isoformat(timespec="seconds"), "complete"),
        )
        for idx, (fid, label, conf, track, zone, offset_m, dlat, dlon, alt, spd, bbox, is_night, desc) in enumerate(samples):
            ts_dt = base + timedelta(minutes=offset_m)
            ts = ts_dt.isoformat(timespec="seconds")
            lat, lon = SITE_LAT + dlat, SITE_LON + dlon
            src_img = samples_dir / f"{fid}.jpg"
            img_path = None
            if src_img.is_file():
                target_img = UPLOAD_DIR / f"{fid}.jpg"
                target_img.write_bytes(src_img.read_bytes())
                img_path = str(target_img)
            con.execute(
                "INSERT INTO frames(id,session_id,frame_no,timestamp,latitude,longitude,altitude,speed,drone_status,zone,description,source,image_path) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (fid, "demo-session", idx * 30, ts, lat, lon, alt, spd, "active", zone, desc, "simulated", img_path),
            )
            con.execute(
                "INSERT INTO objects(frame_id,label,confidence,track_id,attributes) VALUES(?,?,?,?,?)",
                (fid, label, conf, track, json.dumps({"zone": zone, "bbox": bbox, "simulated": True})),
            )
            con.execute(
                "INSERT INTO telemetry(session_id,timestamp,latitude,longitude,altitude,speed,status,source) VALUES(?,?,?,?,?,?,?,?)",
                ("demo-session", ts, lat, lon, alt, spd, "active", "simulated"),
            )
            db.sync_frame_fts(con, fid)

        # Open high-severity after-hours vehicle alert (aligned 1:1 with demo-f007 Car)
        ev_high = uuid.uuid4().hex[:8]
        con.execute(
            """INSERT INTO events(
                id,session_id,kind,severity,title,detail,rule,risk_score,
                created_at,latitude,longitude,incident_id,frame_ids,track_key,status,source
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                ev_high, "demo-session", "after_hours_vehicle", "high",
                "After-hours vehicle at Night Lot",
                "Unscheduled vehicle detected at 00:15 UTC under floodlights (restricted window 22:00–06:00 UTC). Immediate review recommended.",
                "Vehicle detected during after-hours (22:00–06:00 UTC)", 82,
                (base + timedelta(minutes=-825)).isoformat(timespec="seconds"),
                SITE_LAT + 0.00018, SITE_LON + 0.00014, "demo-inc-high",
                json.dumps(["demo-f007"]), "car:track-car-04", "open", "simulated",
            ),
        )

        # Open medium repeated-sighting alert
        ev_rep = uuid.uuid4().hex[:8]
        con.execute(
            """INSERT INTO events(
                id,session_id,kind,severity,title,detail,rule,risk_score,
                created_at,latitude,longitude,incident_id,frame_ids,track_key,status,source
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                ev_rep, "demo-session", "repeated_sighting", "medium",
                "Repeated vehicle sightings · Main Gate",
                "Track 'track-car-01' appeared in 3 observations across North Lot, Main Gate, and West Deck.",
                "Repeated track observed in 3+ sampled frames", 66,
                (base + timedelta(minutes=18)).isoformat(timespec="seconds"),
                SITE_LAT + 0.00090, SITE_LON + 0.00080, "demo-inc-rep",
                json.dumps(["demo-f003", "demo-f001", "demo-f005"]), "car:track-car-01", "open", "simulated",
            ),
        )

        # Pre-seeded ACKNOWLEDGED alert
        ev_ack = uuid.uuid4().hex[:8]
        ack_ts = (base + timedelta(minutes=18)).isoformat(timespec="seconds")
        con.execute(
            """INSERT INTO events(
                id,session_id,kind,severity,title,detail,rule,risk_score,
                created_at,latitude,longitude,incident_id,frame_ids,track_key,status,updated_at,source
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                ev_ack, "demo-session", "zone_entry", "medium",
                "Person near Garage courtyard",
                "Person observed standing beside parked vehicles during daytime sweep.",
                "Person proximity check in Garage zone", 46,
                ack_ts, SITE_LAT + 0.00120, SITE_LON + 0.00035, "demo-inc-ack",
                json.dumps(["demo-f004"]), "person:track-person-02", "acknowledged", ack_ts, "simulated",
            ),
        )
        con.execute(
            "INSERT INTO event_audit(event_id, old_status, new_status, note, changed_at) VALUES(?,?,?,?,?)",
            (ev_ack, "open", "acknowledged", "Verified as facility staff during shift change.", ack_ts),
        )

        # Pre-seeded DISMISSED alert
        ev_dis = uuid.uuid4().hex[:8]
        dis_ts = (base + timedelta(minutes=30)).isoformat(timespec="seconds")
        con.execute(
            """INSERT INTO events(
                id,session_id,kind,severity,title,detail,rule,risk_score,
                created_at,latitude,longitude,incident_id,frame_ids,track_key,status,updated_at,source
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                ev_dis, "demo-session", "zone_entry", "low",
                "Utility van parked at South Bay",
                "White utility van parked across loading bay lane during maintenance window.",
                "Bay obstruction check", 24,
                dis_ts, SITE_LAT - 0.00020, SITE_LON - 0.00025, "demo-inc-dis",
                json.dumps(["demo-f006"]), "van:track-van-03", "dismissed", dis_ts, "simulated",
            ),
        )
        con.execute(
            "INSERT INTO event_audit(event_id, old_status, new_status, note, changed_at) VALUES(?,?,?,?,?)",
            (ev_dis, "open", "dismissed", "Authorized contractor maintenance vehicle.", dis_ts),
        )
