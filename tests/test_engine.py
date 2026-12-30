import tempfile
import unittest
from pathlib import Path
from app import db
from app.ai_providers import answer_question, generate_one_sentence_summary
from app.engine import add_telemetry, analyze_events, seed_demo
from app.tracker import IoUTracker


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old = db.DATABASE_PATH
        db.DATABASE_PATH = Path(self.temp.name) / "test.db"
        db.init_db()

    def tearDown(self):
        db.DATABASE_PATH = self.old
        self.temp.cleanup()

    def _insert_frame_with_obj(self, session_id, frame_id, ts, label, track_id, zone="Main Gate", desc="test frame"):
        with db.connect() as con:
            if not con.execute("SELECT id FROM sessions WHERE id=?", (session_id,)).fetchone():
                con.execute(
                    "INSERT INTO sessions(id,name,source,started_at,status) VALUES(?,?,?,?,?)",
                    (session_id, session_id, "test", ts, "complete"),
                )
            con.execute(
                "INSERT INTO frames(id,session_id,frame_no,timestamp,zone,description,source) VALUES(?,?,?,?,?,?,?)",
                (frame_id, session_id, 0, ts, zone, desc, "test"),
            )
            con.execute(
                "INSERT INTO objects(frame_id,label,confidence,track_id,attributes) VALUES(?,?,?,?,?)",
                (frame_id, label, 0.92, track_id, "{}"),
            )
            db.sync_frame_fts(con, frame_id)

    def test_demo_evidence_and_investigation_are_labelled(self):
        seed_demo()
        self.assertEqual(db.row("SELECT COUNT(*) n FROM frames")["n"], 7)
        event = db.row("SELECT * FROM events WHERE session_id='demo-session' AND kind='repeated_sighting'")
        self.assertEqual(event["source"], "simulated")
        self.assertIn("Review frames to confirm authorized access", event["detail"])
        # Re-running analyze_events should NOT duplicate the seeded car repeated_sighting event
        created = analyze_events("demo-session")
        repeated = db.rows("SELECT * FROM events WHERE session_id='demo-session' AND kind='repeated_sighting'")
        self.assertEqual(len(repeated), 1)
        # Loitering event IS created for the seeded car (14 minutes apart)
        loitering = db.rows("SELECT * FROM events WHERE session_id='demo-session' AND kind='loitering'")
        self.assertEqual(len(loitering), 1)
        self.assertIn(loitering[0]["id"], created)

    def test_telemetry_flags_abnormal_values_creates_events_and_aligns_timestamp(self):
        seed_demo()
        target_frame = db.row("SELECT id, timestamp FROM frames WHERE id='demo-f002'")
        result = add_telemetry(
            "demo-session",
            {
                "timestamp": target_frame["timestamp"],
                "latitude": None,
                "longitude": None,
                "altitude": 700,
                "speed": 50,
            },
            "test",
        )
        self.assertIn("missing_gps", result["anomalies"])
        self.assertIn("altitude_out_of_range", result["anomalies"])
        self.assertIn("speed_out_of_range", result["anomalies"])
        self.assertEqual(result["linked_frame_id"], "demo-f002")
        self.assertEqual(len(result["events_created"]), 3)
        tel_events = db.rows("SELECT * FROM events WHERE kind='telemetry_anomaly'")
        self.assertEqual(len(tel_events), 3)

    def test_after_hours_person_alert_raised_at_midnight_only(self):
        self._insert_frame_with_obj("s-night", "f-mid", "2026-12-30T00:15:00+00:00", "Person", "p-1", "Main Gate")
        self._insert_frame_with_obj("s-day", "f-noon", "2026-12-30T12:15:00+00:00", "Person", "p-2", "Main Gate")

        night_created = analyze_events("s-night")
        day_created = analyze_events("s-day")

        self.assertEqual(len(night_created), 1)
        night_event = db.row("SELECT * FROM events WHERE id=?", (night_created[0],))
        self.assertEqual(night_event["kind"], "after_hours_person")
        self.assertEqual(night_event["severity"], "high")
        self.assertEqual(day_created, [])

    def test_distinct_repeated_tracks_both_trigger(self):
        for i in range(3):
            self._insert_frame_with_obj("s-dup", f"a-{i}", f"2026-12-30T13:0{i}:00+00:00", "Car", "track-car-A")
            self._insert_frame_with_obj("s-dup", f"b-{i}", f"2026-12-30T13:1{i}:00+00:00", "Car", "track-car-B")

        analyze_events("s-dup")
        repeated = db.rows("SELECT * FROM events WHERE session_id='s-dup' AND kind='repeated_sighting'")
        self.assertEqual(len(repeated), 2)

    def test_iou_tracker_preserves_identity_across_movement(self):
        tracker = IoUTracker(iou_threshold=0.2, max_center_dist=160.0)
        t0 = tracker.update(0, [{"label": "car", "bbox": [100, 100, 200, 180]}])
        t1 = tracker.update(1, [{"label": "car", "bbox": [130, 105, 230, 185]}])
        t2 = tracker.update(2, [{"label": "car", "bbox": [190, 110, 290, 190]}])
        self.assertEqual(t0[0], t1[0])
        self.assertEqual(t1[0], t2[0])

    def test_fts5_search_indexes_frames(self):
        self._insert_frame_with_obj("s-fts", "f-truck", "2026-12-30T10:00:00+00:00", "Truck", "t-1", "Garage", "Blue Ford F150 parked at garage")
        with db.connect() as con:
            if not db.has_fts5(con):
                self.skipTest("SQLite build does not include FTS5")
        hits = db.rows("SELECT frame_id FROM frames_fts WHERE frames_fts MATCH ?", ('"truck"*',))
        self.assertEqual([h["frame_id"] for h in hits], ["f-truck"])

    def test_grounded_chat_answers_objects_and_summary(self):
        seed_demo()
        all_frames = db.rows(
            "SELECT f.*, GROUP_CONCAT(o.label, ', ') objects FROM frames f "
            "LEFT JOIN objects o ON o.frame_id=f.id GROUP BY f.id ORDER BY f.timestamp"
        )
        all_events = db.rows("SELECT * FROM events ORDER BY created_at")
        counts = db.rows("SELECT label, COUNT(*) count FROM objects GROUP BY label ORDER BY count DESC")

        obj_reply = answer_question("What objects were in the video?", all_frames, all_events, counts)
        self.assertIn("Car (3)", obj_reply["answer"])
        self.assertIn("Truck (1)", obj_reply["answer"])
        self.assertIn("Person (2)", obj_reply["answer"])
        self.assertIn("Motorcycle (1)", obj_reply["answer"])

        summary = generate_one_sentence_summary(all_frames, counts, all_events)
        self.assertIn("7 indexed frame(s)", summary["summary"])


if __name__ == "__main__":
    unittest.main()
