import tempfile
import unittest
from pathlib import Path
from fastapi.testclient import TestClient
from app import db
from app.main import app


class ApiIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old_db = db.DATABASE_PATH
        db.DATABASE_PATH = Path(self.temp.name) / "api_test.db"
        self.client_ctx = TestClient(app)
        self.client = self.client_ctx.__enter__()

    def tearDown(self):
        self.client_ctx.__exit__(None, None, None)
        db.DATABASE_PATH = self.old_db
        self.temp.cleanup()

    def test_overview_summary_and_session_scoping(self):
        ov = self.client.get("/api/overview").json()
        self.assertEqual(ov["frames"], 7)
        self.assertIn("lat", ov["site"])

        scoped = self.client.get("/api/overview?session_id=nonexistent").json()
        self.assertEqual(scoped["frames"], 0)
        self.assertEqual(scoped["events"], [])

        summary = self.client.get("/api/summary").json()
        self.assertIn("7 indexed frame(s)", summary["summary"])

    def test_midnight_simulation_and_alert_audit_trail(self):
        events = self.client.get("/api/events?status=open").json()
        high = next(e for e in events if e["kind"] == "after_hours_vehicle")
        self.assertEqual(high["severity"], "high")
        self.assertTrue(len(high["evidence_frames"]) >= 1)
        self.assertEqual(high["evidence_frames"][0]["zone"], "Night Lot")

        patch = self.client.patch(
            f"/api/events/{high['id']}",
            json={"status": "acknowledged", "note": "Guard verified gate camera"},
        )
        self.assertEqual(patch.status_code, 200)

        audit = self.client.get(f"/api/events/{high['id']}/audit").json()
        self.assertEqual(len(audit), 1)
        self.assertEqual(audit[0]["old_status"], "open")
        self.assertEqual(audit[0]["new_status"], "acknowledged")
        self.assertEqual(audit[0]["note"], "Guard verified gate camera")

        # Also verify pre-seeded dismissed alert is present
        dismissed = self.client.get("/api/events?status=dismissed").json()
        self.assertGreaterEqual(len(dismissed), 1)

    def test_telemetry_validation_and_anomaly_event(self):
        bad = self.client.post("/api/telemetry", json={"altitude": "not-a-number"})
        self.assertEqual(bad.status_code, 422)

        res = self.client.post(
            "/api/telemetry",
            json={"session_id": "demo-session", "latitude": None, "longitude": None, "altitude": 700, "speed": 55},
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.json()["events_created"]), 3)

    def test_agent_chat_returns_tool_trace(self):
        res = self.client.post("/api/chat", json={"question": "What objects were in the video?"})
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertIn("Car (4)", data["answer"])
        self.assertTrue(len(data["trace"]) >= 1)
        tool_names = [t["tool"] for t in data["trace"]]
        self.assertIn("count_objects", tool_names)

    def test_report_endpoint(self):
        rep = self.client.get("/api/report").json()
        self.assertEqual(rep["frames"], 7)
        self.assertIn("one_sentence_summary", rep)


if __name__ == "__main__":
    unittest.main()
