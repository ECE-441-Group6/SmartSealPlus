#include "accelerometer.h"

#include <Arduino.h>
#include <Wire.h>
#include <math.h>

namespace {

// =====================================================================
// Settings - tune these after a test drive.
// =====================================================================

// A jolt is how far the acceleration (averaged over ~50 ms, which cancels
// most road vibration) moves away from its usual value. The seal sends the
// strongest jolt since the last packet; the gateway decides what counts as
// movement.
//
// These only decide when the seal sends a packet RIGHT AWAY instead of
// waiting for the next regular one:
//   - a jolt of at least MIN_JOLT_MG (and NOISE_FACTOR x the usual road
//     vibration) lasting MOVEMENT_SAMPLES readings: a push, pickup or slide;
//   - one sharp raw reading of at least IMPACT_MIN_MG: an impact;
//   - resting TILT_DEGREES away from the usual direction for TILT_HOLD_MS.
constexpr float MIN_JOLT_MG = 100.0f;
constexpr float NOISE_FACTOR = 4.0f;
constexpr uint16_t MOVEMENT_SAMPLES = 3;        // 30 ms
constexpr float IMPACT_MIN_MG = 300.0f;
constexpr float IMPACT_NOISE_FACTOR = 4.0f;
constexpr float TILT_DEGREES = 15.0f;
constexpr uint32_t TILT_HOLD_MS = 3000;         // a corner does not count

// How quickly things are learned (time constants, seconds).
constexpr float ORIENTATION_SECONDS = 0.25f;  // smoothed X/Y/Z that is sent
constexpr float SHORT_SECONDS = 0.05f;        // averaging that cancels vibration
constexpr float BASELINE_SECONDS = 0.5f;      // usual acceleration; slow changes
                                              // (normal braking, corners)
                                              // follow along unnoticed
constexpr float NOISE_SECONDS = 5.0f;         // usual road-vibration level
constexpr float WARMUP_NOISE_SECONDS = 1.0f;  // faster learning during warm-up
constexpr float REST_SECONDS = 20.0f;         // usual resting direction (tilt)
constexpr uint32_t QUIET_BEFORE_LEARNING_MS = 2000;
constexpr uint16_t WARMUP_SAMPLES = 300;      // learn for 3 s after a reset

// =====================================================================
// ADXL345
// =====================================================================

constexpr uint8_t ADXL345_ADDRESS = 0x53;
constexpr uint8_t ADXL345_DEVICE_ID = 0xE5;
constexpr uint8_t REG_DEVICE_ID = 0x00;
constexpr uint8_t REG_DATA_FORMAT = 0x31;
constexpr uint8_t REG_BW_RATE = 0x2C;
constexpr uint8_t REG_POWER_CTL = 0x2D;
constexpr uint8_t REG_DATA_X0 = 0x32;
constexpr uint8_t MEASURE_MODE = 0x08;
constexpr uint8_t FULL_RESOLUTION_16G = 0x0B;
constexpr uint8_t DATA_RATE_100_HZ = 0x0A;
constexpr float MG_PER_COUNT = 3.9f;

constexpr uint32_t SAMPLE_INTERVAL_MS = 10;          // 100 Hz
constexpr float SAMPLE_SECONDS = SAMPLE_INTERVAL_MS / 1000.0f;

struct Vec {
    float x, y, z;
};

Vec operator-(Vec a, Vec b) { return {a.x - b.x, a.y - b.y, a.z - b.z}; }
float length(Vec v) { return sqrtf(v.x * v.x + v.y * v.y + v.z * v.z); }

// Move `average` a little toward `sample` (exponential moving average).
void smooth(Vec &average, Vec sample, float seconds) {
    const float k = SAMPLE_SECONDS / seconds;
    average.x += (sample.x - average.x) * k;
    average.y += (sample.y - average.y) * k;
    average.z += (sample.z - average.z) * k;
}

void smooth(float &average, float sample, float seconds) {
    average += (sample - average) * (SAMPLE_SECONDS / seconds);
}

float degreesBetween(Vec a, Vec b) {
    const float lengths = length(a) * length(b);
    if (lengths <= 0.0f) return 0.0f;
    float cosine = (a.x * b.x + a.y * b.y + a.z * b.z) / lengths;
    cosine = fminf(1.0f, fmaxf(-1.0f, cosine));
    return acosf(cosine) * 57.29578f;
}

// ---------------- State ----------------
bool sensorReady = false;
uint32_t lastReadMs = 0;
uint16_t warmup = 0;

Vec orientation = {0, 0, 1000};   // smoothed, sent in packets
Vec shortAverage = {0, 0, 1000};  // ~50 ms average
Vec baseline = {0, 0, 1000};      // usual acceleration
Vec rest = {0, 0, 1000};          // usual resting direction
float noiseMg = 0.0f;             // usual (averaged) jolt from road vibration
float rawNoiseMg = 0.0f;          // usual single-reading jolt

uint16_t samplesOverInARow = 0;
uint32_t lastOverMs = 0;
uint32_t tiltedSinceMs = 0;
bool tiltReported = false;

bool reported = false;            // already asked for a packet since the last one
float peakJoltMg = 0.0f;          // since the last packet

bool writeRegister(uint8_t reg, uint8_t value) {
    Wire.beginTransmission(ADXL345_ADDRESS);
    Wire.write(reg);
    Wire.write(value);
    return Wire.endTransmission() == 0;
}

bool readMg(Vec &sample) {
    Wire.beginTransmission(ADXL345_ADDRESS);
    Wire.write(REG_DATA_X0);
    if (Wire.endTransmission(false) != 0 ||
        Wire.requestFrom(ADXL345_ADDRESS, (uint8_t)6) != 6) {
        return false;
    }
    const int16_t rawX = (int16_t)(Wire.read() | (Wire.read() << 8));
    const int16_t rawY = (int16_t)(Wire.read() | (Wire.read() << 8));
    const int16_t rawZ = (int16_t)(Wire.read() | (Wire.read() << 8));
    sample = {rawX * MG_PER_COUNT, rawY * MG_PER_COUNT, rawZ * MG_PER_COUNT};
    return true;
}

// Ask for an immediate packet, once until the next packet goes out.
bool sendNow() {
    if (reported) {
        return false;
    }
    reported = true;
    return true;
}

}  // namespace

bool accelerometerBegin() {
    Wire.begin();

    Wire.beginTransmission(ADXL345_ADDRESS);
    Wire.write(REG_DEVICE_ID);
    if (Wire.endTransmission(false) != 0 ||
        Wire.requestFrom(ADXL345_ADDRESS, (uint8_t)1) != 1 ||
        Wire.read() != ADXL345_DEVICE_ID) {
        Serial.println("ADXL345 not detected.");
        return false;
    }
    if (!writeRegister(REG_DATA_FORMAT, FULL_RESOLUTION_16G) ||
        !writeRegister(REG_BW_RATE, DATA_RATE_100_HZ) ||
        !writeRegister(REG_POWER_CTL, MEASURE_MODE)) {
        Serial.println("ADXL345 configuration failed.");
        return false;
    }
    sensorReady = true;
    resetMovementDetection();
    Serial.println("ADXL345 initialized.");
    return true;
}

void resetMovementDetection() {
    warmup = 0;
    noiseMg = 0.0f;
    rawNoiseMg = 0.0f;
    samplesOverInARow = 0;
    tiltReported = false;
    tiltedSinceMs = 0;
    clearMovement();
}

bool sampleMovement() {
    const uint32_t now = millis();
    if (!sensorReady || now - lastReadMs < SAMPLE_INTERVAL_MS) {
        return false;
    }
    lastReadMs = now;

    Vec sample;
    if (!readMg(sample)) {
        return false;
    }
    if (warmup == 0) {
        orientation = shortAverage = baseline = rest = sample;
    }

    // ---- Jolt: how far the acceleration is from its usual value ----
    const float rawJolt = length(sample - baseline);       // one reading
    smooth(shortAverage, sample, SHORT_SECONDS);
    const float jolt = length(shortAverage - baseline);    // ~50 ms average
    smooth(baseline, sample, BASELINE_SECONDS);
    smooth(orientation, sample, ORIENTATION_SECONDS);

    // ---- Warm-up: learn the usual direction and vibration level ----
    if (warmup < WARMUP_SAMPLES) {
        smooth(rest, sample, ORIENTATION_SECONDS);
        if (warmup > 20) {
            smooth(noiseMg, jolt, WARMUP_NOISE_SECONDS);
            smooth(rawNoiseMg, rawJolt, WARMUP_NOISE_SECONDS);
        }
        warmup++;
        lastOverMs = now;
        return false;
    }

    const float bar = fmaxf(MIN_JOLT_MG, NOISE_FACTOR * noiseMg);
    const float impactBar = fmaxf(IMPACT_MIN_MG, IMPACT_NOISE_FACTOR * rawNoiseMg);
    bool newEvent = false;

    // Report the averaged jolt (ignores road buzz), except that a sharp
    // impact is reported at full strength.
    peakJoltMg = fmaxf(peakJoltMg, jolt);
    if (rawJolt > impactBar) {
        peakJoltMg = fmaxf(peakJoltMg, rawJolt);
        lastOverMs = now;
        newEvent |= sendNow();
    } else {
        smooth(rawNoiseMg, rawJolt, NOISE_SECONDS);
    }

    if (jolt > bar) {
        lastOverMs = now;
        if (++samplesOverInARow >= MOVEMENT_SAMPLES) {
            newEvent |= sendNow();
        }
    } else {
        samplesOverInARow = 0;
        smooth(noiseMg, jolt, NOISE_SECONDS);   // learn only from ordinary readings
    }

    // ---- Tilt: resting at a new angle for a while ----
    const float angle = degreesBetween(orientation, rest);
    if (angle > TILT_DEGREES) {
        if (tiltedSinceMs == 0) {
            tiltedSinceMs = now;
        }
        if (!tiltReported && now - tiltedSinceMs >= TILT_HOLD_MS) {
            tiltReported = true;
            newEvent |= sendNow();
        }
    } else {
        tiltedSinceMs = 0;
        if (angle < TILT_DEGREES / 2) {
            tiltReported = false;
        }
    }
    // Once it has been still at its new angle, that becomes the usual one.
    if (now - lastOverMs > QUIET_BEFORE_LEARNING_MS) {
        smooth(rest, orientation, REST_SECONDS);
    }

    return newEvent;
}

uint16_t getPeakJoltMg() {
    if (!isfinite(peakJoltMg) || peakJoltMg <= 0.0f) return 0;
    if (peakJoltMg >= 65535.0f) return 65535;
    return (uint16_t)lroundf(peakJoltMg);
}

void clearMovement() {
    reported = false;
    peakJoltMg = 0.0f;
}

void getOrientationMg(int16_t &x, int16_t &y, int16_t &z) {
    x = (int16_t)lroundf(orientation.x);
    y = (int16_t)lroundf(orientation.y);
    z = (int16_t)lroundf(orientation.z);
}
