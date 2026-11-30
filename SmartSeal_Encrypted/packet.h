#pragma once

// =====================================================================
// SmartSeal+ radio packet: THE ONE PLACE THAT DEFINES THE PACKET.
//
// To add or change a field:
//   1. Add it to SealReading below.
//   2. Write it in buildPacket() in packet.cpp and update PLAINTEXT_LENGTH.
//   3. Read it in decode_fields() in the gateway's Gateway/seal_packet.py.
//   4. Bump PROTOCOL_VERSION here and in Gateway/seal_packet.py.
//
// Packet bytes (sent after the 2-byte company ID 0x5353):
//   [0]      magic 0xA5                      (plain, authenticated)
//   [1]      protocol version                (plain, authenticated)
//   [2]      seal ID                         (plain, authenticated)
//   [3-6]    sequence number, uint32 LE      (plain, authenticated)
//   [7-14]   encrypted sensor fields (8 bytes, layout below)
//   [15-22]  AES-CCM authentication tag (8 bytes)
// With the BLE flags this uses 30 of the 31 advertisement bytes.
//
// Encrypted sensor fields:
//   [0-1]  temperature, deg F x 10, int16 LE   (-32768 = not ready yet)
//   [2-3]  vibration, uint16 LE: top bit = vibration detected,
//          other 15 bits = vibration RMS in millivolts (0-32767)
//   [4]    strongest jolt since the last packet, units of 16 mg (0-4080 mg)
//   [5]    orientation X, units of 1/64 g (~16 mg), int8 (-2 g to +2 g)
//   [6]    orientation Y, same units
//   [7]    orientation Z, same units
// =====================================================================

#include <Arduino.h>

struct SealReading {
    float    temperatureF;      // NAN until the averaging window is full
    bool     vibrationDetected;
    float    vibrationMv;
    uint16_t peakJoltMg;        // strongest jolt since the last packet
    int16_t  orientationXMg;    // which way gravity points (smoothed)
    int16_t  orientationYMg;
    int16_t  orientationZMg;
};

constexpr uint16_t MANUFACTURER_ID  = 0x5353;
constexpr uint8_t  MAGIC            = 0xA5;
constexpr uint8_t  PROTOCOL_VERSION = 8;

constexpr uint8_t HEADER_LENGTH    = 7;
constexpr uint8_t PLAINTEXT_LENGTH = 8;
constexpr uint8_t TAG_LENGTH       = 8;
constexpr uint8_t PACKET_LENGTH    = HEADER_LENGTH + PLAINTEXT_LENGTH + TAG_LENGTH;  // 23

constexpr int16_t TEMPERATURE_NOT_READY = INT16_MIN;
constexpr uint16_t VIBRATION_DETECTED_BIT = 0x8000;
constexpr uint16_t VIBRATION_MV_MASK = 0x7FFF;
constexpr float   JOLT_MG_PER_UNIT = 16.0f;
constexpr float   ORIENTATION_MG_PER_UNIT = 1000.0f / 64.0f;

// Encodes the reading, encrypts it, and writes PACKET_LENGTH bytes to packet.
// Returns false if no sequence number is available or encryption fails.
bool buildPacket(const SealReading &reading, uint8_t packet[PACKET_LENGTH]);
