"""Shared test setup: point the database at a throwaway folder."""

import os
import tempfile
from pathlib import Path

# Must be set before Gateway modules are imported anywhere in the test run.
os.environ.setdefault("SMARTSEAL_SIMULATION", "1")
os.environ.setdefault("SMARTSEAL_AI_PROVIDER", "none")
os.environ.setdefault("SMARTSEAL_DASHBOARD_SECRET", "x" * 40)

from Gateway import database  # noqa: E402


class TempDatabase:
    """Use in setUp/tearDown: every database path moves into a temp folder."""

    def __init__(self):
        self._dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(self._dir.name)
        self._saved = (database.DB_NAME, database.IMAGE_FOLDER, database.ARCHIVE_DIRECTORY)
        database.DB_NAME = root / "smartseal.db"
        database.IMAGE_FOLDER = root / "images"
        database.ARCHIVE_DIRECTORY = root / "archives"
        database.init_database()
        self.root = root

    def close(self):
        database.DB_NAME, database.IMAGE_FOLDER, database.ARCHIVE_DIRECTORY = self._saved
        self._dir.cleanup()


def reading(seal_id=1, sequence=1, **overrides):
    """A decoded packet, as seal_packet.decode_packet() returns it."""
    values = {
        "seal_id": seal_id,
        "sequence": sequence,
        "temperature_f": 40.0,
        "vibration_detected": False,
        "vibration_mv": 1600,
        "jolt_mg": 32,
        "accel_x_mg": 0,
        "accel_y_mg": 0,
        "accel_z_mg": 1000,
    }
    values.update(overrides)
    return values
