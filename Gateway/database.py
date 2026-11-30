"""SQLite storage shared by the gateway (writes) and the dashboard (reads).

Tables
    events           one row per received packet in the current session
    seal_replay      highest sequence number accepted per seal (kept across
                     sessions so old packets can never be replayed)
    gps_track        gateway GPS positions and speed for the current session
    gateway_session  when the current session started
    gateway_control  is a session running, Start/Stop requests from the
                     dashboard, and where the last session was archived
    artifact_jobs    queued photo + image-analysis work
    dashboard_users  dashboard sign-in accounts

A "session" is one run of the gateway. At startup the gateway archives the
previous session to CSV and clears events, gps_track and the seal list.
"""

import csv
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import tempfile

from .rules import MOVEMENT_JOLT_MG

SIMULATION_MODE = os.getenv("SMARTSEAL_SIMULATION", "0") == "1"
DATA_DIRECTORY = Path(__file__).resolve().parent
if SIMULATION_MODE:
    DATA_DIRECTORY = DATA_DIRECTORY / "simulation"

DB_NAME = DATA_DIRECTORY / "smartseal.db"
IMAGE_FOLDER = DATA_DIRECTORY / "images"
ARCHIVE_DIRECTORY = DATA_DIRECTORY / "archives"
RETENTION_DAYS = 90
MAX_ARTIFACT_JOBS = 64  # bound queued photo work so it cannot fill the disk

# Every event column, in order. Used for the table, queries and CSV archives.
EVENT_COLUMNS = (
    "id",
    "timestamp",
    "seal_id",
    "event_number",
    "sequence",
    "temperature_f",
    "vibration_detected",
    "vibration_mv",
    "jolt_mg",
    "accel_x_mg",
    "accel_y_mg",
    "accel_z_mg",
    "image_path",
    "ai_analysis",
    "gps_latitude",
    "gps_longitude",
)
_EVENT_SELECT = f"SELECT {', '.join(EVENT_COLUMNS)} FROM events"


def now_utc():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _connect():
    conn = sqlite3.connect(DB_NAME, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def _event_dict(row):
    event = dict(row)
    event["vibration_detected"] = bool(event["vibration_detected"])
    return event


# ---------------------------------------------------------------------------
# Setup
# ---------------------------------------------------------------------------

def init_database():
    DB_NAME.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    for directory in (IMAGE_FOLDER, ARCHIVE_DIRECTORY):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)

    conn = _connect()
    try:
        conn.execute("PRAGMA journal_mode=WAL")  # readers never block the gateway
        _migrate_old_schema(conn)
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS events(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            seal_id INTEGER NOT NULL,
            event_number INTEGER NOT NULL,
            sequence INTEGER NOT NULL,
            temperature_f REAL,
            vibration_detected INTEGER NOT NULL,
            vibration_mv REAL NOT NULL,
            jolt_mg INTEGER NOT NULL,
            accel_x_mg INTEGER NOT NULL,
            accel_y_mg INTEGER NOT NULL,
            accel_z_mg INTEGER NOT NULL,
            image_path TEXT,
            ai_analysis TEXT,
            gps_latitude REAL,
            gps_longitude REAL,
            UNIQUE(seal_id, sequence)
        );
        CREATE INDEX IF NOT EXISTS idx_events_seal ON events(seal_id, id);
        CREATE TABLE IF NOT EXISTS seal_replay(
            seal_id INTEGER PRIMARY KEY,
            last_sequence INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS gps_track(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            latitude REAL NOT NULL,
            longitude REAL NOT NULL,
            speed_mph REAL
        );
        CREATE TABLE IF NOT EXISTS gateway_session(
            id INTEGER PRIMARY KEY CHECK (id = 1),
            started_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS gateway_control(
            id INTEGER PRIMARY KEY CHECK (id = 1),
            running INTEGER NOT NULL DEFAULT 0,
            started_at TEXT,
            stopped_at TEXT,
            last_archive TEXT,
            message TEXT,
            request TEXT
        );
        INSERT OR IGNORE INTO gateway_control(id) VALUES (1);
        CREATE TABLE IF NOT EXISTS dashboard_users(
            username TEXT PRIMARY KEY COLLATE NOCASE,
            password_hash TEXT NOT NULL,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS artifact_jobs(
            job_id INTEGER PRIMARY KEY AUTOINCREMENT,
            seal_id INTEGER NOT NULL,
            sequence INTEGER NOT NULL,
            packet_json TEXT NOT NULL,
            image_filename TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(seal_id, sequence)
        );
        """)
        conn.commit()
    finally:
        conn.close()

    if os.name == "posix":
        DB_NAME.chmod(0o600)
        for directory in (IMAGE_FOLDER, ARCHIVE_DIRECTORY):
            directory.chmod(0o700)
    apply_retention_policy()


def _columns(conn, table):
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _migrate_old_schema(conn):
    """Move data out of tables written by the previous gateway version."""
    # Any events table whose columns differ from EVENT_COLUMNS came from an
    # older version: save its rows to a CSV archive, then rebuild the table.
    if "events" in _tables(conn) and _columns(conn, "events") != set(EVENT_COLUMNS):
        rows = conn.execute("SELECT * FROM events ORDER BY id").fetchall()
        if rows:
            _write_csv(
                _new_archive_path(),
                rows[0].keys(),
                (tuple(row) for row in rows),
            )
        conn.execute("DROP TABLE events")
        print("Archived and replaced the old-format events table.")

    # The GPS route is only for the current session, so rebuild it if old.
    if "gps_track" in _tables(conn) and "speed_mph" not in _columns(conn, "gps_track"):
        conn.execute("DROP TABLE gps_track")

    if "seal_status" in _tables(conn):
        conn.execute(
            "CREATE TABLE IF NOT EXISTS seal_replay("
            "seal_id INTEGER PRIMARY KEY, last_sequence INTEGER NOT NULL)"
        )
        conn.execute("""
            INSERT OR IGNORE INTO seal_replay(seal_id, last_sequence)
            SELECT seal_id, last_event_sequence FROM seal_status
            WHERE last_event_sequence IS NOT NULL
        """)
        conn.execute("DROP TABLE seal_status")

    if "artifact_jobs" in _tables(conn) and "sequence" not in _columns(conn, "artifact_jobs"):
        conn.execute("DROP TABLE artifact_jobs")
    conn.commit()


def _tables(conn):
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


# ---------------------------------------------------------------------------
# Session (called by the gateway at startup)
# ---------------------------------------------------------------------------

def start_new_session():
    """Archive the previous session, then clear the live tables."""
    archive_path = archive_events()
    conn = _connect()
    try:
        with conn:
            conn.execute("DELETE FROM events")
            conn.execute("DELETE FROM gps_track")
            conn.execute(
                "INSERT INTO gateway_session(id, started_at) VALUES (1, ?) "
                "ON CONFLICT(id) DO UPDATE SET started_at = excluded.started_at",
                (now_utc(),),
            )
            # The simulator restarts its fake counters each run; real seals
            # keep their replay marks forever.
            if SIMULATION_MODE:
                conn.execute("DELETE FROM seal_replay")
    finally:
        conn.close()
    _delete_unreferenced_images()
    return archive_path


def end_session():
    """Archive the session on a clean shutdown."""
    archive_path = archive_events()
    conn = _connect()
    try:
        with conn:
            conn.execute("DELETE FROM events")
    finally:
        conn.close()
    return archive_path


# ---------------------------------------------------------------------------
# Session control: run_smartseal.py starts/stops the gateway; the dashboard
# asks for that with request_gateway(); the gateway reports its archive.
# ---------------------------------------------------------------------------

def _update_control(**values):
    conn = _connect()
    try:
        with conn:
            columns = ", ".join(f"{name} = ?" for name in values)
            conn.execute(f"UPDATE gateway_control SET {columns} WHERE id = 1", tuple(values.values()))
    finally:
        conn.close()


def get_gateway_status():
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT running, started_at, stopped_at, last_archive, message, request "
            "FROM gateway_control WHERE id = 1"
        ).fetchone()
    finally:
        conn.close()
    status = dict(row) if row else {"running": 0}
    status["running"] = bool(status.get("running"))
    return status


def request_gateway(action):
    """Dashboard: ask run_smartseal.py to "start" or "stop" the session."""
    if action not in ("start", "stop"):
        raise ValueError(action)
    _update_control(request=action)


def take_gateway_request():
    """run_smartseal.py: the waiting request ("start"/"stop") or None, cleared."""
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT request FROM gateway_control WHERE id = 1").fetchone()
        request = row[0] if row else None
        if request:
            conn.execute("UPDATE gateway_control SET request = NULL WHERE id = 1")
        conn.commit()
        return request
    finally:
        conn.close()


def set_gateway_running(running, message=None):
    """run_smartseal.py: record that the gateway started or stopped."""
    if running:
        _update_control(running=1, started_at=now_utc(), message=None)
    else:
        _update_control(running=0, stopped_at=now_utc(), message=message)


def set_gateway_archive(archive_path):
    """Gateway: record where the session it just ended was saved."""
    _update_control(last_archive=archive_path.name if archive_path else None)


def set_gateway_message(message):
    """Gateway: a problem to show on the dashboard (e.g. missing keys)."""
    _update_control(message=message)


def reset_gateway_control():
    """run_smartseal.py at start-up: nothing is running, no stale requests."""
    _update_control(running=0, request=None, message=None)


# ---------------------------------------------------------------------------
# Writing events (gateway)
# ---------------------------------------------------------------------------

def accept_event(reading, queue_photo=False):
    """Store one decoded packet. Returns the stored event dict, or None.

    Rejects packets whose sequence is not newer than the last accepted one
    for that seal (replays and duplicates). Assigns event_number 0, 1, 2 ...
    per seal for the current session. When queue_photo is true, also queues
    a photo + analysis job (unless the queue is full).
    """
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        seal_id = reading["seal_id"]
        sequence = reading["sequence"]

        row = conn.execute(
            "SELECT last_sequence FROM seal_replay WHERE seal_id = ?", (seal_id,)
        ).fetchone()
        if row is not None and sequence <= row["last_sequence"]:
            conn.rollback()
            return None

        event_number = conn.execute(
            "SELECT COALESCE(MAX(event_number) + 1, 0) FROM events WHERE seal_id = ?",
            (seal_id,),
        ).fetchone()[0]

        photo_queued = queue_photo and conn.execute(
            "SELECT COUNT(*) FROM artifact_jobs"
        ).fetchone()[0] < MAX_ARTIFACT_JOBS
        if photo_queued:
            ai_analysis = "Photo and analysis queued."
        elif queue_photo:
            ai_analysis = "Photo skipped; the photo queue is full."
        else:
            ai_analysis = None

        event = {
            "timestamp": now_utc(),
            "seal_id": seal_id,
            "event_number": event_number,
            "sequence": sequence,
            "temperature_f": reading["temperature_f"],
            "vibration_detected": bool(reading["vibration_detected"]),
            "vibration_mv": reading["vibration_mv"],
            "jolt_mg": reading["jolt_mg"],
            "accel_x_mg": reading["accel_x_mg"],
            "accel_y_mg": reading["accel_y_mg"],
            "accel_z_mg": reading["accel_z_mg"],
            "image_path": None,
            "ai_analysis": ai_analysis,
            "gps_latitude": reading.get("gps_latitude"),
            "gps_longitude": reading.get("gps_longitude"),
        }
        columns = [c for c in EVENT_COLUMNS if c != "id"]
        cur = conn.execute(
            f"INSERT INTO events({', '.join(columns)}) "
            f"VALUES ({', '.join('?' for _ in columns)})",
            [
                int(event[c]) if c == "vibration_detected" else event[c]
                for c in columns
            ],
        )
        event["id"] = cur.lastrowid

        conn.execute(
            "INSERT INTO seal_replay(seal_id, last_sequence) VALUES (?, ?) "
            "ON CONFLICT(seal_id) DO UPDATE SET last_sequence = excluded.last_sequence",
            (seal_id, sequence),
        )
        if photo_queued:
            conn.execute(
                "INSERT INTO artifact_jobs(seal_id, sequence, packet_json) VALUES (?, ?, ?)",
                (seal_id, sequence, json.dumps(event)),
            )
        conn.commit()
        event["photo_queued"] = photo_queued
        return event
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()


def record_gps_point(latitude, longitude, speed_mph=None):
    conn = _connect()
    try:
        with conn:
            conn.execute(
                "INSERT INTO gps_track(timestamp, latitude, longitude, speed_mph) "
                "VALUES (?, ?, ?, ?)",
                (now_utc(), latitude, longitude, speed_mph),
            )
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Photo / analysis jobs (gateway background worker)
# ---------------------------------------------------------------------------

def recover_artifact_jobs():
    """Make jobs interrupted by a crash available again."""
    conn = _connect()
    try:
        with conn:
            conn.execute("UPDATE artifact_jobs SET status = 'pending' WHERE status = 'processing'")
    finally:
        conn.close()


def claim_artifact_job():
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT job_id, packet_json, image_filename FROM artifact_jobs "
            "WHERE status = 'pending' ORDER BY job_id LIMIT 1"
        ).fetchone()
        if row is None:
            conn.commit()
            return None
        conn.execute("UPDATE artifact_jobs SET status = 'processing' WHERE job_id = ?", (row[0],))
        conn.commit()
        return row[0], json.loads(row[1]), row[2]
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()


def save_artifact_image(job_id, image_filename):
    conn = _connect()
    try:
        with conn:
            conn.execute(
                "UPDATE artifact_jobs SET image_filename = ? WHERE job_id = ?",
                (image_filename, job_id),
            )
    finally:
        conn.close()


def retry_artifact_job(job_id):
    conn = _connect()
    try:
        with conn:
            conn.execute("UPDATE artifact_jobs SET status = 'pending' WHERE job_id = ?", (job_id,))
    finally:
        conn.close()


def complete_artifact_job(job_id, event, image_filename, ai_analysis):
    """Save the photo and analysis on the event (live or archived), then drop the job."""
    conn = _connect()
    try:
        with conn:
            conn.execute(
                "UPDATE events SET image_path = ?, ai_analysis = ? "
                "WHERE seal_id = ? AND sequence = ?",
                (image_filename, ai_analysis, event["seal_id"], event["sequence"]),
            )
    finally:
        conn.close()
    _update_archived_event(event, image_filename, ai_analysis)
    conn = _connect()
    try:
        with conn:
            conn.execute("DELETE FROM artifact_jobs WHERE job_id = ?", (job_id,))
    finally:
        conn.close()


def _update_archived_event(event, image_filename, ai_analysis):
    """A job can finish after its session was archived; update the CSV too."""
    for archive_path in ARCHIVE_DIRECTORY.glob("*.csv"):
        fieldnames, rows = _read_csv(archive_path)
        if not fieldnames or "sequence" not in fieldnames:
            continue
        changed = False
        for row in rows:
            if (
                row.get("seal_id") == str(event["seal_id"])
                and row.get("sequence") == str(event["sequence"])
            ):
                row["image_path"] = image_filename or ""
                row["ai_analysis"] = _spreadsheet_safe(ai_analysis or "")
                changed = True
        if changed:
            _rewrite_csv(archive_path, fieldnames, rows)


# ---------------------------------------------------------------------------
# Reading (dashboard)
# ---------------------------------------------------------------------------

def get_session_start():
    conn = _connect()
    try:
        row = conn.execute("SELECT started_at FROM gateway_session WHERE id = 1").fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def get_seal_summaries():
    """Latest event plus event count for every seal heard this session."""
    conn = _connect()
    try:
        rows = conn.execute(f"""
            {_EVENT_SELECT}
            WHERE id IN (SELECT MAX(id) FROM events GROUP BY seal_id)
            ORDER BY seal_id
        """).fetchall()
        counts = dict(conn.execute(
            "SELECT seal_id, COUNT(*) FROM events GROUP BY seal_id"
        ).fetchall())
        detections = dict(conn.execute(
            "SELECT seal_id, COUNT(*) FROM events "
            "WHERE vibration_detected = 1 OR jolt_mg >= ? GROUP BY seal_id",
            (MOVEMENT_JOLT_MG,),
        ).fetchall())
    finally:
        conn.close()
    return [
        {
            "seal_id": row["seal_id"],
            "event_count": counts.get(row["seal_id"], 0),
            "detection_count": detections.get(row["seal_id"], 0),
            "latest": _event_dict(row),
        }
        for row in rows
    ]


def get_seal_events(seal_id):
    """All events for one seal this session, newest first."""
    conn = _connect()
    try:
        rows = conn.execute(
            f"{_EVENT_SELECT} WHERE seal_id = ? ORDER BY id DESC", (seal_id,)
        ).fetchall()
    finally:
        conn.close()
    return [_event_dict(row) for row in rows]


def get_gps_track():
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT timestamp, latitude, longitude, speed_mph FROM gps_track ORDER BY id"
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# CSV archives
# ---------------------------------------------------------------------------

def _new_archive_path():
    """A not-yet-used archive name. Microseconds keep quick restarts from
    reusing (and overwriting) an earlier archive's name."""
    while True:
        stamp = datetime.now().strftime("%m-%d-%y_%I-%M-%S-%f-%p")
        path = ARCHIVE_DIRECTORY / f"SmartSeal_Events_{stamp}.csv"
        if not path.exists():
            return path


def archive_events():
    """Write all live events to a timestamped CSV. Returns its path or None."""
    conn = _connect()
    try:
        rows = conn.execute(f"{_EVENT_SELECT} ORDER BY id").fetchall()
    finally:
        conn.close()
    if not rows:
        return None
    path = _new_archive_path()
    _write_csv(path, EVENT_COLUMNS, (tuple(row) for row in rows))
    return path


def read_archive(path):
    """Archive rows as dicts with numbers converted (missing columns are None)."""
    _, rows = _read_csv(path)
    numeric = {
        "id": int, "seal_id": int, "event_number": int, "sequence": int,
        "temperature_f": float, "vibration_mv": float,
        "jolt_mg": int, "accel_x_mg": int, "accel_y_mg": int, "accel_z_mg": int,
        "gps_latitude": float, "gps_longitude": float,
    }
    events = []
    for row in rows:
        event = {}
        for column in EVENT_COLUMNS:
            value = (row.get(column) or "").strip()
            if column == "vibration_detected":
                event[column] = value in ("1", "True", "true")
            elif column in numeric:
                try:
                    event[column] = numeric[column](float(value)) if value else None
                except ValueError:
                    event[column] = None
            else:
                event[column] = value.lstrip("'") or None
        events.append(event)
    return events


def _write_csv(path, header, rows):
    """Write to a temporary file first, so the dashboard never sees half a CSV."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", newline="", encoding="utf-8", dir=path.parent,
            prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as archive_file:
            temporary_path = Path(archive_file.name)
            writer = csv.writer(archive_file)
            writer.writerow(header)
            writer.writerows([_spreadsheet_safe(v) for v in row] for row in rows)
        os.replace(temporary_path, path)
        if os.name == "posix":
            path.chmod(0o600)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def _read_csv(path):
    try:
        with path.open(newline="", encoding="utf-8") as archive_file:
            reader = csv.DictReader(archive_file)
            return reader.fieldnames, list(reader)
    except (OSError, csv.Error):
        return None, []


def _rewrite_csv(path, fieldnames, rows):
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", newline="", encoding="utf-8", dir=path.parent,
            prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            writer = csv.DictWriter(temporary_file, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
        os.replace(temporary_path, path)
        if os.name == "posix":
            path.chmod(0o600)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def _spreadsheet_safe(value):
    """Stop spreadsheet apps from treating text as a formula."""
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


# ---------------------------------------------------------------------------
# Retention and image cleanup
# ---------------------------------------------------------------------------

def _parse_timestamp(value):
    try:
        parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def apply_retention_policy():
    """Delete events, archive rows and images older than RETENTION_DAYS."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)
    conn = _connect()
    try:
        with conn:
            expired = [
                (row[0],) for row in conn.execute("SELECT id, timestamp FROM events")
                if (ts := _parse_timestamp(row[1])) is None or ts < cutoff
            ]
            conn.executemany("DELETE FROM events WHERE id = ?", expired)
            conn.execute(
                "DELETE FROM artifact_jobs WHERE datetime(created_at) < ?",
                (cutoff.strftime("%Y-%m-%d %H:%M:%S"),),
            )
    finally:
        conn.close()

    for archive_path in ARCHIVE_DIRECTORY.glob("*.csv"):
        fieldnames, rows = _read_csv(archive_path)
        if fieldnames is None:
            continue
        kept = [
            row for row in rows
            if (ts := _parse_timestamp(row.get("timestamp"))) is not None and ts >= cutoff
        ]
        if not kept:
            archive_path.unlink()
        elif len(kept) != len(rows):
            _rewrite_csv(archive_path, fieldnames, kept)

    _delete_unreferenced_images()


def _delete_unreferenced_images():
    """Remove images that no live event, queued job or archive refers to."""
    conn = _connect()
    try:
        referenced = {
            row[0] for row in conn.execute(
                "SELECT image_path FROM events WHERE COALESCE(image_path, '') != '' "
                "UNION SELECT image_filename FROM artifact_jobs "
                "WHERE COALESCE(image_filename, '') != ''"
            )
        }
    finally:
        conn.close()

    for archive_path in ARCHIVE_DIRECTORY.glob("*.csv"):
        fieldnames, rows = _read_csv(archive_path)
        if fieldnames is None:
            return  # cannot read an archive: keep every image to be safe
        referenced.update(
            (row.get("image_path") or "").strip() for row in rows
        )

    image_folder = IMAGE_FOLDER.resolve()
    for image in IMAGE_FOLDER.glob("*"):
        if image.is_file() and image.name not in referenced and image.resolve().parent == image_folder:
            image.unlink()
