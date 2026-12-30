"""Detection, indexing, telemetry and explainable incident correlation."""
import json
import logging
import math
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from . import db
from .config import YOLO_MODEL, SITE_LAT, SITE_LON

log = logging.getLogger(__name__)
UTC = timezone.utc

def now_iso():
    return datetime.now(UTC).isoformat(timespec="seconds")

def detector_status():
    if not YOLO_MODEL:
        return {"available": False, "mode": "metadata_only", "message": "No YOLO_MODEL configured. Uploads are indexed; detections are not fabricated."}
    try:
        from ultralytics import YOLO  # optional dependency
        weights = Path(YOLO_MODEL)
        if not weights.is_file():
            return {"available": False, "mode": "metadata_only", "message": f"YOLO weights not found: {weights.name}. Uploads are indexed without detections."}
        import torch
        device = "CUDA" if torch.cuda.is_available() else "CPU"
        return {"available": True, "mode": "yolo", "model": weights.stem, "device": device, "message": f"Loaded {weights.name} · {device} inference"}
    except Exception as exc:
        return {"available": False, "mode": "metadata_only", "message": f"YOLO is configured but unavailable: {exc}"}

def extract_video(path: Path, session_id: str, sample_seconds: float = 2.0):
    """Sample a real video and persist frames. Object predictions require configured YOLO weights."""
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
    frame_no, sampled, detected = 0, 0, 0
    started = datetime.now(UTC)
    with db.connect() as con:
        while True:
            ok, image = capture.read()
            if not ok: break
            if frame_no % interval == 0:
                timestamp = (started + timedelta(seconds=frame_no / fps)).isoformat(timespec="seconds")
                frame_id = f"{session_id}-f{frame_no:06d}"
                image_path = path.parent / f"{frame_id}.jpg"
                if not cv2.imwrite(str(image_path), image):
                    raise ValueError(f"Could not save sampled frame {frame_no}")
                desc = f"Video frame {frame_no}; sampled from uploaded footage. " + ("YOLO inference enabled." if model else "No object model configured; visual objects are not asserted.")
                con.execute("INSERT INTO frames(id,session_id,frame_no,timestamp,description,source,image_path) VALUES(?,?,?,?,?,?,?)", (frame_id,session_id,frame_no,timestamp,desc,"uploaded_video",str(image_path)))
                found = []
                if model:
                    results = model.predict(image, verbose=False)[0]
                    names = results.names
                    for box in results.boxes:
                        label = names[int(box.cls[0])]
                        confidence = float(box.conf[0])
                        track_id = f"{label}-{int(box.xywh[0][0] // 80)}-{int(box.xywh[0][1] // 80)}"
                        con.execute("INSERT INTO objects(frame_id,label,confidence,track_id,attributes) VALUES(?,?,?,?,?)", (frame_id,label,confidence,track_id,json.dumps({"bbox": [round(float(x),2) for x in box.xyxy[0].tolist()]})))
                        detected += 1
                        found.append(f"{label} ({confidence:.0%})")
                if found:
                    con.execute("UPDATE frames SET description=? WHERE id=?", (f"Video frame {frame_no}; detected: {', '.join(found)}. Movement and identity are not asserted by this frame classifier.", frame_id))
                sampled += 1
            frame_no += 1
    capture.release()
    return {"sampled_frames": sampled, "objects": detected, "detector": status}

def add_telemetry(session_id: str, payload: dict, source="simulated"):
    ts = payload.get("timestamp") or now_iso()
    lat, lon = payload.get("latitude"), payload.get("longitude")
    alt, speed = payload.get("altitude"), payload.get("speed")
    anomalies = []
    if lat is None or lon is None: anomalies.append("missing_gps")
    if alt is not None and not 0 <= alt <= 500: anomalies.append("altitude_out_of_range")
    if speed is not None and not 0 <= speed <= 40: anomalies.append("speed_out_of_range")
    with db.connect() as con:
        con.execute("INSERT INTO telemetry(session_id,timestamp,latitude,longitude,altitude,speed,status,anomaly,source) VALUES(?,?,?,?,?,?,?,?,?)", (session_id,ts,lat,lon,alt,speed,payload.get("status","active"),", ".join(anomalies) or None,source))
        con.execute("UPDATE frames SET latitude=?,longitude=?,altitude=?,speed=?,drone_status=? WHERE session_id=? AND id=(SELECT id FROM frames WHERE session_id=? ORDER BY timestamp DESC LIMIT 1)", (lat,lon,alt,speed,payload.get("status","active"),session_id,session_id))
    return {"timestamp": ts, "anomalies": anomalies}

def analyze_events(session_id: str):
    """Correlate repeated object sightings; risk is evidence-based and review-only."""
    with db.connect() as con:
        appearances = con.execute("""SELECT o.label,o.track_id,f.id frame_id,f.timestamp,f.latitude,f.longitude FROM objects o JOIN frames f ON f.id=o.frame_id WHERE f.session_id=? ORDER BY f.timestamp""", (session_id,)).fetchall()
        groups = {}
        for x in appearances:
            key = (x["label"], x["track_id"] or x["label"])
            groups.setdefault(key, []).append(dict(x))
        created = []
        for (label, track), hits in groups.items():
            # Repeated visits based on distinct frame observations; no intent inference.
            if len(hits) < 3: continue
            exists = con.execute("SELECT id FROM events WHERE session_id=? AND kind='repeated_sighting' AND LOWER(title) LIKE LOWER(?)", (session_id, f"Repeated {label}%")).fetchone()
            if exists: continue
            score = min(90, 30 + len(hits) * 12)
            event_id, incident_id = str(uuid.uuid4())[:8], str(uuid.uuid4())[:8]
            evidence = [x["frame_id"] for x in hits]
            detail = f"The same approximate track was observed in {len(hits)} sampled frames. This is a repeated sighting pattern, not evidence of intent. Review timestamps and footage."
            con.execute("INSERT INTO events(id,session_id,kind,severity,title,detail,rule,risk_score,created_at,latitude,longitude,incident_id,frame_ids,source) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (event_id,session_id,"repeated_sighting","medium",f"Repeated {label} sightings",detail,"Repeated track observed in 3+ sampled frames",score,hits[-1]["timestamp"],hits[-1]["latitude"],hits[-1]["longitude"],incident_id,json.dumps(evidence),"derived"))
            created.append(event_id)
    return created

def seed_demo():
    """Create clearly simulated local demo data once, useful for evaluating workflows."""
    if db.row("SELECT id FROM sessions WHERE id='demo-session'"): return
    start = datetime.now(UTC).replace(hour=20, minute=0, second=0, microsecond=0) - timedelta(hours=1)
    samples = [("vehicle", "Car", 0.93, "track-car-01"),("person", "Person", 0.88, "track-person-02"),("vehicle", "Car", 0.91, "track-car-01"),("vehicle", "Car", 0.90, "track-car-01"),("vehicle", "Truck", 0.85, "track-truck-03")]
    with db.connect() as con:
        con.execute("INSERT INTO sessions(id,name,source,started_at,status) VALUES(?,?,?,?,?)", ("demo-session","Perimeter patrol · demo","simulated",start.isoformat(timespec="seconds"),"complete"))
        for i,(kind,label,conf,track) in enumerate(samples):
            frame_id=f"demo-f{i+1:03d}"; ts=(start+timedelta(minutes=i*7)).isoformat(timespec="seconds")
            lat=SITE_LAT+(i*0.00012); lon=SITE_LON+(i*0.00009)
            con.execute("INSERT INTO frames(id,session_id,frame_no,timestamp,latitude,longitude,altitude,speed,drone_status,description,source) VALUES(?,?,?,?,?,?,?,?,?,?,?)", (frame_id,"demo-session",i*30,ts,lat,lon,38.0,4.5,"active",f"SIMULATED: {label} sighting near Main Gate; evidence is sample data for interface evaluation.","simulated"))
            con.execute("INSERT INTO objects(frame_id,label,confidence,track_id,attributes) VALUES(?,?,?,?,?)", (frame_id,label,conf,track,json.dumps({"zone":"Main Gate","simulated":True})))
            con.execute("INSERT INTO telemetry(session_id,timestamp,latitude,longitude,altitude,speed,status,source) VALUES(?,?,?,?,?,?,?,?)", ("demo-session",ts,lat,lon,38,4.5,"active","simulated"))
        eid=str(uuid.uuid4())[:8]
        con.execute("INSERT INTO events(id,session_id,kind,severity,title,detail,rule,risk_score,created_at,latitude,longitude,incident_id,frame_ids,source) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (eid,"demo-session","repeated_sighting","medium","Repeated car sightings near Main Gate","The same simulated track appears in three observations across the patrol. This is a repeated sighting pattern; no intent is inferred.","Repeated track observed in 3+ sampled frames",66,(start+timedelta(minutes=14)).isoformat(timespec="seconds"),SITE_LAT,SITE_LON,"demo-incident",json.dumps(["demo-f001","demo-f003","demo-f004"]),"simulated"))
