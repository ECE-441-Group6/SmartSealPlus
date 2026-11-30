#pragma once

// ADXL345 accelerometer: orientation (X, Y, Z) and the strongest jolt.
//
// The seal learns its usual resting direction and the usual road vibration
// while it rides in the vehicle. A jolt is how far the acceleration moves
// away from its usual value. The seal sends the strongest jolt since the last
// packet plus its orientation; the gateway decides what counts as movement.
// A push, pickup, impact or tilt also makes the seal send a packet at once.
// All the numbers that decide this are at the top of accelerometer.cpp.

#include <stdint.h>

bool accelerometerBegin();
// Forget what was learned (called at start-up).
void resetMovementDetection();

// Read the sensor if a new sample is due (100 Hz). Returns true when
// something happened that should be sent right away.
bool sampleMovement();

// Strongest jolt since the last packet, in milli-g.
uint16_t getPeakJoltMg();
// Start the next packet's "since the last packet" values.
void clearMovement();

// Smoothed orientation: which way gravity points, in milli-g per axis.
// Lying flat face-up is about (0, 0, 1000).
void getOrientationMg(int16_t &x, int16_t &y, int16_t &z);
