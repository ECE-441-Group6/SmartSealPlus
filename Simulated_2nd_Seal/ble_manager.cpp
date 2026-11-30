#include "ble_manager.h"

#include <bluefruit.h>
#include <string.h>

namespace {
constexpr char DEVICE_NAME[] = "SmartSeal-XIAO";
}

void initializeBle() {
    Bluefruit.begin();
    Bluefruit.setName(DEVICE_NAME);
    Serial.println("BLE initialized.");
}

void advertisePacket(const uint8_t packet[PACKET_LENGTH]) {
    // Manufacturer data = company ID (little-endian) + packet.
    uint8_t manufacturerData[2 + PACKET_LENGTH];
    manufacturerData[0] = MANUFACTURER_ID & 0xFF;
    manufacturerData[1] = MANUFACTURER_ID >> 8;
    memcpy(manufacturerData + 2, packet, PACKET_LENGTH);

    Bluefruit.Advertising.stop();
    Bluefruit.Advertising.clearData();

    // An advertisement holds 31 bytes: flags (3) + manufacturer data
    // (length + type + company ID + 23-byte packet = 27) = 30.
    // The name goes in the scan response instead, and TX power is left out.
    Bluefruit.Advertising.addFlags(BLE_GAP_ADV_FLAGS_LE_ONLY_GENERAL_DISC_MODE);
    if (!Bluefruit.Advertising.addManufacturerData(manufacturerData, sizeof(manufacturerData))) {
        Serial.println("ERROR: packet does not fit in the advertisement.");
    }

    Bluefruit.ScanResponse.clearData();
    Bluefruit.ScanResponse.addName();

    // 20 ms - 152.5 ms (units of 0.625 ms); 0 = advertise until replaced.
    Bluefruit.Advertising.setInterval(32, 244);
    Bluefruit.Advertising.start(0);
}
