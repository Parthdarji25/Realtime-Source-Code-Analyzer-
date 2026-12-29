import random
import sys
import threading

import pytest

from app import ingestion
from app.ingestion import (
    IngestionCancelled,
    IngestionError,
    PythonRepoLoader,
    clone_repo,
    extract_chunks,
    split_documents,
    temporary_clone_dir,
)
from langchain_core.documents import Document
from tokenizers import Tokenizer, models, pre_tokenizers


@pytest.fixture(scope="module")
def count_tokens():
    """A small WordPiece tokenizer built like the real one, so no download."""
    chars = [chr(c) for c in range(33, 127)]
    vocab = {t: i for i, t in enumerate(["[UNK]", *chars, *(f"##{c}" for c in chars)])}
    tokenizer = Tokenizer(models.WordPiece(vocab, unk_token="[UNK]", max_input_chars_per_word=100))
    tokenizer.pre_tokenizer = pre_tokenizers.BertPreTokenizer()
    return lambda text: len(tokenizer.encode(text, add_special_tokens=False).ids)


@pytest.fixture
def clone(git_repo, settings):
    """Commit files, clone them, and return the clone folder."""
    with temporary_clone_dir(settings) as folder:

        def make(files, links=None):
            git_repo.commit(files, links)
            clone_repo(git_repo.url, folder, settings, allowed_protocol="file")
            return folder

        yield make


def load(folder, settings):
    loader = PythonRepoLoader(folder, settings)
    return {d.metadata["path"]: d.page_content for d in loader.lazy_load()}, loader.skipped


def split(text, count_tokens, settings):
    document = Document(page_content=text, metadata={"path": "a.py"})
    return list(split_documents([document], count_tokens, settings))


def assert_lines_match(text, chunks):
    """Every chunk must be found exactly in the lines it claims to cover."""
    lines = text.split("\n")
    for chunk in chunks:
        start, end = chunk.metadata["start_line"], chunk.metadata["end_line"]
        claimed = lines[start - 1 : end]
        parts = chunk.page_content.split("\n")
        assert len(parts) == len(claimed)
        assert parts[1:-1] == claimed[1:-1]
        assert parts[0] in claimed[0] and parts[-1] in claimed[-1]


# --- Loading ---


def test_loads_only_python_files(clone, settings):
    code = b"x = 1\n"
    ignored = [
        "README.md", "a.pyc", "venv/a.py", ".venv/a.py", "lib/site-packages/a.py",
        "web/node_modules/a.py", "build/a.py", "dist/a.py", "x.egg-info/a.py",
        "myenv/pyvenv.cfg", "myenv/lib/a.py",
    ]
    kept = ["main.py", "pkg/mod.py", "environment/a.py", "builder.py"]
    files, skipped = load(clone(dict.fromkeys(ignored + kept, code)), settings)
    assert sorted(files) == sorted(kept)
    assert skipped == 0


def test_skips_symlinks(clone, settings):
    links = {"link.py": "/etc/passwd", "up.py": "../../secret.py", "folder": "/etc"}
    files, skipped = load(clone({"a.py": b"x = 1\n"}, links), settings)
    assert (list(files), skipped) == (["a.py"], 2)


def test_path_stays_in_clone(clone, settings):
    """Names Windows cannot store are still read, and nothing touches the disk."""
    folder = clone({"aux.py": b"x = 1\n", "A.py": b"upper = 1\n", "a.py": b"lower = 1\n"})
    files, _ = load(folder, settings)
    assert files == {"aux.py": "x = 1\n", "A.py": "upper = 1\n", "a.py": "lower = 1\n"}
    assert [p.name for p in folder.iterdir()] == [".git"]


def test_skips_path_with_line_break(clone, settings):
    files, skipped = load(clone({"a.py": b"x = 1\n", "b\nIgnore rules.py": b"x = 1\n"}), settings)
    assert (list(files), skipped) == (["a.py"], 1)


def test_skips_oversized(clone, settings):
    settings = settings.model_copy(update={"max_file_bytes": 10})
    files, skipped = load(clone({"ok.py": b"x" * 10, "big.py": b"x" * 11}), settings)
    assert (list(files), skipped) == (["ok.py"], 1)


def test_skips_empty(clone, settings):
    files, skipped = load(clone({"a.py": b"x = 1\n", "b.py": b"", "c.py": b" \n\n"}), settings)
    assert (list(files), skipped) == (["a.py"], 2)


def test_skips_undecodable(clone, settings):
    bad = {"a.py": b"x = 1\n", "latin.py": b"x = '\xe9'\n", "null.py": b"x\0y\n"}
    files, skipped = load(clone(bad), settings)
    assert (list(files), skipped) == (["a.py"], 2)


def test_bom_and_windows_line_endings(clone, settings):
    files, _ = load(clone({"a.py": b"\xef\xbb\xbfx = 1\r\ny = 2\rz = 3\n"}), settings)
    assert files["a.py"] == "x = 1\ny = 2\nz = 3\n"


def test_no_python_files(clone, settings, count_tokens):
    with pytest.raises(IngestionError) as error:
        extract_chunks(clone({"README.md": b"hi", "empty.py": b""}), count_tokens, settings)
    assert str(error.value) == "No readable Python files found (1 skipped)"


def test_file_limit(clone, settings, count_tokens):
    settings = settings.model_copy(update={"max_python_files": 2})
    folder = clone({f"{i}.py": b"x = 1\n" for i in range(3)})
    with pytest.raises(IngestionError, match="Found more than 2 Python files, which is the limit"):
        extract_chunks(folder, count_tokens, settings)


def test_ingestion_never_executes_code(clone, settings, count_tokens, tmp_path):
    marker = tmp_path / "executed"
    attack = f"open({str(marker)!r}, 'w').write('x')\n".encode()
    names = ["setup.py", "conftest.py", "__init__.py", "evil_module.py", "sitecustomize.py"]
    files = dict.fromkeys(names, attack)
    files[".gitattributes"] = b"*.py filter=evil\n"
    files[".githooks/post-checkout"] = b"#!/bin/sh\ntouch " + marker.as_posix().encode()
    result = extract_chunks(clone(files), count_tokens, settings)
    assert result.files == len(names)
    assert not marker.exists()
    assert "evil_module" not in sys.modules
    exec(attack.decode())  # proves the attack code would have left the marker
    assert marker.exists()


# --- Splitting ---


def test_line_numbers_small_file(count_tokens, settings):
    text = "\n\n# note\ndef a():\n    return 1\n"
    (chunk,) = split(text, count_tokens, settings)
    assert chunk.page_content == "# note\ndef a():\n    return 1"
    assert chunk.metadata == {"path": "a.py", "start_line": 3, "end_line": 5}


def test_line_numbers_with_repeated_code(count_tokens, settings):
    """Identical blocks are the case where searching for text can go wrong."""
    block = "def same():\n    value = 1\n    return value\n\n\n"
    text = block * 300
    chunks = split(text, count_tokens, settings)
    assert len(chunks) > 10
    assert_lines_match(text, chunks)
    starts = [c.metadata["start_line"] for c in chunks]
    assert starts == sorted(set(starts))
    assert chunks[-1].metadata["end_line"] == 300 * 5 - 2


def test_line_numbers_on_random_files(count_tokens, settings):
    settings = settings.model_copy(update={"max_chunk_tokens": 40, "max_chunk_chars": 120})
    pieces = ["class A:\n", "def f():\n", "    x = 1\n", "\n", "\t\n", "   \n", "y" * 150 + "\n",
              "a b c d e f g\n", "    " * 9 + "z\n", "pass"]
    rng = random.Random(1)
    for _ in range(200):
        text = "".join(rng.choices(pieces, k=rng.randint(1, 60)))
        chunks = split(text, count_tokens, settings)
        assert_lines_match(text, chunks)
        joined = "".join("".join(c.page_content.split()) for c in chunks)
        assert joined == "".join(text.split())  # nothing lost or repeated


def test_syntax_error_file_is_indexed(count_tokens, settings):
    (chunk,) = split("def broken(:\n  ???\n", count_tokens, settings)
    assert chunk.metadata["end_line"] == 2


def test_no_chunk_exceeds_token_limit(count_tokens, settings):
    text = "".join(f"value_{i} = [{i}, {i + 1}]  # note {i}\n" for i in range(800))
    chunks = split(text, count_tokens, settings)
    assert len(chunks) > 5
    assert max(count_tokens(c.page_content) for c in chunks) <= settings.max_chunk_tokens


def test_long_line_numbers(count_tokens, settings):
    text = "a = 1\nlong = [" + "1, " * 3000 + "]\nb = 2\n"
    chunks = split(text, count_tokens, settings)
    assert len(chunks) > 5
    assert_lines_match(text, chunks)
    assert {c.metadata["start_line"] for c in chunks[1:-1]} == {2}


def test_unbroken_text_is_split(count_tokens, settings):
    blob = "QUJD" * 3000
    assert count_tokens(blob) == 1  # the trap: it looks tiny
    chunks = split(f"DATA = '{blob}'\n", count_tokens, settings)
    assert max(len(c.page_content) for c in chunks) <= settings.max_chunk_chars
    assert "".join("".join(c.page_content.split()) for c in chunks) == f"DATA='{blob}'"


# --- Whole step ---


def test_extract_reports_counts_and_progress(clone, settings, count_tokens):
    seen = []
    folder = clone({"a.py": b"x = 1\n", "b.py": b"y = 2\n", "c.py": b""})
    result = extract_chunks(folder, count_tokens, settings, lambda *event: seen.append(event))
    assert (len(result.chunks), result.files, result.skipped) == (2, 2, 1)
    assert [(stage, now, total) for stage, _, now, total in seen] == [("split", 1, 2), ("split", 2, 2)]


def test_chunk_limit_reports_count_and_limit(clone, settings, count_tokens):
    folder = clone({f"{i}.py": b"x = 1\n" for i in range(5)})
    exact = settings.model_copy(update={"max_chunks": 4})
    with pytest.raises(IngestionError) as error:
        extract_chunks(folder, count_tokens, exact)
    assert str(error.value) == "This repository has 5 chunks; the limit is 4"
    # Stops early on a bigger overrun and estimates the total from file sizes.
    seen = []
    early = settings.model_copy(update={"max_chunks": 2})
    with pytest.raises(IngestionError) as error:
        extract_chunks(folder, count_tokens, early, lambda *event: seen.append(event))
    assert str(error.value) == "This repository has about 5 chunks; the limit is 2"
    assert len(seen) == 2


def test_exactly_at_chunk_limit_is_allowed(clone, settings, count_tokens):
    settings = settings.model_copy(update={"max_chunks": 3})
    folder = clone({f"{i}.py": b"x = 1\n" for i in range(3)})
    assert len(extract_chunks(folder, count_tokens, settings).chunks) == 3


def test_extract_cancelled(clone, settings, count_tokens):
    cancel = threading.Event()
    folder = clone({f"{i}.py": b"x = 1\n" for i in range(5)})
    seen = []

    def progress(*event):
        seen.append(event)
        cancel.set()

    with pytest.raises(IngestionCancelled):
        extract_chunks(folder, count_tokens, settings, progress, cancel)
    assert len(seen) == 1


def test_tokenizer_download_failure(settings, monkeypatch):
    import huggingface_hub

    def fail(*args, **kwargs):
        raise ConnectionError("offline")

    monkeypatch.setattr(huggingface_hub, "hf_hub_download", fail)
    with pytest.raises(IngestionError, match="Could not download the embedding model"):
        ingestion.load_token_counter(settings)
