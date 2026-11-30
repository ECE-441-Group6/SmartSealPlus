#pragma once

#include <stdint.h>

// Copy this file to secrets.h (Git ignores secrets.h), then use a UNIQUE
// test-only key and nonce prefix that also appear in Gateway/keys.json.
// Do not use the all-zero example values for real or test transmissions.
constexpr uint8_t SEAL_ID = 2;  // Set one different ID per physical XIAO.
constexpr uint8_t AES_KEY[16] = {
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00
};
constexpr uint8_t NONCE_PREFIX[9] = {
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00
};
