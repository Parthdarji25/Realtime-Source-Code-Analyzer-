import errno
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app import ingestion
from app.ingestion import IngestionCancelled, IngestionError, clone_repo, temporary_clone_dir


@pytest.fixture
def hanging_url():
    """A server that accepts connections and never answers."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        yield f"http://127.0.0.1:{server.getsockname()[1]}/a/b"


@pytest.fixture
def login_server():
    """Like GitHub for a missing or private repo: always asks for a login."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get("Authorization"))
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="x"')
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    seen: list[str | None] = []
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/a/b", seen
    server.shutdown()
    server.server_close()


def clone_error(url, settings, protocol) -> str:
    with pytest.raises(IngestionError) as error:
        with temporary_clone_dir(settings) as folder:
            clone_repo(url, folder, settings, allowed_protocol=protocol)
    assert list(settings.repo_dir.iterdir()) == []  # always cleaned up
    return str(error.value)


def test_clone_returns_sha_checks_out_nothing_and_cleans_up(git_repo, settings):
    git_repo.commit({"old.py": b"x = 1\n"})
    sha = git_repo.commit({"a.py": b"x = 1\n"})
    with temporary_clone_dir(settings) as folder:
        assert clone_repo(git_repo.url, folder, settings, allowed_protocol="file") == sha
        assert [p.name for p in folder.iterdir()] == [".git"]
        assert (folder / ".git" / "shallow").exists()  # only the newest commit
        assert not (folder / ".git" / "hooks").exists()
    assert list(settings.repo_dir.iterdir()) == []


def test_local_path_is_refused_by_default(git_repo, settings):
    git_repo.commit({"a.py": b"x = 1\n"})
    assert clone_error(git_repo.url, settings, "https") == "Cloning failed. Try again"


def test_empty_repo(git_repo, settings):
    assert clone_error(git_repo.url, settings, "file") == "This repository has no commits"


def test_clone_missing_or_private(login_server, settings):
    url, _ = login_server
    assert clone_error(url, settings, "http") == "Repository not found, or it is private"


def test_clone_environment_is_isolated(login_server, settings, tmp_path, monkeypatch):
    """A saved login and a URL rewrite in the user's Git settings are ignored."""
    url, seen = login_server
    personal = tmp_path / "gitconfig"
    personal.write_text(
        '[credential]\n\thelper = "!f() { echo username=me; echo password=secret; }; f"\n'
        f'[url "file:///elsewhere"]\n\tinsteadOf = {url}\n'
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(personal))
    assert clone_error(url, settings, "http") == "Repository not found, or it is private"
    assert seen and set(seen) == {None}


def test_clone_network_failure(settings):
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]  # closed again before Git connects
    message = clone_error(f"http://127.0.0.1:{port}/a/b", settings, "http")
    assert message == "Could not reach GitHub. Check your connection and try again"


def test_errors_say_whether_retrying_helps(git_repo, login_server, settings, tmp_path):
    """git_repo has no commits; the last address refuses connections."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
    cases = [
        (git_repo.url, "file", False),
        (login_server[0], "http", False),
        (f"http://127.0.0.1:{port}/a/b", "http", True),
    ]
    for number, (url, protocol, can_retry) in enumerate(cases):
        with pytest.raises(IngestionError) as caught:
            clone_repo(url, tmp_path / f"clone{number}", settings, allowed_protocol=protocol)
        assert caught.value.can_retry is can_retry, str(caught.value)


def test_clone_timeout(hanging_url, settings):
    settings = settings.model_copy(update={"clone_timeout_seconds": 1})
    started = time.monotonic()
    assert clone_error(hanging_url, settings, "http") == "Cloning took longer than 1 seconds"
    assert time.monotonic() - started < 10


def test_clone_cancelled(hanging_url, settings):
    cancel = threading.Event()
    threading.Timer(0.5, cancel.set).start()
    with pytest.raises(IngestionCancelled):
        with temporary_clone_dir(settings) as folder:
            clone_repo(hanging_url, folder, settings, cancel, allowed_protocol="http")
    assert list(settings.repo_dir.iterdir()) == []


def test_disk_full(settings, monkeypatch):
    def full(**kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    assert ingestion._clone_failure_message("fatal: No space left on device") == ingestion.DISK_FULL
    monkeypatch.setattr(ingestion.tempfile, "mkdtemp", full)
    with pytest.raises(IngestionError, match="The disk is full"):
        with temporary_clone_dir(settings):
            pass


def test_git_output_is_never_shown():
    assert "secret" not in ingestion._clone_failure_message("fatal: odd failure secret")
