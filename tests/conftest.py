"""A local stand-in for the Claude API, so tests exercise the real SDK without a key."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


class FakeAPI:
    def __init__(self):
        self.replies: list[tuple[str, str]] = []  # (text, stop_reason), used in order
        self.requests: list[dict] = []
        self.paths: list[str] = []

    def reply(self, *texts, stop="end_turn"):
        self.replies += [(t if isinstance(t, str) else json.dumps(t), stop) for t in texts]

    def pick(self, *paths, role="edit"):
        self.reply({"files": [{"path": p, "role": role, "reason": "test"} for p in paths]})


def _message(model, text, stop):
    return {
        "id": "msg_1", "type": "message", "role": "assistant", "model": model,
        "content": [
            {"type": "thinking", "thinking": "", "signature": "sig"},
            {"type": "text", "text": text},
        ],
        "stop_reason": stop, "stop_sequence": None,
        "usage": {"input_tokens": 1000, "output_tokens": 100},
    }  # fmt: skip


def _events(message):
    """The same message as the server-sent events a streaming request receives."""
    yield {"type": "message_start", "message": message | {"content": [], "stop_reason": None}}
    for i, block in enumerate(message["content"]):
        if block["type"] == "text":
            start, delta = {"text": ""}, {"type": "text_delta", "text": block["text"]}
        else:
            start = {"thinking": "", "signature": ""}
            delta = {"type": "signature_delta", "signature": block["signature"]}
        yield {"type": "content_block_start", "index": i, "content_block": block | start}
        yield {"type": "content_block_delta", "index": i, "delta": delta}
        yield {"type": "content_block_stop", "index": i}
    stop = {"stop_reason": message["stop_reason"], "stop_sequence": None}
    yield {"type": "message_delta", "delta": stop, "usage": message["usage"]}
    yield {"type": "message_stop"}


@pytest.fixture
def api(monkeypatch):
    fake = FakeAPI()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            fake.requests.append(body)
            fake.paths.append(self.path)
            message = _message(body["model"], *fake.replies.pop(0))
            if body.get("stream"):
                kind = "text/event-stream"
                data = "".join(
                    f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in _events(message)
                )
            else:
                kind, data = "application/json", json.dumps(message)
            self.send_response(200)
            self.send_header("content-type", kind)
            self.end_headers()
            self.wfile.write(data.encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    yield fake
    server.shutdown()
