#pragma once

#include <Arduino.h>

#include "packet.h"

void initializeBle();
// Replaces whatever is on air with this packet and keeps advertising it.
void advertisePacket(const uint8_t packet[PACKET_LENGTH]);
