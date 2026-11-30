"""Every decision rule in one place: temperature range, photos, offline seals.

The dashboard reads these values from the gateway, so changing a number here
changes it everywhere.
"""

# Allowed temperature range, degrees Fahrenheit (about 2-8 C, cold chain).
TEMP_LOW_F = 36.0
TEMP_HIGH_F = 46.0

# A seal is shown as offline (grayed out) after this long with no packet.
# The seal sends a packet every 2 seconds while it is powered on.
SEAL_OFFLINE_SECONDS = 15

# At most one photo per seal in this many seconds, so continuous shaking
# does not take a photo for every packet.
PHOTO_COOLDOWN_SECONDS = 10

# A jolt at least this big (milli-g) counts as movement: a push, pickup,
# slide or impact. Normal riding in the vehicle stays well below it.
MOVEMENT_JOLT_MG = 100

# How often the gateway saves its GPS position and speed.
GPS_TRACK_INTERVAL_SECONDS = 5


def temperature_status(temperature_f):
    """'low', 'high', 'normal', or 'unknown' (seal still warming up)."""
    if temperature_f is None:
        return "unknown"
    if temperature_f < TEMP_LOW_F:
        return "low"
    if temperature_f > TEMP_HIGH_F:
        return "high"
    return "normal"


def is_movement(reading):
    return (reading.get("jolt_mg") or 0) >= MOVEMENT_JOLT_MG


def is_detection(reading):
    """Vibration (as decided by the seal) or movement (from the jolt)."""
    return bool(reading["vibration_detected"]) or is_movement(reading)


def alerts_for(reading):
    alerts = []
    status = temperature_status(reading["temperature_f"])
    if status in ("low", "high"):
        alerts.append(f"{status.upper()} TEMPERATURE ({reading['temperature_f']:.1f} F)")
    if reading["vibration_detected"]:
        alerts.append(f"VIBRATION DETECTED ({reading['vibration_mv']} mV)")
    if is_movement(reading):
        alerts.append(f"MOVEMENT DETECTED (jolt {reading['jolt_mg']} mg)")
    return alerts
