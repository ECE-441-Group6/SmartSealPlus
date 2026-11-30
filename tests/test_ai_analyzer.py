"""Ollama photo analysis, against a fake Ollama server (no model needed)."""

import base64
import io
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

from PIL import Image

from helpers import reading
from Gateway import ai_analyzer


class FakeOllama(BaseHTTPRequestHandler):
    """Records each request body; answers with the next queued reply."""

    requests = []
    replies = []   # (status, body dict)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeOllama.requests.append(body)
        status, reply = FakeOllama.replies.pop(0) if FakeOllama.replies else (200, {"response": ""})
        data = json.dumps(reply).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def answer(label="INTACT", reason="Seal strap closed", person=False):
    return (200, {"response": json.dumps({"label": label, "reason": reason, "person_visible": person})})


class OllamaAnalysisTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), FakeOllama)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}/api/generate"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        FakeOllama.requests = []
        FakeOllama.replies = []
        self.dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.dir.cleanup)
        self.photo = os.path.join(self.dir.name, "photo.jpg")
        Image.new("RGB", (1280, 720), (40, 60, 80)).save(self.photo, "JPEG")
        self.event = reading(vibration_detected=True, vibration_mv=1900)
        for patcher in (
            patch.dict(os.environ, {"SMARTSEAL_AI_PROVIDER": "ollama"}),
            patch.object(ai_analyzer, "OLLAMA_URL", self.url),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_request_is_small_and_keeps_model_loaded(self):
        FakeOllama.replies = [answer()]
        ai_analyzer.analyze_image(self.photo, self.event)
        [request] = FakeOllama.requests
        self.assertEqual(request["model"], "moondream")
        self.assertEqual(request["keep_alive"], -1)
        self.assertFalse(request["stream"])
        self.assertEqual(request["options"]["num_predict"], ai_analyzer.MAX_ANSWER_TOKENS)
        self.assertEqual(request["format"]["properties"]["label"]["enum"], list(ai_analyzer.LABELS))
        sent = Image.open(io.BytesIO(base64.b64decode(request["images"][0])))
        self.assertLessEqual(max(sent.size), ai_analyzer.MAX_IMAGE_SIDE)

    def test_answer_is_formatted(self):
        FakeOllama.replies = [answer("POSSIBLE DAMAGE", "Strap looks loose.", person=True)]
        self.assertEqual(
            ai_analyzer.analyze_image(self.photo, self.event),
            "POSSIBLE DAMAGE: Strap looks loose. A person is visible.",
        )

    def test_old_ollama_without_format_support(self):
        FakeOllama.replies = [(400, {"error": "invalid format"}), (200, {"response": " The seal looks closed. "})]
        result = ai_analyzer.analyze_image(self.photo, self.event)
        self.assertEqual(result, "The seal looks closed.")
        self.assertIn("format", FakeOllama.requests[0])
        self.assertNotIn("format", FakeOllama.requests[1])

    def test_ollama_down_falls_back_to_sensor_summary(self):
        with patch.object(ai_analyzer, "OLLAMA_URL", "http://127.0.0.1:9/api/generate"):
            result = ai_analyzer.analyze_image(self.photo, self.event)
        self.assertTrue(result.startswith("AI analysis unavailable; sensor evidence:"))
        self.assertIn("vibration detected", result)

    def test_warm_up_only_loads_the_model(self):
        FakeOllama.replies = [(200, {"response": "", "done": True})]
        ai_analyzer.warm_up()
        [request] = FakeOllama.requests
        self.assertEqual(request, {"model": "moondream", "keep_alive": -1})

    def test_refuses_a_non_local_ollama_url(self):
        with patch.object(ai_analyzer, "OLLAMA_URL", "http://example.com/api/generate"):
            result = ai_analyzer.analyze_image(self.photo, self.event)
        self.assertEqual(FakeOllama.requests, [])
        self.assertTrue(result.startswith("AI analysis unavailable"))

    def test_none_provider_sends_nothing(self):
        with patch.dict(os.environ, {"SMARTSEAL_AI_PROVIDER": "none"}):
            result = ai_analyzer.analyze_image(self.photo, self.event)
            ai_analyzer.warm_up()
        self.assertEqual(FakeOllama.requests, [])
        self.assertIn("vibration detected", result)


if __name__ == "__main__":
    unittest.main()
