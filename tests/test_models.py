"""Send each provider's real client to a stand-in server, to pin down what goes over the wire."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from lawclerk.models import MODELS, ModelAccessError, ModelError, ask
from lawclerk.support import Findings

ANSWER = {"findings": [{"place": 0, "verdict": "supports", "reason": "Yes.", "passage": ""}]}


@pytest.fixture
def server(monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        status = 200
        reply: dict = {}
        seen: list = []

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            type(self).seen.append((self.path, dict(self.headers), body))
            data = json.dumps(self.reply).encode()
            self.send_response(self.status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    http = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{http.server_port}"
    monkeypatch.setenv("ANTHROPIC_BASE_URL", base)
    monkeypatch.setenv("OPENAI_BASE_URL", base + "/v1")
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", base)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setattr("time.sleep", lambda _: None)  # the clients wait between retries
    yield Handler
    http.shutdown()


def replies(provider: str, text: str) -> dict:
    if provider == "anthropic":
        return {
            "id": "m", "type": "message", "role": "assistant", "model": "x", "stop_reason": "end_turn",
            "stop_sequence": None, "content": [{"type": "text", "text": text}],
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }  # fmt: skip
    if provider == "openai":
        return {
            "id": "r", "object": "response", "created_at": 1, "model": "x", "status": "completed",
            "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
            "output": [{"id": "o", "type": "message", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "text": text, "annotations": []}]}],
        }  # fmt: skip
    return {
        "id": "i", "status": "completed", "model": "x", "created": "2026-01-01T00:00:00Z",
        "updated": "2026-01-01T00:00:00Z",
        "steps": [{"type": "model_output", "content": [{"type": "text", "text": text}]}],
    }  # fmt: skip


@pytest.mark.parametrize("model", MODELS, ids=lambda m: m.id)
def test_every_model_can_answer(server, model):
    server.seen = []
    server.reply = replies(model.provider, json.dumps(ANSWER))
    result = ask(model, "the-key", "system words", "prompt words", Findings)
    assert result.findings[0].verdict == "supports"
    [(path, headers, body)] = server.seen
    sent = json.dumps(body)
    assert body["model"] == model.id and "system words" in sent and "prompt words" in sent and "verdict" in sent
    assert "the-key" in json.dumps(headers) and "the-key" not in path
    if model.provider != "anthropic":
        assert body["store"] is False


@pytest.mark.parametrize("model", [MODELS[0], MODELS[3], MODELS[5]], ids=lambda m: m.provider)
def test_errors_are_sorted_into_fixable_and_passing(server, model):
    server.reply = {"error": {"type": "x", "code": "x", "message": "no"}}
    server.status = 401
    with pytest.raises(ModelAccessError):
        ask(model, "k", "s", "p", Findings)
    for status in (429, 500):
        server.status = status
        with pytest.raises(ModelError) as caught:
            ask(model, "k", "s", "p", Findings)
        assert not isinstance(caught.value, ModelAccessError)
    server.status, server.reply = 200, replies(model.provider, '{"findings": [')
    with pytest.raises(ModelError):
        ask(model, "k", "s", "p", Findings)
