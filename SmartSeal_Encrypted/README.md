# SmartSeal_Encrypted — seal firmware

Board: Seeed XIAO nRF52840 Sense (Seeed nRF52 board package).

| File | What it does |
|---|---|
| `main.cpp` | `setup()`, `loop()`, record button, deciding when to send |
| `packet.h` / `packet.cpp` | **The packet.** `SealReading` and `buildPacket()` are the one place to change what is sent |
| `sensor_manager.*` | Temperature (°F, 1 s average) and vibration (RMS + on/off detection), 1 kHz |
| `accelerometer.*` | ADXL345 at 100 Hz: orientation (X/Y/Z) and the strongest jolt, learned against the vehicle's normal vibration. A push, pickup, impact or tilt sends a packet at once. Settings at the top of `accelerometer.cpp` |
| `ble_manager.*` | Puts a packet on air |
| `sequence_manager.*` | Never-repeating sequence numbers stored in flash |
| `config.h` | Pins, timing, ADC settings |
| `secrets.h` | Seal ID, AES key, nonce prefix (copy `secrets.example.h`; keep private) |

The seal starts sampling and advertising as soon as it gets power. It sends
a packet every 2 s, and immediately when vibration or movement starts (no
closer than 300 ms apart). The gateway's matching decoder is
`Gateway/seal_packet.py`; the byte layout is written at the top of `packet.h`.
If you change the packet, change both and bump `PROTOCOL_VERSION` on both sides.

**Button (D6)** turns the buzzer on or off (a short chirp means on). While on,
the **buzzer (D3)** sounds for `BUZZER_EVENT_MS` (500 ms) on every vibration
or accelerometer event, never for temperature. Buzzer settings are in
`config.h`.

First-time setup: hold D6 while powering on to initialize the sequence
counter.
