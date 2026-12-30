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
    """Create rich, clearly labelled sample data once so no demo tab is ever blank."""
    if db.row("SELECT id FROM sessions WHERE id='demo-session'"):
        return
    base = datetime.now(UTC).replace(hour=14, minute=0, second=0, microsecond=0)
    samples = [
        # (frame_id, label, conf, track, zone, ts_offset_min, dlat, dlon, alt, speed, bbox, is_night, desc)
        ("demo-f001", "Car", 0.93, "track-car-01", "Main Gate", 0, 0.00000, 0.00000, 34.0, 4.2, [210, 162, 340, 232], False, "Blue sedan entering Main Gate driveway."),
        ("demo-f002", "Person", 0.88, "track-person-02", "Main Gate", 6, 0.00045, 0.00030, 38.5, 5.1, [270, 148, 318, 238], False, "Pedestrian walking past Main Gate checkpoint."),
        ("demo-f003", "Car", 0.91, "track-car-01", "Main Gate", 12, 0.00090, 0.00080, 42.0, 6.2, [260, 162, 390, 232], False, "Same blue sedan spotted idling near Main Gate."),
        ("demo-f004", "Car", 0.90, "track-car-01", "Main Gate", 18, 0.00120, 0.00035, 36.0, 4.8, [300, 162, 430, 232], False, "Repeated sighting of track-car-01 at Main Gate."),
        ("demo-f005", "Truck", 0.87, "track-truck-03", "Garage", 24, 0.00070, -0.00045, 41.0, 5.4, [330, 152, 500, 240], False, "Delivery truck parked near Garage loading bay."),
        ("demo-f006", "Motorcycle", 0.84, "track-moto-04", "East Fence", 30, -0.00020, -0.00025, 35.5, 4.0, [225, 168, 305, 234], False, "Maintenance motorcycle traveling along East Fence."),
        ("demo-f007", "Person", 0.92, "track-person-05", "Main Gate", -825, 0.00018, 0.00014, 32.0, 3.6, [315, 146, 365, 238], True, "Person observed near Main Gate during after-hours window."),
    ]
    with db.connect() as con:
        con.execute(
            "INSERT INTO sessions(id,name,source,started_at,status) VALUES(?,?,?,?,?)",
            ("demo-session", "Perimeter patrol · demo", "simulated", base.isoformat(timespec="seconds"), "complete"),
        )
        for idx, (fid, label, conf, track, zone, offset_m, dlat, dlon, alt, spd, bbox, is_night, desc) in enumerate(samples):
            ts_dt = base + timedelta(minutes=offset_m)
            ts = ts_dt.isoformat(timespec="seconds")
            lat, lon = SITE_LAT + dlat, SITE_LON + dlon
            img_path = _generate_sample_frame_image(fid, label, zone, ts_dt.strftime("%H:%M UTC"), alt, spd, bbox, is_night=is_night)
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

        # Open high-severity after-hours person alert
        ev_high = uuid.uuid4().hex[:8]
        con.execute(
            """INSERT INTO events(
                id,session_id,kind,severity,title,detail,rule,risk_score,
                created_at,latitude,longitude,incident_id,frame_ids,track_key,status,source
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                ev_high, "demo-session", "after_hours_person", "high",
                "Person detected after hours near Main Gate",
                "A person observation was recorded at 00:15 UTC near Main Gate (restricted window 22:00–06:00 UTC). Review footage immediately.",
                "Person observed during after-hours (22:00–06:00 UTC)", 85,
                (base + timedelta(minutes=-825)).isoformat(timespec="seconds"),
                SITE_LAT + 0.00018, SITE_LON + 0.00014, "demo-inc-high",
                json.dumps(["demo-f007"]), "person:track-person-05", "open", "simulated",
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
                "Repeated Car sightings near Main Gate",
                "Track 'track-car-01' appeared in 3 observations across the patrol. Review frames to confirm authorized access.",
                "Repeated track observed in 3+ sampled frames", 66,
                (base + timedelta(minutes=18)).isoformat(timespec="seconds"),
                SITE_LAT + 0.00090, SITE_LON + 0.00080, "demo-inc-rep",
                json.dumps(["demo-f001", "demo-f003", "demo-f004"]), "car:track-car-01", "open", "simulated",
            ),
        )

        # Pre-seeded ACKNOWLEDGED alert (so Acknowledged tab isn't blank in demo!)
        ev_ack = uuid.uuid4().hex[:8]
        ack_ts = (base + timedelta(minutes=24)).isoformat(timespec="seconds")
        con.execute(
            """INSERT INTO events(
                id,session_id,kind,severity,title,detail,rule,risk_score,
                created_at,latitude,longitude,incident_id,frame_ids,track_key,status,updated_at,source
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                ev_ack, "demo-session", "zone_entry", "medium",
                "Delivery truck at Garage loading bay",
                "Vehicle 'track-truck-03' arrived at Garage loading bay at 14:24 UTC. Scheduled vendor delivery.",
                "Vehicle entry monitored at Garage", 48,
                ack_ts, SITE_LAT + 0.00070, SITE_LON - 0.00045, "demo-inc-ack",
                json.dumps(["demo-f005"]), "truck:track-truck-03", "acknowledged", ack_ts, "simulated",
            ),
        )
        con.execute(
            "INSERT INTO event_audit(event_id, old_status, new_status, note, changed_at) VALUES(?,?,?,?,?)",
            (ev_ack, "open", "acknowledged", "Guard confirmed scheduled delivery van.", ack_ts),
        )

        # Pre-seeded DISMISSED alert (so Dismissed tab isn't blank in demo!)
        ev_dis = uuid.uuid4().hex[:8]
        dis_ts = (base + timedelta(minutes=30)).isoformat(timespec="seconds")
        con.execute(
            """INSERT INTO events(
                id,session_id,kind,severity,title,detail,rule,risk_score,
                created_at,latitude,longitude,incident_id,frame_ids,track_key,status,updated_at,source
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                ev_dis, "demo-session", "zone_entry", "low",
                "Motorcycle patrol along East Fence",
                "Track 'track-moto-04' crossed East Fence perimeter at 14:30 UTC.",
                "Perimeter vehicle motion check", 24,
                dis_ts, SITE_LAT - 0.00020, SITE_LON - 0.00025, "demo-inc-dis",
                json.dumps(["demo-f006"]), "moto:track-moto-04", "dismissed", dis_ts, "simulated",
            ),
        )
        con.execute(
            "INSERT INTO event_audit(event_id, old_status, new_status, note, changed_at) VALUES(?,?,?,?,?)",
            (ev_dis, "open", "dismissed", "Authorized maintenance crew.", dis_ts),
        )
