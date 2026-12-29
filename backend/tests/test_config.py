import pytest
from pydantic import ValidationError

from app.config import DEFAULT_EMBEDDING_REVISION, Settings


def test_defaults():
    settings = Settings(_env_file=None)
    assert settings.groq_api_key is None
    assert settings.groq_chat_model == "openai/gpt-oss-120b"
    assert settings.embedding_model == "BAAI/bge-small-en-v1.5"
    assert settings.embedding_revision == DEFAULT_EMBEDDING_REVISION
    assert (settings.max_python_files, settings.max_file_bytes) == (2_000, 1_000_000)
    assert (settings.max_chunks, settings.clone_timeout_seconds) == (5_000, 120)


def test_limits_come_from_environment(monkeypatch):
    monkeypatch.setenv("MAX_CHUNKS", "7")
    assert Settings(_env_file=None).max_chunks == 7


def test_key_is_hidden_when_printed(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_secret")
    settings = Settings(_env_file=None)
    assert settings.groq_api_key.get_secret_value() == "gsk_secret"
    assert "gsk_secret" not in f"{settings!r} {settings} {settings.model_dump()}"


@pytest.mark.parametrize("value", ["0", "-1", "private-text"])
def test_bad_limit_is_rejected_without_echoing_it(monkeypatch, value):
    monkeypatch.setenv("MAX_CHUNKS", value)
    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None)
    assert "private-text" not in str(error.value)


def test_chunks_cannot_be_set_above_model_limit(monkeypatch):
    monkeypatch.setenv("MAX_CHUNK_TOKENS", "511")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)
