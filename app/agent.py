"""Structured tool-calling Security Analyst Agent (100% free & open source).

Implements an explicit Plan -> Tool Execution -> Grounded Synthesis pipeline:
- All data access flows through typed, read-only SQLite tools (`TOOLS`).
- When a local Ollama server is configured, it can plan/synthesize over tool outputs.
- Without an external/local LLM, a deterministic planner selects and runs the exact
  same tools and returns a transparent `trace` of every step executed.
"""
import json
import re
import urllib.error
import urllib.request
from typing import Callable
from . import db
from .config import OLLAMA_MODEL, OLLAMA_TIMEOUT_SECONDS, OLLAMA_URL

VEHICLE_LABELS = {"car", "truck", "motorcycle", "bus", "van", "pickup"}
STOP_WORDS = {
    "find", "show", "all", "frames", "where", "did", "the", "a", "an", "of",
    "during", "what", "happened", "were", "any", "detected", "today", "near",
    "main", "gate", "object", "objects", "appearance", "appearances", "particular",
    "summarise", "summarize", "summary", "incidents", "incident", "times", "enter",
    "property", "video", "in", "on", "at", "are", "is", "there", "list", "me",
    "give", "sentence", "one", "tell", "about", "seen", "logged",
}


# ---------------------------------------------------------------------------
# Typed read-only tools over the evidence database
# ---------------------------------------------------------------------------

def tool_count_objects(session_id: str = "") -> dict:
    if session_id:
        counts = db.rows(
            "SELECT o.label, COUNT(*) count FROM objects o JOIN frames f ON f.id=o.frame_id "
            "WHERE f.session_id=? GROUP BY o.label ORDER BY count DESC",
            (session_id,),
        )
        total_frames = db.row("SELECT COUNT(*) n FROM frames WHERE session_id=?", (session_id,))["n"]
    else:
        counts = db.rows("SELECT label, COUNT(*) count FROM objects GROUP BY label ORDER BY count DESC")
        total_frames = db.row("SELECT COUNT(*) n FROM frames")["n"]
    return {"counts": counts, "total_frames": total_frames}


def tool_list_events(session_id: str = "", kind: str = "", status: str = "") -> dict:
    sql = "SELECT * FROM events WHERE 1=1"
    params = []
    if session_id:
        sql += " AND session_id=?"
        params.append(session_id)
    if kind:
        sql += " AND kind=?"
        params.append(kind)
    if status:
        sql += " AND COALESCE(status, 'open')=?"
        params.append(status)
    sql += " ORDER BY created_at DESC"
    rows = db.rows(sql, params)
    for r in rows:
        r["frame_ids"] = _safe_json_list(r.get("frame_ids"))
    return {"events": rows}


def tool_search_frames(query: str = "", session_id: str = "", after_hours_only: bool = False, limit: int = 12) -> dict:
    sql = (
        "SELECT f.id, f.timestamp, f.zone, f.description, f.source, "
        "GROUP_CONCAT(o.label, ', ') objects "
        "FROM frames f LEFT JOIN objects o ON o.frame_id=f.id WHERE 1=1"
    )
    params = []
    if session_id:
        sql += " AND f.session_id=?"
        params.append(session_id)
    if query:
        terms = [w.lower() for w in re.findall(r"[\w-]+", query) if w.lower() not in STOP_WORDS]
        if terms:
            clauses = []
            for t in terms:
                clauses.append("(LOWER(f.description) LIKE ? OR LOWER(COALESCE(o.label,'')) LIKE ? OR LOWER(COALESCE(f.zone,'')) LIKE ?)")
                params.extend([f"%{t}%"] * 3)
            sql += " AND (" + " OR ".join(clauses) + ")"
    sql += " GROUP BY f.id ORDER BY f.timestamp DESC LIMIT ?"
    params.append(max(1, min(limit, 50)))
    frames = db.rows(sql, params)
    if after_hours_only:
        frames = [
            f for f in frames
            if any(h in (f.get("timestamp") or "") for h in ("T22:", "T23:", "T00:", "T01:", "T02:", "T03:", "T04:", "T05:"))
        ]
    return {"frames": frames}


def tool_get_telemetry_summary(session_id: str = "") -> dict:
    if session_id:
        rows = db.rows("SELECT * FROM telemetry WHERE session_id=? ORDER BY timestamp DESC LIMIT 20", (session_id,))
    else:
        rows = db.rows("SELECT * FROM telemetry ORDER BY timestamp DESC LIMIT 20")
    anomalies = [r for r in rows if r.get("anomaly")]
    return {
        "reading_count": len(rows),
        "latest": rows[0] if rows else None,
        "anomaly_count": len(anomalies),
    }


TOOLS: dict[str, Callable[..., dict]] = {
    "count_objects": tool_count_objects,
    "list_events": tool_list_events,
    "search_frames": tool_search_frames,
    "get_telemetry_summary": tool_get_telemetry_summary,
}


# ---------------------------------------------------------------------------
# Optional local Ollama helper (zero API cost)
# ---------------------------------------------------------------------------

def _call_ollama(prompt: str) -> str | None:
    if not OLLAMA_URL:
        return None
    payload = json.dumps(
        {"model": OLLAMA_MODEL, "prompt": prompt, "stream": False, "options": {"temperature": 0.1}}
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{OLLAMA_URL}/api/generate",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=OLLAMA_TIMEOUT_SECONDS) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            text = (data.get("response") or "").strip()
            return text or None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return None


def _safe_json_list(val) -> list:
    if isinstance(val, list):
        return val
    try:
        parsed = json.loads(val or "[]")
        return parsed if isinstance(parsed, list) else []
    except (TypeError, json.JSONDecodeError):
        return []


def _format_evidence(frames: list[dict]) -> list[dict]:
    return [
        {
            "frame_id": f["id"],
            "timestamp": f["timestamp"],
            "description": f["description"],
            "objects": f.get("objects"),
            "zone": f.get("zone"),
            "source": f["source"],
        }
        for f in frames[:12]
    ]


# ---------------------------------------------------------------------------
# Agent entry point: Plan -> Execute tools -> Synthesize grounded response
# ---------------------------------------------------------------------------

def run_analyst_agent(question: str, session_id: str = "") -> dict:
    q = question.strip().lower()
    trace: list[dict] = []
    evidence_frames: list[dict] = []
    events_out: list[dict] = []

    def invoke(name: str, **kwargs) -> dict:
        res = TOOLS[name](**kwargs)
        summary_count = (
            len(res.get("frames", []))
            if "frames" in res
            else len(res.get("events", []))
            if "events" in res
            else len(res.get("counts", []))
            if "counts" in res
            else res.get("reading_count", 0)
        )
        trace.append({"tool": name, "args": kwargs, "results": summary_count})
        return res

    # Intent -> tool plan
    if ("one" in q and "sentence" in q) or "summary" in q or "what happened" in q:
        obj_res = invoke("count_objects", session_id=session_id)
        ev_res = invoke("list_events", session_id=session_id)
        fr_res = invoke("search_frames", session_id=session_id, limit=8)
        counts = obj_res["counts"]
        events_out = ev_res["events"]
        evidence_frames = fr_res["frames"]
        obj_str = ", ".join(f"{c['count']} {c['label'].lower()}" for c in counts[:4]) or "no classified objects"
        high = [e for e in events_out if e.get("severity") == "high"]
        answer = (
            f"Across {obj_res['total_frames']} indexed frame(s), Aegis logged {obj_str} "
            f"and raised {len(events_out)} review event(s)"
            + (f" ({len(high)} high-severity, including '{high[0]['title']}')" if high else "")
            + "."
        )
    elif any(w in q for w in ("midnight", "night", "after hours", "after-hours")):
        ev_res = invoke("list_events", session_id=session_id, kind="after_hours_person")
        fr_res = invoke("search_frames", session_id=session_id, after_hours_only=True, limit=12)
        events_out = ev_res["events"]
        evidence_frames = fr_res["frames"]
        if events_out:
            answer = (
                f"During after-hours monitoring, I found {len(events_out)} alert(s): "
                + "; ".join(f"{e['title']} ({e['severity']}, risk {e['risk_score']}/100)" for e in events_out)
                + ". Verify supporting frame timestamps."
            )
        elif evidence_frames:
            answer = f"Found {len(evidence_frames)} after-hours frame(s) with no high-severity person alerts."
        else:
            answer = "No frames or alerts were recorded during the after-hours window (22:00–06:00 UTC)."
    elif any(w in q for w in ("telemetry", "gps", "altitude", "speed", "anomal")):
        tel_res = invoke("get_telemetry_summary", session_id=session_id)
        ev_res = invoke("list_events", session_id=session_id, kind="telemetry_anomaly")
        events_out = ev_res["events"]
        if events_out:
            answer = f"Found {len(events_out)} telemetry anomaly alert(s): " + "; ".join(
                f"{e['title']} ({e['severity']})" for e in events_out
            ) + "."
        else:
            latest = tel_res.get("latest")
            answer = (
                f"No telemetry anomalies recorded across {tel_res['reading_count']} recent reading(s)."
                + (f" Latest altitude: {latest.get('altitude')} m, speed: {latest.get('speed')} m/s." if latest else "")
            )
    elif ("object" in q or "what was" in q or "what were" in q) and not any(w in q for w in ("how many", "count")):
        obj_res = invoke("count_objects", session_id=session_id)
        fr_res = invoke("search_frames", session_id=session_id, limit=12)
        counts = obj_res["counts"]
        evidence_frames = fr_res["frames"]
        if counts:
            listing = ", ".join(f"{c['label']} ({c['count']})" for c in counts)
            answer = (
                f"Recorded object detections across {obj_res['total_frames']} indexed frame(s) are: {listing}. "
                "Counts reflect frame-level detections rather than unique physical objects."
            )
        else:
            answer = "No object detections are stored for the selected patrol yet."
    elif any(w in q for w in ("suspicious", "incident", "security", "report", "alert", "loiter")):
        ev_res = invoke("list_events", session_id=session_id)
        fr_res = invoke("search_frames", session_id=session_id, limit=8)
        events_out = ev_res["events"]
        evidence_frames = fr_res["frames"]
        if events_out:
            answer = f"I found {len(events_out)} review event(s): " + "; ".join(
                f"{e['title']} ({e['severity']}, risk {e['risk_score']}/100)" for e in events_out
            ) + "."
        else:
            answer = "No security events are recorded for the selected patrol."
    else:
        fr_res = invoke("search_frames", query=q, session_id=session_id, limit=12)
        evidence_frames = fr_res["frames"]
        answer = f"I found {len(evidence_frames)} matching frame(s) in the selected patrol."

    mode = "agent_tools_deterministic"
    if OLLAMA_URL:
        ctx = "\n".join(
            f"- {f['id']} @ {f['timestamp']} ({f.get('zone') or 'Perimeter'}): {f.get('objects') or 'unclassified'} | {f['description']}"
            for f in evidence_frames[:8]
        )
        llm_reply = _call_ollama(
            "You are Aegis, an honest drone security analyst. Answer concisely using ONLY the tool output below. "
            "Never invent facts.\n\n"
            f"Question: {question}\n"
            f"Tool summary: {answer}\n"
            f"Evidence:\n{ctx}\n\nAnswer:"
        )
        if llm_reply:
            answer = llm_reply
            mode = "agent_tools_ollama"

    return {
        "answer": answer,
        "mode": mode,
        "trace": trace,
        "evidence": _format_evidence(evidence_frames),
        "events": [{"id": e["id"], "title": e["title"], "severity": e["severity"], "kind": e.get("kind")} for e in events_out],
    }
