"""SmartSeal+ radio packet: THE ONE PLACE THE GATEWAY READS THE PACKET.

This mirrors packet.h / packet.cpp in the seal firmware. To add or change a
field, edit buildPacket() in the firmware and decode_fields() here, and bump
PROTOCOL_VERSION on both sides.

Packet bytes (after the 2-byte company ID 0x5353):
    [0]      magic 0xA5                      (plain, authenticated)
    [1]      protocol version                (plain, authenticated)
    [2]      seal ID                         (plain, authenticated)
    [3-6]    sequence number, uint32 LE      (plain, authenticated)
    [7-14]   encrypted sensor fields (8 bytes)
    [15-22]  AES-CCM authentication tag (8 bytes)

Encrypted sensor fields:
    [0-1]  temperature, deg F x 10, int16 LE   (-32768 = not ready yet)
    [2-3]  vibration, uint16 LE: top bit = vibration detected,
           other 15 bits = vibration RMS in millivolts
    [4]    strongest jolt since the last packet, units of 16 mg
    [5]    orientation X, units of 1/64 g (~16 mg), int8
    [6]    orientation Y, same
    [7]    orientation Z, same
"""

import struct

MANUFACTURER_ID = 0x5353
MAGIC = 0xA5
PROTOCOL_VERSION = 8

HEADER_LENGTH = 7
PLAINTEXT_LENGTH = 8
TAG_LENGTH = 8
PACKET_LENGTH = HEADER_LENGTH + PLAINTEXT_LENGTH + TAG_LENGTH  # 23

TEMPERATURE_NOT_READY = -32768
VIBRATION_DETECTED_BIT = 0x8000
VIBRATION_MV_MASK = 0x7FFF
JOLT_MG_PER_UNIT = 16
ORIENTATION_MG_PER_UNIT = 1000 / 64
FIELDS_FORMAT = "<hHBbbb"     # matches the 8 bytes above


def decode_fields(plaintext):
    """Turn the 8 decrypted bytes into named sensor values."""
    temperature_tenths, vibration, jolt, x, y, z = struct.unpack(FIELDS_FORMAT, plaintext)
    return {
        "temperature_f": (
            None if temperature_tenths == TEMPERATURE_NOT_READY
            else temperature_tenths / 10.0
        ),
        "vibration_detected": bool(vibration & VIBRATION_DETECTED_BIT),
        "vibration_mv": vibration & VIBRATION_MV_MASK,
        "jolt_mg": jolt * JOLT_MG_PER_UNIT,
        # Which way gravity points, in milli-g (flat face-up = 0, 0, 1000).
        "accel_x_mg": round(x * ORIENTATION_MG_PER_UNIT),
        "accel_y_mg": round(y * ORIENTATION_MG_PER_UNIT),
        "accel_z_mg": round(z * ORIENTATION_MG_PER_UNIT),
    }


def decode_packet(payload, seal_keys):
    """Authenticate, decrypt and decode one packet.

    seal_keys maps seal ID -> (AESCCM cipher, 9-byte nonce prefix).
    Returns a dict, or None if the bytes are not a valid packet from a
    known seal (wrong length, wrong version, unknown seal, bad tag ...).
    """
    if not isinstance(payload, (bytes, bytearray)):
        return None
    payload = bytes(payload)
    # Some BLE backends leave the company ID in front of the payload.
    if len(payload) == PACKET_LENGTH + 2 and payload[:2] == MANUFACTURER_ID.to_bytes(2, "little"):
        payload = payload[2:]
    if (
        len(payload) != PACKET_LENGTH
        or payload[0] != MAGIC
        or payload[1] != PROTOCOL_VERSION
    ):
        return None

    seal_id = payload[2]
    crypto = seal_keys.get(seal_id)
    if crypto is None:
        return None
    cipher, nonce_prefix = crypto

    header = payload[:HEADER_LENGTH]
    sequence_bytes = payload[3:7]
    try:
        plaintext = cipher.decrypt(
            nonce_prefix + sequence_bytes, payload[HEADER_LENGTH:], header
        )
        fields = decode_fields(plaintext)
    except Exception:
        return None

    return {
        "seal_id": seal_id,
        "sequence": int.from_bytes(sequence_bytes, "little"),
        **fields,
    }


def encode_packet(seal_id, sequence, fields, cipher, nonce_prefix):
    """Build a packet exactly like the firmware does (for tests and simulation)."""
    def clamp(value, low, high):
        return max(low, min(high, round(value)))

    temperature = fields.get("temperature_f")
    vibration = clamp(fields.get("vibration_mv", 0), 0, VIBRATION_MV_MASK)
    if fields.get("vibration_detected"):
        vibration |= VIBRATION_DETECTED_BIT
    plaintext = struct.pack(
        FIELDS_FORMAT,
        TEMPERATURE_NOT_READY if temperature is None else round(temperature * 10),
        vibration,
        clamp(fields.get("jolt_mg", 0) / JOLT_MG_PER_UNIT, 0, 255),
        clamp(fields.get("accel_x_mg", 0) / ORIENTATION_MG_PER_UNIT, -128, 127),
        clamp(fields.get("accel_y_mg", 0) / ORIENTATION_MG_PER_UNIT, -128, 127),
        clamp(fields.get("accel_z_mg", 1000) / ORIENTATION_MG_PER_UNIT, -128, 127),
    )
    header = bytes([MAGIC, PROTOCOL_VERSION, seal_id]) + sequence.to_bytes(4, "little")
    return header + cipher.encrypt(nonce_prefix + header[3:7], plaintext, header)
