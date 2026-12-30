import sqlite3
from contextlib import contextmanager
from .config import DATABASE_PATH

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS sessions(
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    source TEXT NOT NULL,
    started_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'complete'
);
CREATE TABLE IF NOT EXISTS frames(
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    frame_no INTEGER NOT NULL,
    timestamp TEXT NOT NULL,
    latitude REAL,
    longitude REAL,
    altitude REAL,
    speed REAL,
    drone_status TEXT,
    zone TEXT,
    description TEXT NOT NULL,
    source TEXT NOT NULL,
    image_path TEXT,
    FOREIGN KEY(session_id) REFERENCES sessions(id)
);
CREATE TABLE IF NOT EXISTS objects(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    frame_id TEXT NOT NULL,
    label TEXT NOT NULL,
    confidence REAL NOT NULL,
    track_id TEXT,
    attributes TEXT NOT NULL DEFAULT '{}',
    FOREIGN KEY(frame_id) REFERENCES frames(id)
);
CREATE TABLE IF NOT EXISTS events(
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    severity TEXT NOT NULL,
    title TEXT NOT NULL,
    detail TEXT NOT NULL,
    rule TEXT NOT NULL,
    risk_score INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    latitude REAL,
    longitude REAL,
    incident_id TEXT,
    frame_ids TEXT NOT NULL DEFAULT '[]',
    track_key TEXT,
    status TEXT NOT NULL DEFAULT 'open',
    updated_at TEXT,
    source TEXT NOT NULL,
    FOREIGN KEY(session_id) REFERENCES sessions(id)
);
CREATE TABLE IF NOT EXISTS telemetry(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    latitude REAL,
    longitude REAL,
    altitude REAL,
    speed REAL,
    status TEXT,
    anomaly TEXT,
    source TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS event_audit(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL,
    old_status TEXT NOT NULL,
    new_status TEXT NOT NULL,
    note TEXT,
    changed_at TEXT NOT NULL,
    FOREIGN KEY(event_id) REFERENCES events(id)
);
CREATE INDEX IF NOT EXISTS idx_frames_time ON frames(timestamp);
CREATE INDEX IF NOT EXISTS idx_frames_session ON frames(session_id);
CREATE INDEX IF NOT EXISTS idx_objects_label ON objects(label);
CREATE INDEX IF NOT EXISTS idx_objects_frame ON objects(frame_id);
CREATE INDEX IF NOT EXISTS idx_events_time ON events(created_at);
CREATE INDEX IF NOT EXISTS idx_events_dedup ON events(session_id, kind, track_key);
"""

FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS frames_fts USING fts5(
    frame_id UNINDEXED,
    description,
    objects,
    zone,
    source
);
"""


def has_fts5(con: sqlite3.Connection) -> bool:
    try:
        con.execute("SELECT 1 FROM frames_fts LIMIT 1")
        return True
    except sqlite3.OperationalError:
        return False


@contextmanager
def connect():
    con = sqlite3.connect(DATABASE_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    try:
        yield con
        con.commit()
    finally:
        con.close()


def init_db():
    with connect() as con:
        con.executescript(SCHEMA)
        # Backward-compatible migrations for databases created by earlier versions.
        frame_cols = {r[1] for r in con.execute("PRAGMA table_info(frames)")}
        if "image_path" not in frame_cols:
            con.execute("ALTER TABLE frames ADD COLUMN image_path TEXT")
        if "zone" not in frame_cols:
            con.execute("ALTER TABLE frames ADD COLUMN zone TEXT")
        event_cols = {r[1] for r in con.execute("PRAGMA table_info(events)")}
        if "track_key" not in event_cols:
            con.execute("ALTER TABLE events ADD COLUMN track_key TEXT")
        if "status" not in event_cols:
            con.execute("ALTER TABLE events ADD COLUMN status TEXT NOT NULL DEFAULT 'open'")
        if "updated_at" not in event_cols:
            con.execute("ALTER TABLE events ADD COLUMN updated_at TEXT")
        try:
            con.executescript(FTS_SCHEMA)
        except sqlite3.OperationalError:
            # SQLite builds without FTS5 fall back transparently to LIKE search.
            pass
    rebuild_missing_fts()


def sync_frame_fts(con: sqlite3.Connection, frame_id: str):
    """Keep the FTS5 index synchronized for a single frame."""
    row_data = con.execute(
        """SELECT f.id, f.description, COALESCE(GROUP_CONCAT(o.label, ' '), '') AS objects,
                  COALESCE(f.zone, '') AS zone, f.source
           FROM frames f
           LEFT JOIN objects o ON o.frame_id = f.id
           WHERE f.id = ?
           GROUP BY f.id""",
        (frame_id,),
    ).fetchone()
    try:
        con.execute("DELETE FROM frames_fts WHERE frame_id = ?", (frame_id,))
        if row_data:
            con.execute(
                "INSERT INTO frames_fts(frame_id, description, objects, zone, source) VALUES(?,?,?,?,?)",
                (row_data["id"], row_data["description"], row_data["objects"], row_data["zone"], row_data["source"]),
            )
    except sqlite3.OperationalError:
        pass


def rebuild_missing_fts():
    with connect() as con:
        if not has_fts5(con):
            return
        frame_ids = [r[0] for r in con.execute("SELECT id FROM frames").fetchall()]
        fts_ids = {r[0] for r in con.execute("SELECT frame_id FROM frames_fts").fetchall()}
        for fid in frame_ids:
            if fid not in fts_ids:
                sync_frame_fts(con, fid)


def rows(sql, params=()):
    with connect() as con:
        return [dict(row) for row in con.execute(sql, params).fetchall()]


def row(sql, params=()):
    with connect() as con:
        result = con.execute(sql, params).fetchone()
        return dict(result) if result else None
