"""Routes, tested in process or against a real local server."""

import asyncio
import json
import logging
import socket
import threading
import time
from contextlib import contextmanager
from functools import partial

import httpx
import pytest
import uvicorn
from langchain_core.language_models import GenericFakeChatModel
from langchain_core.messages import AIMessageChunk
from langchain_core.outputs import ChatGenerationChunk
from pydantic import SecretStr
from starlette.testclient import TestClient
from test_vector_store import REF, CountingEmbeddings, files, names

from app import main
from app.chat import ChatError, ChatService
from app.ingestion import URL_HELP, IngestionError, clone_repo
from app.vector_store import DatabaseInUse, VectorStore, index_repository

URL = {"repo_url": REF.url}
QUESTION = {"repo_id": REF.repo_id, "session_id": "s1", "message": "What is x0?"}


class SlowEmbeddings(CountingEmbeddings):
    delay: float = 0

    def embed_documents(self, texts):
        time.sleep(self.delay)
        return super().embed_documents(texts)


class ScriptedModel(GenericFakeChatModel):
    """Sends each part in turn; a number is a pause, an exception is raised."""

    script: list = []
    closed: list = []

    async def _astream(self, messages, *args, **kwargs):
        try:
            for part in self.script:
                if isinstance(part, Exception):
                    raise part
                if isinstance(part, (int, float)):
                    await asyncio.sleep(part)
                else:
                    yield ChatGenerationChunk(message=AIMessageChunk(part))
        except (asyncio.CancelledError, GeneratorExit):
            self.closed.append(True)
            raise


@pytest.fixture
def parts(git_repo, settings, monkeypatch, tmp_path):
    """A store, a scripted model and the app, cloning a local repo."""
    git_repo.commit(files(6))
    settings = settings.model_copy(update={"embedding_batch_size": 1})

    def clone(url, folder, settings, cancel=None):
        assert url == REF.url or url.startswith("https://github.com/")
        return clone_repo(git_repo.url, folder, settings, cancel, allowed_protocol="file")

    monkeypatch.setattr(main, "index_repository", partial(index_repository, clone=clone))

    class Parts:
        pass

    p = Parts()
    p.settings, p.clone, p.repo = settings, clone, git_repo
    p.embeddings = SlowEmbeddings(embedded=[])
    p.store = VectorStore(settings, p.embeddings, count_tokens=lambda text: len(text.split()))
    p.model = ScriptedModel(messages=iter([]), script=["It ", "is 0."], closed=[])
    p.chat = ChatService(settings, p.store, create_model=lambda n: p.model)
    p.frontend = tmp_path / "dist"
    p.app = main.create_app(
        settings, p.store, p.chat, extra_hosts=("testserver",), frontend_dir=p.frontend
    )
    p.index = lambda: index_repository(REF, p.store, clone=clone)
    return p


@pytest.fixture
def client(parts):
    with TestClient(parts.app) as client:
        yield client


def failed(message, can_retry=True, wait=0):
    return "error", {"message": message, "can_retry": can_retry, "wait_seconds": wait}


def events_of(text):
    found = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.split("\n") if not line.startswith(":"))
        if lines:
            found.append((lines["event"], json.loads(lines["data"])))
    return found


# --- Before a stream starts ---


def test_rejects_bad_host(client):
    for host in ("evil.com", "127.0.0.1.evil.com", "localhost.evil.com", "192.168.1.5:8000", ""):
        response = client.post("/chatbot", json=URL, headers={"Host": host})
        assert response.status_code == 400, host
    for host in ("localhost:8000", "127.0.0.1:8000", "localhost:5173"):
        assert client.post("/get", json={}, headers={"Host": host}).status_code == 422


@pytest.mark.parametrize("path", ["/chatbot", "/get"])
@pytest.mark.parametrize("kind", ["text/plain", "application/x-www-form-urlencoded", None])
def test_rejects_non_json(client, parts, path, kind):
    """These are the types another website can send without permission."""
    body = json.dumps(URL if path == "/chatbot" else QUESTION).encode()
    response = client.post(path, content=body, headers={"Content-Type": kind} if kind else {})
    assert response.status_code == 422
    assert parts.embeddings.embedded == []


def test_no_cors_permission(client):
    headers = {"Origin": "https://evil.com", "Access-Control-Request-Method": "POST"}
    response = client.options("/get", headers=headers)
    assert response.status_code == 405
    assert not [h for h in response.headers if h.startswith("access-control")]


@pytest.mark.parametrize("url", ["file:///C:/x", "C:\\x", "../x", "https://gitlab.com/a/b", ""])
def test_route_rejects_local_path(client, url):
    response = client.post("/chatbot", json={"repo_url": url})
    assert (response.status_code, response.json()) == (422, {"detail": URL_HELP})


def test_422_does_not_echo_input(client, caplog):
    caplog.set_level(logging.DEBUG)
    secret = "https://me:ghp_secret@github.com/a/b"
    bodies = [{"repo_url": secret}, {"repo_url": [secret]}, {"other": secret}, secret]
    for body in bodies:
        response = client.post("/chatbot", json=body)
        assert response.status_code == 422 and "ghp_secret" not in response.text
    response = client.post(
        "/chatbot", content=b'{"repo_url": "ghp_secret', headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 422 and "ghp_secret" not in response.text
    assert "ghp_secret" not in caplog.text


@pytest.mark.parametrize("message", ["", "  \n "])
def test_empty_message(client, message):
    response = client.post("/get", json={**QUESTION, "message": message})
    assert (response.status_code, response.json()) == (422, {"detail": "Enter a question"})


def test_long_message(client, parts):
    parts.index()
    response = client.post("/get", json={**QUESTION, "message": "x" * 4_001})
    assert response.status_code == 422
    assert response.json() == {"detail": "Messages can be at most 4,000 characters"}
    assert client.post("/get", json={**QUESTION, "message": "x" * 4_000}).status_code == 200


def test_unknown_repo(client):
    response = client.post("/get", json=QUESTION)
    assert (response.status_code, response.json()) == (404, {"detail": main.NOT_INDEXED})


# --- Streams ---


def test_ingest_event_order(client):
    response = client.post("/chatbot", json=URL)
    assert response.headers["content-type"].startswith("text/event-stream")
    events = events_of(response.text)
    assert {name for name, _ in events[:-1]} == {"progress"}
    assert set(events[0][1]) == {"stage", "message", "current", "total"}
    stages = list(dict.fromkeys(data["stage"] for _, data in events[:-1]))
    assert stages == ["clone", "split", "embed"]
    assert events[-1] == ("done", {"repo_id": REF.repo_id, "files": 6, "chunks": 6, "skipped": 0})


def test_ingest_then_chat_event_order(client):
    client.post("/chatbot", json=URL)
    events = events_of(client.post("/get", json=QUESTION).text)
    assert [name for name, _ in events] == ["token", "token", "sources", "done"]
    assert "".join(data["text"] for name, data in events if name == "token") == "It is 0."
    assert set(events[2][1][0]) == {"path", "start_line", "end_line"}


def test_follow_up_memory_over_http(client, parts):
    parts.index()
    client.post("/get", json=QUESTION)
    client.post("/get", json={**QUESTION, "message": "And why?"})
    client.post("/get", json={**QUESTION, "session_id": "s2"})
    history = parts.chat.memory
    assert [e.question for e in history.get("s1", REF.repo_id)] == ["What is x0?", "And why?"]
    assert len(history.get("s2", REF.repo_id)) == 1


def test_ingest_failure_is_an_error_event(client, monkeypatch):
    def fail(*args):
        raise IngestionError("Repository not found, or it is private", can_retry=False)

    monkeypatch.setattr(main, "index_repository", fail)
    response = client.post("/chatbot", json=URL)
    assert response.status_code == 200
    assert events_of(response.text) == [
        failed("Repository not found, or it is private", can_retry=False)
    ]
    # The repo was released, so trying again is possible.
    assert events_of(client.post("/chatbot", json=URL).text) != [failed(main.ALREADY_RUNNING)]


def test_mid_stream_error_event(client, parts):
    parts.index()
    parts.model.script = ["Half", RuntimeError("secret detail")]
    events = events_of(client.post("/get", json=QUESTION).text)
    assert events == [
        ("token", {"text": "Half"}),
        failed("The answer was interrupted. Try again"),
    ]
    assert parts.chat.memory.get("s1", REF.repo_id) == []


def test_key_never_in_errors_or_logs(parts, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    key = "gsk_very_secret"
    parts.index()
    settings = parts.settings.model_copy(update={"groq_api_key": SecretStr(key)})
    chat = ChatService(settings, parts.store, lambda n: parts.model)

    def explode(*args):
        raise RuntimeError(f"failed with {key}")

    app = main.create_app(settings, parts.store, chat, extra_hosts=("testserver",))
    with TestClient(app) as client:
        monkeypatch.setattr(main, "index_repository", explode)
        replies = [client.post("/chatbot", json=URL).text]
        monkeypatch.setattr(parts.store, "retrieve", explode)
        replies.append(client.post("/get", json=QUESTION).text)
        assert [events_of(r) for r in replies] == [[failed(main.UNEXPECTED)]] * 2
    assert "Unexpected RuntimeError at" in caplog.text
    assert key not in caplog.text + "".join(replies)


def test_missing_key_over_http(parts):
    parts.index()
    chat = ChatService(parts.settings, parts.store)
    with TestClient(main.create_app(parts.settings, parts.store, chat, ("testserver",))) as client:
        ((name, data),) = events_of(client.post("/get", json=QUESTION).text)
    assert name == "error" and data["message"].startswith("GROQ_API_KEY is not set")
    assert data["can_retry"] is False


def test_wait_time_reaches_the_browser(client, parts, monkeypatch):
    parts.index()

    async def limited(*args):
        raise ChatError("Groq's usage limit was reached. Try again after 21:40", wait=90.2)
        yield

    monkeypatch.setattr(parts.chat, "answer", limited)
    events = events_of(client.post("/get", json=QUESTION).text)
    assert events == [failed("Groq's usage limit was reached. Try again after 21:40", wait=91)]


# --- Home page ---


@pytest.fixture
def built(parts):
    (parts.frontend / "assets").mkdir(parents=True)
    (parts.frontend / "index.html").write_text("<p>app</p>")
    (parts.frontend / "assets" / "index-1.js").write_text("let a = 1")
    (parts.frontend / "private.txt").write_text("private")


def test_home_without_build(client):
    response = client.get("/")
    assert (response.status_code, response.text) == (503, main.FRONTEND_MISSING)


def test_home_serves_the_build(built, client):
    response = client.get("/")
    assert (response.status_code, response.text) == (200, "<p>app</p>")
    assert response.headers["content-type"].startswith("text/html")
    script = client.get("/assets/index-1.js")
    assert (script.status_code, script.text) == (200, "let a = 1")
    assert script.headers["content-type"].startswith("text/javascript")


def test_page_blocks_foreign_content_and_framing(built, client):
    policy = client.get("/").headers["content-security-policy"]
    rules = dict(rule.split(" ", 1) for rule in policy.split("; "))
    assert rules["default-src"] == rules["frame-ancestors"] == "'none'"
    assert rules["script-src"] == rules["connect-src"] == "'self'"
    assert "unsafe" not in policy and "http" not in policy


@pytest.mark.parametrize(
    "path",
    ["../private.txt", "..%2fprivate.txt", "..%5cprivate.txt", "%2e%2e/private.txt", "", "missing.js"],
)
def test_only_built_files_are_served(built, client, path):
    response = client.get(f"/assets/{path}")
    assert response.status_code == 404 and "private" not in response.text


def test_built_files_need_a_local_host(built, client):
    response = client.get("/assets/index-1.js", headers={"host": "evil.example"})
    assert response.status_code == 400


def test_api_pages_are_off(client):
    assert [client.get(p).status_code for p in ("/docs", "/redoc", "/openapi.json")] == [404] * 3


# --- A real server: timing, disconnects and restarts ---


@contextmanager
def running(app):
    with socket.create_server(("127.0.0.1", 0)) as sock:
        config = uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=5)
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        wait_for(lambda: server.started)
        try:
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            thread.join(15)
            assert not thread.is_alive()


def wait_for(condition, seconds=10):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)


def read_until(lines, text):
    for line in lines:
        if text in line:
            return
    raise AssertionError(f"stream ended before {text!r}")


def test_answers_other_requests_during_ingest(parts):
    parts.embeddings.delay = 0.3  # six batches: about two seconds
    with running(parts.app) as url, httpx.stream("POST", f"{url}/chatbot", json=URL) as stream:
        lines = stream.iter_lines()
        read_until(lines, "embed")
        started = time.monotonic()
        other = httpx.post(f"{url}/get", json=QUESTION)
        assert other.status_code == 404
        assert time.monotonic() - started < 0.3 * 4
        assert parts.store.find_index(REF.repo_id) is None  # ingestion was still running
        read_until(lines, "event: done")


def test_concurrent_ingest_rejected(parts):
    parts.embeddings.delay = 0.2
    with running(parts.app) as url, httpx.stream("POST", f"{url}/chatbot", json=URL) as stream:
        lines = stream.iter_lines()
        read_until(lines, "embed")
        same = {"repo_url": "https://github.com/DEMO/shop.git"}  # another spelling
        second = events_of(httpx.post(f"{url}/chatbot", json=same).text)
        assert second == [failed(main.ALREADY_RUNNING)]
        read_until(lines, "event: done")  # the first one is not disturbed
        again = events_of(httpx.post(f"{url}/chatbot", json=URL).text)
        assert again[-1][0] == "done"


def test_ingest_disconnect(parts, settings):
    parts.embeddings.delay = 0.2
    with running(parts.app) as url:
        with httpx.stream("POST", f"{url}/chatbot", json=URL) as stream:
            read_until(stream.iter_lines(), "embed")
        jobs = parts.app.state.jobs
        wait_for(lambda: not jobs._running)
        assert 1 <= len(parts.embeddings.embedded) < 6  # stopped early
        assert parts.store.find_index(REF.repo_id) is None
        assert len(names(parts.store)) == 1  # left behind, marked incomplete
        assert list(settings.repo_dir.iterdir()) == []
        parts.embeddings.delay = 0
        assert events_of(httpx.post(f"{url}/chatbot", json=URL).text)[-1][0] == "done"


def test_chat_disconnect(parts):
    parts.index()
    parts.model.script = ["a", 0.05] * 200
    with running(parts.app) as url:
        with httpx.stream("POST", f"{url}/get", json=QUESTION) as stream:
            read_until(stream.iter_lines(), "event: token")
        wait_for(lambda: parts.model.closed, seconds=3)
    assert parts.chat.memory.get("s1", REF.repo_id) == []


def test_chat_disconnect_while_waiting_for_groq(parts):
    """No data is moving here, so the server must notice by itself."""
    parts.index()
    parts.model.script = [30]
    with running(parts.app) as url:
        with pytest.raises(httpx.ReadTimeout):
            httpx.post(f"{url}/get", json=QUESTION, timeout=1)
        wait_for(lambda: parts.model.closed, seconds=3)


def test_shutdown_stops_a_running_ingest(parts, settings):
    parts.embeddings.delay = 0.3
    with running(parts.app) as url:
        client = httpx.Client()
        stream = client.stream("POST", f"{url}/chatbot", json=URL)
        read_until(stream.__enter__().iter_lines(), "embed")
        client.close()
    assert not [t for t in threading.enumerate() if "_run" in t.name]
    assert list(settings.repo_dir.iterdir()) == []


def test_startup_cleans_up_and_keeps_index(parts, settings):
    parts.index()
    leftover = settings.repo_dir / "clone-crashed"
    leftover.mkdir()
    parts.store.close()
    store = VectorStore(parts.settings, parts.embeddings, count_tokens=lambda t: len(t.split()))
    chat = ChatService(parts.settings, store, lambda n: parts.model)
    with TestClient(main.create_app(parts.settings, store, chat, ("testserver",))) as client:
        assert not leftover.exists()
        with pytest.raises(DatabaseInUse):  # a second server stops before its cleanup
            with TestClient(main.create_app(parts.settings, store)):
                pass
        assert events_of(client.post("/get", json=QUESTION).text)[-1][0] == "done"


def test_model_download_is_shown_as_progress(client, parts, monkeypatch):
    def get_embeddings(on_progress=None):
        on_progress("model", "Downloading the embedding model (first use only)", 0, 1)
        return parts.embeddings

    monkeypatch.setattr(parts.store, "get_embeddings", get_embeddings)
    events = events_of(client.post("/chatbot", json=URL).text)
    assert ("progress", {
        "stage": "model",
        "message": "Downloading the embedding model (first use only)",
        "current": 0,
        "total": 1,
    }) in events
