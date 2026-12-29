"""The web server: routes, live event streams and request checks.

Run from the backend folder:
    python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
"""

import asyncio
import logging
import math
import mimetypes
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

from app.config import BACKEND_DIR, Settings, get_settings  # first, as elsewhere

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.sse import EventSourceResponse, ServerSentEvent
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.chat import ChatError, ChatService
from app.ingestion import IngestionCancelled, IngestionError, RepoRef, validate_repo_url
from app.schemas import (
    ChatRequest,
    ErrorEvent,
    IngestDoneEvent,
    IngestRequest,
    ProgressEvent,
    Source,
    TokenEvent,
)
from app.vector_store import VectorStore, index_repository, lock_database

logger = logging.getLogger("uvicorn.error")

FRONTEND_DIR = BACKEND_DIR.parent / "frontend" / "dist"
PAGE_HEADERS = {
    # The browser may only load and contact this server, and no other website
    # may show this page inside its own.
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-cache",  # check for a newer build each time
}
# Windows programs can change the type registered for .js; browsers then refuse it.
mimetypes.add_type("text/javascript", ".js")

UNEXPECTED = "Something went wrong. Try again"
NOT_INDEXED = "This repository is not indexed. Analyze it first"
ALREADY_RUNNING = "This repository is already being analyzed. Try again when it finishes"
FRONTEND_MISSING = (
    "The web page has not been built yet. "
    "In the frontend folder, run: npm install, then npm run build"
)


class IngestJobs:
    """Runs each ingestion in its own thread, at most one per repo."""

    def __init__(self, store: VectorStore) -> None:
        self._store = store
        self._lock = threading.Lock()
        self._running: dict[str, tuple[threading.Thread, threading.Event]] = {}

    def start(self, ref: RepoRef, send) -> threading.Event | None:
        """Start a job that reports through `send`, which must be thread-safe.

        Returns the event that cancels it, or None if this repo is already being
        analyzed. The job itself releases the repo, after all cleanup is done.
        """
        cancel = threading.Event()
        thread = threading.Thread(target=self._run, args=(ref, send, cancel), daemon=True)
        with self._lock:
            if ref.repo_id in self._running:
                return None
            self._running[ref.repo_id] = (thread, cancel)
        thread.start()
        return cancel

    def _run(self, ref: RepoRef, send, cancel: threading.Event) -> None:
        def on_progress(stage: str, message: str, current: int, total: int) -> None:
            event = ProgressEvent(stage=stage, message=message, current=current, total=total)
            send(("progress", event))

        result: tuple[str, Any] | None = None
        try:
            info = index_repository(ref, self._store, on_progress, cancel)
            done = IngestDoneEvent(
                repo_id=info.repo_id, files=info.files, chunks=info.chunks, skipped=info.skipped
            )
            result = ("done", done)
        except IngestionCancelled:
            pass  # nobody is listening any more
        except IngestionError as error:
            result = ("error", ErrorEvent(message=str(error), can_retry=error.can_retry))
        except Exception as error:
            log_unexpected(error)
            result = ("error", ErrorEvent(message=UNEXPECTED))
        finally:
            with self._lock:
                del self._running[ref.repo_id]
            send(result)

    def stop_all(self) -> None:
        """Cancel every job and wait for its cleanup. Used at shutdown."""
        with self._lock:
            jobs = list(self._running.values())
        for _, cancel in jobs:
            cancel.set()
        for thread, _ in jobs:
            thread.join(timeout=30)


def log_unexpected(error: Exception) -> None:
    """Log the type and place only: messages could contain code or a key."""
    place = error.__traceback__
    while place is not None and place.tb_next is not None:
        place = place.tb_next
    where = f"{place.tb_frame.f_code.co_filename}:{place.tb_lineno}" if place else "unknown"
    logger.error("Unexpected %s at %s", type(error).__name__, where)


# --- What each route needs. Cleanup here runs even if the browser leaves. ---


async def ingest_events(body: IngestRequest, request: Request) -> AsyncIterator[AsyncIterator]:
    ref = validate_repo_url(body.repo_url)
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()

    def send(item) -> None:
        try:
            loop.call_soon_threadsafe(queue.put_nowait, item)
        except RuntimeError:
            pass  # the server has already stopped

    async def events():
        while (item := await queue.get()) is not None:
            yield item
            if item[0] != "progress":
                return

    cancel = request.app.state.jobs.start(ref, send)
    if cancel is None:
        send(("error", ErrorEvent(message=ALREADY_RUNNING)))
    try:
        yield events()
    finally:
        if cancel is not None:
            cancel.set()  # no effect if the job has finished


async def chat_events(body: ChatRequest, request: Request) -> AsyncIterator[AsyncIterator]:
    state = request.app.state
    limit = state.settings.max_message_chars
    if len(body.message) > limit:
        raise HTTPException(422, f"Messages can be at most {limit:,} characters")
    info = await asyncio.to_thread(state.store.find_index, body.repo_id)
    if info is None:
        raise HTTPException(404, NOT_INDEXED)
    answer = state.chat.answer(body.repo_id, info.repo, body.session_id, body.message)
    try:
        yield answer
    finally:
        await answer.aclose()  # closes the connection to Groq


# --- App -------------------------------------------------------------------


def create_app(
    settings: Settings | None = None,
    store: VectorStore | None = None,
    chat: ChatService | None = None,
    extra_hosts: tuple[str, ...] = (),
    frontend_dir: Path = FRONTEND_DIR,
) -> FastAPI:
    """Every argument is for tests; normal use passes none."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        state = app.state
        state.settings = settings or get_settings()
        # First: cleanup would delete the work of another running server.
        with lock_database(state.settings):
            state.store = store or await asyncio.to_thread(VectorStore, state.settings)
            await asyncio.to_thread(state.store.cleanup)
            state.chat = chat or ChatService(state.settings, state.store)
            state.jobs = IngestJobs(state.store)
            yield
            await asyncio.to_thread(state.jobs.stop_all)
            state.store.close()

    # The automatic API pages are off: they load scripts from other websites.
    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    # Stops other websites from reaching this server under a name of their own.
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["localhost", "127.0.0.1", *extra_hosts],
        www_redirect=False,
    )
    # Only this folder is served. It may be missing until the page is built.
    app.mount("/assets", StaticFiles(directory=frontend_dir / "assets", check_dir=False))

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, error: RequestValidationError) -> JSONResponse:
        # Never repeat the input: a pasted URL could contain a password.
        first = error.errors()[0]
        own_message = first.get("ctx", {}).get("error")
        is_own = first["type"] == "value_error" and isinstance(own_message, ValueError)
        return JSONResponse({"detail": str(own_message) if is_own else "Invalid request"}, 422)

    @app.get("/")
    async def home() -> Response:
        page = frontend_dir / "index.html"
        if page.is_file():
            return FileResponse(page, headers=PAGE_HEADERS)
        return PlainTextResponse(FRONTEND_MISSING, 503)

    @app.post("/chatbot", response_class=EventSourceResponse)
    async def chatbot(events: Annotated[Any, Depends(ingest_events)]) -> AsyncIterator[ServerSentEvent]:
        async for name, data in events:
            yield ServerSentEvent(event=name, data=data)

    @app.post("/get", response_class=EventSourceResponse)
    async def get_answer(events: Annotated[Any, Depends(chat_events)]) -> AsyncIterator[ServerSentEvent]:
        try:
            async for name, data in events:
                if name == "token":
                    data = TokenEvent(**data)
                elif name == "sources":
                    data = [Source(**source) for source in data]
                yield ServerSentEvent(event=name, data=data)
        except ChatError as error:
            data = ErrorEvent(
                message=str(error), can_retry=error.can_retry, wait_seconds=math.ceil(error.wait)
            )
            yield ServerSentEvent(event="error", data=data)
        except IngestionError as error:  # the model could not be downloaded
            data = ErrorEvent(message=str(error), can_retry=error.can_retry)
            yield ServerSentEvent(event="error", data=data)
        except Exception as error:
            log_unexpected(error)
            yield ServerSentEvent(event="error", data=ErrorEvent(message=UNEXPECTED))

    return app


app = create_app()
