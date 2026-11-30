#include "packet.h"

#include <math.h>
#include <string.h>
#include <nrf_cc310/include/crys_aesccm.h>

#include "secrets.h"            // SEAL_ID, AES_KEY, NONCE_PREFIX
#include "sequence_manager.h"

namespace {

constexpr uint8_t NONCE_PREFIX_LENGTH = 9;
constexpr uint8_t NONCE_LENGTH = NONCE_PREFIX_LENGTH + 4;  // prefix + sequence

void putUint16(uint8_t *destination, uint16_t value) {
    destination[0] = value & 0xFF;
    destination[1] = (value >> 8) & 0xFF;
}

void putUint32(uint8_t *destination, uint32_t value) {
    destination[0] = value & 0xFF;
    destination[1] = (value >> 8) & 0xFF;
    destination[2] = (value >> 16) & 0xFF;
    destination[3] = (value >> 24) & 0xFF;
}

// Round and clamp a float into an unsigned 16-bit field.
uint16_t toUint16(float value) {
    if (!isfinite(value) || value <= 0.0f) {
        return 0;
    }
    if (value >= 65535.0f) {
        return 65535;
    }
    return (uint16_t)lroundf(value);
}

// Scale a value into one byte, rounding and clamping.
uint8_t toUnsignedByte(float value, float perUnit) {
    const float units = value / perUnit;
    if (!isfinite(units) || units <= 0.0f) return 0;
    if (units >= 255.0f) return 255;
    return (uint8_t)lroundf(units);
}

int8_t toSignedByte(float value, float perUnit) {
    const float units = value / perUnit;
    if (!isfinite(units)) return 0;
    if (units <= -128.0f) return -128;
    if (units >= 127.0f) return 127;
    return (int8_t)lroundf(units);
}

int16_t temperatureTenths(float temperatureF) {
    if (!isfinite(temperatureF)) {
        return TEMPERATURE_NOT_READY;
    }
    const float tenths = temperatureF * 10.0f;
    if (tenths <= -32767.0f) return -32767;
    if (tenths >= 32767.0f) return 32767;
    return (int16_t)lroundf(tenths);
}

// AES-128-CCM with the Nordic CryptoCell. The header is authenticated too.
bool encrypt(const uint8_t *nonce, const uint8_t *header,
             const uint8_t *plaintext, uint8_t *ciphertext, uint8_t *tag) {
    CRYS_AESCCM_Key_t key = {0};
    memcpy(key, AES_KEY, sizeof(AES_KEY));
    CRYS_AESCCM_Mac_Res_t mac = {0};

    const CRYSError_t result = CRYS_AESCCM(
        SASI_AES_ENCRYPT, key, CRYS_AES_Key128BitSize,
        (uint8_t *)nonce, NONCE_LENGTH,
        (uint8_t *)header, HEADER_LENGTH,
        (uint8_t *)plaintext, PLAINTEXT_LENGTH,
        ciphertext, TAG_LENGTH, mac);

    if (result != CRYS_OK) {
        Serial.print("AES-CCM encryption error: 0x");
        Serial.println((uint32_t)result, HEX);
        return false;
    }
    memcpy(tag, mac, TAG_LENGTH);
    return true;
}

}  // namespace

bool buildPacket(const SealReading &reading, uint8_t packet[PACKET_LENGTH]) {
    uint32_t sequence;
    if (!getNextSequence(sequence)) {
        Serial.println("No sequence number available; packet not sent.");
        return false;
    }

    // ---- Header (sent in the clear, but authenticated) ----
    packet[0] = MAGIC;
    packet[1] = PROTOCOL_VERSION;
    packet[2] = SEAL_ID;
    putUint32(packet + 3, sequence);

    // ---- Sensor fields (encrypted) ----
    uint8_t plaintext[PLAINTEXT_LENGTH];
    putUint16(plaintext + 0, (uint16_t)temperatureTenths(reading.temperatureF));
    uint16_t vibration = toUint16(reading.vibrationMv);
    if (vibration > VIBRATION_MV_MASK) vibration = VIBRATION_MV_MASK;
    if (reading.vibrationDetected) vibration |= VIBRATION_DETECTED_BIT;
    putUint16(plaintext + 2, vibration);
    plaintext[4] = toUnsignedByte(reading.peakJoltMg, JOLT_MG_PER_UNIT);
    plaintext[5] = (uint8_t)toSignedByte(reading.orientationXMg, ORIENTATION_MG_PER_UNIT);
    plaintext[6] = (uint8_t)toSignedByte(reading.orientationYMg, ORIENTATION_MG_PER_UNIT);
    plaintext[7] = (uint8_t)toSignedByte(reading.orientationZMg, ORIENTATION_MG_PER_UNIT);

    // ---- Encrypt: nonce = per-seal prefix + the 4 sequence bytes ----
    uint8_t nonce[NONCE_LENGTH];
    memcpy(nonce, NONCE_PREFIX, NONCE_PREFIX_LENGTH);
    memcpy(nonce + NONCE_PREFIX_LENGTH, packet + 3, 4);

    return encrypt(nonce, packet, plaintext,
                   packet + HEADER_LENGTH,
                   packet + HEADER_LENGTH + PLAINTEXT_LENGTH);
}
