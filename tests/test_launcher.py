"""run_smartseal.py: dashboard always on, gateway started and stopped on request."""

import importlib.util
from pathlib import Path
import sys
import time
import unittest

from helpers import TempDatabase
from Gateway import database

LAUNCHER = Path(__file__).resolve().parents[1] / "run_smartseal.py"
SLEEPER = [sys.executable, "-c", "import time; time.sleep(60)"]     # stands in for a program
FAILS = [sys.executable, "-c", "raise SystemExit(1)"]               # a gateway that cannot start


def load_launcher():
    spec = importlib.util.spec_from_file_location("run_smartseal", LAUNCHER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        self.db = TempDatabase()
        database.reset_gateway_control()
        self.launcher = load_launcher()
        self.supervisor = self.launcher.Supervisor(SLEEPER, SLEEPER)

    def tearDown(self):
        self.supervisor.shutdown()
        self.db.close()

    def test_dashboard_starts_but_gateway_waits(self):
        self.supervisor.poll()
        self.assertIsNotNone(self.supervisor.dashboard)
        self.assertFalse(self.supervisor.gateway_running())
        self.assertFalse(database.get_gateway_status()["running"])

    def test_dashboard_start_and_stop_requests(self):
        self.supervisor.poll()
        database.request_gateway("start")
        self.supervisor.poll()
        self.assertTrue(self.supervisor.gateway_running())
        self.assertTrue(database.get_gateway_status()["running"])

        database.request_gateway("stop")
        self.supervisor.poll()
        self.assertFalse(self.supervisor.gateway_running())
        status = database.get_gateway_status()
        self.assertFalse(status["running"])
        self.assertIsNotNone(status["stopped_at"])
        self.assertIsNone(database.take_gateway_request())   # request was used up

    def test_button_toggles_session(self):
        self.supervisor.poll()
        self.supervisor.press_button()
        self.supervisor.poll()
        self.assertTrue(self.supervisor.gateway_running())
        self.supervisor.press_button()          # within 2 s: ignored
        self.supervisor.poll()
        self.assertTrue(self.supervisor.gateway_running())
        self.supervisor._last_press -= 10       # as if 10 s had passed
        self.supervisor.press_button()
        self.supervisor.poll()
        self.assertFalse(self.supervisor.gateway_running())

    def test_gateway_that_fails_returns_to_no_session_with_message(self):
        self.supervisor.gateway_command = FAILS
        self.supervisor.start_session()
        deadline = time.monotonic() + 10
        while self.supervisor.gateway is not None and time.monotonic() < deadline:
            self.supervisor.poll()
            time.sleep(0.1)
        status = database.get_gateway_status()
        self.assertFalse(status["running"])
        self.assertIn("exit code 1", status["message"])


if __name__ == "__main__":
    unittest.main()
