"""GitHub URL -> code chunks with line numbers: validate, clone, load, split.

Cloned code is untrusted. It is only ever read as text, straight from Git's
database: files are never checked out, imported, parsed or run.
"""

import errno
import hashlib
import math
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path, PurePosixPath

from app.config import Settings  # first: it sets variables the libraries read

from git import Git, Repo
from git.exc import GitCommandNotFound
from langchain_core.document_loaders import BaseLoader
from langchain_core.documents import Document
from langchain_text_splitters import Language, RecursiveCharacterTextSplitter

# (stage, message, current, total)
ProgressCallback = Callable[[str, str, int, int], None]
# Text -> number of tokens, without the model's own markers
TokenCounter = Callable[[str], int]

URL_HELP = "Enter a public GitHub URL such as https://github.com/owner/repo"
DISK_FULL = "The disk is full. Free some space and try again"
NOT_FOUND = "Repository not found, or it is private"

_URL_PATTERN = re.compile(
    r"https://github\.com/"
    r"(?P<owner>[A-Za-z0-9][A-Za-z0-9_-]{0,38})/"
    r"(?P<name>[A-Za-z0-9._-]{1,100}?)(?:\.git)?/?"
)
_SKIPPED_FOLDERS = {
    ".git", ".venv", "venv", "virtualenv", "site-packages", "node_modules",
    "build", "dist", "__pycache__", ".tox", ".nox", ".eggs",
}


class IngestionError(Exception):
    """A failure whose text is safe and useful to show to the user.

    `can_retry` is False when the same request would fail again until the user
    changes something, such as the URL or a setting.
    """

    def __init__(self, message: str, can_retry: bool = True) -> None:
        super().__init__(message)
        self.can_retry = can_retry


class IngestionCancelled(Exception):
    """The user left before ingestion finished."""


@dataclass(frozen=True)
class RepoRef:
    owner: str
    name: str

    @property
    def url(self) -> str:
        return f"https://github.com/{self.owner}/{self.name}"

    @property
    def repo_id(self) -> str:
        """Same for every commit and spelling: GitHub names ignore case."""
        return hashlib.sha256(f"{self.owner}/{self.name}".lower().encode()).hexdigest()[:16]


@dataclass(frozen=True)
class PythonFile:
    path: str
    blob_sha: str
    size: int


@dataclass(frozen=True)
class ExtractResult:
    chunks: list[Document]
    files: int
    skipped: int


# --- 1. Validate -----------------------------------------------------------


def validate_repo_url(url: str) -> RepoRef:
    """Accept only https://github.com/{owner}/{repo}. Raises ValueError."""
    match = _URL_PATTERN.fullmatch(url.strip())
    if match is None:
        raise ValueError(URL_HELP)
    name = match["name"]
    if name in {".", ".."} or name.lower().endswith(".git"):
        raise ValueError(URL_HELP)
    return RepoRef(match["owner"], name)


# --- 2. Clone --------------------------------------------------------------


@contextmanager
def temporary_clone_dir(settings: Settings) -> Iterator[Path]:
    """A new, empty folder that is always deleted afterwards."""
    try:
        settings.repo_dir.mkdir(parents=True, exist_ok=True)
        path = Path(tempfile.mkdtemp(prefix="clone-", dir=settings.repo_dir))
    except OSError as error:
        raise _disk_error(error) from error
    try:
        yield path
    finally:
        _delete_folder(path)


def delete_leftover_clones(settings: Settings) -> None:
    """Remove clones left by a crash. Only safe when no ingestion is running."""
    for path in settings.repo_dir.glob("clone-*"):
        _delete_folder(path)


def clone_repo(
    url: str,
    dest: Path,
    settings: Settings,
    cancel: threading.Event | None = None,
    allowed_protocol: str = "https",
) -> str:
    """Shallow-clone `url` into the empty folder `dest` and return the commit SHA.

    This does NOT validate the URL; the route must call validate_repo_url first.
    `allowed_protocol` exists only so tests can clone a local fixture.
    """
    command = [
        "git",
        "-c", "credential.helper=",
        "-c", "core.longpaths=true",
        "clone",
        "--quiet",
        "--depth=1",
        "--no-checkout",
        "--no-tags",
        "--no-recurse-submodules",
        "--template=",
        "--",
        url,
        str(dest),
    ]
    # A separate process group lets us stop Git's helper processes too.
    options = {} if sys.platform == "win32" else {"start_new_session": True}
    try:
        # Keep `handle`: GitPython stops the process when it is discarded.
        handle = Git().execute(
            command, as_process=True, env=_git_environment(allowed_protocol), **options
        )
    except GitCommandNotFound as error:
        raise IngestionError("Git is not installed, or is not on the PATH", can_retry=False) from error

    process = handle.proc
    deadline = time.monotonic() + settings.clone_timeout_seconds
    while True:
        try:
            _, stderr = process.communicate(timeout=0.2)
            break
        except subprocess.TimeoutExpired:
            if cancel is not None and cancel.is_set():
                _stop_process_tree(process)
                raise IngestionCancelled from None
            if time.monotonic() >= deadline:
                _stop_process_tree(process)
                raise IngestionError(
                    f"Cloning took longer than {settings.clone_timeout_seconds:g} seconds"
                ) from None

    if process.returncode != 0:
        message = _clone_failure_message(stderr.decode("utf-8", "replace"))
        raise IngestionError(message, can_retry=message != NOT_FOUND)

    with _open_repo(dest) as repo:
        if not repo.head.is_valid():
            raise IngestionError("This repository has no commits", can_retry=False)
        return repo.head.commit.hexsha


def _git_environment(allowed_protocol: str = "https") -> dict[str, str]:
    """Never prompt, use saved logins, or read personal Git settings."""
    return {
        "GIT_ALLOW_PROTOCOL": allowed_protocol,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "",
        "SSH_ASKPASS": "",
        "GCM_INTERACTIVE": "never",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }


def _clone_failure_message(stderr: str) -> str:
    """Turn Git's output into a fixed message. Git's own text is never shown."""
    text = stderr.lower()
    if "no space left" in text:
        return DISK_FULL
    if any(s in text for s in ("could not read username", "authentication failed", "not found")):
        return NOT_FOUND
    if "unable to access" in text or "could not resolve" in text:
        return "Could not reach GitHub. Check your connection and try again"
    return "Cloning failed. Try again"


def _stop_process_tree(process: subprocess.Popen) -> None:
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(process.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
            check=False,
        )
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.kill()
    process.communicate()


@contextmanager
def _open_repo(path: Path) -> Iterator[Repo]:
    repo = Repo(path)
    try:
        repo.git.update_environment(**_git_environment())
        yield repo
    finally:
        repo.close()  # Windows cannot delete files that are still open


def _delete_folder(path: Path) -> None:
    def make_writable_and_retry(function, failed_path, _error):
        os.chmod(failed_path, stat.S_IWRITE)  # Git marks its files read-only
        function(failed_path)

    handler = "onexc" if sys.version_info >= (3, 12) else "onerror"
    for attempt in range(5):
        try:
            shutil.rmtree(path, **{handler: make_writable_and_retry})
            return
        except FileNotFoundError:
            return
        except OSError:
            # Windows can hold files briefly after a process stops.
            if attempt == 4:
                raise
            time.sleep(0.2 * (attempt + 1))


def _disk_error(error: OSError) -> IngestionError:
    if error.errno == errno.ENOSPC:
        return IngestionError(DISK_FULL)
    return IngestionError("Could not write to the disk. Check the folder's permissions")


# --- 3. Load ---------------------------------------------------------------


class PythonRepoLoader(BaseLoader):
    """LangChain loader for the .py files in a clone's latest commit.

    `skipped` counts .py files that were found but not loaded. Files in ignored
    folders, such as virtualenvs, are not counted.
    """

    def __init__(self, clone_path: Path, settings: Settings) -> None:
        self.clone_path = clone_path
        self.settings = settings
        self.skipped = 0
        self.files = self._list_files()

    def _list_files(self) -> list[PythonFile]:
        # Each entry is: mode, type, SHA and size, then a tab and the path.
        with _open_repo(self.clone_path) as repo:
            listing = repo.git.execute(
                ["git", "ls-tree", "-r", "-l", "-z", "HEAD"], stdout_as_string=False
            )
        entries = [entry.split(b"\t", 1) for entry in listing.split(b"\0") if entry]

        virtualenvs = {
            path.rpartition(b"/")[0]
            for _, path in entries
            if path.rpartition(b"/")[2] == b"pyvenv.cfg"
        }
        found: list[tuple[list[bytes], bytes]] = []
        for info, path in entries:
            if not path.endswith(b".py") or _in_skipped_folder(path, virtualenvs):
                continue
            found.append((info.split(), path))
            if len(found) > self.settings.max_python_files:
                raise IngestionError(
                    f"Found more than {self.settings.max_python_files:,} Python files, "
                    "which is the limit",
                    can_retry=False,
                )

        files = []
        for (mode, _, sha, size), raw_path in found:
            path = raw_path.decode("utf-8", "replace")
            # Only regular files: mode 120000 is a symlink, 160000 a submodule.
            is_regular = mode in (b"100644", b"100755")
            # Line breaks in a path could fake extra lines in a prompt.
            has_safe_path = path.isprintable() and "\ufffd" not in path
            if is_regular and has_safe_path and 0 < int(size) <= self.settings.max_file_bytes:
                files.append(PythonFile(path, sha.decode(), int(size)))
            else:
                self.skipped += 1
        return files

    def lazy_load(self) -> Iterator[Document]:
        with _open_repo(self.clone_path) as repo:
            for file in self.files:
                text = _decode(repo.odb.stream(bytes.fromhex(file.blob_sha)).read())
                if text is None:
                    self.skipped += 1
                else:
                    yield Document(page_content=text, metadata={"path": file.path})


def _in_skipped_folder(path: bytes, virtualenvs: set[bytes]) -> bool:
    folders = PurePosixPath(path.decode("utf-8", "replace")).parts[:-1]
    if any(f in _SKIPPED_FOLDERS or f.endswith(".egg-info") for f in folders):
        return True
    return any(folder == b"" or path.startswith(folder + b"/") for folder in virtualenvs)


def _decode(data: bytes) -> str | None:
    """UTF-8 text with \\n line endings, or None if blank or not text."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    if "\0" in text or not text.strip():
        return None
    return text.replace("\r\n", "\n").replace("\r", "\n")


# --- 4. Split --------------------------------------------------------------


def load_token_counter(settings: Settings) -> TokenCounter:
    """The embedding model's own tokenizer. Downloaded on first use, then cached."""
    from huggingface_hub import hf_hub_download
    from tokenizers import Tokenizer

    try:
        path = hf_hub_download(
            settings.embedding_model,
            "tokenizer.json",
            revision=settings.embedding_revision,
            token=False,  # never send a saved Hugging Face login
        )
        tokenizer = Tokenizer.from_file(path)
    except Exception as error:
        if isinstance(error, OSError) and error.errno == errno.ENOSPC:
            raise IngestionError(DISK_FULL) from error
        raise IngestionError(
            "Could not download the embedding model. Check your connection and try again"
        ) from error
    tokenizer.no_truncation()  # count everything; never cut silently
    return lambda text: len(tokenizer.encode(text, add_special_tokens=False).ids)


def split_documents(
    documents: Iterable[Document], count_tokens: TokenCounter, settings: Settings
) -> Iterator[Document]:
    """Split files into chunks with path, start_line and end_line."""

    @lru_cache(maxsize=4096)  # LangChain measures the same text several times
    def size(text: str) -> int:
        # The tokenizer counts an unbroken run of over 100 characters as one
        # token, so characters are limited too, scaled to the same limit.
        if len(text) == 1:
            return 0 if text.isspace() else 1
        by_chars = math.ceil(len(text) * settings.max_chunk_tokens / settings.max_chunk_chars)
        return max(count_tokens(text), by_chars)

    # No overlap: only whitespace lies between chunks, so start_index, which
    # LangChain finds by searching for the chunk's text, is always exact.
    splitter = RecursiveCharacterTextSplitter.from_language(
        Language.PYTHON,
        chunk_size=settings.max_chunk_tokens,
        chunk_overlap=0,
        length_function=size,
        add_start_index=True,
    )
    for document in documents:
        text = document.page_content
        line, position = 1, 0
        for chunk in splitter.split_documents([document]):
            start = chunk.metadata.pop("start_index")
            if start < position or count_tokens(chunk.page_content) > settings.max_chunk_tokens:
                raise IngestionError(
                    f"Could not split {document.metadata['path']} safely", can_retry=False
                )
            line += text.count("\n", position, start)
            position = start
            chunk.metadata["start_line"] = line
            chunk.metadata["end_line"] = line + chunk.page_content.count("\n")
            yield chunk


def check_chunk_limit(count: int, settings: Settings, fraction_done: float = 1.0) -> None:
    """Stop over the limit. Part-way through, the total is estimated from file
    sizes, because counting a very large repo exactly could take many minutes."""
    if count > settings.max_chunks:
        about = "" if fraction_done >= 1 else "about "
        total = round(count / fraction_done)
        raise IngestionError(
            f"This repository has {about}{total:,} chunks; the limit is {settings.max_chunks:,}",
            can_retry=False,
        )


def extract_chunks(
    clone_path: Path,
    count_tokens: TokenCounter,
    settings: Settings,
    on_progress: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
) -> ExtractResult:
    """Load and split a clone, one file at a time, within the chunk limit."""
    loader = PythonRepoLoader(clone_path, settings)
    total = len(loader.files)
    skipped_before = loader.skipped
    total_bytes = sum(file.size for file in loader.files)
    chunks: list[Document] = []
    files = 0
    for document in loader.lazy_load():
        if cancel is not None and cancel.is_set():
            raise IngestionCancelled
        files += 1
        chunks.extend(split_documents([document], count_tokens, settings))
        done = files + loader.skipped - skipped_before
        bytes_done = sum(file.size for file in loader.files[:done])
        check_chunk_limit(len(chunks), settings, bytes_done / total_bytes)
        if on_progress is not None:
            on_progress("split", "Splitting Python files", done, total)
    if files == 0:
        raise IngestionError(
            f"No readable Python files found ({loader.skipped} skipped)", can_retry=False
        )
    return ExtractResult(chunks, files, loader.skipped)
