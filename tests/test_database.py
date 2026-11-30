import csv
import sqlite3
import unittest

from helpers import TempDatabase, reading
from Gateway import database


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase()
        database.start_new_session()

    def tearDown(self):
        self.db.close()

    def test_event_numbers_count_from_zero_per_seal(self):
        numbers = [
            database.accept_event(reading(seal_id=seal, sequence=seq))["event_number"]
            for seal, seq in [(1, 10), (1, 11), (2, 500), (1, 12), (2, 501)]
        ]
        self.assertEqual(numbers, [0, 1, 0, 2, 1])

    def test_replayed_or_old_sequence_is_rejected(self):
        self.assertIsNotNone(database.accept_event(reading(sequence=5)))
        self.assertIsNone(database.accept_event(reading(sequence=5)))
        self.assertIsNone(database.accept_event(reading(sequence=4)))
        self.assertIsNotNone(database.accept_event(reading(sequence=6)))

    def test_new_session_archives_clears_and_restarts_numbering(self):
        database.accept_event(reading(sequence=1))
        database.accept_event(reading(sequence=2))
        database.record_gps_point(33.4, -112.0, 61.5)

        archive = database.start_new_session()

        self.assertTrue(archive.is_file())
        with archive.open(newline="", encoding="utf-8") as archive_file:
            self.assertEqual(len(list(csv.DictReader(archive_file))), 2)
        self.assertEqual(database.get_seal_summaries(), [])
        self.assertEqual(database.get_gps_track(), [])
        # Simulation resets replay marks, so sequence 1 is new again.
        self.assertEqual(database.accept_event(reading(sequence=1))["event_number"], 0)

    def test_photo_job_is_queued_and_completed(self):
        event = database.accept_event(
            reading(vibration_detected=True), queue_photo=True
        )
        self.assertTrue(event["photo_queued"])
        job_id, job_event, _ = database.claim_artifact_job()
        self.assertEqual(job_event["event_number"], 0)
        database.complete_artifact_job(job_id, job_event, "photo.jpg", "looks fine")
        stored = database.get_seal_events(1)[0]
        self.assertEqual((stored["image_path"], stored["ai_analysis"]), ("photo.jpg", "looks fine"))
        self.assertIsNone(database.claim_artifact_job())

    def test_seal_summaries(self):
        database.accept_event(reading(seal_id=2, sequence=1))
        database.accept_event(reading(seal_id=2, sequence=2, jolt_mg=480, accel_x_mg=-250))
        database.accept_event(reading(seal_id=1, sequence=1))
        summaries = database.get_seal_summaries()
        self.assertEqual([s["seal_id"] for s in summaries], [1, 2])
        seal_2 = summaries[1]
        self.assertEqual(seal_2["event_count"], 2)
        self.assertEqual(seal_2["detection_count"], 1)
        self.assertEqual(seal_2["latest"]["jolt_mg"], 480)
        self.assertEqual(seal_2["latest"]["accel_x_mg"], -250)

    def test_archive_round_trip(self):
        database.accept_event(reading(sequence=1, temperature_f=None, vibration_detected=True))
        archive = database.archive_events()
        [event] = database.read_archive(archive)
        self.assertIsNone(event["temperature_f"])
        self.assertTrue(event["vibration_detected"])
        self.assertEqual(event["event_number"], 0)
        self.assertEqual((event["accel_x_mg"], event["accel_z_mg"], event["jolt_mg"]), (0, 1000, 32))


class MigrationTests(unittest.TestCase):
    def test_old_tables_are_archived_and_replay_marks_kept(self):
        db = TempDatabase()
        try:
            database.DB_NAME.unlink()
            for leftover in database.DB_NAME.parent.glob("smartseal.db-*"):
                leftover.unlink()
            conn = sqlite3.connect(database.DB_NAME)
            conn.executescript("""
                CREATE TABLE events(id INTEGER PRIMARY KEY, timestamp TEXT, seal_id INTEGER,
                    event_sequence INTEGER, temperature REAL);
                INSERT INTO events VALUES (1, '2026-11-20T10:00:00+00:00', 1, 40, 5.0);
                CREATE TABLE seal_status(seal_id INTEGER PRIMARY KEY, last_seen TEXT,
                    last_event_sequence INTEGER);
                INSERT INTO seal_status VALUES (1, '2026-11-20', 40);
            """)
            conn.commit()
            conn.close()

            database.init_database()

            self.assertEqual(len(list(database.ARCHIVE_DIRECTORY.glob("*.csv"))), 1)
            self.assertIsNone(database.accept_event(reading(sequence=40)))
            self.assertIsNotNone(database.accept_event(reading(sequence=41)))
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
