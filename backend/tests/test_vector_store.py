import errno
import os
import threading
from functools import partial
from typing import Any

import pytest
from langchain_core.embeddings import DeterministicFakeEmbedding

from app import vector_store
from app.ingestion import (
    IngestionCancelled,
    IngestionError,
    clone_repo,
    validate_repo_url,
)
from app.vector_store import DatabaseInUse, VectorStore, index_repository, lock_database

REF = validate_repo_url("https://github.com/demo/shop")
OTHER = validate_repo_url("https://github.com/demo/other")


class CountingEmbeddings(DeterministicFakeEmbedding):
    """Fake embeddings: the same text always gives the same numbers."""

    size: int = 8
    embedded: list[str] = []
    fail_after: int | None = None
    error: Any = RuntimeError("secret detail")

    def embed_documents(self, texts):
        if self.fail_after is not None and len(self.embedded) >= self.fail_after:
            raise self.error
        self.embedded.extend(texts)
        return super().embed_documents(texts)


@pytest.fixture
def make_store(settings):
    stores = []

    def make(embeddings=None, **changes):
        new_settings = settings.model_copy(update={"embedding_batch_size": 2, **changes})
        fake = embeddings or CountingEmbeddings(embedded=[])
        stores.append(VectorStore(new_settings, fake, count_tokens=lambda text: len(text.split())))
        return stores[-1]

    yield make
    for store in stores:
        store.close()


@pytest.fixture
def index(git_repo):
    """index_repository, but cloning the local fixture instead of GitHub."""

    def clone(url, folder, settings, cancel=None):
        return clone_repo(git_repo.url, folder, settings, cancel, allowed_protocol="file")

    return partial(index_repository, clone=clone)


def files(count, text="x"):
    return {f"f{i}.py": f"{text}{i} = {i}\n".encode() for i in range(count)}


def saved(store, info):
    data = store._client.get_collection(info.collection, embedding_function=None).get()
    return sorted(zip((m["path"] for m in data["metadatas"]), data["documents"], strict=True))


def names(store):
    return [c.name for c in store._client.list_collections()]


def test_index_saves_chunks_with_lines(git_repo, make_store, index, settings):
    sha = git_repo.commit({"pkg/a.py": b"\n\ndef a():\n    return 1\n", "empty.py": b""})
    store, seen = make_store(), []
    info = index(REF, store, lambda *event: seen.append(event))
    assert (info.sha, info.repo, info.files, info.chunks, info.skipped) == (sha, "demo/shop", 1, 1, 1)
    data = store._client.get_collection(info.collection, embedding_function=None).get()
    assert data["metadatas"] == [{"path": "pkg/a.py", "start_line": 3, "end_line": 4}]
    assert data["documents"] == ["def a():\n    return 1"]
    assert [event[0] for event in seen] == ["clone", "clone", "split", "embed"]
    assert list(settings.repo_dir.iterdir()) == []


def test_progress_after_each_batch(git_repo, make_store, index):
    git_repo.commit(files(5))
    seen = []
    index(REF, make_store(), lambda *event: seen.append(event))
    assert [event[2:] for event in seen if event[0] == "embed"] == [(2, 5), (4, 5), (5, 5)]


def test_reingest_reuses_index(git_repo, make_store, index):
    git_repo.commit(files(3))
    store, seen = make_store(), []
    first = index(REF, store)
    embedded = len(store.get_embeddings().embedded)
    second = index(REF, store, lambda *event: seen.append(event))
    assert second == first
    assert len(store.get_embeddings().embedded) == embedded == 3
    assert len(saved(store, second)) == 3  # no duplicates
    assert seen[-1][:2] == ("reuse", "Using the existing index")


def test_rebuild_on_new_sha(git_repo, make_store, index):
    git_repo.commit(files(3, "old"))
    store = make_store()
    first = index(REF, store)
    sha = git_repo.commit(files(2, "new"))
    second = index(REF, store)
    assert second.sha == sha != first.sha
    assert saved(store, second) == [("f0.py", "new0 = 0"), ("f1.py", "new1 = 1")]
    assert names(store) == [second.collection]  # the old one is gone


def test_rebuild_on_model_change(git_repo, make_store, index):
    git_repo.commit(files(2))
    old_store = make_store()
    old = index(REF, old_store)
    store = make_store(CountingEmbeddings(size=4, embedded=[]), embedding_model="other/model")
    assert store.find_index(REF.repo_id) is None  # never searched with another model
    assert names(store) == [old.collection]  # but kept until its replacement is ready
    new = index(REF, store)
    assert new.embedding_model == "other/model@main"
    assert names(store) == [new.collection]


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (RuntimeError("secret detail"), "Could not build the index. Try again"),
        (OSError(errno.ENOSPC, "x"), "The disk is full. Free some space and try again"),
    ],
)
def test_failed_rebuild_keeps_old_index(git_repo, make_store, index, settings, error, reason):
    git_repo.commit(files(3, "old"))
    first = index(REF, make_store())
    git_repo.commit(files(5, "new"))
    store = make_store(CountingEmbeddings(embedded=[], fail_after=2, error=error))
    with pytest.raises(IngestionError) as caught:
        index(REF, store)
    assert str(caught.value) == f"{reason}. The previous index is still available"
    assert store.find_index(REF.repo_id) == first
    assert len(saved(store, first)) == 3
    unfinished = [name for name in names(store) if name != first.collection]
    assert len(unfinished) == (0 if reason.startswith("The disk") else 1)
    assert list(settings.repo_dir.iterdir()) == []


def test_first_build_failure_does_not_mention_old_index(git_repo, make_store, index):
    git_repo.commit(files(3))
    store = make_store(CountingEmbeddings(embedded=[], fail_after=0))
    with pytest.raises(IngestionError) as caught:
        index(REF, store)
    assert str(caught.value) == "Could not build the index. Try again"
    assert store.find_index(REF.repo_id) is None


def test_database_full(git_repo, make_store, index, monkeypatch):
    git_repo.commit(files(3))

    def full(*args, **kwargs):
        raise RuntimeError("Error executing: (code: 13) database or disk is full")

    monkeypatch.setattr(vector_store.chromadb.Collection, "add", full)
    store = make_store()
    with pytest.raises(IngestionError, match="^The disk is full"):
        index(REF, store)
    assert names(store) == []  # gives the space back


def test_cancel_stops_after_batch_and_leaves_index_incomplete(git_repo, make_store, index, settings):
    git_repo.commit(files(6))
    store, cancel = make_store(), threading.Event()

    def progress(stage, *_):
        if stage == "embed":
            cancel.set()

    with pytest.raises(IngestionCancelled):
        index(REF, store, progress, cancel)
    assert len(store.get_embeddings().embedded) == 2  # one batch only
    assert len(names(store)) == 1
    assert store.find_index(REF.repo_id) is None
    assert list(settings.repo_dir.iterdir()) == []
    done = index(REF, store)  # trying again replaces the unfinished one
    assert names(store) == [done.collection]


def interrupt(index, store):
    """Stop an analysis after its first batch, as closing the page does."""
    cancel = threading.Event()
    with pytest.raises(IngestionCancelled):
        index(REF, store, lambda stage, *_: stage == "embed" and cancel.set(), cancel)


def vectors(store, info):
    data = store._client.get_collection(info.collection, embedding_function=None).get(
        include=["documents", "embeddings"]
    )
    return {t: list(v) for t, v in zip(data["documents"], data["embeddings"], strict=True)}


def test_interrupted_analysis_continues(git_repo, make_store, index):
    git_repo.commit(files(7))
    first = make_store()
    interrupt(index, first)
    first.close()

    store, seen = make_store(), []
    store.cleanup()  # a restart does not lose the finished part
    done = index(REF, store, lambda *event: seen.append(event))
    assert store.get_embeddings().embedded == [f"x{i} = {i}" for i in range(2, 7)]
    assert ("unchanged", "Reusing 2 unchanged chunks", 1, 1) in seen
    assert [e[2:] for e in seen if e[0] == "embed"] == [(4, 7), (6, 7), (7, 7)]
    assert len(saved(store, done)) == 7
    assert names(store) == [done.collection]


def test_interrupted_twice_keeps_all_finished_work(git_repo, make_store, index):
    git_repo.commit(files(6))
    store = make_store()
    interrupt(index, store)
    interrupt(index, store)
    assert len(names(store)) == 1  # the second includes the first
    index(REF, store)
    assert len(store.get_embeddings().embedded) == 6  # nothing was embedded twice


def test_failed_build_continues(git_repo, make_store, index):
    git_repo.commit(files(5))
    with pytest.raises(IngestionError):
        index(REF, make_store(CountingEmbeddings(embedded=[], fail_after=2)))
    store = make_store()
    index(REF, store)
    assert len(store.get_embeddings().embedded) == 3


def test_new_commit_embeds_only_changed_chunks(git_repo, make_store, index):
    code = files(4)
    git_repo.commit(code)
    store = make_store()
    index(REF, store)
    store.get_embeddings().embedded.clear()

    # One file changes, one goes, one moves down its file, and one is new.
    code["f0.py"] = b"changed = 1\n"
    del code["f1.py"]
    code["f2.py"] = b"\n\n\n" + code["f2.py"]
    code["new.py"] = b"new = 1\n"
    git_repo.commit(code)
    info = index(REF, store)
    assert sorted(store.get_embeddings().embedded) == ["changed = 1", "new = 1"]
    assert saved(store, info) == [
        ("f0.py", "changed = 1"), ("f2.py", "x2 = 2"), ("f3.py", "x3 = 3"), ("new.py", "new = 1"),
    ]
    data = store._client.get_collection(info.collection, embedding_function=None).get()
    line = {m["path"]: m["start_line"] for m in data["metadatas"]}
    assert line["f2.py"] == 4 and line["f3.py"] == 1  # reused, but with today's lines


def test_reused_index_equals_a_fresh_one(git_repo, make_store, index, tmp_path):
    git_repo.commit(files(5))
    store = make_store()
    interrupt(index, store)
    fresh = make_store(db_dir=tmp_path / "fresh")
    reused, new = index(REF, store), index(REF, fresh)
    assert saved(store, reused) == saved(fresh, new)
    copied, original = vectors(store, reused), vectors(fresh, new)
    assert copied.keys() == original.keys()
    for text in copied:  # Chroma rounds in the seventh digit
        assert copied[text] == pytest.approx(original[text], rel=1e-6)
    found = [
        [d.page_content for d in s.retrieve(REF.repo_id, "x3 = 3")] for s in (store, fresh)
    ]
    assert found[0] == found[1]


def test_nothing_to_embed_does_not_load_the_model(git_repo, make_store, index, monkeypatch):
    git_repo.commit(files(3))
    store = make_store()
    index(REF, store)
    git_repo.commit({**files(3), "README.md": b"new"})
    monkeypatch.setattr(store, "get_embeddings", lambda *_: pytest.fail("model was loaded"))
    assert index(REF, store).chunks == 3


def test_other_models_and_repos_are_not_reused(git_repo, make_store, index):
    git_repo.commit(files(3))
    index(REF, make_store())
    store = make_store(CountingEmbeddings(size=4, embedded=[]), embedding_model="other/model")
    index(REF, store)
    assert len(store.get_embeddings().embedded) == 3
    index(OTHER, store)
    assert len(store.get_embeddings().embedded) == 6


def test_damaged_unfinished_index_is_ignored(git_repo, make_store, index, monkeypatch):
    git_repo.commit(files(4))
    store = make_store()
    interrupt(index, store)
    store.get_embeddings().embedded.clear()

    def broken(self, *args, **kwargs):
        raise RuntimeError("damaged")

    with monkeypatch.context() as patch:
        patch.setattr(vector_store.chromadb.Collection, "get", broken)
        info = index(REF, store)
    assert len(store.get_embeddings().embedded) == 4
    assert len(saved(store, info)) == 4


def test_only_one_server_per_database(settings):
    with lock_database(settings):
        with pytest.raises(DatabaseInUse, match="already running"):
            with lock_database(settings):
                pass
        other = settings.model_copy(update={"db_dir": settings.db_dir / "other"})
        with lock_database(other):
            pass
    with lock_database(settings):  # released, although the file still exists
        assert (settings.db_dir / "server.lock").exists()


def test_incomplete_index_ignored_after_restart(git_repo, make_store, index, settings):
    """A crash is copied by leaving an unfinished index and an old clone behind."""
    git_repo.commit(files(3, "old"))
    first_store = make_store()
    good = index(REF, first_store)
    git_repo.commit(files(6, "new"))
    cancel = threading.Event()
    with pytest.raises(IngestionCancelled):
        index(REF, first_store, lambda stage, *_: stage == "embed" and cancel.set(), cancel)
    assert len(names(first_store)) == 2
    leftover = settings.repo_dir / "clone-crashed"
    leftover.mkdir()
    first_store.close()

    restarted = make_store()
    assert restarted.find_index(REF.repo_id) == good
    restarted.cleanup()
    assert len(names(restarted)) == 2  # kept, to continue from
    assert restarted.find_index(REF.repo_id) == good
    assert len(saved(restarted, good)) == 3
    assert not leftover.exists()


def test_crash_between_switch_and_delete(git_repo, make_store, index, monkeypatch):
    git_repo.commit(files(2, "old"))
    store = make_store()
    index(REF, store)
    git_repo.commit(files(2, "new"))
    with monkeypatch.context() as patch:
        patch.setattr(VectorStore, "_delete_collections", lambda *args, **kwargs: None)
        new = index(REF, store)
    assert len(names(store)) == 2
    assert store.find_index(REF.repo_id) == new
    store.cleanup()
    assert names(store) == [new.collection]


def test_cleanup_removes_unfinished_index_of_another_model(git_repo, make_store, index):
    git_repo.commit(files(4))
    interrupt(index, make_store())
    store = make_store(embedding_model="other/model")
    store.cleanup()
    assert names(store) == []


def test_cleanup_removes_only_unused_folders(git_repo, make_store, index, settings):
    git_repo.commit(files(2))
    store = make_store()
    info = index(REF, store)
    unused = settings.db_dir / "512962ab-e52c-4294-8b30-9336833493c6"
    unrelated = settings.db_dir / "notes"
    unused.mkdir(), unrelated.mkdir()
    in_use = [p for p in settings.db_dir.iterdir() if p.is_dir() and p not in (unused, unrelated)]
    store.cleanup()
    assert in_use and all(p.exists() for p in in_use)
    assert unrelated.exists() and not unused.exists()
    assert len(saved(store, info)) == 2


def test_repos_are_separate(git_repo, make_store, index):
    git_repo.commit(files(2, "shop"))
    store = make_store()
    shop = index(REF, store)
    git_repo.commit(files(2, "other"))
    other = index(OTHER, store)
    store.cleanup()
    assert shop.collection != other.collection
    assert store.find_index(REF.repo_id) == shop
    assert all(text.startswith("shop") for _, text in saved(store, shop))
    assert all(text.startswith("other") for _, text in saved(store, other))


def test_repo_isolation(git_repo, make_store, index):
    """The same question only ever finds code from the chosen repo."""
    git_repo.commit(files(8, "shop"))
    store = make_store(retrieval_k=3)
    index(REF, store)
    git_repo.commit(files(8, "other"))
    index(OTHER, store)
    for ref, word in ((REF, "shop"), (OTHER, "other")):
        found = store.retrieve(ref.repo_id, "other0 = 0")
        assert len(found) == 3
        assert all(d.page_content.startswith(word) for d in found)
        assert set(found[0].metadata) == {"path", "start_line", "end_line"}
    assert store.retrieve("unknown", "x") == []


def test_retrieve_during_a_rebuild(git_repo, make_store, index, monkeypatch):
    """The index is replaced between choosing it and searching it."""
    git_repo.commit(files(2, "old"))
    store = make_store()
    old = index(REF, store)
    git_repo.commit(files(2, "new"))
    new = index(REF, store)
    answers = iter([old, new])
    monkeypatch.setattr(store, "find_index", lambda repo_id: next(answers))
    assert {d.page_content for d in store.retrieve(REF.repo_id, "x")} == {"new0 = 0", "new1 = 1"}


def test_long_question_is_not_cut(make_store):
    asked = []

    class Recorder(CountingEmbeddings):
        def embed_query(self, text):
            asked.append(text)
            return [float(len(asked)), 0.0]

    store = make_store(Recorder(embedded=[]))
    words = [f"word{i}" for i in range(1200)]
    vector = store._embed_question(" ".join(words))
    assert " ".join(asked).split() == words
    assert len(asked) == 3 and all(len(text.split()) <= 510 for text in asked)
    assert vector == [2.0, 0.0]  # the average of 1, 2 and 3


def test_restart_keeps_index_without_history(git_repo, make_store, index, settings):
    from app.chat import ChatService, Exchange

    git_repo.commit(files(2))
    store = make_store()
    index(REF, store)
    service = ChatService(settings, store)
    service.memory.add("s", REF.repo_id, Exchange("q", "a"))
    store.close()
    restarted = make_store()
    assert len(restarted.retrieve(REF.repo_id, "x0")) == 2
    assert ChatService(settings, restarted).memory.get("s", REF.repo_id) == []


def test_chunk_limit_before_embedding(git_repo, make_store, index):
    git_repo.commit(files(5))
    store = make_store(max_chunks=4)
    with pytest.raises(IngestionError, match="has 5 chunks; the limit is 4"):
        index(REF, store)
    assert store.get_embeddings().embedded == []
    assert names(store) == []


def test_telemetry_and_tracing_disabled(make_store):
    from huggingface_hub import constants
    from langsmith.utils import tracing_is_enabled

    assert make_store()._client.get_settings().anonymized_telemetry is False
    assert constants.HF_HUB_DISABLE_TELEMETRY
    assert not tracing_is_enabled()
    assert os.environ["LANGCHAIN_TRACING_V2"] == "false"


# --- Embedding model (nothing is downloaded here) ---


@pytest.fixture
def fake_hub(tmp_path, monkeypatch):
    """Stands in for Hugging Face. `calls` records every request."""
    import huggingface_hub

    folder = tmp_path / "model"
    folder.mkdir()
    calls = []

    def snapshot_download(repo, **options):
        calls.append(options)
        if not options["local_files_only"]:
            (folder / "modules.json").touch()
            (folder / "model.safetensors").touch()
        return str(folder)

    monkeypatch.setattr(huggingface_hub, "snapshot_download", snapshot_download)
    return folder, calls


def test_model_download_progress(settings, fake_hub, monkeypatch):
    _, calls = fake_hub
    monkeypatch.setattr(vector_store, "_open_model", lambda path, settings: "model")
    seen = []
    assert vector_store.load_embedding_model(settings, lambda *e: seen.append(e)) == "model"
    assert seen[0] == ("model", "Downloading the embedding model (first use only)", 0, 1)
    assert [c["local_files_only"] for c in calls] == [True, False]
    calls.clear(), seen.clear()
    vector_store.load_embedding_model(settings, lambda *e: seen.append(e))
    assert [event[1] for event in seen] == ["Loading the embedding model"]
    assert [c["local_files_only"] for c in calls] == [True]  # cached: no network


def test_model_download_failure(settings, monkeypatch):
    import huggingface_hub

    def fail(*args, **kwargs):
        raise ConnectionError("offline")

    monkeypatch.setattr(huggingface_hub, "snapshot_download", fail)
    with pytest.raises(IngestionError) as caught:
        vector_store.load_embedding_model(settings)
    assert str(caught.value) == vector_store.MODEL_DOWNLOAD_FAILED


def test_model_loading_is_safe(settings, fake_hub, monkeypatch):
    import langchain_huggingface

    opened = {}
    monkeypatch.setattr(langchain_huggingface, "HuggingFaceEmbeddings", lambda **o: opened.update(o))
    vector_store.load_embedding_model(settings)
    download = fake_hub[1][-1]
    assert len(download["revision"]) == 40  # an exact version, not a moving name
    assert not {"*.py", "*.bin", "*"} & set(download["allow_patterns"])
    assert download["token"] is False
    assert opened["model_kwargs"]["trust_remote_code"] is False
    assert opened["model_kwargs"]["model_kwargs"] == {"use_safetensors": True}
