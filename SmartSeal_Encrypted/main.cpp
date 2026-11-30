// SmartSeal+ seal firmware: sample sensors and broadcast encrypted packets.
//
//   Power-up     starts sampling and advertising straight away
//   Button D6    turns the buzzer on or off (hold during power-up = first-time
//                sequence provisioning)
//   Buzzer D3    while turned on, sounds for BUZZER_EVENT_MS on every
//                vibration or accelerometer event (never for temperature)
//
//   - temperature and vibration sampled at 1 kHz, accelerometer at 100 Hz
//   - a packet every PERIODIC_PACKET_INTERVAL_MS
//   - an extra packet immediately when vibration or movement starts
//     (but never closer together than MIN_PACKET_GAP_MS)

#include <Arduino.h>
#include <Adafruit_TinyUSB.h>
#include <Adafruit_nRFCrypto.h>
#include <math.h>

#include "accelerometer.h"
#include "ble_manager.h"
#include "config.h"
#include "packet.h"
#include "sensor_manager.h"
#include "sequence_manager.h"

namespace {

bool eventPending = false;      // vibration/movement started; send ASAP
uint32_t lastPacketMs = 0;

int lastButtonReading = HIGH;
int stableButtonState = HIGH;
uint32_t lastDebounceMs = 0;

bool buzzerEnabled = BUZZER_ON_AT_POWER_UP;
bool buzzerOn = false;
uint32_t buzzerOffAtMs = 0;

// ---------------- Buzzer (never blocks sampling) ----------------

void buzz(uint32_t now, uint32_t durationMs) {
    if (durationMs == 0) {
        return;
    }
    digitalWrite(BUZZER_PIN, HIGH);
    buzzerOn = true;
    buzzerOffAtMs = now + durationMs;   // a new event restarts the time
}

void updateBuzzer(uint32_t now) {
    if (buzzerOn && (int32_t)(now - buzzerOffAtMs) >= 0) {
        digitalWrite(BUZZER_PIN, LOW);
        buzzerOn = false;
    }
}

void toggleBuzzer(uint32_t now) {
    buzzerEnabled = !buzzerEnabled;
    if (buzzerEnabled) {
        buzz(now, BUZZER_CONFIRM_MS);
        Serial.println("Buzzer ON: sounds on vibration and accelerometer events.");
    } else {
        digitalWrite(BUZZER_PIN, LOW);
        buzzerOn = false;
        Serial.println("Buzzer OFF.");
    }
}

// A vibration or accelerometer event: send a packet soon and, if the buzzer
// is turned on, sound it.
void onSensorEvent(uint32_t now) {
    eventPending = true;
    if (buzzerEnabled) {
        buzz(now, BUZZER_EVENT_MS);
    }
}

// ---------------- Button ----------------

void updateButton(uint32_t now) {
    const int reading = digitalRead(BUTTON_PIN);
    if (reading != lastButtonReading) {
        lastButtonReading = reading;
        lastDebounceMs = now;
    }
    if (now - lastDebounceMs < BUTTON_DEBOUNCE_MS || reading == stableButtonState) {
        return;
    }
    stableButtonState = reading;
    if (stableButtonState == LOW) {   // pressed
        toggleBuzzer(now);
    }
}

// ---------------- Packets ----------------

void printReading(const SealReading &reading) {
    Serial.print("Packet sent | temp ");
    if (isnan(reading.temperatureF)) {
        Serial.print("(warming up)");
    } else {
        Serial.print(reading.temperatureF, 1);
        Serial.print(" F");
    }
    Serial.print(" | vibration ");
    Serial.print(reading.vibrationDetected ? "DETECTED " : "none ");
    Serial.print(reading.vibrationMv, 0);
    Serial.print(" mV | jolt ");
    Serial.print(reading.peakJoltMg);
    Serial.print(" mg | X/Y/Z ");
    Serial.print(reading.orientationXMg);
    Serial.print("/");
    Serial.print(reading.orientationYMg);
    Serial.print("/");
    Serial.print(reading.orientationZMg);
    Serial.println(" mg");
}

void sendPacket(uint32_t now) {
    const VibrationReading vibration = getVibration();
    int16_t x, y, z;
    getOrientationMg(x, y, z);
    const SealReading reading = {
        getTemperatureF(),
        vibration.detected,
        vibration.rmsMv,
        getPeakJoltMg(),
        x,
        y,
        z,
    };

    uint8_t packet[PACKET_LENGTH];
    if (!buildPacket(reading, packet)) {
        Serial.println("Could not build encrypted packet.");
        return;
    }

    advertisePacket(packet);
    clearMovement();            // next packet reports the jolt since this one
    eventPending = false;
    lastPacketMs = now;
    printReading(reading);
}

// Retry a hardware init step until it succeeds.
void initializeOrRetry(bool (*init)(), const char *name) {
    while (!init()) {
        Serial.print("ERROR: ");
        Serial.print(name);
        Serial.println(" initialization failed... retrying");
        delay(1000);
    }
}

bool cryptoBegin() { return nRFCrypto.begin(); }

}  // namespace

void setup() {
    Serial.begin(115200);
    delay(1000);
    Serial.println();
    Serial.println("==============================");
    Serial.println(" SmartSeal+ Secure BLE");
    Serial.println("==============================");

    analogReadResolution(ADC_RESOLUTION_BITS);
    pinMode(TEMP_PIN, INPUT);
    pinMode(VIBRATION_PIN, INPUT);
    pinMode(BUTTON_PIN, INPUT_PULLUP);
    pinMode(BUZZER_PIN, OUTPUT);
    digitalWrite(BUZZER_PIN, LOW);

    // Holding the button during power-up allows first-time sequence setup.
    const bool provisioningRequested = digitalRead(BUTTON_PIN) == LOW;

    initializeOrRetry(accelerometerBegin, "Accelerometer");
    initializeOrRetry(cryptoBegin, "CryptoCell");

    if (!initializeSequenceCounter(provisioningRequested)) {
        Serial.println("ERROR: Secure sequence initialization failed.");
        while (true) {
            delay(1000);
        }
    }

    initializeBle();

    // Start sampling now. The first packet goes out one interval from now,
    // once the temperature average has a full second of samples.
    resetSensors();
    resetMovementDetection();
    lastPacketMs = millis();
    // A button held for provisioning must be released before it counts.
    lastButtonReading = stableButtonState = digitalRead(BUTTON_PIN);
    Serial.println("Running. Press the button to turn the buzzer on or off.");
}

void loop() {
    const uint32_t now = millis();
    updateButton(now);
    updateBuzzer(now);

    sampleTemperature();
    if (sampleVibration()) {
        onSensorEvent(now);
    }
    if (sampleMovement()) {
        onSensorEvent(now);
    }

    const uint32_t sinceLastPacket = now - lastPacketMs;
    const bool periodicDue = sinceLastPacket >= PERIODIC_PACKET_INTERVAL_MS;
    const bool eventDue = eventPending && sinceLastPacket >= MIN_PACKET_GAP_MS;
    if (periodicDue || eventDue) {
        sendPacket(now);
    }
}
