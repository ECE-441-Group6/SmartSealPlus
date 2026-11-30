"""The gateway's camera: live feed for the dashboard plus event photos.

Only one program can open the Pi camera, so the gateway owns it. The camera
runs continuously and its encoder hands over one JPEG per frame; each frame is
kept in memory (for event photos) and written to LIVE_FRAME_PATH, which the
dashboard streams to the browser.

LIVE_FRAME_PATH is in /dev/shm (RAM) on the Pi, so writing many frames a
second does not wear out the SD card.

Without a camera (or in simulation) an animated placeholder is drawn instead.
"""

from datetime import datetime, timezone
import io
import os
from pathlib import Path
import threading
import time

from .database import DATA_DIRECTORY, IMAGE_FOLDER, SIMULATION_MODE

# Smoothness vs. Pi CPU and network: each viewer receives every frame
# (~60-120 KB each at 1280x720).
CAMERA_FPS = 15
FRAME_SIZE = (1280, 720)

_RAM_DIRECTORY = Path("/dev/shm")
LIVE_FRAME_PATH = (
    _RAM_DIRECTORY / ("smartseal-sim" if SIMULATION_MODE else "smartseal") / "camera.jpg"
    if _RAM_DIRECTORY.is_dir()
    else DATA_DIRECTORY / "live" / "camera.jpg"
)


class _FrameOutput(io.BufferedIOBase):
    """picamera2 encoder output: every write() is one complete JPEG frame."""

    def __init__(self, on_frame):
        self._on_frame = on_frame

    def write(self, frame):
        self._on_frame(bytes(frame))
        return len(frame)


class CameraService:
    def __init__(self):
        self._lock = threading.Lock()
        self._latest = None          # newest JPEG bytes
        self._stop = threading.Event()
        self._thread = None
        self._camera = None

    def start(self):
        LIVE_FRAME_PATH.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not SIMULATION_MODE and self._start_camera():
            return
        self._thread = threading.Thread(
            target=self._placeholder_loop, name="smartseal-camera", daemon=True
        )
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        if self._camera is not None:
            try:
                self._camera.stop_recording()
                self._camera.close()
            except Exception:
                pass
            self._camera = None

    def capture_photo(self, event):
        """Save the newest frame as this event's photo. Returns the filename."""
        with self._lock:
            frame = self._latest
        if frame is None:
            frame = _placeholder_frame(f"Seal {event['seal_id']} event - no camera frame yet")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        filename = f"seal_{event['seal_id']}_{event['event_number']}_{stamp}.jpg"
        path = IMAGE_FOLDER / filename
        path.write_bytes(frame)
        if os.name == "posix":
            path.chmod(0o600)
        return filename

    # -- internals ---------------------------------------------------------

    def _publish(self, frame):
        with self._lock:
            self._latest = frame
        temporary = LIVE_FRAME_PATH.with_suffix(".tmp")
        for attempt in range(5):
            try:
                temporary.write_bytes(frame)
                os.replace(temporary, LIVE_FRAME_PATH)   # readers never see half a frame
                return
            except PermissionError:
                # Windows only: the file is briefly locked while the dashboard
                # reads it. Linux (the Pi) never blocks here.
                time.sleep(0.003)
            except OSError as error:
                print(f"Could not save live camera frame: {error}")
                return

    def _start_camera(self):
        """Run the Pi camera with a JPEG encoder. Returns False if unavailable."""
        camera = None
        try:
            from picamera2 import Picamera2
            from picamera2.encoders import JpegEncoder, MJPEGEncoder
            from picamera2.outputs import FileOutput

            camera = Picamera2()
            camera.configure(camera.create_video_configuration(
                main={"size": FRAME_SIZE},
                controls={"FrameRate": CAMERA_FPS},
            ))
            output = FileOutput(_FrameOutput(self._publish))
            try:
                # Hardware JPEG encoder (Pi 4 and earlier): almost no CPU.
                camera.start_recording(MJPEGEncoder(), output)
                encoder_name = "hardware MJPEG"
            except Exception:
                # Pi 5 has no hardware JPEG encoder; encode in software.
                camera.start_recording(JpegEncoder(q=70), output)
                encoder_name = "software JPEG"
        except Exception as error:
            print(f"Camera unavailable ({error}); using placeholder frames.")
            if camera is not None:
                try:
                    camera.close()
                except Exception:
                    pass
            return False
        self._camera = camera
        print(
            f"Camera streaming {FRAME_SIZE[0]}x{FRAME_SIZE[1]} at {CAMERA_FPS} fps "
            f"({encoder_name})."
        )
        return True

    def _placeholder_loop(self):
        interval = 1.0 / CAMERA_FPS
        while not self._stop.is_set():
            started = time.monotonic()
            self._publish(_placeholder_frame("No camera connected"))
            self._stop.wait(max(0.0, interval - (time.monotonic() - started)))


def _placeholder_frame(message):
    from PIL import Image, ImageDraw

    now = datetime.now()
    image = Image.new("RGB", (640, 360), (24, 35, 45))
    draw = ImageDraw.Draw(image)
    draw.text((32, 32), "SmartSeal+ camera", fill=(235, 240, 242))
    draw.text((32, 72), message, fill=(255, 184, 77))
    draw.text((32, 112), now.strftime("%Y-%m-%d %I:%M:%S.%f")[:-4], fill=(235, 240, 242))
    # A moving dot, so you can see how smooth the feed is.
    x = 32 + int((now.timestamp() * 120) % 576)
    draw.ellipse((x, 300, x + 24, 324), fill=(74, 222, 128))
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=80)
    return buffer.getvalue()
