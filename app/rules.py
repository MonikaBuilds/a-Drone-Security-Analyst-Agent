"""Explainable, rule-based security & safety alert engine.

All rules are deterministic, inspectable, and produce evidence-backed events
with explicit frame references and per-track duplicate suppression.
"""
import json
import uuid
from datetime import datetime, timezone
from . import db
from .config import (
    AFTER_HOURS_END,
    AFTER_HOURS_START,
    LOITERING_MIN_FRAMES,
    LOITERING_MIN_SECONDS,
    REPEATED_SIGHTING_MIN_FRAMES,
)

UTC = timezone.utc
VEHICLE_LABELS = {"car", "truck", "bus", "motorcycle", "van", "pickup"}


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    except ValueError:
        return None


def is_after_hours(ts: str | None) -> bool:
    dt = parse_iso(ts)
    if not dt:
        return False
    hour = dt.hour
    if AFTER_HOURS_START > AFTER_HOURS_END:
        return hour >= AFTER_HOURS_START or hour < AFTER_HOURS_END
    return AFTER_HOURS_START <= hour < AFTER_HOURS_END


def fmt_ts(ts: str | None) -> str:
    dt = parse_iso(ts)
    if not dt:
        return ts or "unknown time"
    return dt.strftime("%b %d, %H:%M UTC")


def _insert_event_if_new(
    con,
    *,
    session_id: str,
    kind: str,
    severity: str,
    title: str,
    detail: str,
    rule: str,
    risk_score: int,
    created_at: str,
    latitude: float | None,
    longitude: float | None,
    frame_ids: list[str],
    track_key: str,
    source: str = "derived",
) -> str | None:
    exists = con.execute(
        "SELECT id FROM events WHERE session_id=? AND kind=? AND track_key=?",
        (session_id, kind, track_key),
    ).fetchone()
    if exists:
        return None
    # Backward compatibility with seeded demo rows that may lack track_key
    legacy = con.execute(
        "SELECT id FROM events WHERE session_id=? AND kind=? AND LOWER(title)=LOWER(?)",
        (session_id, kind, title),
    ).fetchone()
    if legacy:
        return None
    event_id = uuid.uuid4().hex[:8]
    incident_id = uuid.uuid4().hex[:8]
    con.execute(
        """INSERT INTO events(
            id, session_id, kind, severity, title, detail, rule, risk_score,
            created_at, latitude, longitude, incident_id, frame_ids, track_key, source
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            event_id,
            session_id,
            kind,
            severity,
            title,
            detail,
            rule,
            max(0, min(95, int(risk_score))),
            created_at,
            latitude,
            longitude,
            incident_id,
            json.dumps(frame_ids),
            track_key,
            source,
        ),
    )
    return event_id


def analyze_events(session_id: str) -> list[str]:
    """Run all explainable alert rules for a session and return created event IDs."""
    created: list[str] = []
    with db.connect() as con:
        appearances = con.execute(
            """SELECT o.label, o.track_id, o.confidence, f.id AS frame_id, f.timestamp,
                      f.latitude, f.longitude, f.zone
               FROM objects o
               JOIN frames f ON f.id = o.frame_id
               WHERE f.session_id = ?
               ORDER BY f.timestamp ASC""",
            (session_id,),
        ).fetchall()

        groups: dict[tuple[str, str], list[dict]] = {}
        for row in appearances:
            item = dict(row)
            label_norm = item["label"].lower()
            track = item["track_id"] or f"untracked-{label_norm}"
            groups.setdefault((label_norm, track), []).append(item)

            # Rule 1: After-hours person alert (e.g., midnight near main gate)
            if label_norm == "person" and is_after_hours(item["timestamp"]):
                zone_label = f" near {item['zone']}" if item.get("zone") else ""
                eid = _insert_event_if_new(
                    con,
                    session_id=session_id,
                    kind="after_hours_person",
                    severity="high",
                    title=f"Person detected after hours{zone_label}",
                    detail=(
                        f"A person observation was recorded at {fmt_ts(item['timestamp'])}{zone_label} "
                        f"(within restricted window {AFTER_HOURS_START:02d}:00–{AFTER_HOURS_END:02d}:00 UTC). "
                        "Verify against frame imagery immediately; detection alone does not establish intent."
                    ),
                    rule=f"Person observed during after-hours ({AFTER_HOURS_START:02d}:00–{AFTER_HOURS_END:02d}:00 UTC)",
                    risk_score=85,
                    created_at=item["timestamp"],
                    latitude=item["latitude"],
                    longitude=item["longitude"],
                    frame_ids=[item["frame_id"]],
                    track_key=f"person:{track}:{item['timestamp'][:13]}",
                )
                if eid:
                    created.append(eid)

            # Rule 2: After-hours vehicle alert
            if label_norm in VEHICLE_LABELS and is_after_hours(item["timestamp"]):
                zone_label = f" near {item['zone']}" if item.get("zone") else ""
                eid = _insert_event_if_new(
                    con,
                    session_id=session_id,
                    kind="after_hours_vehicle",
                    severity="medium",
                    title=f"After-hours {item['label']} activity{zone_label}",
                    detail=(
                        f"A {item['label']} was observed at {fmt_ts(item['timestamp'])}{zone_label} "
                        f"(within restricted window {AFTER_HOURS_START:02d}:00–{AFTER_HOURS_END:02d}:00 UTC). "
                        "Human review recommended to confirm authorized entry."
                    ),
                    rule=f"Vehicle observed during after-hours ({AFTER_HOURS_START:02d}:00–{AFTER_HOURS_END:02d}:00 UTC)",
                    risk_score=62,
                    created_at=item["timestamp"],
                    latitude=item["latitude"],
                    longitude=item["longitude"],
                    frame_ids=[item["frame_id"]],
                    track_key=f"{label_norm}:{track}:{item['timestamp'][:13]}",
                )
                if eid:
                    created.append(eid)

        for (label_norm, track), hits in groups.items():
            display_label = hits[0]["label"]
            zone_label = f" near {hits[-1]['zone']}" if hits[-1].get("zone") else ""
            evidence = [h["frame_id"] for h in hits]

            # Rule 3: Repeated sighting per (label, track_id) — fixes old title collision bug
            if len(hits) >= REPEATED_SIGHTING_MIN_FRAMES:
                eid = _insert_event_if_new(
                    con,
                    session_id=session_id,
                    kind="repeated_sighting",
                    severity="medium",
                    title=f"Repeated {display_label} sightings ({track}){zone_label}",
                    detail=(
                        f"Track '{track}' ({display_label}) was observed in {len(hits)} sampled frames. "
                        "This is a repeated sighting pattern, not evidence of intent. Review timestamps and footage."
                    ),
                    rule=f"Repeated track observed in {REPEATED_SIGHTING_MIN_FRAMES}+ sampled frames",
                    risk_score=min(90, 30 + len(hits) * 12),
                    created_at=hits[-1]["timestamp"],
                    latitude=hits[-1]["latitude"],
                    longitude=hits[-1]["longitude"],
                    frame_ids=evidence,
                    track_key=f"{label_norm}:{track}",
                )
                if eid:
                    created.append(eid)

            # Rule 4: Loitering (same track persisted over >= LOITERING_MIN_SECONDS)
            first_dt = parse_iso(hits[0]["timestamp"])
            last_dt = parse_iso(hits[-1]["timestamp"])
            if (
                len(hits) >= LOITERING_MIN_FRAMES
                and first_dt
                and last_dt
                and (last_dt - first_dt).total_seconds() >= LOITERING_MIN_SECONDS
            ):
                dwell = int((last_dt - first_dt).total_seconds())
                severity = "high" if (label_norm == "person" and is_after_hours(hits[-1]["timestamp"])) else "medium"
                score = 88 if severity == "high" else min(82, 48 + dwell // 30)
                eid = _insert_event_if_new(
                    con,
                    session_id=session_id,
                    kind="loitering",
                    severity=severity,
                    title=f"Possible {display_label} loitering{zone_label} ({dwell}s)",
                    detail=(
                        f"Track '{track}' ({display_label}) persisted across {len(hits)} frames "
                        f"for approximately {dwell}s ({fmt_ts(hits[0]['timestamp'])} → {fmt_ts(hits[-1]['timestamp'])}). "
                        "Verify whether activity is authorized; duration alone does not imply wrongdoing."
                    ),
                    rule=f"Same track present in {LOITERING_MIN_FRAMES}+ frames over {int(LOITERING_MIN_SECONDS)}s+",
                    risk_score=score,
                    created_at=hits[-1]["timestamp"],
                    latitude=hits[-1]["latitude"],
                    longitude=hits[-1]["longitude"],
                    frame_ids=evidence,
                    track_key=f"loiter:{label_norm}:{track}",
                )
                if eid:
                    created.append(eid)

    return created


def raise_telemetry_anomaly_event(
    con,
    *,
    session_id: str,
    timestamp: str,
    anomalies: list[str],
    latitude: float | None,
    longitude: float | None,
    altitude: float | None,
    speed: float | None,
    frame_id: str | None = None,
) -> list[str]:
    """Rule 5: Surface telemetry anomalies directly as reviewable events."""
    created: list[str] = []
    hour_bucket = (timestamp or "")[:13]
    for anomaly in anomalies:
        if anomaly == "missing_gps":
            title = "Drone telemetry missing GPS coordinates"
            detail = f"Telemetry received at {timestamp} lacked latitude/longitude. Spatial correlation is unavailable."
            severity, score = "high", 78
        elif anomaly == "altitude_out_of_range":
            title = f"Drone altitude out of safe range ({altitude} m)"
            detail = f"Telemetry at {timestamp} reported altitude {altitude} m (expected 0–500 m). Check sensor calibration."
            severity, score = "high", 80
        elif anomaly == "speed_out_of_range":
            title = f"Drone speed out of expected range ({speed} m/s)"
            detail = f"Telemetry at {timestamp} reported speed {speed} m/s (expected 0–40 m/s). Verify flight controller logs."
            severity, score = "medium", 68
        else:
            title = f"Telemetry anomaly: {anomaly}"
            detail = f"Abnormal telemetry reading ({anomaly}) recorded at {timestamp}."
            severity, score = "medium", 55

        eid = _insert_event_if_new(
            con,
            session_id=session_id,
            kind="telemetry_anomaly",
            severity=severity,
            title=title,
            detail=detail,
            rule=f"Telemetry safety check: {anomaly}",
            risk_score=score,
            created_at=timestamp,
            latitude=latitude,
            longitude=longitude,
            frame_ids=[frame_id] if frame_id else [],
            track_key=f"telemetry:{anomaly}:{hour_bucket}",
            source="telemetry_rule",
        )
        if eid:
            created.append(eid)
    return created
