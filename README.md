# SmartSeal+

SmartSeal+ is a tamper-detection system for shipments. Each **seal** (a Seeed
XIAO nRF52840 Sense) measures temperature, vibration and acceleration and
broadcasts an encrypted BLE packet. A **Raspberry Pi gateway** hears those
packets, stores them in a local SQLite database, takes a photo when a seal
detects vibration or movement, and serves a **web dashboard** on the local
network.

This repository holds the gateway and dashboard. The seal firmware is kept
separately (`SmartSeal_Encrypted`).

## How it fits together

```text
 Seal (XIAO nRF52840)                 Raspberry Pi
 ─────────────────────                ──────────────────────────────────────────────
 packet.cpp buildPacket()  ──BLE──▶   Gateway/ble_scanner.py   listens all the time
   every 2 s, and right away           Gateway/seal_packet.py   decrypts + decodes
   when vibration/movement starts      Gateway/gateway_main.py  stores each packet now,
                                                                queues photos
                                       Gateway/database.py  ──▶ Gateway/smartseal.db
                                       Gateway/camera_manager.py  live frame + photos
                                       Gateway/gps_tracker.py     route points + speed
                                                    │
                                       Dashboard/dashboard.py ◀─┘ pushes updates to
                                       the browser the moment the database changes
```

`run_smartseal.py` keeps the dashboard running and starts or stops the gateway
session (push button or dashboard);
`install_smartseal_service.sh` makes the Pi start them at boot.

## Folder layout

```text
run_smartseal.py              Main entry point: dashboard always on; gateway session started/stopped
                              by the GPIO 2 push button or the dashboard
install_smartseal_service.sh  Installs run_smartseal.py as a boot-time systemd service
requirements.txt              Python dependencies

Gateway/
  gateway_main.py      Main loop: packet → database → photo job; GPS route points
  seal_packet.py       THE packet format: decode_fields() is the one place to edit
  ble_scanner.py       Continuous BLE listening (and the simulator)
  seal_keys.py         Loads per-seal keys from Gateway/keys.json
  rules.py             Temperature range, movement threshold, offline timeout, photo cooldown
  database.py          SQLite tables, sessions, archives, retention
  camera_manager.py    Owns the Pi camera: live frame for the dashboard + event photos
  gps_tracker.py       Reads the Pi's GPS position and speed (or a fake route in simulation)
  ai_analyzer.py       Photo analysis on the Pi with Ollama (or none)

Dashboard/
  dashboard.py         Flask server and JSON/stream API
  auth.py              Password hashing and sign-in checks
  manage_accounts.py   Command-line tool to add dashboard accounts
  templates/, static/  Page, script and styles

tests/                 Automated tests (python -m unittest)
tests/manual/          Hardware check scripts to run by hand on the Pi
```

Created at runtime (not in version control): `Gateway/keys.json`,
`Gateway/smartseal.db`, `Gateway/.dashboard_secret`, `Gateway/images/`,
`Gateway/archives/`, and `Gateway/simulation/` (plus `/dev/shm/smartseal/` for the live frame).

## The packet (protocol version 8)

Defined once on each side: `buildPacket()` in the firmware's `packet.cpp`
and `decode_fields()` in `Gateway/seal_packet.py`. To change a field, edit
both and bump `PROTOCOL_VERSION` on both sides.

BLE manufacturer data = company ID `0x5353` + 23 bytes (30 of the 31
advertisement bytes with the BLE flags):

| Bytes | Contents |
|---|---|
| 0 | Magic `0xA5` |
| 1 | Protocol version `8` |
| 2 | Seal ID (1–255) |
| 3–6 | Sequence number, uint32 little-endian |
| 7–14 | Encrypted sensor fields (below) |
| 15–22 | AES-CCM authentication tag |

Encrypted sensor fields:

| Bytes | Field |
|---|---|
| 0–1 | Temperature, °F × 10, int16 (−32768 = seal still warming up) |
| 2–3 | Vibration, uint16: top bit = vibration detected (decided by the seal), other 15 bits = vibration RMS in mV |
| 4 | Strongest jolt since the last packet, units of 16 mg (0–4080 mg) |
| 5, 6, 7 | Orientation X, Y, Z: which way gravity points, units of 1/64 g (~16 mg), int8. Flat, face up ≈ 0, 0, +1 g |

The nonce is the seal's 9-byte prefix + the 4 sequence bytes; bytes 0–6 are
authenticated. The gateway rejects other versions, bad tags, unknown seals,
and any sequence number not newer than the last one accepted for that seal.

## Rules (all in `Gateway/rules.py`)

| Setting | Value | Meaning |
|---|---|---|
| `TEMP_LOW_F` / `TEMP_HIGH_F` | 36 / 46 °F | Allowed temperature range |
| `SEAL_OFFLINE_SECONDS` | 15 | Card grays out after this long without a packet |
| `MOVEMENT_JOLT_MG` | 100 mg | A jolt this big counts as movement |
| `PHOTO_COOLDOWN_SECONDS` | 10 | At most one photo per seal in this time |
| `GPS_TRACK_INTERVAL_SECONDS` | 5 | How often the GPS position and speed are saved |

The dashboard reads these from the gateway, so they are set in one place.

## Movement and acceleration

**On the seal** (`accelerometer.cpp`): it learns its usual resting direction
and the usual road vibration (3 s after power-up, then continuously).
A **jolt** is how far the acceleration, averaged over ~50 ms to cancel road
vibration, moves from its usual value; a single sharp impact counts at full
strength. Each packet carries the strongest jolt since the last one and the
X/Y/Z orientation. A push, pickup or slide (over 100 mg for 30 ms), an impact
(one reading over 300 mg) or a tilt (more than 15° for 3 s) also makes the
seal send a packet immediately. Settings are at the top of `accelerometer.cpp`.

**On the gateway**:
- A jolt of at least `MOVEMENT_JOLT_MG` (100 mg) is **movement**. That decides
  "Movement detected" on the dashboard, the alerts and the photo.
- **Speed** comes from the GPS receiver (its RMC sentence) and is shown at
  the top of the Route card. It is not calculated from the accelerometer:
  adding up acceleration over time drifts too quickly to be useful.

Hard braking, or letting off the brake quickly, can show as a jolt over the
threshold: to the seal it feels like a push.

## Sessions and event numbers

Each start of the gateway is a new session. At startup it saves the previous
session's events to a CSV in `Gateway/archives/`, then clears the seal list,
events and route. Event numbers count 0, 1, 2 … per seal and restart every
session. (The seal's own sequence number never restarts; the encryption
depends on it never repeating.) During a session a seal that stops sending is
grayed out as offline but never removed.

## Dashboard

- **Home:** a card for every seal heard this session (temperature with
  in-range status, vibration in mV with detected / not detected, accelerometer
  jolt and movement, online/offline), a load information card (made-up
  load, driver and route details in `LOAD_INFO` in `Dashboard/dashboard.py`,
  plus the live GPS position and clock), the session's route on a map with the current GPS speed above it, and the
  live camera feed.
- **More details** on a seal card: graphs of temperature, vibration and
  accelerometer jolts, an orientation card (a 3D box tilted the way
  the seal sits, with X/Y/Z bars), and every event this session with its photo
  and analysis.
- **Archives:** earlier sessions; sign in to delete one.

The page updates the moment the gateway stores a packet. Map tiles need
internet access.

### Live camera

The gateway owns the Pi camera and runs it continuously at 1280×720,
15 frames a second (`CAMERA_FPS` / `FRAME_SIZE` in `Gateway/camera_manager.py`).
It uses the Pi's hardware JPEG encoder (Pi 4 and earlier) or software JPEG
(Pi 5). Each frame is kept in RAM (`/dev/shm/smartseal/camera.jpg`), so the
SD card is not written for every frame. The dashboard sends the frames to the
browser as one continuous MJPEG stream (`/camera/stream`), which the page
shows in an ordinary image. Event photos are taken from the same stream.

Each viewer receives every frame (roughly 1–2 MB/s at 1280×720, 15 fps). If
several people watch over weak Wi-Fi, lower `FRAME_SIZE` or `CAMERA_FPS`.

## Install

On Raspberry Pi OS:

```bash
sudo apt update
sudo apt install python3-bleak python3-flask python3-pil python3-cryptography python3-serial python3-picamera2
# Packages apt does not have go in a virtual environment that can still see
# the apt packages above (the boot service uses .venv automatically):
python3 -m venv --system-site-packages .venv
.venv/bin/pip install waitress
```

Run it with `.venv/bin/python run_smartseal.py` from then on.

Or, on any computer, in a virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate          # PowerShell: .\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

## Configure seal keys

The gateway reads `Gateway/keys.json`. Every seal ID needs its own random AES
key (32 hex characters) and nonce prefix (18 hex characters), and the same
values must be in that seal's firmware `secrets.h`.

```bash
python3 -c 'import json,secrets; from pathlib import Path; ids=(1,2); data={"seals":{str(i):{"SMARTSEAL_AES_KEY":secrets.token_hex(16),"SMARTSEAL_NONCE_PREFIX":secrets.token_hex(9)} for i in ids}}; Path("Gateway/keys.json").write_text(json.dumps(data,indent=2),encoding="utf-8")'
chmod 600 Gateway/keys.json
```

```json
{
  "seals": {
    "1": { "SMARTSEAL_AES_KEY": "<32 hex>", "SMARTSEAL_NONCE_PREFIX": "<18 hex>" },
    "2": { "SMARTSEAL_AES_KEY": "<32 hex>", "SMARTSEAL_NONCE_PREFIX": "<18 hex>" }
  }
}
```

When adding a seal, keep the existing entries and add a new one. Never share
`keys.json` or `secrets.h`.

## Run

Create a dashboard account once:

```bash
python3 -m Dashboard.manage_accounts add seal-admin
```

Start SmartSeal+ from the repository root:

```bash
python3 run_smartseal.py
```

The dashboard starts straight away: open `http://<pi-ip-address>:5000` from
a device on the same network (`hostname -I` shows the Pi's address). Do not
expose port 5000 to the internet.

### Gateway sessions

With no session running, the dashboard shows **No gateway session active**
and a **Start session** button. A session starts with either:

- the **Start session** button on the dashboard (sign in first), or
- the **push button on GPIO 2 (physical pin 3)**, wired to a ground pin
  (e.g. pin 6). Presses within 2 s of the last one are ignored.

While a session runs, the dashboard shows the seals, load information, route
and camera, with a **Stop session** button at the top. Stopping (from the
dashboard or the push button) archives the session to `Gateway/archives/` and
the dashboard shows **Gateway session archived** with the file name, then
the Start session button again. If the gateway cannot start (for example
`Gateway/keys.json` is missing), the reason appears there instead.

GPIO 2 is also the I2C data pin, so turn the Pi's I2C off: `sudo raspi-config`
-> Interface Options -> I2C -> No, then reboot. The Pi 5 uses the `gpiozero`
library with its `lgpio` backend, both included in Raspberry Pi OS. Set
`SMARTSEAL_BUTTON_GPIO=none` to run without the button.

Ctrl+C stops the session (archiving it) and then the dashboard.

To start the dashboard at every boot:

```bash
sudo bash install_smartseal_service.sh
systemctl status smartseal.service
```

To keep viewing available from devices on the same LAN, run this from the
repository root on the Pi:

```bash
sudo bash enable_smartseal_tailscale.sh
```

The dashboard is viewable on the LAN at `http://<pi-ip-address>:5000`, even if
Tailscale is unavailable. The script enables secure session cookies, so login
will not persist over plain HTTP. If Tailscale is installed and connected, the
script also configures Tailscale Serve for private HTTPS or preserves an
existing Serve route. Sign in and manage gateway sessions or archives through
the HTTPS URL shown by `sudo tailscale serve status`. If Tailscale is not
available, the dashboard remains view-only over the LAN until HTTPS management
access is configured. Do not enable Tailscale Funnel or forward port 5000 on
the router. Tailscale Serve uses background mode and resumes after reboot.

Check the service and listener after setup:

```bash
sudo systemctl status --no-pager -l smartseal.service
sudo ss -lntp | grep ':5000'   # should show 0.0.0.0:5000 for LAN access
sudo tailscale serve status
```

### Photo analysis (Ollama, on the Pi)

When a seal reports vibration or movement, the gateway takes a photo and asks
a vision model running on the Pi (Ollama, default `moondream`) whether the seal
looks tampered with. The event's AI analysis column then shows one of
`INTACT`, `POSSIBLE DAMAGE`, `DAMAGED` or `INCONCLUSIVE`, a short reason, and
whether a person is visible. Photos never leave the Pi.

To keep it fast:
- the model is loaded when the gateway starts and stays in memory
  (`keep_alive`), so no event waits for it to load;
- the photo is shrunk to 512 px before it is sent;
- the question is short and the answer is a fixed, short JSON shape
  (Ollama 0.5 or newer; older versions get a plain-text answer).

Check Ollama on the Pi:

```bash
ollama list          # moondream should be listed; if not: ollama pull moondream
ollama ps            # after the gateway starts, moondream should show as loaded
```

If Ollama is not running or a photo takes longer than `OLLAMA_TIMEOUT_SECONDS`,
the event gets a sensor-only summary instead.

### Environment settings

| Variable | Default | Meaning |
|---|---|---|
| `SMARTSEAL_SIMULATION` | `0` | `1` = fake seals 1 and 2, fake GPS route, placeholder camera |
| `SMARTSEAL_AI_PROVIDER` | `ollama` | `ollama` (photo analysis on the Pi) or `none` (sensor-only text) |
| `OLLAMA_VISION_MODEL` | `moondream` | Vision model Ollama uses |
| `OLLAMA_KEEP_ALIVE` | `-1` | How long the model stays loaded (`-1` = always) |
| `OLLAMA_TIMEOUT_SECONDS` | `90` | Give up on one photo after this long |
| `SMARTSEAL_DASHBOARD_HOST` | `0.0.0.0` on the Pi, `127.0.0.1` on Windows | Address the dashboard listens on |
| `SMARTSEAL_DASHBOARD_PORT` | `5000` | Dashboard port |
| `SMARTSEAL_BUTTON_GPIO` | `2` | GPIO pin of the start/stop button (`none` = no button) |
| `SMARTSEAL_GPS_PORT` / `SMARTSEAL_GPS_BAUD` | `/dev/serial0` / `9600` | GPS receiver |

### Simulation (no hardware)

```powershell
$env:SMARTSEAL_SIMULATION = "1"
$env:SMARTSEAL_AI_PROVIDER = "none"
python .\run_smartseal.py
```

Simulation keeps its own data in `Gateway/simulation/`, including dashboard
accounts: create one with `$env:SMARTSEAL_SIMULATION = "1"` set before
`python -m Dashboard.manage_accounts add <name>`, then click Start session.

## Tests

```bash
python3 -m unittest discover -s tests -p "test_*.py" -v
```

Scripts in `tests/manual/` check the camera, GPS, raw BLE advertisements and
database tables on the Pi.
