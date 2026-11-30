#!/usr/bin/env python3
"""Bounded Ollama automation endpoint; never log prompts, images or embeddings."""

import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import threading
import urllib.error
import urllib.request

PRIMARY = os.environ.get("PRIMARY_MODEL", "qwen3.5:4b")
FALLBACK = os.environ.get("FALLBACK_MODEL", "gpt-oss:20b")
UPSTREAM = os.environ.get("OLLAMA_UPSTREAM", "http://127.0.0.1:11434").rstrip("/")
MAX_BODY = 16 * 1024 * 1024
SLOTS = threading.BoundedSemaphore(2)
GENERATE = {"/api/generate", "/api/chat"}
READ_POST = {"/api/embed", "/api/embeddings", "/api/show"}


class InvalidAnswer(ValueError):
    """An incomplete or malformed answer must not become application data."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Keep application data on the configured inference server."""

    def redirect_request(self, *_args, **_kwargs):
        """Reject redirects so credentials and inference input stay on the configured host."""
        return None


def reject_constant(value):
    """Python accepts NaN by default; the JavaScript application parser does not."""
    raise InvalidAnswer("nonfinite JSON value")


def upstream(path, payload=None, timeout=240):
    """Use a fixed backend and bounded response size, without forwarding headers."""
    request = urllib.request.Request(
        UPSTREAM + path,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=timeout) as response:
        body = response.read(MAX_BODY + 1)
    if len(body) > MAX_BODY:
        raise InvalidAnswer("oversized response")
    value = json.loads(body, parse_constant=reject_constant)
    if not isinstance(value, dict) or value.get("error"):
        raise InvalidAnswer("upstream error")
    return value


def validate_answer(path, request, response):
    """Validate the envelope and strict JSON; each application validates its schema."""
    if response.get("done") is not True or response.get("done_reason") == "length":
        raise InvalidAnswer("incomplete answer")
    message = response.get("message") or {}
    text = message.get("content") if path == "/api/chat" else response.get("response")
    if not isinstance(text, str) or not text.strip():
        raise InvalidAnswer("empty answer")
    if "<think>" in text or "</think>" in text:
        raise InvalidAnswer("reasoning in answer")
    if request.get("format"):
        try:
            json.loads(text, parse_constant=reject_constant)
        except (ValueError, TypeError) as error:
            raise InvalidAnswer("invalid JSON") from error


def has_images(payload):
    """Identify image-bearing inputs before considering a text-only fallback."""
    return bool(payload.get("images")) or any(
        message.get("images") for message in payload.get("messages", [])
    )


def infer(path, payload, send=upstream):
    """Enforce nonthinking Qwen and retry failed text requests once with GPT-OSS."""
    request = copy.deepcopy(payload)
    request["stream"] = (
        False  # Buffer until validated; emit one NDJSON event for streaming clients.
    )
    if request.get("model") not in {PRIMARY, FALLBACK}:
        raise InvalidAnswer("unsupported inference model")
    request["think"] = "low" if request["model"] == FALLBACK else False
    request.setdefault("options", {}).setdefault("num_ctx", 8192)
    try:
        response = send(path, request, timeout=90)
        validate_answer(path, request, response)
    except (OSError, ValueError, urllib.error.URLError) as error:
        if request["model"] == FALLBACK:
            raise
        # GPT-OSS is text-only. Never discard images to fabricate a fallback answer.
        if has_images(request):
            raise InvalidAnswer("vision inference failed; text fallback is unavailable") from error
        request["model"] = FALLBACK
        request["think"] = "low"  # GPT-OSS supports effort levels, not think:false.
        response = send(path, request, timeout=240)
        validate_answer(path, request, response)
        print(
            json.dumps(
                {
                    "event": "ollama_automation_fallback",
                    "model": FALLBACK,
                    "reason": type(error).__name__,
                }
            ),
            flush=True,
        )
    print(
        json.dumps(
            {
                "event": "ollama_automation_complete",
                "model": response.get("model"),
                "path": path,
                "structured": bool(request.get("format")),
                "vision": has_images(request),
            }
        ),
        flush=True,
    )
    return response


class Handler(BaseHTTPRequestHandler):
    """Expose only inference/read APIs; keep model management on the original port."""

    close_connection = True

    def log_message(self, *args):
        pass

    def reply(self, status, value, stream=False):
        """Send one bounded JSON response and close the HTTP connection."""
        data = json.dumps(value).encode() + (b"\n" if stream else b"")
        self.send_response(status)
        self.send_header("Content-Type", "application/x-ndjson" if stream else "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        self.wfile.write(data)

    def do_GET(self):  # pylint: disable=invalid-name
        # BaseHTTPRequestHandler dispatches this exact HTTP method name.
        """Serve only health, version and model inventory endpoints."""
        try:
            if self.path == "/healthz":
                self.reply(200, {"ok": True})
                return
            if self.path not in {"/api/version", "/api/tags"}:
                self.reply(404, {"error": "unsupported endpoint"})
                return
            self.reply(200, upstream(self.path, timeout=10))
        except (OSError, ValueError, urllib.error.URLError):
            self.reply(502, {"error": "inference backend unavailable"})

    def do_POST(self):  # pylint: disable=invalid-name
        # BaseHTTPRequestHandler dispatches this exact HTTP method name.
        """Validate and buffer inference without exposing management endpoints."""
        if self.path not in GENERATE | READ_POST:
            self.reply(404, {"error": "unsupported endpoint"})
            return
        # A context manager would block: overload must return HTTP 503 immediately.
        if not SLOTS.acquire(blocking=False):  # pylint: disable=consider-using-with
            self.reply(503, {"error": "automation capacity busy; retry later"})
            return
        try:
            self.connection.settimeout(30)
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_BODY:
                self.reply(413, {"error": "invalid request size"})
                return
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                self.reply(400, {"error": "expected JSON object"})
                return
            if self.path in GENERATE:
                response = infer(self.path, payload)
            else:
                # Preserve embedding model, dimensions, input and all options exactly.
                response = upstream(self.path, payload)
            self.reply(200, response, self.path in GENERATE and payload.get("stream", True))
        except (OSError, ValueError, TypeError, urllib.error.URLError):
            # Do not expose upstream exception text: it can include input or private data.
            self.reply(502, {"error": "automation inference failed; no valid answer"})
        finally:
            SLOTS.release()


if __name__ == "__main__":
    # Kubernetes Service traffic requires the pod interface; NetworkPolicy scopes access.
    ThreadingHTTPServer(
        ("0.0.0.0", int(os.environ.get("PORT", "11435"))),  # nosec B104
        Handler,  # nosec B104
    ).serve_forever()
