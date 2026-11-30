import os
import unittest

from cryptography.hazmat.primitives.ciphers.aead import AESCCM

import helpers  # noqa: F401  (sets up the environment)
from Gateway import seal_packet
from Gateway.seal_packet import decode_packet, encode_packet

FIELDS = {
    "temperature_f": 38.4,
    "vibration_detected": True,
    "vibration_mv": 1734,
    "jolt_mg": 480,          # multiples of 16 mg survive exactly
    "accel_x_mg": -250,      # multiples of 15.625 mg survive exactly
    "accel_y_mg": 500,
    "accel_z_mg": 828,
}


class SealPacketTests(unittest.TestCase):
    def setUp(self):
        self.cipher = AESCCM(os.urandom(16), tag_length=8)
        self.prefix = os.urandom(9)
        self.keys = {3: (self.cipher, self.prefix)}

    def packet(self, fields=FIELDS, seal_id=3, sequence=77):
        return encode_packet(seal_id, sequence, fields, self.cipher, self.prefix)

    def test_round_trip(self):
        payload = self.packet()
        self.assertEqual(len(payload), seal_packet.PACKET_LENGTH)
        self.assertEqual(
            decode_packet(payload, self.keys),
            {"seal_id": 3, "sequence": 77, **FIELDS},
        )

    def test_fits_in_one_ble_advertisement(self):
        # flags (3) + manufacturer data length/type (2) + company ID (2) + packet
        self.assertLessEqual(3 + 2 + 2 + len(self.packet()), 31)

    def test_large_values_are_clamped(self):
        decoded = decode_packet(self.packet({**FIELDS, "jolt_mg": 9000, "accel_x_mg": -3000}), self.keys)
        self.assertEqual(decoded["jolt_mg"], 255 * 16)
        self.assertEqual(decoded["accel_x_mg"], -2000)

    def test_negative_temperature(self):
        decoded = decode_packet(self.packet({**FIELDS, "temperature_f": -4.5}), self.keys)
        self.assertEqual(decoded["temperature_f"], -4.5)

    def test_temperature_not_ready_is_none(self):
        decoded = decode_packet(self.packet({**FIELDS, "temperature_f": None}), self.keys)
        self.assertIsNone(decoded["temperature_f"])

    def test_company_id_prefix_is_accepted(self):
        payload = seal_packet.MANUFACTURER_ID.to_bytes(2, "little") + self.packet()
        self.assertIsNotNone(decode_packet(payload, self.keys))

    def test_rejects_changed_bytes(self):
        payload = bytearray(self.packet())
        for index in (2, 4, 9, 20):   # seal id, sequence, ciphertext, tag
            changed = bytearray(payload)
            changed[index] ^= 0x01
            self.assertIsNone(decode_packet(bytes(changed), self.keys), index)

    def test_rejects_unknown_seal_wrong_version_and_length(self):
        self.assertIsNone(decode_packet(self.packet(seal_id=9), self.keys))
        payload = bytearray(self.packet())
        payload[1] = seal_packet.PROTOCOL_VERSION - 1
        self.assertIsNone(decode_packet(bytes(payload), self.keys))
        self.assertIsNone(decode_packet(self.packet()[:-1], self.keys))
        self.assertIsNone(decode_packet(None, self.keys))

    def test_vibration_flag_and_millivolts_share_two_bytes(self):
        quiet = decode_packet(self.packet({**FIELDS, "vibration_detected": False, "vibration_mv": 3300}), self.keys)
        self.assertEqual((quiet["vibration_detected"], quiet["vibration_mv"]), (False, 3300))
        loud = decode_packet(self.packet({**FIELDS, "vibration_detected": True, "vibration_mv": 0}), self.keys)
        self.assertEqual((loud["vibration_detected"], loud["vibration_mv"]), (True, 0))


if __name__ == "__main__":
    unittest.main()
