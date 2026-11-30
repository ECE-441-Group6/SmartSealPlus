"""SmartSeal+ web dashboard (Flask, served by Waitress on port 5000).

Pages
    /                    single-page dashboard (home, seal details, archives)
API
    /api/state           seals, route, load info and rules for the home page
    /api/session/start|stop  ask run_smartseal.py to start/stop a session (sign-in)
    /api/seals/<id>/events   every event for one seal this session
    /api/stream          Server-Sent Events: "update" whenever the database changes
    /api/archives[...]   saved sessions (CSV); delete needs sign-in
    /camera/live.jpg     newest camera frame from the gateway
    /images/<file>       event photos
"""

from collections import defaultdict, deque
import hmac
import os
import re
import secrets
import stat
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from threading import Lock

from flask import (
    Flask,
    Response,
    abort,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    session,
    send_from_directory,
    url_for,
)
from waitress import serve

REPOSITORY_PATH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY_PATH))

from Gateway import database, rules
from Gateway.camera_manager import LIVE_FRAME_PATH
from Gateway.database import ARCHIVE_DIRECTORY, IMAGE_FOLDER, apply_retention_policy, init_database
from Dashboard.auth import verify_user

# Made-up shipment details for the "Load information" card.
LOAD_INFO = {
    "load_id": "LD-20481",
    "driver_name": "John Doe",
    "driver_id": "DRV-1042",
    "truck_id": "TRK-17",
    "cargo": "Refrigerated vaccines",
    "start_location": "Phoenix, AZ",
    "destination": "Los Angeles, CA",
}

app = Flask(__name__)
SECRET_FILE = REPOSITORY_PATH / "Gateway" / ".dashboard_secret"


def _load_secret_key():
    configured = os.getenv("SMARTSEAL_DASHBOARD_SECRET")
    if configured:
        key = configured.encode("utf-8")
        if len(key) < 32:
            raise RuntimeError("SMARTSEAL_DASHBOARD_SECRET must be at least 32 bytes.")
        return key

    if SECRET_FILE.is_symlink():
        raise RuntimeError(f"{SECRET_FILE} must not be a symbolic link.")

    def read_created_secret():
        # Another dashboard process may have won the exclusive create race and
        # still be writing the 32-byte key. Wait briefly instead of accepting
        # a partial secret or failing spuriously during concurrent startup.
        key = b""
        for _ in range(50):
            try:
                key = SECRET_FILE.read_bytes()
            except FileNotFoundError:
                key = b""
            if len(key) >= 32:
                return key
            time.sleep(0.02)
        return key

    try:
        if os.name == "posix" and SECRET_FILE.exists():
            # Restrict an existing key before reading it, rather than leaving
            # a permissive mode in place during dashboard startup.
            SECRET_FILE.chmod(0o600)
        key = SECRET_FILE.read_bytes()
    except FileNotFoundError:
        key = secrets.token_bytes(32)
        try:
            descriptor = os.open(
                SECRET_FILE,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
            )
        except FileExistsError:
            key = read_created_secret()
        else:
            with os.fdopen(descriptor, "wb") as secret_file:
                secret_file.write(key)
                secret_file.flush()
                os.fsync(secret_file.fileno())

    if len(key) < 32:
        raise RuntimeError(
            f"{SECRET_FILE} must contain at least 32 random bytes."
        )
    if os.name == "posix":
        mode = stat.S_IMODE(SECRET_FILE.stat().st_mode)
        if mode & 0o077:
            SECRET_FILE.chmod(0o600)
    return key


app.config.update(
    SECRET_KEY=_load_secret_key(),
    # This dashboard has no upload endpoints; reject oversized form bodies.
    MAX_CONTENT_LENGTH=16 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv("SMARTSEAL_DASHBOARD_HTTPS") == "1",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
)
init_database()
_last_retention_check = 0.0
ARCHIVE_FILENAME = re.compile(
    r"SmartSeal_Events_(?:"
    r"\d{2}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}(?:-\d{6})?-[AP]M"
    r"|\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}-\d+"
    r")\.csv"
)
LOGIN_WINDOW_SECONDS = 15 * 60
LOGIN_MAX_FAILURES = 8
MAX_TRACKED_LOGIN_CLIENTS = 4096
_login_failures = defaultdict(deque)
_login_failures_lock = Lock()


@app.after_request
def add_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; base-uri 'self'; object-src 'none'; "
        "frame-ancestors 'none'; form-action 'self'; connect-src 'self'; "
        "img-src 'self' data: https://unpkg.com https://tile.openstreetmap.org https://*.tile.openstreetmap.org; "
        "script-src 'self' https://unpkg.com; "
        "style-src 'self' 'unsafe-inline' https://unpkg.com",
    )
    if app.config["SESSION_COOKIE_SECURE"]:
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000"
        )
    return response


def _login_retry_after(client):
    now = time.monotonic()
    with _login_failures_lock:
        attempts = _login_failures.get(client)
        if not attempts:
            return 0
        while attempts and now - attempts[0] >= LOGIN_WINDOW_SECONDS:
            attempts.popleft()
        if not attempts:
            _login_failures.pop(client, None)
            return 0
        if len(attempts) < LOGIN_MAX_FAILURES:
            return 0
        return max(1, int(LOGIN_WINDOW_SECONDS - (now - attempts[0])))


def _record_login_failure(client):
    now = time.monotonic()
    with _login_failures_lock:
        attempts = _login_failures[client]
        while attempts and now - attempts[0] >= LOGIN_WINDOW_SECONDS:
            attempts.popleft()
        attempts.append(now)

        if len(_login_failures) > 1024:
            for stale_client, stale_attempts in list(_login_failures.items()):
                while (
                    stale_attempts
                    and now - stale_attempts[0] >= LOGIN_WINDOW_SECONDS
                ):
                    stale_attempts.popleft()
                if not stale_attempts:
                    _login_failures.pop(stale_client, None)

        # Keep attacker-controlled remote addresses from growing this
        # in-memory throttle table without bound.
        while len(_login_failures) > MAX_TRACKED_LOGIN_CLIENTS:
            oldest_client = min(
                _login_failures,
                key=lambda address: _login_failures[address][0],
            )
            _login_failures.pop(oldest_client, None)


def _clear_login_failures(client):
    with _login_failures_lock:
        _login_failures.pop(client, None)


def _archive_path(filename):
    if not ARCHIVE_FILENAME.fullmatch(filename):
        return None
    path = (ARCHIVE_DIRECTORY / filename).resolve()
    if path.parent != ARCHIVE_DIRECTORY.resolve() or not path.is_file():
        return None
    return path


def _csrf_token():
    token = session.get("csrf_token")
    if token is None:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


@app.context_processor
def inject_csrf_token():
    return {"csrf_token": _csrf_token}


@app.before_request
def require_dashboard_account():
    global _last_retention_check
    now = time.monotonic()
    if now - _last_retention_check >= 3600:
        apply_retention_policy()
        _last_retention_check = now

    protected_endpoints = {"delete_archive", "logout", "start_session", "stop_session"}
    if request.endpoint in protected_endpoints and not session.get("username"):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Sign in first"}), 401
        return redirect(url_for("login"))

    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        expected = session.get("csrf_token", "")
        provided = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token", "")
        if not expected or not hmac.compare_digest(expected, provided):
            abort(400, "Invalid CSRF token")


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    status_code = 200
    if request.method == "POST":
        client = request.remote_addr or "unknown"
        retry_after = _login_retry_after(client)
        if retry_after:
            error = f"Too many failed attempts. Try again in {retry_after} seconds."
            status_code = 429
        else:
            username = request.form.get("username", "")
            password = request.form.get("password", "")
            authenticated_username = verify_user(username, password)
            if authenticated_username is None:
                _record_login_failure(client)
                error = "The username or password is incorrect."
            else:
                _clear_login_failures(client)
                session.clear()
                session.permanent = True
                session["username"] = authenticated_username
                session["csrf_token"] = secrets.token_urlsafe(32)
                return redirect(url_for("home"))

    response = make_response(render_template("login.html", error=error))
    response.headers["Cache-Control"] = "no-store"
    response.status_code = status_code
    if status_code == 429:
        response.headers["Retry-After"] = str(retry_after)
    return response


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


def _no_store(response):
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response


def _seconds_since(timestamp):
    try:
        then = datetime.fromisoformat(timestamp)
    except (TypeError, ValueError):
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - then).total_seconds()


@app.route("/")
def home():
    return _no_store(make_response(render_template("index.html")))


@app.route("/api/state")
def state_api():
    seals = database.get_seal_summaries()
    for seal in seals:
        age = _seconds_since(seal["latest"]["timestamp"])
        seal["online"] = age is not None and age <= rules.SEAL_OFFLINE_SECONDS
    track = database.get_gps_track()
    return _no_store(jsonify({
        "server_time": database.now_utc(),
        "session_start": database.get_session_start(),
        "rules": {
            "temp_low_f": rules.TEMP_LOW_F,
            "temp_high_f": rules.TEMP_HIGH_F,
            "seal_offline_seconds": rules.SEAL_OFFLINE_SECONDS,
            "movement_jolt_mg": rules.MOVEMENT_JOLT_MG,
        },
        "seals": seals,
        "gps_track": track,
        "load": LOAD_INFO,
        "gateway": database.get_gateway_status(),
        "signed_in": bool(session.get("username")),
    }))


@app.route("/api/session/start", methods=["POST"])
def start_session():
    """Ask run_smartseal.py to start a gateway session (signed-in users)."""
    database.request_gateway("start")
    return jsonify({"requested": "start"})


@app.route("/api/session/stop", methods=["POST"])
def stop_session():
    """Ask run_smartseal.py to stop and archive the session (signed-in users)."""
    database.request_gateway("stop")
    return jsonify({"requested": "stop"})


@app.route("/api/seals/<int:seal_id>/events")
def seal_events_api(seal_id):
    return _no_store(jsonify(database.get_seal_events(seal_id)))


@app.route("/api/stream")
def stream_api():
    """Tell the browser the moment the gateway writes anything.

    SQLite's data_version changes whenever another connection commits, so
    checking it 4 times a second is cheap. The stream ends after 5 minutes
    and the browser reconnects, so a closed tab never holds a thread for long.
    """
    def generate():
        conn = sqlite3.connect(database.DB_NAME)
        last_version = None
        last_sent = time.monotonic()
        stop_at = last_sent + 300
        try:
            yield "retry: 1000\n\n"
            while time.monotonic() < stop_at:
                version = conn.execute("PRAGMA data_version").fetchone()[0]
                now = time.monotonic()
                if version != last_version:
                    last_version = version
                    last_sent = now
                    yield "event: update\ndata: {}\n\n"
                elif now - last_sent >= 10:
                    last_sent = now
                    yield ": keep-alive\n\n"
                time.sleep(0.25)
        finally:
            conn.close()

    response = Response(generate(), mimetype="text/event-stream")
    response.headers["X-Accel-Buffering"] = "no"
    return _no_store(response)


@app.route("/camera/live.jpg")
def camera_frame():
    try:
        frame = LIVE_FRAME_PATH.read_bytes()
    except OSError:
        return _no_store(make_response(("Camera feed unavailable", 404)))
    return _no_store(Response(frame, mimetype="image/jpeg"))


CAMERA_STREAM_MAX_SECONDS = 600   # the page reconnects before this
CAMERA_STREAM_MAX_FPS = 30


@app.route("/camera/stream")
def camera_stream():
    """Live camera as MJPEG: one long response, a new JPEG part per frame.

    The browser shows it in a plain <img>. A frame is sent whenever the
    gateway saves a new one; the last frame is re-sent every 2 s so a closed
    tab is noticed (the write fails) and its thread is freed.
    """
    if not LIVE_FRAME_PATH.is_file():
        return _no_store(make_response(("Camera feed unavailable", 404)))

    def generate():
        last_change = None
        last_sent = 0.0
        stop_at = time.monotonic() + CAMERA_STREAM_MAX_SECONDS
        while time.monotonic() < stop_at:
            try:
                change = LIVE_FRAME_PATH.stat().st_mtime_ns
                now = time.monotonic()
                if change != last_change or now - last_sent >= 2:
                    frame = LIVE_FRAME_PATH.read_bytes()
                    last_change, last_sent = change, now
                    yield (
                        b"--frame\r\nContent-Type: image/jpeg\r\n"
                        b"Content-Length: " + str(len(frame)).encode() + b"\r\n\r\n"
                        + frame + b"\r\n"
                    )
                    time.sleep(1.0 / CAMERA_STREAM_MAX_FPS)
                else:
                    time.sleep(0.01)
            except OSError:
                # Frame being replaced (Windows) or gateway restarting.
                time.sleep(0.02)

    response = Response(generate(), mimetype="multipart/x-mixed-replace; boundary=frame")
    response.headers["X-Accel-Buffering"] = "no"
    return _no_store(response)


@app.route("/api/archives")
def archives_api():
    archives = sorted(
        (
            path.name
            for path in ARCHIVE_DIRECTORY.glob("*.csv")
            if ARCHIVE_FILENAME.fullmatch(path.name) and path.is_file()
        ),
        reverse=True,
    ) if ARCHIVE_DIRECTORY.is_dir() else []
    return _no_store(jsonify(archives))


@app.route("/api/archives/<filename>")
def archive_events_api(filename):
    path = _archive_path(filename)
    if path is None:
        return jsonify({"error": "Archive not found"}), 404
    return _no_store(jsonify(database.read_archive(path)))


@app.route("/api/archives/<filename>", methods=["DELETE"])
def delete_archive(filename):
    path = _archive_path(filename)
    if path is None:
        return jsonify({"error": "Archive not found"}), 404

    try:
        path.unlink()
        # Preserve pictures still referenced by live events or other archives;
        # remove orphaned evidence as part of deleting the selected archive.
        database._delete_unreferenced_images()
    except OSError:
        app.logger.exception("Could not delete archive %s", filename)
        return jsonify({"error": "Could not delete the selected archive."}), 500

    return jsonify({"deleted": filename})


#gets image file
@app.route("/images/<path:filename>")
def images(filename):
    # Serve captured or simulated evidence images from the gateway storage.
    response = send_from_directory(IMAGE_FOLDER, filename)
    response.headers["Cache-Control"] = "no-store"
    return response


def main():
    host = os.getenv(
        "SMARTSEAL_DASHBOARD_HOST",
        "0.0.0.0" if os.name == "posix" else "127.0.0.1",
    )
    port = int(os.getenv("SMARTSEAL_DASHBOARD_PORT", "5000"))
    try:
        _serve(host, port)
    except OSError as error:
        print(
            f"Dashboard cannot start on {host}:{port}: {error}\n"
            f"Something else is already using port {port}. Usually this is the "
            "SmartSeal boot service, which already runs the dashboard and "
            "gateway. Check with:  systemctl status smartseal.service\n"
            "Either use that running copy, or stop it first with:  "
            "sudo systemctl stop smartseal.service\n"
            "(or pick another port with SMARTSEAL_DASHBOARD_PORT).",
            file=sys.stderr,
        )
        raise SystemExit(1) from None


def _serve(host, port):
    # Use a production WSGI server for LAN access instead of Flask's
    # development server. Bound resources to limit the effect of slow or
    # oversized client requests on the Pi.
    serve(
        app,
        host=host,
        port=port,
        # Each open home page holds two threads (live updates + camera
        # stream), so this allows about ten viewers at once.
        threads=24,
        # Reject excess connections and close clients that stay idle too long.
        connection_limit=64,
        channel_timeout=30,
        # Bound headers and bodies before Flask needs to parse a request.
        max_request_header_size=8192,
        max_request_body_size=16 * 1024,
        # Do not let untrusted proxy headers alter request metadata.
        clear_untrusted_proxy_headers=True,
    )


if __name__ == "__main__":
    main()
