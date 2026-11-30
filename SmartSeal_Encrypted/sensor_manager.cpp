#include "sensor_manager.h"

#include <math.h>
#include <string.h>

#include "config.h"

namespace {

// ---------------- Shared sampling ----------------
constexpr uint32_t SAMPLE_RATE_HZ = 1000;
constexpr uint32_t SAMPLE_INTERVAL_US = 1000000UL / SAMPLE_RATE_HZ;

// ---------------- Temperature settings ----------------
constexpr float R25 = 10000.0f;
constexpr float BETA = 3950.0f;
constexpr float T25_K = 298.15f;
constexpr float R_BOTTOM_OHMS = 1000.0f;
constexpr float TEMP_OFFSET_F = 5.2f;   // calibration offset
constexpr int   TEMP_WINDOW_SIZE = 1000; // 1 second of samples

// ---------------- Vibration settings ----------------
constexpr int VIB_RMS_WINDOW_SIZE = 1000;   // 1 second of samples
constexpr int VIB_RMS_STEP_SIZE = 10;       // recompute RMS every 10 samples
constexpr int VIB_RMS_SCALE = 100;
constexpr uint32_t VIB_ON_OFF_THRESHOLD = 6000;
constexpr unsigned long VIB_OFF_DEBOUNCE_MS = 500;

// ---------------- Temperature state ----------------
uint16_t tempSamples[TEMP_WINDOW_SIZE] = {0};
int tempIndex = 0;
int tempCount = 0;
uint32_t tempSum = 0;
unsigned long tempLastSampleUs = 0;

// ---------------- Vibration state ----------------
uint16_t vibSamples[VIB_RMS_WINDOW_SIZE] = {0};
int vibIndex = 0;
int vibCount = 0;
int samplesSinceUpdate = 0;
double sumSquares = 0;

int previousRMS = 0;
int previousDifference1 = 0;
bool firstRMS = true;
bool firstDifference1 = true;

unsigned long belowThresholdStart = 0;
bool waitingToTurnOff = false;
unsigned long vibLastSampleUs = 0;

VibrationReading vibration = {false, 0.0f};

// True (and advances the timer) when the next 1 kHz sample is due.
bool sampleDue(unsigned long &lastSampleUs) {
    if (micros() - lastSampleUs < SAMPLE_INTERVAL_US) {
        return false;
    }
    lastSampleUs += SAMPLE_INTERVAL_US;
    return true;
}

// Run the on/off detector on a new RMS value. Returns true on OFF -> ON.
bool updateDetection(int rms) {
    const int difference1 = firstRMS ? 0 : rms - previousRMS;
    const int difference2 = firstDifference1 ? 0 : difference1 - previousDifference1;

    // Square only positive acceleration of the RMS.
    uint32_t difference2Squared = 0;
    if (!firstDifference1 && difference1 > 0 && difference2 > 0) {
        difference2Squared = (uint32_t)difference2 * difference2;
    }

    bool turnedOn = false;
    const unsigned long nowMs = millis();

    if (difference1 > 0 && difference2 > 0 &&
        difference2Squared > VIB_ON_OFF_THRESHOLD) {
        if (!vibration.detected) {
            vibration.detected = true;
            turnedOn = true;
        }
        waitingToTurnOff = false;   // reset the OFF countdown
    } else if (vibration.detected) {
        if (!waitingToTurnOff) {
            belowThresholdStart = nowMs;
            waitingToTurnOff = true;
        }
        if (nowMs - belowThresholdStart >= VIB_OFF_DEBOUNCE_MS) {
            vibration.detected = false;
            waitingToTurnOff = false;
        }
    }

    previousRMS = rms;
    previousDifference1 = difference1;
    if (firstRMS) {
        firstRMS = false;
    } else if (firstDifference1) {
        firstDifference1 = false;
    }
    return turnedOn;
}

}  // namespace

void resetSensors() {
    const unsigned long nowUs = micros();

    memset(tempSamples, 0, sizeof(tempSamples));
    tempIndex = 0;
    tempCount = 0;
    tempSum = 0;
    tempLastSampleUs = nowUs;

    memset(vibSamples, 0, sizeof(vibSamples));
    vibIndex = 0;
    vibCount = 0;
    samplesSinceUpdate = 0;
    sumSquares = 0;
    previousRMS = 0;
    previousDifference1 = 0;
    firstRMS = true;
    firstDifference1 = true;
    waitingToTurnOff = false;
    vibLastSampleUs = nowUs;
    vibration = {false, 0.0f};
}

// =====================================================
// TEMPERATURE
// =====================================================

void sampleTemperature() {
    if (!sampleDue(tempLastSampleUs)) {
        return;
    }
    const uint16_t adcValue = analogRead(TEMP_PIN);

    // Moving sum over a circular buffer.
    if (tempCount >= TEMP_WINDOW_SIZE) {
        tempSum -= tempSamples[tempIndex];
    } else {
        tempCount++;
    }
    tempSamples[tempIndex] = adcValue;
    tempSum += adcValue;
    tempIndex = (tempIndex + 1) % TEMP_WINDOW_SIZE;
}

float getTemperatureF() {
    if (tempCount < TEMP_WINDOW_SIZE) {
        return NAN;   // still filling the first second
    }

    const float raw = (float)tempSum / tempCount;
    if (raw <= 0.0f || raw >= ADC_MAX) {
        return NAN;
    }

    const float voltage = (raw / ADC_MAX) * ADC_REFERENCE_VOLTAGE;
    const float resistance =
        R_BOTTOM_OHMS * (ADC_REFERENCE_VOLTAGE - voltage) / voltage;
    if (resistance <= 0.0f) {
        return NAN;
    }

    // Beta equation.
    const float temperatureK =
        1.0f / ((1.0f / T25_K) + (log(resistance / R25) / BETA));
    const float temperatureC = temperatureK - 273.15f;
    return (temperatureC * 9.0f / 5.0f) + 32.0f + TEMP_OFFSET_F;
}

// =====================================================
// VIBRATION
// =====================================================

bool sampleVibration() {
    if (!sampleDue(vibLastSampleUs)) {
        return false;
    }
    const uint16_t adcValue = analogRead(VIBRATION_PIN);

    // Moving sum of squares over a circular buffer.
    if (vibCount >= VIB_RMS_WINDOW_SIZE) {
        const double oldValue = vibSamples[vibIndex];
        sumSquares -= oldValue * oldValue;
    } else {
        vibCount++;
    }
    vibSamples[vibIndex] = adcValue;
    sumSquares += (double)adcValue * adcValue;
    vibIndex = (vibIndex + 1) % VIB_RMS_WINDOW_SIZE;
    samplesSinceUpdate++;

    // Recompute RMS every VIB_RMS_STEP_SIZE samples once the window is full.
    if (vibCount < VIB_RMS_WINDOW_SIZE || samplesSinceUpdate < VIB_RMS_STEP_SIZE) {
        return false;
    }
    samplesSinceUpdate = 0;

    // RMS in ADC units, scaled by 100.
    const int rms = (int)(sqrt(sumSquares / VIB_RMS_WINDOW_SIZE) * VIB_RMS_SCALE);
    const bool turnedOn = updateDetection(rms);

    vibration.rmsMv =
        ((float)rms / VIB_RMS_SCALE) * ADC_REFERENCE_VOLTAGE * 1000.0f / ADC_MAX;
    return turnedOn;
}

VibrationReading getVibration() {
    return vibration;
}
