#pragma once

// Hardware pins and timing for the SmartSeal+ seal.
// The radio packet layout lives in packet.h / packet.cpp.

#include <Arduino.h>

// ---------------- Pins ----------------
#define TEMP_PIN          A0
#define VIBRATION_PIN     A2
#define BUTTON_PIN        D6   // reads LOW while pressed: turns the buzzer on/off
#define BUZZER_PIN        D3   // active buzzer: HIGH = sound

// ---------------- Timing ----------------
// Regular packet, even when nothing happens.
constexpr uint32_t PERIODIC_PACKET_INTERVAL_MS = 2000;

// Shortest time between two packets. A vibration or movement event sends a
// packet immediately, but no faster than this, so each packet stays on air
// long enough for the gateway to hear it.
constexpr uint32_t MIN_PACKET_GAP_MS = 300;

constexpr uint32_t BUTTON_DEBOUNCE_MS = 40;

// ---------------- Buzzer ----------------
// How long the buzzer sounds for each vibration or accelerometer event
// (not temperature), while the buzzer is turned on with the button.
constexpr uint32_t BUZZER_EVENT_MS = 500;
// A short chirp when the button turns the buzzer on (0 = no chirp).
constexpr uint32_t BUZZER_CONFIRM_MS = 100;
// The buzzer starts off at power-up; set to true to start with it on.
constexpr bool BUZZER_ON_AT_POWER_UP = false;

// ---------------- ADC ----------------
constexpr uint8_t  ADC_RESOLUTION_BITS = 12;
constexpr uint16_t ADC_MAX = 4095;
constexpr float    ADC_REFERENCE_VOLTAGE = 3.31f;
