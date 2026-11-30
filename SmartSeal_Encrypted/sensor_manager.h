#pragma once

// Temperature (thermistor on A0) and vibration (sensor on A2).
// Both are sampled at 1 kHz from the main loop.

#include <Arduino.h>

struct VibrationReading {
    bool  detected;
    float rmsMv;
};

// Clears both sample windows. Called at start-up.
void resetSensors();

// Take one temperature sample if it is time (keeps a 1-second moving average).
void sampleTemperature();
// Average temperature in deg F, or NAN until the first full second of samples.
float getTemperatureF();

// Take one vibration sample if it is time. Returns true only at the moment
// vibration changes from not detected to detected.
bool sampleVibration();
VibrationReading getVibration();
