import unittest
from unittest.mock import patch

from helpers import TempDatabase, reading
from Gateway import database
from Dashboard import dashboard


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase()
        database.start_new_session()
        self.client = dashboard.app.test_client()

    def tearDown(self):
        self.db.close()

    def test_state_lists_seals_rules_and_load(self):
        database.accept_event(reading(seal_id=4, sequence=1))
        database.record_gps_point(33.4, -112.0, 58.2)
        state = self.client.get("/api/state").get_json()
        self.assertEqual(state["rules"]["temp_low_f"], 36.0)
        self.assertEqual(state["rules"]["temp_high_f"], 46.0)
        self.assertEqual([s["seal_id"] for s in state["seals"]], [4])
        self.assertTrue(state["seals"][0]["online"])
        self.assertEqual(state["gps_track"][0]["speed_mph"], 58.2)
        self.assertEqual(state["rules"]["movement_jolt_mg"], 100)
        self.assertEqual(state["load"]["driver_name"], "John Doe")

    def test_seal_events_newest_first(self):
        for sequence in (1, 2, 3):
            database.accept_event(reading(sequence=sequence))
        events = self.client.get("/api/seals/1/events").get_json()
        self.assertEqual([e["event_number"] for e in events], [2, 1, 0])

    def test_camera_frame(self):
        frame = self.db.root / "camera.jpg"
        with patch.object(dashboard, "LIVE_FRAME_PATH", frame):
            self.assertEqual(self.client.get("/camera/live.jpg").status_code, 404)
            frame.write_bytes(b"\xff\xd8jpeg")
            response = self.client.get("/camera/live.jpg")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.mimetype, "image/jpeg")

    def test_session_start_and_stop_need_sign_in(self):
        self.assertEqual(self.client.post("/api/session/start").status_code, 401)
        self.assertIsNone(database.take_gateway_request())

        with self.client.session_transaction() as signed_in:
            signed_in["username"] = "seal-admin"
            signed_in["csrf_token"] = "token"
        headers = {"X-CSRF-Token": "token"}
        self.assertEqual(self.client.post("/api/session/start", headers=headers).status_code, 200)
        self.assertEqual(database.take_gateway_request(), "start")
        self.assertEqual(self.client.post("/api/session/stop", headers=headers).status_code, 200)
        self.assertEqual(database.take_gateway_request(), "stop")

    def test_state_reports_the_session(self):
        database.set_gateway_running(False)
        database.set_gateway_archive(database.ARCHIVE_DIRECTORY / "SmartSeal_Events_x.csv")
        gateway = self.client.get("/api/state").get_json()["gateway"]
        self.assertFalse(gateway["running"])
        self.assertEqual(gateway["last_archive"], "SmartSeal_Events_x.csv")
        database.set_gateway_running(True)
        self.assertTrue(self.client.get("/api/state").get_json()["gateway"]["running"])

    def test_home_page_renders(self):
        self.assertEqual(self.client.get("/").status_code, 200)

    def test_quick_archives_do_not_overwrite_and_are_listed(self):
        database.accept_event(reading(sequence=1))
        first = database.archive_events()
        database.accept_event(reading(sequence=2))
        second = database.archive_events()
        self.assertNotEqual(first, second)
        with patch.object(dashboard, "ARCHIVE_DIRECTORY", database.ARCHIVE_DIRECTORY):
            listed = self.client.get("/api/archives").get_json()
            self.assertEqual(sorted(listed), sorted([first.name, second.name]))
            # Goes through the real file-name check (ARCHIVE_FILENAME).
            rows = self.client.get(f"/api/archives/{first.name}").get_json()
        self.assertEqual(len(rows), 1)


if __name__ == "__main__":
    unittest.main()
