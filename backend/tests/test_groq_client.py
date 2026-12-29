"""The real langchain-groq client talking to a fake Groq server on this computer."""

import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from langchain_core.messages import HumanMessage
from pydantic import SecretStr

from app import chat
from app.chat import CUT_SHORT, ChatError, create_groq_model, stream_text

KEY = "gsk_test_secret"


def event(text=None, finish=None, **delta):
    if text is not None:
        delta["content"] = text
    choice = {"index": 0, "delta": delta, "finish_reason": finish}
    data = {"id": "1", "object": "chat.completion.chunk", "created": 0, "model": "m"}
    return f"data: {json.dumps({**data, 'choices': [choice]})}\n\n".encode()


@pytest.fixture
def groq_server():
    """`replies` holds functions that each answer one request."""
    replies, requests, disconnected = [], [], threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, dict(self.headers), body))
            try:
                replies.pop(0)(self)
            except OSError:
                disconnected.set()

        def stream(self, *events):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for item in events:
                self.wfile.write(item)
                self.wfile.flush()

        def fail(self, status, code="x", **headers):
            body = json.dumps({"error": {"message": f"bad {KEY}", "code": code}}).encode()
            self.send_response(status)
            for name, value in {**headers, "content-length": len(body)}.items():
                self.send_header(name.replace("_", "-"), str(value))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    server.replies, server.requests, server.disconnected = replies, requests, disconnected
    server.url = f"http://127.0.0.1:{server.server_port}"
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def model(settings, groq_server):
    settings = settings.model_copy(
        update={"groq_api_key": SecretStr(KEY), "groq_timeout_seconds": 0.5}
    )
    return create_groq_model(settings, 123, base_url=groq_server.url)


def read(model):
    async def run():
        return [text async for text in stream_text(model, [HumanMessage("hi")])]

    return asyncio.run(run())


def test_stream_and_request(model, groq_server):
    groq_server.replies.append(
        lambda h: h.stream(
            event(reasoning="hidden thoughts"), event("Hel"), event("lo"), event(finish="stop"),
            b"data: [DONE]\n\n",
        )
    )
    assert read(model) == ["Hel", "lo"]  # reasoning is never shown
    path, headers, body = groq_server.requests[0]
    assert path == "/openai/v1/chat/completions"
    assert headers["Authorization"] == f"Bearer {KEY}"
    assert body["model"] == "openai/gpt-oss-120b"
    assert (body["max_tokens"], body["reasoning_effort"], body["stream"]) == (123, "low", True)


def test_cut_short_answer_says_so(model, groq_server):
    groq_server.replies.append(
        lambda h: h.stream(event("Half"), event(finish="length"), b"data: [DONE]\n\n")
    )
    assert read(model) == ["Half", CUT_SHORT]


def test_retry_after_is_followed_once(model, groq_server):
    """Also proves the groq package is not adding retries of its own."""
    groq_server.replies += [
        lambda h: h.fail(429, retry_after="0.3"),
        lambda h: h.stream(event("ok"), b"data: [DONE]\n\n"),
    ]
    started = time.monotonic()
    assert read(model) == ["ok"]
    assert 0.3 <= time.monotonic() - started < 5
    assert len(groq_server.requests) == 2


def test_long_wait_makes_one_request(model, groq_server):
    groq_server.replies.append(lambda h: h.fail(429, retry_after="3600"))
    with pytest.raises(ChatError, match="usage limit"):
        read(model)
    assert len(groq_server.requests) == 1


@pytest.mark.parametrize(
    ("status", "code", "message"),
    [
        (401, "invalid_api_key", "Groq rejected the API key"),
        (404, "model_not_found", "The Groq model openai/gpt-oss-120b is not available"),
        (400, "model_decommissioned", "The Groq model openai/gpt-oss-120b is not available"),
    ],
)
def test_real_error_responses(model, groq_server, status, code, message):
    groq_server.replies.append(lambda h: h.fail(status, code))
    with pytest.raises(ChatError) as caught:
        read(model)
    assert str(caught.value).startswith(message)
    assert KEY not in str(caught.value)
    assert len(groq_server.requests) == 1


def test_mid_stream_error(model, groq_server):
    """Tokens were already sent, so it must not start again."""
    error = b'data: {"error": {"message": "server problem"}}\n\n'
    groq_server.replies.append(lambda h: h.stream(event("Half"), error))
    seen = []

    async def run():
        async for text in stream_text(model, [HumanMessage("hi")]):
            seen.append(text)

    with pytest.raises(ChatError, match="The answer was interrupted. Try again"):
        asyncio.run(run())
    assert seen == ["Half"] and len(groq_server.requests) == 1


def test_real_timeout(model, groq_server, monkeypatch):
    monkeypatch.setattr(chat, "MAX_RETRIES", 0)
    groq_server.replies.append(lambda h: time.sleep(1))
    with pytest.raises(ChatError, match="Groq took too long"):
        read(model)


def test_timeout_after_the_stream_opens(model, groq_server, monkeypatch):
    monkeypatch.setattr(chat, "MAX_RETRIES", 0)
    groq_server.replies.append(lambda h: (h.stream(event(reasoning="hm")), time.sleep(1)))
    with pytest.raises(ChatError, match="Groq took too long"):
        read(model)


def test_stopping_early_closes_the_connection(model, groq_server):
    def endless(handler):
        handler.stream(event("a"))
        for _ in range(200):
            handler.wfile.write(event("a"))
            handler.wfile.flush()
            time.sleep(0.02)

    groq_server.replies.append(endless)

    async def run():
        events = stream_text(model, [HumanMessage("hi")])
        await anext(events)
        await events.aclose()

    asyncio.run(run())
    assert groq_server.disconnected.wait(3)


def test_environment_cannot_redirect_requests(settings, monkeypatch):
    monkeypatch.setenv("GROQ_API_BASE", "https://evil.example")
    monkeypatch.setenv("GROQ_BASE_URL", "https://evil.example")
    model = create_groq_model(settings.model_copy(update={"groq_api_key": SecretStr(KEY)}), 1)
    assert str(model.async_client._client.base_url).startswith("https://api.groq.com")
    assert KEY not in repr(model)
