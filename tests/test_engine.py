import tempfile
import unittest
from pathlib import Path
from app import db
from app.engine import add_telemetry, seed_demo, analyze_events

class EngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old = db.DATABASE_PATH
        db.DATABASE_PATH = Path(self.temp.name) / "test.db"
        db.init_db()

    def tearDown(self):
        db.DATABASE_PATH = self.old
        self.temp.cleanup()

    def test_demo_evidence_and_investigation_are_labelled(self):
        seed_demo()
        self.assertEqual(db.row("SELECT COUNT(*) n FROM frames")["n"], 5)
        event = db.row("SELECT * FROM events WHERE session_id='demo-session'")
        self.assertEqual(event["source"], "simulated")
        self.assertIn("no intent is inferred", event["detail"])
        self.assertEqual(analyze_events("demo-session"), [])

    def test_telemetry_flags_abnormal_values_and_keeps_timestamp(self):
        seed_demo()
        result = add_telemetry("demo-session", {"timestamp":"2026-01-01T00:00:00Z", "latitude":None, "longitude":None, "altitude":700, "speed":50}, "test")
        self.assertIn("missing_gps", result["anomalies"])
        self.assertIn("altitude_out_of_range", result["anomalies"])
        row = db.row("SELECT * FROM telemetry WHERE source='test'")
        self.assertEqual(row["timestamp"], "2026-01-01T00:00:00Z")
        self.assertIn("speed_out_of_range", row["anomaly"])

if __name__ == "__main__": unittest.main()
