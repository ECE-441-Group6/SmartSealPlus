// Sensorless SmartSeal+ test transmitter.
//
// This sketch represents ONE logical seal. It generates synthetic sensor
// readings, encodes the repository's version-8 packet, authenticates/encrypts
// it with the configured test key, and broadcasts it over BLE advertising.
// No sensors, buttons, buzzer, or GATT connection are used.

#include <Arduino.h>
#include <Adafruit_nRFCrypto.h>
#include <math.h>

#include "ble_manager.h"
#include "packet.h"
#include "secrets.h"
#include "sequence_manager.h"

namespace {
constexpr uint32_t PACKET_INTERVAL_MS = 2000;
// Set true only for the first upload to a board with blank sequence storage.
// After it starts successfully, set false and upload again. This makes a
// missing/corrupt sequence store fail closed rather than reuse a CCM nonce.
constexpr bool TEST_FIRST_BOOT_PROVISIONING = true;

uint32_t lastPacketMs = 0;

void stopOnError(const char *message) {
    Serial.println(message);
    while (true) {
        delay(1000);
    }
}

SealReading makeSimulatedReading(uint32_t sequence) {
    // Give each configured seal a distinct, slowly changing temperature curve.
    const float phase = (float)sequence * 0.23f + (float)SEAL_ID * 0.91f;
    float temperatureF = 38.0f + (float)SEAL_ID + 1.6f * sinf(phase);

    // Periodically put seal 2 above the configured 46 F high limit so the
    // dashboard's temperature-alert path can be exercised.
    if (SEAL_ID == 2 && sequence % 20 == 0) {
        temperatureF = 48.0f;
    }

    // Distinct event cadence helps identify which simulated seal produced an
    // event. The gateway still decides how to interpret these decoded fields.
    const bool vibrationDetected = sequence % (7U + SEAL_ID) == 0;
    const float vibrationMv = vibrationDetected
        ? 2700.0f + (float)SEAL_ID * 120.0f
        : 1100.0f + (float)SEAL_ID * 180.0f;
    const uint16_t peakJoltMg = vibrationDetected
        ? (uint16_t)(640U + (uint16_t)SEAL_ID * 160U)
        : 32U;

    // A slowly rotating gravity vector makes the dashboard orientation display
    // move without requiring an accelerometer to be attached.
    const float roll = 0.32f * sinf(phase * 0.7f);
    const float pitch = 0.28f * cosf(phase * 0.53f);
    const float xMg = 1000.0f * sinf(pitch);
    const float yMg = -1000.0f * sinf(roll) * cosf(pitch);
    const float zSquared = fmaxf(0.0f, 1000000.0f - xMg * xMg - yMg * yMg);
    const float zMg = sqrtf(zSquared);

    return {
        temperatureF,
        vibrationDetected,
        vibrationMv,
        peakJoltMg,
        (int16_t)lroundf(xMg),
        (int16_t)lroundf(yMg),
        (int16_t)lroundf(zMg),
    };
}

void sendSimulatedPacket() {
    uint8_t packet[PACKET_LENGTH];
    uint32_t sequenceForLog = 0;

    // buildPacket obtains its sequence from the same persistent flash-backed
    // allocator used by the production seal firmware.
    const SealReading reading = makeSimulatedReading(millis() / PACKET_INTERVAL_MS);
    if (!buildPacket(reading, packet)) {
        Serial.println("Could not build encrypted test packet; packet not sent.");
        return;
    }

    sequenceForLog = (uint32_t)packet[3]
        | ((uint32_t)packet[4] << 8)
        | ((uint32_t)packet[5] << 16)
        | ((uint32_t)packet[6] << 24);
    advertisePacket(packet);

    Serial.print("Simulated seal ");
    Serial.print(SEAL_ID);
    Serial.print(" | sequence ");
    Serial.print(sequenceForLog);
    Serial.print(" | temperature ");
    Serial.print(reading.temperatureF, 1);
    Serial.print(" F | vibration ");
    Serial.print(reading.vibrationDetected ? "DETECTED" : "none");
    Serial.print(" / ");
    Serial.print(reading.vibrationMv, 0);
    Serial.print(" mV | jolt ");
    Serial.print(reading.peakJoltMg);
    Serial.println(" mg");
}
}  // namespace

void setup() {
    Serial.begin(115200);
    delay(1000);
    Serial.println();
    Serial.println("SmartSeal+ sensorless BLE test transmitter");
    Serial.print("Configured logical seal ID: ");
    Serial.println(SEAL_ID);
    Serial.println("No sensors, button, buzzer, or GATT connection are used.");

    while (!nRFCrypto.begin()) {
        Serial.println("CryptoCell initialization failed; retrying.");
        delay(1000);
    }
    Serial.println("CryptoCell initialized.");

    if (!initializeSequenceCounter(TEST_FIRST_BOOT_PROVISIONING)) {
        stopOnError(
            "Sequence storage is missing or invalid. If this is the first upload, "
            "enable TEST_FIRST_BOOT_PROVISIONING. Otherwise provision a NEW test "
            "key and nonce prefix before resetting sequence state."
        );
    }

    initializeBle();
    sendSimulatedPacket();
    lastPacketMs = millis();
    Serial.println("Advertising simulated version-8 packets every 2 seconds.");
}

void loop() {
    const uint32_t now = millis();
    if ((uint32_t)(now - lastPacketMs) >= PACKET_INTERVAL_MS) {
        lastPacketMs = now;
        sendSimulatedPacket();
    }
    delay(5);
}
