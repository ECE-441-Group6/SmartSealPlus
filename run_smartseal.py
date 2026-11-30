#!/usr/bin/env python3
"""Run SmartSeal+: the dashboard always, the gateway when a session is started.

    python3 run_smartseal.py

- The dashboard (port 5000) starts straight away and is kept running.
- A gateway session starts and stops with:
    * the push button on GPIO 2 (physical pin 3, other side to ground), or
    * the Start session / Stop session buttons on the dashboard.
  Stopping a session archives it (Gateway/archives/) before the gateway exits.
- Ctrl+C (or stopping the boot service) stops the session cleanly, then the
  dashboard.

Settings (environment variables):
    SMARTSEAL_BUTTON_GPIO   BCM pin of the start/stop button (default 2);
                            "none" turns the button off.
"""

import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from Gateway import database  # noqa: E402

DASHBOARD_COMMAND = [sys.executable, "Dashboard/dashboard.py"]
GATEWAY_COMMAND = [sys.executable, "-m", "Gateway.gateway_main"]

BUTTON_GPIO = os.getenv("SMARTSEAL_BUTTON_GPIO", "2")
BUTTON_DEBOUNCE_SECONDS = 0.05
MIN_SECONDS_BETWEEN_PRESSES = 2.0     # ignores accidental double presses
POLL_INTERVAL_SECONDS = 0.25
GATEWAY_STOP_TIMEOUT_SECONDS = 45     # time allowed to archive the session
DASHBOARD_RESTART_SECONDS = 5


def _start(command):
    options = {"cwd": ROOT}
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options["start_new_session"] = True
    return subprocess.Popen(command, **options)


def _stop(process, timeout):
    """Ask a child to stop cleanly; force it only if it does not."""
    if process is None or process.poll() is not None:
        return
    try:
        process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM)
    except (OSError, ValueError):
        pass
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


class Supervisor:
    def __init__(self, dashboard_command=DASHBOARD_COMMAND, gateway_command=GATEWAY_COMMAND):
        self.dashboard_command = dashboard_command
        self.gateway_command = gateway_command
        self.dashboard = None
        self.gateway = None
        self._dashboard_retry_at = 0.0
        self._button_pressed = threading.Event()
        self._last_press = -MIN_SECONDS_BETWEEN_PRESSES
        self.stop_requested = threading.Event()

    # -- gateway session --------------------------------------------------

    def gateway_running(self):
        return self.gateway is not None and self.gateway.poll() is None

    def start_session(self):
        if self.gateway_running():
            return
        print("Starting gateway session.", flush=True)
        self.gateway = _start(self.gateway_command)
        database.set_gateway_running(True)

    def stop_session(self):
        if not self.gateway_running():
            return
        print("Stopping gateway session (archiving)...", flush=True)
        _stop(self.gateway, GATEWAY_STOP_TIMEOUT_SECONDS)
        self.gateway = None
        database.set_gateway_running(False)
        print("Gateway session archived. Waiting for Start session.", flush=True)

    def toggle_session(self):
        if self.gateway_running():
            self.stop_session()
        else:
            self.start_session()

    # -- one pass of the main loop ----------------------------------------

    def poll(self):
        now = time.monotonic()

        # Keep the dashboard up.
        if self.dashboard is None or self.dashboard.poll() is not None:
            if self.dashboard is not None:
                print(f"Dashboard stopped (exit code {self.dashboard.poll()}); "
                      f"restarting in {DASHBOARD_RESTART_SECONDS} s.", flush=True)
                self.dashboard = None
                self._dashboard_retry_at = now + DASHBOARD_RESTART_SECONDS
            if now >= self._dashboard_retry_at:
                print("Starting dashboard.", flush=True)
                self.dashboard = _start(self.dashboard_command)

        # Notice a gateway that stopped on its own (e.g. missing keys.json).
        if self.gateway is not None and self.gateway.poll() is not None:
            code = self.gateway.returncode
            self.gateway = None
            message = None
            if code != 0:
                message = (database.get_gateway_status().get("message")
                           or f"The gateway stopped unexpectedly (exit code {code}).")
            database.set_gateway_running(False, message)
            print(f"Gateway stopped (exit code {code}).", flush=True)

        # Start/Stop from the dashboard.
        request = database.take_gateway_request()
        if request == "start":
            self.start_session()
        elif request == "stop":
            self.stop_session()

        # Start/Stop from the push button.
        if self._button_pressed.is_set():
            self._button_pressed.clear()
            self.toggle_session()

    def press_button(self):
        """Called from the button's thread; acted on by poll()."""
        now = time.monotonic()
        if now - self._last_press < MIN_SECONDS_BETWEEN_PRESSES:
            return
        self._last_press = now
        print("Button pressed.", flush=True)
        self._button_pressed.set()

    def shutdown(self):
        self.stop_session()
        _stop(self.dashboard, 10)
        self.dashboard = None

    def run(self):
        database.init_database()
        database.reset_gateway_control()
        button = _open_button(self.press_button)
        try:
            while not self.stop_requested.is_set():
                self.poll()
                self.stop_requested.wait(POLL_INTERVAL_SECONDS)
        finally:
            print("Shutting down SmartSeal+...", flush=True)
            self.shutdown()
            if button is not None:
                button.close()
            print("SmartSeal+ stopped.", flush=True)


def _open_button(on_press):
    """The GPIO start/stop button, or None where there is none."""
    if BUTTON_GPIO.lower() in ("", "none", "off") or os.name != "posix":
        return None
    try:
        from gpiozero import Button   # Raspberry Pi only (lgpio on a Pi 5)

        button = Button(int(BUTTON_GPIO), pull_up=True, bounce_time=BUTTON_DEBOUNCE_SECONDS)
    except Exception as error:      # not a Pi, pin busy (I2C on?), no gpiozero
        print(f"Start/stop button unavailable ({error}); use the dashboard.", flush=True)
        return None
    button.when_pressed = on_press
    print(f"Start/stop button ready on GPIO {BUTTON_GPIO}.", flush=True)
    return button


def main():
    supervisor = Supervisor()

    def request_stop(_signum, _frame):
        supervisor.stop_requested.set()

    signal.signal(signal.SIGINT, request_stop)
    for name in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), request_stop)

    print("SmartSeal+ running: dashboard on port "
          f"{os.getenv('SMARTSEAL_DASHBOARD_PORT', '5000')}. "
          "Start a session with the button or from the dashboard. Ctrl+C to quit.", flush=True)
    supervisor.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
