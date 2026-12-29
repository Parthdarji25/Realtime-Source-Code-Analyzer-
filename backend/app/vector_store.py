"""Code chunks -> a searchable index on disk: embed, save, reuse, switch, search.

Each version of a repo gets its own Chroma collection. A collection is used
only once it is marked complete, so a failed or interrupted build can never
damage the index that is already in use. Embedding is the slow part, so every
build first copies the embeddings of unchanged chunks from earlier versions,
including unfinished ones.
"""

import errno
import shutil
import sqlite3
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.config import Settings  # first: it sets variables the libraries read

import chromadb
from chromadb.config import Settings as ChromaSettings
from chromadb.errors import NotFoundError
from langchain_chroma import Chroma
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.ingestion import (
    DISK_FULL,
    ExtractResult,
    IngestionCancelled,
    IngestionError,
    ProgressCallback,
    RepoRef,
    TokenCounter,
    clone_repo,
    delete_leftover_clones,
    extract_chunks,
    load_token_counter,
    temporary_clone_dir,
)

# (url, empty folder, settings, cancel) -> commit SHA
CloneFunction = Callable[[str, Path, Settings, threading.Event | None], str]

MODEL_DOWNLOAD_FAILED = (
    "Could not download the embedding model. Check your connection and try again"
)
# The model's authors advise this prefix for questions, but not for stored text.
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "
# How much MMR favors relevance (1) over variety (0). LangChain's default, 0.5,
# found the right chunk for 8 of 17 test questions; this found it for 14.
MMR_RELEVANCE = 0.95
# Copying is quick, so it uses larger batches than embedding does.
COPY_BATCH_SIZE = 500


class DatabaseInUse(Exception):
    """Another running server already uses this database folder."""


@contextmanager
def lock_database(settings: Settings) -> Iterator[None]:
    """Allow one server per database folder.

    The operating system releases the lock when the process ends, even after a
    crash. The empty lock file stays behind and means nothing by itself.
    """
    settings.db_dir.mkdir(parents=True, exist_ok=True)
    with open(settings.db_dir / "server.lock", "a+b") as file:
        try:
            if sys.platform == "win32":
                import msvcrt

                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise DatabaseInUse(
                "Another copy of this server is already running. Stop it first, or use that one"
            ) from None
        yield


@dataclass(frozen=True)
class IndexInfo:
    collection: str
    repo_id: str
    repo: str
    sha: str
    embedding_model: str
    files: int
    chunks: int
    skipped: int
    completed_at: int


# --- Embedding model -------------------------------------------------------


def load_embedding_model(
    settings: Settings, on_progress: ProgressCallback | None = None
) -> Embeddings:
    """Load the model from the local cache, downloading it on first use."""
    if on_progress is None:
        on_progress = _ignore_progress
    path = _find_cached_model(settings)
    if path is not None:
        on_progress("model", "Loading the embedding model", 0, 1)
        try:
            return _open_model(path, settings)
        except Exception:
            pass  # an interrupted download; fetch the missing files below
    on_progress("model", "Downloading the embedding model (first use only)", 0, 1)
    try:
        path = _fetch_model(settings, local_files_only=False)
        model = _open_model(path, settings)
    except Exception as error:
        if _is_disk_full(error):
            raise IngestionError(DISK_FULL) from error
        raise IngestionError(MODEL_DOWNLOAD_FAILED) from error
    on_progress("model", "Embedding model ready", 1, 1)
    return model


def _ignore_progress(stage: str, message: str, current: int, total: int) -> None:
    pass


def _fetch_model(settings: Settings, local_files_only: bool) -> Path:
    from huggingface_hub import snapshot_download

    # Data files only: never Python code, nor the older format that can hold it.
    path = snapshot_download(
        settings.embedding_model,
        revision=settings.embedding_revision,
        allow_patterns=["*.json", "*.txt", "*.safetensors"],
        ignore_patterns=["onnx/*", "openvino/*"],
        local_files_only=local_files_only,
        token=False,  # never send a saved Hugging Face login
    )
    return Path(path)


def _find_cached_model(settings: Settings) -> Path | None:
    try:
        path = _fetch_model(settings, local_files_only=True)
    except Exception:
        return None
    # Without modules.json the library would quietly guess how to use the model.
    is_complete = (path / "modules.json").exists() and any(path.rglob("*.safetensors"))
    return path if is_complete else None


def _open_model(path: Path, settings: Settings) -> Embeddings:
    import torch
    from langchain_huggingface import HuggingFaceEmbeddings

    has_gpu = torch.cuda.is_available()
    # On a CPU, one text at a time was fastest: nothing is spent on padding.
    batch_size = settings.embedding_batch_size if has_gpu else 1
    encode = {"normalize_embeddings": True, "batch_size": batch_size}
    return HuggingFaceEmbeddings(
        model_name=str(path),
        model_kwargs={
            "device": "cuda" if has_gpu else "cpu",
            "trust_remote_code": False,
            "local_files_only": True,
            "model_kwargs": {"use_safetensors": True},
        },
        encode_kwargs=encode,
        query_encode_kwargs={**encode, "prompt": QUERY_PREFIX},
    )


# --- Index -----------------------------------------------------------------


class VectorStore:
    """All indexes on disk. Pass `embeddings` and `count_tokens` only in tests."""

    def __init__(
        self,
        settings: Settings,
        embeddings: Embeddings | None = None,
        count_tokens: TokenCounter | None = None,
    ) -> None:
        self.settings = settings
        self.model_name = f"{settings.embedding_model}@{settings.embedding_revision}"
        self._embeddings = embeddings
        self._count_tokens = count_tokens
        self._model_lock = threading.Lock()
        self._client = chromadb.PersistentClient(
            path=str(settings.db_dir),
            settings=ChromaSettings(anonymized_telemetry=False),
        )

    def get_token_counter(self) -> TokenCounter:
        with self._model_lock:
            if self._count_tokens is None:
                self._count_tokens = load_token_counter(self.settings)
            return self._count_tokens

    def get_embeddings(self, on_progress: ProgressCallback | None = None) -> Embeddings:
        with self._model_lock:
            if self._embeddings is None:
                self._embeddings = load_embedding_model(self.settings, on_progress)
            return self._embeddings

    def find_index(self, repo_id: str) -> IndexInfo | None:
        """The newest complete index built with the current embedding model."""
        found = [
            info
            for info in self._complete_indexes(repo_id)
            if info.embedding_model == self.model_name
        ]
        return max(found, key=lambda info: info.completed_at, default=None)

    def find_reusable(self, repo_id: str, sha: str) -> IndexInfo | None:
        info = self.find_index(repo_id)
        return info if info is not None and info.sha == sha else None

    def retrieve(self, repo_id: str, question: str) -> list[Document]:
        """The most useful chunks of one repo, best match first."""
        vector = self._embed_question(question)
        for is_last_try in (False, True):
            info = self.find_index(repo_id)
            if info is None:
                return []
            try:
                index = Chroma(
                    client=self._client,
                    collection_name=info.collection,
                    create_collection_if_not_exists=False,
                )
                k = self.settings.retrieval_k
                return index.max_marginal_relevance_search_by_vector(
                    vector, k=k, fetch_k=k * 2, lambda_mult=MMR_RELEVANCE
                )
            except NotFoundError:
                # A rebuild finished and removed this version: use the new one.
                if is_last_try:
                    raise
        return []

    def _embed_question(self, question: str) -> list[float]:
        """Embed a question; a long one in pieces, so its end is not ignored."""
        count_tokens = self.get_token_counter()
        pieces = RecursiveCharacterTextSplitter(
            chunk_size=510 - count_tokens(QUERY_PREFIX),
            chunk_overlap=0,
            length_function=count_tokens,
        ).split_text(question)
        embeddings = self.get_embeddings()
        vectors = [embeddings.embed_query(piece) for piece in pieces]
        return [sum(values) / len(vectors) for values in zip(*vectors, strict=True)]

    def build_index(
        self,
        ref: RepoRef,
        sha: str,
        extracted: ExtractResult,
        on_progress: ProgressCallback | None = None,
        cancel: threading.Event | None = None,
    ) -> IndexInfo:
        """Build a new collection, switch to it, then delete the older ones."""
        name = f"{ref.repo_id}-{uuid.uuid4().hex[:12]}"
        metadata = {
            "repo_id": ref.repo_id,
            "repo": f"{ref.owner}/{ref.name}",
            "sha": sha,
            "embedding_model": self.model_name,
            "files": extracted.files,
            "chunks": len(extracted.chunks),
            "skipped": extracted.skipped,
            "completed_at": 0,
            "complete": False,
        }
        try:
            self._fill_collection(name, metadata, extracted.chunks, on_progress, cancel)
            # The switch: from this moment, searches use the new collection.
            metadata |= {"completed_at": time.time_ns(), "complete": True}
            self._client.get_collection(name, embedding_function=None).modify(metadata=metadata)
        except (IngestionCancelled, IngestionError):
            raise  # leave it unfinished: it is never searched, only reused
        except Exception as error:
            if _is_disk_full(error):
                self._delete_quietly(name)
                raise IngestionError(DISK_FULL) from error
            raise IngestionError("Could not build the index. Try again") from error

        info = _to_info(name, metadata)
        try:
            self._delete_collections(ref.repo_id, keep=lambda c: c.name == name)
        except Exception:
            pass  # the new index already works; startup cleanup tries again
        return info

    def _fill_collection(self, name, metadata, chunks, on_progress, cancel) -> None:
        report = on_progress or _ignore_progress
        saved = self._saved_embeddings(metadata["repo_id"])
        numbered = list(enumerate(chunks))
        unchanged = [(i, c) for i, c in numbered if c.page_content in saved]
        changed = [(i, c) for i, c in numbered if c.page_content not in saved]

        collection = self._client.create_collection(
            name,
            metadata=metadata,
            configuration={"hnsw": {"space": "cosine"}},
            embedding_function=None,  # the numbers are always given
        )

        def add(batch, vectors) -> None:
            collection.add(
                ids=[str(i) for i, _ in batch],
                embeddings=vectors,
                documents=[c.page_content for _, c in batch],
                metadatas=[c.metadata for _, c in batch],  # with today's line numbers
            )

        def stop_if_cancelled() -> None:
            if cancel is not None and cancel.is_set():
                raise IngestionCancelled

        for start in range(0, len(unchanged), COPY_BATCH_SIZE):
            batch = unchanged[start : start + COPY_BATCH_SIZE]
            add(batch, [saved[c.page_content] for _, c in batch])
            stop_if_cancelled()
        if unchanged:
            report("unchanged", f"Reusing {len(unchanged):,} unchanged chunks", 1, 1)
        # Everything useful in earlier unfinished versions is now in this one.
        self._delete_collections(
            metadata["repo_id"], keep=lambda c: c.metadata["complete"] or c.name == name
        )

        if changed:
            embeddings = self.get_embeddings(on_progress)
            size = self.settings.embedding_batch_size
            for start in range(0, len(changed), size):
                batch = changed[start : start + size]
                add(batch, embeddings.embed_documents([c.page_content for _, c in batch]))
                done = len(unchanged) + start + len(batch)
                report("embed", "Indexing code", done, len(chunks))
                stop_if_cancelled()
        if collection.count() != len(chunks):
            raise RuntimeError(f"saved {collection.count()} of {len(chunks)} chunks")

    def _saved_embeddings(self, repo_id: str) -> dict[str, list[float]]:
        """Chunk text -> its embedding, from every saved version of one repo.

        The text alone decides the embedding, so moved code can be reused too.
        """
        saved: dict[str, list[float]] = {}
        for collection in self._client.list_collections():
            m = collection.metadata
            if m["repo_id"] != repo_id or m["embedding_model"] != self.model_name:
                continue
            try:
                data = self._client.get_collection(collection.name, embedding_function=None).get(
                    include=["documents", "embeddings"]
                )
                saved.update(zip(data["documents"], data["embeddings"], strict=True))
            except Exception:
                pass  # damaged by a crash: embed these chunks again
        return saved

    def cleanup(self) -> None:
        """Run once at startup: remove what a crash may have left behind.

        Unfinished versions stay, so that analyzing the repo again continues
        from them, unless they were made with another embedding model.
        """
        delete_leftover_clones(self.settings)
        newest: dict[str, int] = {}
        for collection in self._client.list_collections():
            m = collection.metadata
            newest[m["repo_id"]] = max(newest.get(m["repo_id"], 0), m["completed_at"])

        def is_useful(collection) -> bool:
            m = collection.metadata
            if m["complete"]:
                return m["completed_at"] == newest[m["repo_id"]]
            return m["embedding_model"] == self.model_name

        for repo_id in newest:
            self._delete_collections(repo_id, keep=is_useful)
        self._delete_unused_folders()

    def _delete_unused_folders(self) -> None:
        """Chroma 1.5.9 deletes a collection but leaves its folder on disk."""
        database = self.settings.db_dir / "chroma.sqlite3"
        try:
            connection = sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)
            try:
                used = {row[0] for row in connection.execute("SELECT id FROM segments")}
            finally:
                connection.close()
        except sqlite3.Error:
            return  # unknown layout: leave everything alone
        for folder in self.settings.db_dir.iterdir():
            if folder.is_dir() and _is_uuid(folder.name) and folder.name not in used:
                shutil.rmtree(folder, ignore_errors=True)

    def close(self) -> None:
        self._client.close()

    def _complete_indexes(self, repo_id: str) -> list[IndexInfo]:
        return [
            _to_info(c.name, c.metadata)
            for c in self._client.list_collections()
            if c.metadata["repo_id"] == repo_id and c.metadata["complete"]
        ]

    def _delete_collections(self, repo_id: str, keep: Callable[[Any], bool]) -> None:
        for collection in self._client.list_collections():
            if collection.metadata["repo_id"] == repo_id and not keep(collection):
                self._client.delete_collection(collection.name)

    def _delete_quietly(self, name: str) -> None:
        try:
            self._client.delete_collection(name)
        except Exception:
            pass  # still marked incomplete, so it is ignored and removed later


def _to_info(name: str, metadata: dict) -> IndexInfo:
    return IndexInfo(name, **{key: value for key, value in metadata.items() if key != "complete"})


def _is_uuid(text: str) -> bool:
    try:
        return str(uuid.UUID(text)) == text
    except ValueError:
        return False


def _is_disk_full(error: BaseException) -> bool:
    text = str(error).lower()
    return (
        (isinstance(error, OSError) and error.errno == errno.ENOSPC)
        or "disk is full" in text
        or "no space left" in text
    )


# --- Whole ingestion -------------------------------------------------------


def index_repository(
    ref: RepoRef,
    store: VectorStore,
    on_progress: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
    clone: CloneFunction = clone_repo,
) -> IndexInfo:
    """GitHub repo -> ready index, reusing the existing one if nothing changed."""
    settings = store.settings
    report = on_progress or _ignore_progress
    try:
        with temporary_clone_dir(settings) as folder:
            report("clone", "Cloning the repository", 0, 1)
            sha = clone(ref.url, folder, settings, cancel)
            report("clone", "Repository cloned", 1, 1)
            existing = store.find_reusable(ref.repo_id, sha)
            if existing is not None:
                report("reuse", "Using the existing index", 1, 1)
                return existing
            extracted = extract_chunks(
                folder, store.get_token_counter(), settings, on_progress, cancel
            )
        # The clone is already deleted: the chunks hold everything needed.
        return store.build_index(ref, sha, extracted, on_progress, cancel)
    except IngestionError as error:
        if store.find_index(ref.repo_id) is None:
            raise
        message = f"{error}. The previous index is still available"
        raise IngestionError(message, can_retry=error.can_retry) from error
