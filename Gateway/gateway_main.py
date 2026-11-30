"""SmartSeal+ gateway: receive seal packets, store them, take event photos.

Run from the repository root:  python -m Gateway.gateway_main

    BLE scanner thread ──packet──▶ handle_packet()
                                      ├─ add GPS position
                                      ├─ database.accept_event()  (event number,
                                      │                            replay check)
                                      └─ queue a photo if vibration/movement
    photo worker thread ──▶ camera photo + image analysis ──▶ database
    camera thread       ──▶ live frame for the dashboard
    every 10 s          ──▶ GPS position saved to the route
"""

import os
import signal
import sys
import threading
import time

from . import database
from .ai_analyzer import analyze_image, warm_up
from .ble_scanner import create_scanner
from .camera_manager import CameraService
from .gps_tracker import GPSLocationTracker, SimulatedGPS
from .rules import GPS_TRACK_INTERVAL_SECONDS, PHOTO_COOLDOWN_SECONDS, alerts_for, is_detection

SIMULATION_MODE = os.getenv("SMARTSEAL_SIMULATION", "0") == "1"


class Gateway:
    def __init__(self, scanner, gps, camera):
        self.scanner = scanner
        self.gps = gps
        self.camera = camera
        self._last_photo = {}          # seal_id -> time.monotonic() of last photo
        self._last_track_point = 0.0
        self._stop = threading.Event()
        self._photo_thread = threading.Thread(
            target=self._photo_worker, name="smartseal-photos", daemon=True
        )

    # -- lifecycle ---------------------------------------------------------

    def run(self):
        database.init_database()
        database.recover_artifact_jobs()
        previous = database.start_new_session()
        if previous:
            print(f"Previous session archived: {previous}")
        print("SmartSeal+ gateway started; new session.")

        self.gps.start()
        self.camera.start()
        self.scanner.start()
        self._photo_thread.start()
        # Load the vision model now, in the background, so the first event's
        # photo analysis does not wait for it.
        threading.Thread(target=warm_up, name="smartseal-ai-warmup", daemon=True).start()
        try:
            while True:
                packet = self.scanner.get(timeout=1.0)
                if packet is not None:
                    self.handle_packet(packet)
                self._save_track_point()
        except KeyboardInterrupt:
            print("\nStopping gateway...")
        finally:
            self.shutdown()

    def shutdown(self):
        self._stop.set()
        self.scanner.stop()
        self.camera.stop()
        self.gps.stop()
        if self._photo_thread.is_alive():
            self._photo_thread.join()
        archive = database.end_session()
        database.set_gateway_archive(archive)     # shown on the dashboard
        print(f"Session archived: {archive}" if archive else "No events to archive.")

    # -- packets -----------------------------------------------------------

    def handle_packet(self, reading):
        reading.update(self.gps.latest_fix() or {})

        want_photo = is_detection(reading) and self._photo_allowed(reading["seal_id"])
        try:
            event = database.accept_event(reading, queue_photo=want_photo)
        except Exception as error:
            print(f"Could not store packet from seal {reading['seal_id']}: {error}")
            return
        if event is None:
            print(f"Old or replayed packet ignored: seal {reading['seal_id']} seq {reading['sequence']}")
            return
        if event["photo_queued"]:
            self._last_photo[event["seal_id"]] = time.monotonic()

        alerts = alerts_for(event)
        print(
            f"Seal {event['seal_id']} event #{event['event_number']}: "
            f"{event['temperature_f']} F, vib {event['vibration_mv']} mV"
            f"{' DETECTED' if event['vibration_detected'] else ''}, "
            f"jolt {event['jolt_mg']} mg, "
            f"X/Y/Z {event['accel_x_mg']}/{event['accel_y_mg']}/{event['accel_z_mg']} mg"
            + (f"  ALERTS: {', '.join(alerts)}" if alerts else "")
        )

    def _photo_allowed(self, seal_id):
        last = self._last_photo.get(seal_id)
        return last is None or time.monotonic() - last >= PHOTO_COOLDOWN_SECONDS

    def _save_track_point(self):
        now = time.monotonic()
        if now - self._last_track_point < GPS_TRACK_INTERVAL_SECONDS:
            return
        self._last_track_point = now
        fix = self.gps.latest_fix()
        if fix:
            database.record_gps_point(
                fix["gps_latitude"], fix["gps_longitude"], fix.get("gps_speed_mph")
            )

    # -- photos ------------------------------------------------------------

    def _photo_worker(self):
        """Take queued photos and analyse them without blocking packets."""
        while not self._stop.is_set():
            job = None
            try:
                job = database.claim_artifact_job()
                if job is None:
                    self._stop.wait(0.5)
                    continue
                job_id, event, image_filename = job
                if not image_filename or not (database.IMAGE_FOLDER / image_filename).is_file():
                    image_filename = self.camera.capture_photo(event)
                    database.save_artifact_image(job_id, image_filename)
                analysis = analyze_image(str(database.IMAGE_FOLDER / image_filename), event)
                database.complete_artifact_job(job_id, event, image_filename, analysis)
                print(f"Photo saved for seal {event['seal_id']} event #{event['event_number']}: {analysis}")
            except Exception as error:
                print(f"Photo/analysis error: {error}")
                if job is not None:
                    database.retry_artifact_job(job[0])
                self._stop.wait(5)


def _stop_on_signal(_signum, _frame):
    # Stop requests (SIGTERM from systemd or run_smartseal.py, Ctrl+Break on
    # Windows) shut down the same way as Ctrl+C, so the session is archived.
    raise KeyboardInterrupt


def main():
    for name in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), _stop_on_signal)
    try:
        scanner = create_scanner()   # loads Gateway/keys.json
    except RuntimeError as error:
        print(f"Gateway cannot start: {error}", file=sys.stderr)
        database.init_database()
        database.set_gateway_message(f"Gateway cannot start: {error}")
        raise SystemExit(1) from None
    gps = SimulatedGPS() if SIMULATION_MODE else GPSLocationTracker()
    Gateway(scanner, gps, CameraService()).run()


if __name__ == "__main__":
    main()
