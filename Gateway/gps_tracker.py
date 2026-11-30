"""Read the latest GPS position and speed without blocking packet processing.

The receiver sends NMEA sentences: GGA gives the position, RMC gives the
speed over ground (in knots, converted to mph here).
"""

import math
import os
import threading
import time

import serial

GPS_PORT = os.getenv("SMARTSEAL_GPS_PORT", "/dev/serial0")
GPS_BAUD = int(os.getenv("SMARTSEAL_GPS_BAUD", "9600"))
GPS_FIX_MAX_AGE_SECONDS = 30
GPS_MAX_LINE_BYTES = 256
MPH_PER_KNOT = 1.15078


def _parse_gga(line):
    if not line.startswith("$") or "*" not in line:
        return None
    body, checksum_text = line[1:].rsplit("*", 1)
    if len(checksum_text) != 2:
        return None
    try:
        expected = int(checksum_text, 16)
        fields = body.split(",")
        if len(fields) < 8 or not fields[0].endswith("GGA"):
            return None
        quality = int(fields[6] or "0")
        satellites = int(fields[7] or "0")
        latitude = _nmea_coordinate(fields[2], fields[3])
        longitude = _nmea_coordinate(fields[4], fields[5])
    except (TypeError, ValueError):
        return None

    checksum = 0
    for char in body:
        checksum ^= ord(char)
    if (
        checksum != expected
        or quality <= 0
        or satellites <= 0
        or latitude is None
        or longitude is None
        or not math.isfinite(latitude)
        or not math.isfinite(longitude)
        or not -90 <= latitude <= 90
        or not -180 <= longitude <= 180
    ):
        return None
    return latitude, longitude


def _parse_rmc_speed(line):
    """Speed in mph from a valid RMC sentence, or None."""
    fields = _checked_fields(line)
    if fields is None or len(fields) < 8 or not fields[0].endswith("RMC"):
        return None
    if fields[2] != "A":            # "A" = valid fix, "V" = no fix
        return None
    try:
        knots = float(fields[7] or "0")
    except ValueError:
        return None
    if not math.isfinite(knots) or not 0 <= knots < 1000:
        return None
    return knots * MPH_PER_KNOT


def _checked_fields(line):
    """The comma-separated fields of an NMEA sentence with a valid checksum."""
    if not line.startswith("$") or "*" not in line:
        return None
    body, checksum_text = line[1:].rsplit("*", 1)
    try:
        expected = int(checksum_text, 16)
    except ValueError:
        return None
    checksum = 0
    for char in body:
        checksum ^= ord(char)
    if len(checksum_text) != 2 or checksum != expected:
        return None
    return body.split(",")


def _nmea_coordinate(value, direction):
    if not value or direction not in ("N", "S", "E", "W"):
        return None
    degree_digits = 2 if direction in ("N", "S") else 3
    degrees = int(value[:degree_digits])
    minutes = float(value[degree_digits:])
    if not 0 <= minutes < 60:
        return None
    coordinate = degrees + minutes / 60
    return -coordinate if direction in ("S", "W") else coordinate


class GPSLocationTracker:
    """Maintain a thread-safe, short-lived GPS fix from a serial receiver."""

    def __init__(self, port=GPS_PORT, baud=GPS_BAUD):
        self.port = port
        self.baud = baud
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._fix = None
        self._speed = None      # (mph, time.monotonic())

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._read_loop,
            name="smartseal-gps-reader",
            daemon=True,
        )
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)

    def latest_fix(self):
        with self._lock:
            fix = self._fix
            speed = self._speed
        now = time.monotonic()
        if fix is None or now - fix[2] > GPS_FIX_MAX_AGE_SECONDS:
            return None
        result = {"gps_latitude": fix[0], "gps_longitude": fix[1]}
        if speed is not None and now - speed[1] <= GPS_FIX_MAX_AGE_SECONDS:
            result["gps_speed_mph"] = round(speed[0], 1)
        return result

    def _read_loop(self):
        while not self._stop.is_set():
            try:
                with serial.Serial(self.port, self.baud, timeout=2) as gps:
                    while not self._stop.is_set():
                        raw_line = gps.readline()
                        if not raw_line or len(raw_line) > GPS_MAX_LINE_BYTES:
                            continue
                        try:
                            line = raw_line.decode("ascii").strip()
                        except UnicodeDecodeError:
                            continue
                        coordinates = _parse_gga(line)
                        if coordinates is not None:
                            with self._lock:
                                self._fix = (*coordinates, time.monotonic())
                        speed = _parse_rmc_speed(line)
                        if speed is not None:
                            with self._lock:
                                self._speed = (speed, time.monotonic())
            except (serial.SerialException, OSError) as error:
                if not self._stop.is_set():
                    print(f"GPS unavailable on {self.port}: {error}; retrying.")
                    self._stop.wait(10)


class SimulatedGPS:
    """Fake fixes moving from Phoenix, AZ toward Los Angeles, CA (simulation)."""

    START = (33.4484, -112.0740)
    END = (34.0522, -118.2437)
    TRIP_SECONDS = 60 * 60   # whole trip in one hour of simulation

    def __init__(self):
        self._started = time.monotonic()

    def start(self):
        pass

    def stop(self):
        pass

    def latest_fix(self):
        progress = min(1.0, (time.monotonic() - self._started) / self.TRIP_SECONDS)
        latitude = self.START[0] + (self.END[0] - self.START[0]) * progress
        longitude = self.START[1] + (self.END[1] - self.START[1]) * progress
        # A gentle wiggle so the route does not look ruler-straight.
        latitude += 0.05 * math.sin(progress * 12)
        # Highway speed that drifts a little.
        speed = 60 + 6 * math.sin(time.monotonic() / 40)
        return {"gps_latitude": latitude, "gps_longitude": longitude,
                "gps_speed_mph": round(speed, 1)}
