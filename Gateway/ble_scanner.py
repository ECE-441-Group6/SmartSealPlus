"""Listen for seal advertisements continuously and hand over each new packet.

The scanner runs in a background thread. Every advertisement goes through
seal_packet.decode_packet(); each new (seal, sequence) is put on a queue the
gateway reads, so a packet reaches the database as soon as it is heard.

With SMARTSEAL_SIMULATION=1, SimulatedScanner makes fake encrypted packets for
two seals instead, so everything can run without hardware.
"""

import asyncio
import math
import os
import queue
import random
import threading
import time

from cryptography.hazmat.primitives.ciphers.aead import AESCCM

from .seal_packet import MANUFACTURER_ID, decode_packet, encode_packet

SIMULATION_MODE = os.getenv("SMARTSEAL_SIMULATION", "0") == "1"
RESTART_DELAY_SECONDS = 5
AUTH_FAILURE_LOG_INTERVAL = 30.0


class SealScanner:
    """Continuous BLE scan; get() returns the next new packet or None."""

    def __init__(self, seal_keys):
        self._seal_keys = seal_keys
        self._packets = queue.Queue(maxsize=1000)
        self._last_sequence = {}   # seal_id -> last sequence put on the queue
        self._stop = threading.Event()
        self._thread = None
        self._rejected = 0
        self._last_reject_log = 0.0

    def start(self):
        self._thread = threading.Thread(target=self._run, name="smartseal-ble", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def get(self, timeout=1.0):
        try:
            return self._packets.get(timeout=timeout)
        except queue.Empty:
            return None

    # -- internals ---------------------------------------------------------

    def _run(self):
        while not self._stop.is_set():
            try:
                asyncio.run(self._scan())
            except Exception as error:   # adapter missing, BlueZ restart ...
                print(f"BLE scanner error: {type(error).__name__}: {error}; restarting.")
                self._stop.wait(RESTART_DELAY_SECONDS)

    async def _scan(self):
        from bleak import BleakScanner

        scanner = BleakScanner(detection_callback=self._on_advertisement)
        await scanner.start()
        print("BLE scanner listening for seals.")
        try:
            while not self._stop.is_set():
                await asyncio.sleep(0.2)
        finally:
            await scanner.stop()

    def _on_advertisement(self, _device, advertisement):
        for manufacturer_id, payload in advertisement.manufacturer_data.items():
            packet = decode_packet(payload, self._seal_keys)
            if packet is not None:
                self._offer(packet)
                return
            if manufacturer_id == MANUFACTURER_ID:
                self._log_rejected()

    def _offer(self, packet):
        # The seal repeats each packet many times a second; pass it on once.
        seal_id, sequence = packet["seal_id"], packet["sequence"]
        if self._last_sequence.get(seal_id) == sequence:
            return
        self._last_sequence[seal_id] = sequence
        try:
            self._packets.put_nowait(packet)
        except queue.Full:
            print("WARNING: packet queue full; dropping a packet.")

    def _log_rejected(self):
        # Rate-limit so a nearby spoofer cannot fill the log.
        self._rejected += 1
        now = time.monotonic()
        if now - self._last_reject_log >= AUTH_FAILURE_LOG_INTERVAL:
            print(
                f"Rejected {self._rejected} SmartSeal advertisement(s) that failed "
                "authentication or use another protocol version."
            )
            self._rejected = 0
            self._last_reject_log = now


class SimulatedScanner(SealScanner):
    """Fake seals 1 and 2: a packet every 2 s plus occasional events.

    Each fake seal has an orientation that wobbles slightly, like a box in a
    truck, and now and then gets knocked to a new angle (a TILT).
    """

    SEAL_IDS = (1, 2)

    def __init__(self):
        keys = {
            seal_id: (AESCCM(os.urandom(16), tag_length=8), os.urandom(9))
            for seal_id in self.SEAL_IDS
        }
        super().__init__(keys)
        self._sequence = {seal_id: 0 for seal_id in self.SEAL_IDS}
        # Tilt angles (degrees) about the X and Y axes, per seal.
        self._tilt = {seal_id: [random.uniform(-5, 5), random.uniform(-5, 5)] for seal_id in self.SEAL_IDS}

    def _run(self):
        print("SIMULATION: generating packets for seals", self.SEAL_IDS)
        while not self._stop.wait(1.0):
            for seal_id in self.SEAL_IDS:
                if random.random() < 0.5:   # each seal about every 2 s
                    self._send(seal_id)

    def _send(self, seal_id):
        event = random.random() < 0.1
        moved = event and random.random() < 0.7
        tilt = self._tilt[seal_id]
        if moved and random.random() < 0.3:     # knocked to a new angle
            tilt[0] += random.choice([-1, 1]) * random.uniform(20, 45)
        tilt[0] += random.uniform(-1, 1)        # gentle wobble
        tilt[1] += random.uniform(-1, 1)
        roll, pitch = (math.radians(a) for a in tilt)
        fields = {
            "temperature_f": round(random.uniform(33.0, 49.0), 1),
            "vibration_detected": event and random.random() < 0.6,
            "vibration_mv": random.randint(1500, 1800) + (400 if event else 0),
            "jolt_mg": random.randint(10, 60) + (random.randint(150, 1500) if moved else 0),
            "accel_x_mg": 1000 * math.sin(pitch),
            "accel_y_mg": -1000 * math.sin(roll) * math.cos(pitch),
            "accel_z_mg": 1000 * math.cos(roll) * math.cos(pitch),
        }
        self._sequence[seal_id] += 1
        cipher, prefix = self._seal_keys[seal_id]
        payload = encode_packet(seal_id, self._sequence[seal_id], fields, cipher, prefix)
        packet = decode_packet(payload, self._seal_keys)
        if packet is not None:
            self._offer(packet)


def create_scanner():
    if SIMULATION_MODE:
        return SimulatedScanner()
    from .seal_keys import load_seal_keys

    return SealScanner(load_seal_keys())
