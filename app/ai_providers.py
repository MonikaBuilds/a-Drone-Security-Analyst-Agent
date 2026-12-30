"""Free, open-source AI synthesis layer (Zero API cost).

Supports an optional local Ollama instance (e.g., llama3.2:3b / qwen2.5:3b / mistral)
for natural-language grounded answers and one-sentence video summaries.
When Ollama is not running/configured, seamlessly falls back to an accurate,
deterministic, evidence-grounded analyst engine.
"""
import json
import re
import urllib.error
import urllib.request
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


def ollama_status() -> dict:
    if not OLLAMA_URL:
        return {
            "available": False,
            "mode": "deterministic_grounded",
            "message": "Using zero-cost deterministic evidence engine (set OLLAMA_URL for local LLM synthesis).",
        }
    try:
        req = urllib.request.Request(f"{OLLAMA_URL}/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            if resp.status == 200:
                return {
                    "available": True,
                    "mode": "ollama",
                    "model": OLLAMA_MODEL,
                    "message": f"Local Ollama connected · {OLLAMA_MODEL}",
                }
    except Exception:
        pass
    return {
        "available": False,
        "mode": "deterministic_grounded",
        "message": f"Ollama configured at {OLLAMA_URL} but unreachable; using deterministic grounded fallback.",
    }


def _call_ollama(prompt: str) -> str | None:
    if not OLLAMA_URL:
        return None
    payload = json.dumps(
        {
            "model": OLLAMA_MODEL,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": 0.1},
        }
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


def generate_one_sentence_summary(frames: list[dict], counts: list[dict], events: list[dict]) -> dict:
    """Return a single concise summary sentence grounded in stored evidence."""
    if not frames:
        return {
            "summary": "No patrol frames have been indexed yet; upload footage or run a simulation to begin analysis.",
            "mode": "deterministic_grounded",
        }
    obj_str = ", ".join(f"{c['count']} {c['label'].lower()}" for c in counts[:4]) or "no classified objects"
    high_events = [e for e in events if str(e.get("severity", "")).lower() == "high"]
    fallback = (
        f"Across {len(frames)} indexed frame(s), Aegis logged {obj_str} "
        f"and raised {len(events)} review event(s)"
        + (f" ({len(high_events)} high-severity, including '{high_events[0]['title']}')" if high_events else "")
        + "."
    )

    if OLLAMA_URL:
        prompt = (
            "Write exactly ONE concise sentence summarizing this drone security log. "
            "Do not invent facts or claim intent.\n"
            f"Frames: {len(frames)}\n"
            f"Object detections: {obj_str}\n"
            f"Events: {[e['title'] + ' (' + e['severity'] + ')' for e in events[:6]]}\n"
            "One-sentence summary:"
        )
        llm_text = _call_ollama(prompt)
        if llm_text:
            one_line = llm_text.splitlines()[0].strip()
            return {"summary": one_line, "mode": "ollama", "model": OLLAMA_MODEL}

    return {"summary": fallback, "mode": "deterministic_grounded"}


def answer_question(question: str, all_frames: list[dict], all_events: list[dict], counts: list[dict]) -> dict:
    """Answer analyst follow-up questions strictly grounded in stored evidence."""
    q = question.strip().lower()
    refs: list[dict] = []

    # 1. One-sentence summary intent
    if ("one" in q and "sentence" in q) or "summary" in q or "what happened" in q:
        summary_data = generate_one_sentence_summary(all_frames, counts, all_events)
        refs = all_frames[-8:]
        answer = summary_data["summary"]
        if "what happened" in q and all_events:
            answer += f" Key event(s): {'; '.join(e['title'] for e in all_events[:3])}."
        return {
            "answer": answer,
            "mode": summary_data["mode"],
            "evidence": _format_evidence(refs),
            "events": _format_events(all_events),
        }

    # 2. "What objects were in the video?" / object inventory intent
    if ("object" in q or "what was" in q or "what were" in q) and not any(
        w in q for w in ("how many", "count", "enter", "entered")
    ):
        if counts:
            listing = ", ".join(f"{c['label']} ({c['count']})" for c in counts)
            answer = (
                f"Recorded object detections across {len(all_frames)} indexed frame(s) are: {listing}. "
                "Counts reflect frame-level detections rather than unique physical objects."
            )
            refs = [f for f in all_frames if f.get("objects")]
        else:
            answer = "No object detections are currently stored. Upload a video with YOLO weights configured or run a patrol simulation."
            refs = all_frames[-6:]
        return _maybe_refine_with_ollama(question, answer, refs, all_events)

    # 3. Night / midnight / after-hours intent
    if any(w in q for w in ("midnight", "night", "after hours", "after-hours", "dark")):
        night_events = [
            e for e in all_events
            if e.get("kind") in {"after_hours_person", "after_hours_vehicle", "loitering"}
            or any(k in (e.get("title", "") + e.get("detail", "")).lower() for k in ("after hours", "midnight", "night"))
        ]
        night_frames = [
            f for f in all_frames
            if any(h in (f.get("timestamp") or "") for h in ("T22:", "T23:", "T00:", "T01:", "T02:", "T03:", "T04:", "T05:"))
            or "midnight" in (f.get("description") or "").lower()
            or "night" in (f.get("description") or "").lower()
        ]
        if night_events:
            answer = (
                f"During after-hours monitoring, I found {len(night_events)} alert event(s): "
                + "; ".join(f"{e['title']} ({e['severity']}, risk {e['risk_score']}/100)" for e in night_events)
                + ". Verify supporting frame timestamps for human review."
            )
        elif night_frames:
            answer = f"I found {len(night_frames)} frame(s) recorded during after-hours (22:00–05:59 UTC), with no high-severity after-hours alerts triggered."
        else:
            answer = "No frames or alert events are recorded in the after-hours window (22:00–05:59 UTC). Try the 'Simulate midnight alert' button to test this rule."
        return _maybe_refine_with_ollama(question, answer, night_frames or all_frames[-4:], night_events or all_events)

    # 4. Telemetry anomalies intent
    if any(w in q for w in ("telemetry", "gps", "altitude", "speed", "anomal")):
        tel_events = [e for e in all_events if e.get("kind") == "telemetry_anomaly"]
        if tel_events:
            answer = f"I found {len(tel_events)} telemetry anomaly event(s): " + "; ".join(
                f"{e['title']} ({e['severity']})" for e in tel_events
            ) + "."
        else:
            answer = "No telemetry anomaly events are currently recorded."
        return _maybe_refine_with_ollama(question, answer, all_frames[-4:], tel_events)

    # 5. Incidents / suspicious / alert / report intent
    if any(w in q for w in ("suspicious", "incident", "security", "report", "alert", "loiter")):
        answer = (
            f"I found {len(all_events)} recorded security event(s). "
            + (
                "Current evidence includes: "
                + "; ".join(f"{e['title']} ({e['severity']}, risk {e['risk_score']}/100)" for e in all_events)
                + ". These are explainable rule-based observations for human review."
                if all_events
                else "No security events are recorded."
            )
        )
        refs = [
            f for f in all_frames
            if any(f["id"] in _safe_json_list(e.get("frame_ids")) for e in all_events)
        ]
        return _maybe_refine_with_ollama(question, answer, refs, all_events)

    # 6. Counts / entry questions
    if "how many" in q or "count" in q:
        if any(w in q for w in ("enter", "entered", "visit", "visits")):
            refs = [
                f for f in all_frames
                if any(lbl in (f.get("objects") or "").lower() for lbl in VEHICLE_LABELS)
            ]
            answer = (
                "I cannot confirm property entry counts from frame detections alone because no geofence crossing "
                f"line is configured. I found {len(refs)} stored vehicle frame observation(s) as supporting evidence."
            )
            return {
                "answer": answer,
                "mode": "deterministic_grounded",
                "evidence": _format_evidence(refs),
                "events": [],
            }
        matching_labels = [
            c for c in counts
            if c["label"].lower() in q or ("vehicle" in q and c["label"].lower() in VEHICLE_LABELS)
        ]
        total = sum(c["count"] for c in matching_labels)
        refs = [
            f for f in all_frames
            if any(c["label"].lower() in (f.get("objects") or "").lower() for c in matching_labels)
        ]
        answer = (
            f"Stored evidence contains {total} matching object observation(s). "
            "This counts frame-level detections, not unique real-world objects."
        )
        return _maybe_refine_with_ollama(question, answer, refs, all_events)

    # 7. General keyword/object retrieval across frames
    terms = [w for w in re.findall(r"[\w-]+", q) if w not in STOP_WORDS]
    wants_vehicles = "vehicle" in q or "vehicles" in q
    for f in all_frames:
        hay = " ".join([f.get("description") or "", f.get("objects") or "", f.get("zone") or "", f.get("source") or ""]).lower()
        if wants_vehicles and any(lbl in hay for lbl in VEHICLE_LABELS):
            refs.append(f)
        elif terms and any(t in hay for t in terms):
            refs.append(f)
        elif not terms and not wants_vehicles:
            refs.append(f)

    answer = (
        f"I found {len(refs)} matching indexed frame(s) from stored observations. "
        "Results may include simulated demo records, which are labelled as such."
    )
    return _maybe_refine_with_ollama(question, answer, refs, all_events)


def _maybe_refine_with_ollama(question: str, grounded_answer: str, refs: list[dict], events: list[dict]) -> dict:
    if OLLAMA_URL and refs:
        context_lines = [
            f"- {f['id']} @ {f['timestamp']}: {f.get('objects') or 'unclassified'} | {f['description']}"
            for f in refs[-10:]
        ]
        prompt = (
            "You are Aegis, an honest drone security analyst. Answer the user's question concisely "
            "using ONLY the verified records below. Cite frame IDs when helpful. Never invent facts.\n\n"
            f"Question: {question}\n"
            f"Baseline factual summary: {grounded_answer}\n"
            f"Evidence frames:\n" + "\n".join(context_lines) + "\n\nAnswer:"
        )
        llm_reply = _call_ollama(prompt)
        if llm_reply:
            return {
                "answer": llm_reply,
                "mode": "ollama",
                "model": OLLAMA_MODEL,
                "evidence": _format_evidence(refs),
                "events": _format_events(events),
            }
    return {
        "answer": grounded_answer,
        "mode": "deterministic_grounded",
        "evidence": _format_evidence(refs),
        "events": _format_events(events),
    }


def _safe_json_list(val) -> list:
    if isinstance(val, list):
        return val
    try:
        parsed = json.loads(val or "[]")
        return parsed if isinstance(parsed, list) else []
    except (TypeError, json.JSONDecodeError):
        return []


def _format_evidence(refs: list[dict]) -> list[dict]:
    return [
        {
            "frame_id": f["id"],
            "timestamp": f["timestamp"],
            "description": f["description"],
            "objects": f.get("objects"),
            "zone": f.get("zone"),
            "source": f["source"],
        }
        for f in refs[-12:]
    ]


def _format_events(events: list[dict]) -> list[dict]:
    return [
        {"id": e["id"], "title": e["title"], "severity": e["severity"], "kind": e.get("kind")}
        for e in events
    ]
