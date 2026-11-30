"""Event photo analysis on the Pi with Ollama: is the seal visibly tampered with?

SMARTSEAL_AI_PROVIDER chooses who looks at the photo:
    ollama  (default)  A local vision model through Ollama (default moondream).
                       Nothing leaves the Pi.
    none               No photo analysis; a summary of the sensor alerts.

What makes it fast:
    - the model stays loaded in memory (keep_alive) and is loaded once when
      the gateway starts (warm_up), so no event waits for a model load;
    - the photo is shrunk to 512 px before sending (the model looks at a
      small image anyway; a full 1280x720 photo only adds work);
    - a short question and a short, fixed-format answer (JSON with a fixed
      list of labels), because on the Pi's CPU every word written costs time.

If Ollama is not running, too slow, or answers nonsense, the event gets the
sensor-only summary, so analysis can never stop the gateway.
"""

import base64
import io
import ipaddress
import json
import os
from urllib.error import HTTPError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .rules import alerts_for

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434/api/generate")
OLLAMA_MODEL = os.getenv("OLLAMA_VISION_MODEL", "moondream")
OLLAMA_TIMEOUT_SECONDS = float(os.getenv("OLLAMA_TIMEOUT_SECONDS", "90"))
# -1 = keep the model in memory for as long as Ollama runs.
OLLAMA_KEEP_ALIVE = os.getenv("OLLAMA_KEEP_ALIVE", "-1")

MAX_IMAGE_SIDE = 512
MAX_ANSWER_TOKENS = 100      # enough for the label and a one-sentence reason
CONTEXT_TOKENS = 2048        # image + short prompt fit easily; smaller = faster
MAX_RESPONSE_BYTES = 1024 * 1024

LABELS = ("INTACT", "POSSIBLE DAMAGE", "DAMAGED", "INCONCLUSIVE")

PROMPT = (
    "This photo shows a security seal on a medical shipment. "
    "Is the seal broken, opened, removed or damaged? "
    "Answer with a label: INTACT (seal looks fine), POSSIBLE DAMAGE, "
    "DAMAGED, or INCONCLUSIVE (seal not visible or photo unclear). "
    "Then give a reason of at most 15 words describing what you see, "
    "and say whether a person is visible."
)

# Ollama forces the answer into this shape, so it can always be read.
ANSWER_FORMAT = {
    "type": "object",
    "properties": {
        "label": {"type": "string", "enum": list(LABELS)},
        "reason": {"type": "string"},
        "person_visible": {"type": "boolean"},
    },
    "required": ["label", "reason", "person_visible"],
}


def analyze_image(filename, packet):
    """Return one line of text for the event's "AI analysis" column."""
    if _provider() == "ollama":
        return _analyze_with_ollama(filename, packet)
    return _fallback_analysis(packet)


def warm_up():
    """Load the model into memory now, so the first event does not wait.

    Called in the background when the gateway starts. Safe to call when
    Ollama is not running (it just reports that).
    """
    if _provider() != "ollama":
        return
    try:
        # A request without a prompt only loads the model.
        _post({"model": OLLAMA_MODEL, "keep_alive": _keep_alive()}, timeout=300)
        print(f"Ollama model '{OLLAMA_MODEL}' loaded and kept in memory.")
    except Exception as error:
        print(
            f"Ollama not ready ({type(error).__name__}); photo analysis will "
            "use sensor summaries until it is. Check: ollama list"
        )


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------

def _provider():
    return os.getenv("SMARTSEAL_AI_PROVIDER", "ollama").lower()


def _keep_alive():
    try:
        return int(OLLAMA_KEEP_ALIVE)       # e.g. -1 or 3600 (seconds)
    except ValueError:
        return OLLAMA_KEEP_ALIVE            # e.g. "24h"


def _analyze_with_ollama(filename, packet):
    try:
        payload = {
            "model": OLLAMA_MODEL,
            "prompt": PROMPT,
            "images": [_small_jpeg_base64(filename)],
            "format": ANSWER_FORMAT,
            "stream": False,
            "keep_alive": _keep_alive(),
            "options": {
                "num_predict": MAX_ANSWER_TOKENS,
                "num_ctx": CONTEXT_TOKENS,
                "temperature": 0,          # same photo -> same answer
            },
        }
        try:
            result = _post(payload, timeout=OLLAMA_TIMEOUT_SECONDS)
        except HTTPError as error:
            if error.code != 400:
                raise
            # Ollama older than 0.5 does not understand the fixed answer
            # format; ask again without it.
            del payload["format"]
            result = _post(payload, timeout=OLLAMA_TIMEOUT_SECONDS)
        return _format_answer(result.get("response", ""), packet)
    except Exception as error:
        # urllib errors can include local URLs or paths; keep those out of
        # the dashboard and print only the error type.
        print(f"Ollama analysis unavailable ({type(error).__name__}).")
        return "AI analysis unavailable; sensor evidence: " + _fallback_analysis(packet)


def _format_answer(text, packet):
    try:
        answer = json.loads(text)
        label = answer["label"]
        if label not in LABELS:
            raise ValueError(label)
        reason = str(answer.get("reason", "")).strip().rstrip(".")
        person = " A person is visible." if answer.get("person_visible") is True else ""
        return f"{label}: {reason}.{person}" if reason else f"{label}.{person}"
    except (ValueError, KeyError, TypeError):
        # An older Ollama may ignore the fixed format; keep its words anyway.
        text = " ".join(str(text).split())
        if not text:
            return "AI analysis unavailable; sensor evidence: " + _fallback_analysis(packet)
        return text[:300]


def _small_jpeg_base64(filename):
    from PIL import Image

    with Image.open(filename) as image:
        image = image.convert("RGB")
        image.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
        buffer = io.BytesIO()
        image.save(buffer, "JPEG", quality=85)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


class _RejectRedirects(HTTPRedirectHandler):
    """Never follow a redirect away from the local Ollama server."""

    def redirect_request(self, request, file_pointer, code, message, headers, new_url):
        return None


def _checked_url():
    """Ollama must be on this machine; photos never leave the Pi."""
    parts = urlsplit(OLLAMA_URL)
    host = (parts.hostname or "").lower()
    local = host == "localhost"
    try:
        local = local or ipaddress.ip_address(host).is_loopback
    except ValueError:
        pass
    if parts.scheme not in {"http", "https"} or not local:
        raise ValueError("OLLAMA_URL must point to this machine (localhost)")
    return urlunsplit(parts)


def _post(payload, timeout):
    request = Request(
        _checked_url(),
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    # Ignore proxy settings so nothing is routed off the Pi.
    opener = build_opener(ProxyHandler({}), _RejectRedirects)
    with opener.open(request, timeout=timeout) as response:
        body = response.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise ValueError("Ollama response too large")
    result = json.loads(body.decode("utf-8"))
    if not isinstance(result, dict):
        raise ValueError("Ollama returned an invalid response")
    return result


def _fallback_analysis(packet):
    """Sensor-only summary used when image analysis is off or fails."""
    return "; ".join(alerts_for(packet)).lower() or "no sensor alerts"
