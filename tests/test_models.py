"""Send each provider's real client to a stand-in server, to pin down what goes over the wire."""

import io
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from lawclerk.models import MODELS, ModelAccessError, ModelError, ask
from lawclerk.models import test_key as check_key
from lawclerk.research import Answer, Notes, Plan
from lawclerk.support import Findings

ANSWER = {
    "findings": [
        {
            "place": 0,
            "use": "relied_on",
            "verdict": "supports",
            "reason": "Yes.",
            "parenthetical": "none",
            "unsupported_part": "",
            "parenthetical_reason": "",
            "better_signal": "keep",
            "signal_reason": "",
            "passage": "",
            "passage_speaker": "this_court",
        }
    ]
}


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

        def do_GET(self):
            self.headers["content-length"] = "2"
            self.rfile = io.BytesIO(b"{}")
            self.do_POST()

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
def test_every_provider_takes_the_shapes_for_legal_questions(server, model):
    for shape, answer in [
        (Plan, {"searches": [], "citations": ["517 U.S. 370"], "read": [1]}),
        (Notes, {"useful": True, "court": "", "notes": "x", "passages": [{"text": "x", "speaker": "this_court"}]}),
        (Answer, {"short_answer": "x", "points": [{"text": "x", "support": ["1.1"]}], "caution": ""}),
    ]:
        server.reply = replies(model.provider, json.dumps(answer))
        assert ask(model, "k", "s", "p", shape).model_dump() == answer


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


def google_refusal(code, status, reason, message):
    info = {"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": reason}
    return code, {"error": {"code": code, "status": status, "message": message, "details": [info]}}


# The first two are what Google sent back for made-up keys on 2027-01-01.
@pytest.mark.parametrize(
    "refusal, says",
    [
        (google_refusal(400, "INVALID_ARGUMENT", "API_KEY_INVALID", "API key not valid."), "did not recognize"),
        (
            google_refusal(401, "UNAUTHENTICATED", "ACCESS_TOKEN_TYPE_UNSUPPORTED", "API key not valid."),
            "did not recognize",
        ),
        (google_refusal(403, "PERMISSION_DENIED", "SERVICE_DISABLED", "The API is disabled."), "API is disabled"),
    ],
)
def test_google_refusals_give_googles_reason(server, refusal, says):
    server.status, server.reply = refusal
    for attempt in (
        lambda: ask(MODELS[5], "the-key", "s", "p", Findings),
        lambda: check_key("google", "the-key"),
    ):
        with pytest.raises(ModelAccessError) as caught:
            attempt()
        assert says in str(caught.value) and refusal[1]["error"]["details"][0]["reason"] in str(caught.value)


@pytest.mark.parametrize("model", [MODELS[0], MODELS[3], MODELS[5]], ids=lambda m: m.provider)
def test_key_test_and_hidden_key(server, model):
    server.seen = []
    server.reply = {"data": [], "models": [], "has_more": False, "object": "list"}
    check_key(model.provider, "the-key")
    [(path, headers, _)] = server.seen
    assert "/models" in path and "the-key" not in path and "the-key" in json.dumps(headers)
    server.status = 401
    server.reply = {"error": {"type": "x", "code": "x", "message": "Wrong key: the-key, sk-ab***yz or AIzaOther."}}
    for attempt in (
        lambda: ask(model, "the-key", "s", "p", Findings),
        lambda: check_key(model.provider, "the-key"),
    ):
        with pytest.raises(ModelAccessError) as caught:
            attempt()
        text = str(caught.value)
        assert "Wrong key: [key]" in text
        assert not any(part in text for part in ("the-key", "sk-ab", "yz", "AIza"))
    server.status = 500
    with pytest.raises(ModelError) as caught:
        check_key(model.provider, "the-key")
    assert not isinstance(caught.value, ModelAccessError)


@pytest.mark.parametrize("provider", ["anthropic", "openai", "google"])
def test_unreachable_provider_is_not_called_a_bad_key(monkeypatch, provider):
    for name in ("ANTHROPIC_BASE_URL", "OPENAI_BASE_URL", "GOOGLE_GEMINI_BASE_URL"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    with pytest.raises(ModelError, match="could not be reached") as caught:
        check_key(provider, "the-key")
    assert not isinstance(caught.value, ModelAccessError)


def test_google_cloud_settings_do_not_redirect_gemini(server, monkeypatch):
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "true")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "some-project")
    server.seen, server.reply = [], replies("google", json.dumps(ANSWER))
    ask(MODELS[5], "the-key", "s", "p", Findings)
    [(_, headers, _)] = server.seen
    assert "the-key" in json.dumps(headers)
