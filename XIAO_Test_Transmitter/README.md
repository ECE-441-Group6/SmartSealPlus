# Sensorless XIAO Multi-Seal Test Transmitter

This Arduino sketch represents **one** SmartSeal. It sends synthetic
temperature, vibration, jolt, and orientation readings using the current
version-8 AES-CCM BLE advertising packet. It requires only a Seeed XIAO
nRF52840 Sense board; no sensor, button, buzzer, or GATT service is used.

The packet builder, BLE advertiser, and flash-backed sequence manager are
copies of the production firmware files in `SmartSeal_Encrypted/`. If the
production packet format changes, keep these test copies synchronized.

## Configure a test seal

1. From the repository root, generate a unique key/prefix and add it to the
   gateway registry without overwriting other seal entries:

   ```bash
   python tests/manual/provision_xiao_test_seal.py --seal-id 2
   ```

   Choose an unused ID from 1 through 255. The command creates this folder's
   ignored `secrets.h` and updates `Gateway/keys.json`; it does not print the
   credentials. If you have a legacy keys file for seal 1, the helper preserves
   it while converting it to the multi-seal JSON form.
2. Copy the updated `Gateway/keys.json` to the Pi and run `chmod 600
   Gateway/keys.json` there. Stop and restart the gateway session so it reloads
   the registry. Do not commit `secrets.h` or `keys.json`.

## Upload and run

Open `XIAO_Test_Transmitter.ino` from this folder in Arduino IDE. Select
the Seeed XIAO nRF52840 Sense board and upload. Open Serial Monitor at 115200
baud. The monitor reports the configured seal ID, sequence, and simulated
values. The sketch advertises immediately, then creates a fresh packet every
2 seconds.

Start the gateway with `SMARTSEAL_SIMULATION=0` and start a dashboard session.
The test XIAO should appear as its configured seal ID. To verify two seal
cards simultaneously, have two physical boards advertising with different
IDs and keys (for example, the real seal as ID 1 and this sensorless board as
ID 2). One XIAO represents one logical seal; it does not impersonate two
simultaneous devices.

The sketch initially has `TEST_FIRST_BOOT_PROVISIONING = true`. Upload once
to initialize sequence storage; after Serial Monitor shows a successful first
packet, change that constant to `false` and upload again. The sequence manager
then reserves persistent sequence-number blocks, so normal restarts do not
reuse a nonce. Do not leave first-boot provisioning enabled for later use: a
corrupt or erased sequence store must fail closed. If that happens, use a new
unused seal ID and newly generated test credentials, then update the gateway
registry. Never erase sequence flash and reuse the same key/prefix, and never
use production keys for this test sketch.
