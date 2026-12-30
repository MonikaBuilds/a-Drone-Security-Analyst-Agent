import json
import logging
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from . import db
from .config import ROOT, UPLOAD_DIR, MAX_UPLOAD_MB, SITE_LAT, SITE_LON
from .engine import add_telemetry, analyze_events, detector_status, extract_video, now_iso, seed_demo

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("security-analyst")
app = FastAPI(title="Aegis · Drone Security Analyst", version="1.0.0")
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")

@app.on_event("startup")
def startup():
    db.init_db()
    seed_demo()

@app.get("/")
def index(): return FileResponse(ROOT / "static" / "index.html")

@app.get("/api/health")
def health(): return {"status":"ok","detector":detector_status()}

@app.get("/api/frames/{frame_id}")
def frame_detail(frame_id: str):
    item=db.row("SELECT f.*,GROUP_CONCAT(o.label, ', ') objects FROM frames f LEFT JOIN objects o ON o.frame_id=f.id WHERE f.id=? GROUP BY f.id",(frame_id,))
    if not item: raise HTTPException(404,"Frame not found")
    item["has_image"] = bool(item.get("image_path"))
    item.pop("image_path",None)
    return item

@app.get("/api/frames/{frame_id}/image")
def frame_image(frame_id: str):
    item=db.row("SELECT image_path FROM frames WHERE id=?",(frame_id,))
    if not item or not item["image_path"]: raise HTTPException(404,"No stored image for this frame (demo observations do not include media).")
    path=Path(item["image_path"]).resolve()
    if UPLOAD_DIR.resolve() not in path.parents or not path.is_file(): raise HTTPException(404,"Frame image unavailable")
    return FileResponse(path,media_type="image/jpeg")

@app.get("/api/overview")
def overview():
    sessions=db.rows("SELECT * FROM sessions ORDER BY started_at DESC")
    active=sessions[0]["id"] if sessions else None
    frame_count=db.row("SELECT COUNT(*) n FROM frames")["n"]
    object_count=db.row("SELECT COUNT(*) n FROM objects")["n"]
    events=db.rows("SELECT * FROM events ORDER BY created_at DESC LIMIT 12")
    telemetry=db.rows("SELECT * FROM telemetry ORDER BY timestamp DESC LIMIT 1")
    labels=db.rows("SELECT label,COUNT(*) count FROM objects GROUP BY label ORDER BY count DESC")
    return {"sessions":sessions,"active_session":active,"frames":frame_count,"objects":object_count,"events":events,"telemetry":telemetry[0] if telemetry else None,"labels":labels,"detector":detector_status()}

@app.get("/api/frames")
def frames(q: str="", object: str="", event: str="", after: str="", before: str="", limit: int=100):
    sql="SELECT f.*, GROUP_CONCAT(o.label, ', ') objects FROM frames f LEFT JOIN objects o ON o.frame_id=f.id WHERE 1=1"
    params=[]
    if q:
        terms=[x.lower() for x in re.findall(r"[\w-]+",q) if x.lower() not in {"find","show","all","frames","where","appeared","near","the","a","of","during"}]
        for t in terms: sql += " AND (LOWER(f.description) LIKE ? OR LOWER(o.label) LIKE ? OR EXISTS (SELECT 1 FROM events e WHERE e.session_id=f.session_id AND instr(e.frame_ids,f.id)>0 AND LOWER(e.title) LIKE ?))"; params.extend([f"%{t}%"]*3)
    if object: sql += " AND LOWER(o.label) LIKE ?"; params.append(f"%{object.lower()}%")
    if event: sql += " AND EXISTS (SELECT 1 FROM events e WHERE e.session_id=f.session_id AND instr(e.frame_ids,f.id)>0 AND LOWER(e.kind || ' ' || e.title) LIKE ?)"; params.append(f"%{event.lower()}%")
    if after: sql += " AND f.timestamp>=?"; params.append(after)
    if before: sql += " AND f.timestamp<=?"; params.append(before)
    sql += " GROUP BY f.id ORDER BY f.timestamp DESC LIMIT ?"; params.append(max(1,min(limit,500)))
    result=db.rows(sql,params)
    for item in result: item["image_path"] = bool(item.get("image_path"))
    return result

@app.get("/api/events")
def events():
    result=db.rows("SELECT * FROM events ORDER BY created_at DESC")
    for x in result: x["frame_ids"]=json.loads(x["frame_ids"])
    return result

@app.get("/api/telemetry")
def telemetry(): return db.rows("SELECT * FROM telemetry ORDER BY timestamp DESC LIMIT 50")

@app.post("/api/telemetry")
def telemetry_ingest(data: dict):
    sid=data.get("session_id") or "demo-session"
    if not db.row("SELECT id FROM sessions WHERE id=?",(sid,)): raise HTTPException(404,"Unknown session")
    try: result=add_telemetry(sid,data,"live")
    except (TypeError,ValueError) as exc: raise HTTPException(422,str(exc))
    return {"ok":True,**result}

@app.post("/api/simulate")
def simulate():
    """Advance one clearly labelled simulated patrol observation."""
    sid="demo-session"
    latest=db.row("SELECT COUNT(*) n FROM frames WHERE session_id=?",(sid,))["n"]
    i=latest+1; ts=now_iso(); lat=SITE_LAT+i*.00008; lon=SITE_LON+i*.00005
    frame_id=f"demo-live-{uuid.uuid4().hex[:6]}"
    with db.connect() as con:
        con.execute("INSERT INTO frames(id,session_id,frame_no,timestamp,latitude,longitude,altitude,speed,drone_status,description,source) VALUES(?,?,?,?,?,?,?,?,?,?,?)",(frame_id,sid,i*30,ts,lat,lon,38,4.2,"active","SIMULATED patrol frame; sample observation generated locally.","simulated"))
        con.execute("INSERT INTO objects(frame_id,label,confidence,track_id,attributes) VALUES(?,?,?,?,?)",(frame_id,"Car",.9,"track-car-01",json.dumps({"zone":"Main Gate","simulated":True})))
    add_telemetry(sid,{"timestamp":ts,"latitude":lat,"longitude":lon,"altitude":38,"speed":4.2,"status":"active"})
    analyze_events(sid)
    return {"frame_id":frame_id,"source":"simulated"}

@app.post("/api/upload")
async def upload_video(file: UploadFile=File(...)):
    suffix=Path(file.filename or "video.mp4").suffix.lower()
    if suffix not in {".mp4",".mov",".avi",".mkv",".webm",".m4v"}: raise HTTPException(415,"Upload an MP4, MOV, AVI, MKV or WebM video.")
    sid="upload-"+uuid.uuid4().hex[:10]
    target=UPLOAD_DIR/(sid+suffix); size=0
    try:
        with target.open("wb") as out:
            while chunk:=await file.read(1024*1024):
                size+=len(chunk)
                if size>MAX_UPLOAD_MB*1024*1024: raise HTTPException(413,f"Video exceeds {MAX_UPLOAD_MB} MB limit.")
                out.write(chunk)
        with db.connect() as con: con.execute("INSERT INTO sessions(id,name,source,started_at,status) VALUES(?,?,?,?,?)",(sid,file.filename or sid,"uploaded_video",now_iso(),"processing"))
        stats=extract_video(target,sid)
        with db.connect() as con: con.execute("UPDATE sessions SET status='complete' WHERE id=?",(sid,))
        analyze_events(sid)
        return {"session_id":sid,"filename":file.filename,"bytes":size,**stats}
    except HTTPException: raise
    except Exception as exc:
        log.exception("Video processing failed")
        if db.row("SELECT id FROM sessions WHERE id=?",(sid,)):
            with db.connect() as con: con.execute("UPDATE sessions SET status='failed' WHERE id=?",(sid,))
        raise HTTPException(422,f"Video processing failed: {exc}")

class ChatRequest(BaseModel):
    question: str=Field(min_length=2,max_length=1000)

@app.post("/api/chat")
def chat(request: ChatRequest):
    q=request.question.strip().lower()
    all_frames=db.rows("SELECT f.*,GROUP_CONCAT(o.label,', ') objects FROM frames f LEFT JOIN objects o ON o.frame_id=f.id GROUP BY f.id ORDER BY f.timestamp")
    all_events=db.rows("SELECT * FROM events ORDER BY created_at")
    counts=db.rows("SELECT label,COUNT(*) count FROM objects GROUP BY label ORDER BY count DESC")
    refs=[]
    for f in all_frames:
        hay=(f["description"]+" "+(f["objects"] or "")).lower()
        if any(word in q for word in ["frame","show","find","appearance","appeared","object","vehicle","car","truck","person"]):
            words=[w for w in re.findall(r"[a-z]+",q) if w not in {"find","show","all","frames","where","did","the","a","an","of","during","what","happened","were","any","detected","today","near","main","gate","object","objects","appearance","appearances","particular","summarise","summarize","incidents","vehicle","vehicles","times","enter","property"}]
            if any(w in hay for w in words) or not words: refs.append(f)
    if "suspicious" in q or "incident" in q or "security" in q or "report" in q:
        answer=f"I found {len(all_events)} recorded security event(s). " + ("The current evidence includes: "+"; ".join(f'{e["title"]} ({e["severity"]}, risk {e["risk_score"]}/100)' for e in all_events)+". These are rule-based observations for human review." if all_events else "No security events are recorded.")
        refs=[f for f in all_frames if any(f["id"] in json.loads(e["frame_ids"]) for e in all_events)]
    elif "how many" in q or "count" in q:
        if any(word in q for word in ("enter", "entered", "visit", "visits")):
            refs=[f for f in all_frames if any(label in (f["objects"] or "").lower() for label in ("car","truck","motorcycle","bus"))]
            answer=f"I cannot confirm property entry counts from frame detections alone because no geofence crossing or visit-boundary observations are configured. I found {len(refs)} stored vehicle frame observation(s) as supporting evidence; these are not independent visits."
            return {"answer":answer,"evidence":[{"frame_id":f["id"],"timestamp":f["timestamp"],"description":f["description"],"objects":f["objects"],"source":f["source"]} for f in refs[-12:]],"events":[]}
        total=sum(c["count"] for c in counts if c["label"].lower() in q or "vehicle" in q and c["label"].lower() in {"car","truck","motorcycle","bus"})
        answer=f"Stored evidence contains {total} matching object observation(s). This counts frame detections, not unique real-world objects."
    elif "summary" in q or "what happened" in q or "during the night" in q:
        answer=f"Across {len(all_frames)} indexed frame(s), recorded labels are "+(", ".join(f"{c['label']} ({c['count']})" for c in counts) or "none")+f". There are {len(all_events)} event(s) for review. Video frames without an available detector remain unclassified."
        refs=all_frames[-8:]
    else:
        answer=f"I found {len(refs)} matching indexed frame(s) from stored observations. Results may include simulated demo records, which are labelled as such. No available model output is inferred beyond stored detections."
    return {"answer":answer,"evidence":[{"frame_id":f["id"],"timestamp":f["timestamp"],"description":f["description"],"objects":f["objects"],"source":f["source"]} for f in refs[-12:]],"events":[{"id":e["id"],"title":e["title"],"severity":e["severity"]} for e in all_events]}

@app.get("/api/report")
def report():
    overview_data=overview(); events_data=events()
    return {"generated_at":now_iso(),"session_count":len(overview_data["sessions"]),"frames":overview_data["frames"],"objects":overview_data["objects"],"object_counts":overview_data["labels"],"events":events_data,"summary":f"{overview_data['frames']} indexed frames and {len(events_data)} review event(s). Findings are grounded in stored frame observations; simulated data is labelled at source.","recommendations":["Review each medium or high severity event against its supporting frames.","Configure a YOLO_MODEL and install Ultralytics for object inference on uploaded footage.","Validate GPS and telemetry cadence before operational use."]}
