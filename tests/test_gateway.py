import unittest
from unittest.mock import patch

from helpers import TempDatabase, reading
from Gateway import database, rules
from Gateway.gateway_main import Gateway
from Gateway.gps_tracker import _parse_rmc_speed


class FakeGPS:
    def latest_fix(self):
        return {"gps_latitude": 33.5, "gps_longitude": -112.1, "gps_speed_mph": 62.0}


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase()
        database.start_new_session()
        self.gateway = Gateway(scanner=None, gps=FakeGPS(), camera=None)

    def tearDown(self):
        self.db.close()

    def test_packet_is_stored_with_gps(self):
        self.gateway.handle_packet(reading(sequence=1))
        [event] = database.get_seal_events(1)
        self.assertEqual(event["event_number"], 0)
        self.assertEqual(event["gps_latitude"], 33.5)

    def test_photo_only_for_detections_and_rate_limited(self):
        self.gateway.handle_packet(reading(sequence=1))                          # normal
        self.gateway.handle_packet(reading(sequence=2, vibration_detected=True))  # photo
        self.gateway.handle_packet(reading(sequence=3, jolt_mg=400))             # cooldown
        self.assertIsNotNone(database.claim_artifact_job())
        self.assertIsNone(database.claim_artifact_job())

        with patch("Gateway.gateway_main.time.monotonic", return_value=10**9):
            self.gateway.handle_packet(reading(sequence=4, jolt_mg=400))         # after cooldown
        self.assertIsNotNone(database.claim_artifact_job())


class RulesTests(unittest.TestCase):
    def test_temperature_status(self):
        self.assertEqual(rules.temperature_status(None), "unknown")
        self.assertEqual(rules.temperature_status(rules.TEMP_LOW_F - 0.1), "low")
        self.assertEqual(rules.temperature_status(rules.TEMP_LOW_F), "normal")
        self.assertEqual(rules.temperature_status(rules.TEMP_HIGH_F), "normal")
        self.assertEqual(rules.temperature_status(rules.TEMP_HIGH_F + 0.1), "high")

    def test_detection_uses_seal_flag_not_millivolts(self):
        self.assertFalse(rules.is_detection(reading(vibration_mv=3000)))
        self.assertTrue(rules.is_detection(reading(vibration_detected=True, vibration_mv=0)))
        self.assertFalse(rules.is_detection(reading(jolt_mg=rules.MOVEMENT_JOLT_MG - 1)))
        self.assertTrue(rules.is_detection(reading(jolt_mg=rules.MOVEMENT_JOLT_MG)))

    def test_gps_speed_from_rmc(self):
        def nmea(body):
            checksum = 0
            for char in body:
                checksum ^= ord(char)
            return f"${body}*{checksum:02X}"

        self.assertAlmostEqual(
            _parse_rmc_speed(nmea("GPRMC,123519,A,4807.038,N,01131.000,E,052.3,084.4,230394,003.1,W")),
            60.19, places=2,
        )
        self.assertIsNone(_parse_rmc_speed(nmea("GPRMC,123519,V,,,,,,,230394,,")))


if __name__ == "__main__":
    unittest.main()
