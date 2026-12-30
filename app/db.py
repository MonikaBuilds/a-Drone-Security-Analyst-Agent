import sqlite3
from contextlib import contextmanager
from .config import DATABASE_PATH

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, name TEXT NOT NULL, source TEXT NOT NULL, started_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'complete');
CREATE TABLE IF NOT EXISTS frames(id TEXT PRIMARY KEY, session_id TEXT NOT NULL, frame_no INTEGER NOT NULL, timestamp TEXT NOT NULL, latitude REAL, longitude REAL, altitude REAL, speed REAL, drone_status TEXT, description TEXT NOT NULL, source TEXT NOT NULL, image_path TEXT, FOREIGN KEY(session_id) REFERENCES sessions(id));
CREATE TABLE IF NOT EXISTS objects(id INTEGER PRIMARY KEY AUTOINCREMENT, frame_id TEXT NOT NULL, label TEXT NOT NULL, confidence REAL NOT NULL, track_id TEXT, attributes TEXT NOT NULL DEFAULT '{}', FOREIGN KEY(frame_id) REFERENCES frames(id));
CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, session_id TEXT NOT NULL, kind TEXT NOT NULL, severity TEXT NOT NULL, title TEXT NOT NULL, detail TEXT NOT NULL, rule TEXT NOT NULL, risk_score INTEGER NOT NULL, created_at TEXT NOT NULL, latitude REAL, longitude REAL, incident_id TEXT, frame_ids TEXT NOT NULL DEFAULT '[]', source TEXT NOT NULL, FOREIGN KEY(session_id) REFERENCES sessions(id));
CREATE TABLE IF NOT EXISTS telemetry(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, timestamp TEXT NOT NULL, latitude REAL, longitude REAL, altitude REAL, speed REAL, status TEXT, anomaly TEXT, source TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_frames_time ON frames(timestamp);
CREATE INDEX IF NOT EXISTS idx_objects_label ON objects(label);
CREATE INDEX IF NOT EXISTS idx_events_time ON events(created_at);
"""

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
        # Upgrade databases created by earlier app versions.
        if "image_path" not in {r[1] for r in con.execute("PRAGMA table_info(frames)")}:
            con.execute("ALTER TABLE frames ADD COLUMN image_path TEXT")

def rows(sql, params=()):
    with connect() as con:
        return [dict(row) for row in con.execute(sql, params).fetchall()]

def row(sql, params=()):
    with connect() as con:
        result = con.execute(sql, params).fetchone()
        return dict(result) if result else None
