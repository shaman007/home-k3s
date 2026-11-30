"""Exercise real request/response boundaries, fallback and embedding preservation."""

import importlib.util
import json
from functools import partial
from pathlib import Path
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "adapter", ROOT / "tools/ollama/automation_adapter.py"
)
adapter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adapter)


def answer(text='{"summary":"Verified the restore."}', model="qwen3.5:4b"):
    """Build a complete synthetic inference response."""
    return {"model": model, "response": text, "done": True, "done_reason": "stop"}


class AdapterTest(unittest.TestCase):
    """Exercise Adapter behavior."""

    def test_native_schema_and_options_are_preserved_without_thinking(self):
        """Verify native schema and options are preserved without thinking."""
        calls = []
        payload = {
            "model": adapter.PRIMARY,
            "stream": True,
            "think": True,
            "format": {"type": "object"},
            "prompt": "untrusted data",
            "options": {"num_ctx": 32768, "num_predict": 2048},
            "keep_alive": "5m",
        }

        def send(_path, request, **_kwargs):
            calls.append(request)
            return answer()

        adapter.infer("/api/generate", payload, send)
        self.assertFalse(calls[0]["think"])
        self.assertFalse(calls[0]["stream"])
        self.assertEqual(payload["options"], calls[0]["options"])
        self.assertEqual(payload["format"], calls[0]["format"])
        self.assertEqual("5m", calls[0]["keep_alive"])
        self.assertTrue(payload["think"])  # caller data was not mutated

    def test_failures_retry_once_with_text_fallback(self):
        """Verify failures retry once with text fallback."""
        for bad in (
            OSError("offline"),
            answer(""),
            answer("```json\n{}\n```"),
            dict(answer(), done_reason="length"),
            answer("<think>reason</think>"),
            answer('{"value":NaN}'),
        ):
            with self.subTest(bad=bad):
                calls = []

                def send(calls, bad, _path, request, **_kwargs):
                    calls.append(dict(request))
                    if len(calls) == 1:
                        if isinstance(bad, Exception):
                            raise bad
                        return bad
                    return answer(model=adapter.FALLBACK)

                send = partial(send, calls, bad)

                result = adapter.infer(
                    "/api/generate", {"model": adapter.PRIMARY, "format": "json"}, send
                )
                self.assertEqual(adapter.FALLBACK, result["model"])
                self.assertEqual([False, "low"], [c["think"] for c in calls])
                self.assertEqual(2, len(calls))

    def test_failing_fallback_is_not_accepted(self):
        """Verify failing fallback is not accepted."""
        with self.assertRaises(adapter.InvalidAnswer):
            adapter.infer("/api/generate", {"model": adapter.PRIMARY}, lambda *a, **k: answer(""))

    def test_explicit_fallback_selection_does_not_retry_itself(self):
        """Verify explicit fallback selection does not retry itself."""
        calls = []

        def backend(_path, payload, **_kwargs):
            calls.append(payload)
            return answer(model=adapter.FALLBACK)

        adapter.infer("/api/generate", {"model": adapter.FALLBACK}, backend)
        self.assertEqual(1, len(calls))
        self.assertEqual("low", calls[0]["think"])

    def test_images_never_fall_back_to_text_only_model(self):
        """Verify images never fall back to text only model."""
        for path, payload in (
            ("/api/generate", {"images": ["image"]}),
            ("/api/chat", {"messages": [{"images": ["image"]}]}),
        ):
            with self.subTest(path=path):
                calls = []

                def fail(calls, *_args, **_kwargs):
                    calls.append(1)
                    return answer("")

                fail = partial(fail, calls)

                with self.assertRaises(adapter.InvalidAnswer):
                    adapter.infer(path, {"model": adapter.PRIMARY, **payload}, fail)
                self.assertEqual(1, len(calls))

    def test_streaming_sdk_receives_validated_ndjson_and_embeddings_pass_through(self):
        """Verify streaming sdk receives validated ndjson and embeddings pass through."""
        server = ThreadingHTTPServer(("127.0.0.1", 0), adapter.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        embedding = {"model": "nomic-embed-text", "input": ["same text"], "truncate": True}
        calls = []

        def backend(path, payload=None, **_kwargs):
            calls.append((path, payload))
            return {"embeddings": [[0.1, 0.2]]} if path == "/api/embed" else answer()

        try:
            with (
                patch.object(adapter, "upstream", backend),
                patch.object(adapter, "infer", wraps=lambda p, d: adapter_infer(p, d, backend)),
            ):
                for path, payload in (
                    ("/api/generate", {"model": adapter.PRIMARY, "stream": True, "format": "json"}),
                    ("/api/embed", embedding),
                ):
                    request = urllib.request.Request(base + path, data=json.dumps(payload).encode())
                    # Fixture URL is constructed only from 127.0.0.1 and an owned local port.
                    with urllib.request.urlopen(request) as response:  # nosec B310
                        body = response.read()
                        json.loads(body)
                        if path == "/api/generate":
                            self.assertTrue(body.endswith(b"\n"))
                            self.assertEqual(
                                "application/x-ndjson", response.headers["Content-Type"]
                            )
                self.assertEqual(("/api/embed", embedding), calls[-1])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


adapter_infer = adapter.infer

if __name__ == "__main__":
    unittest.main()
