"""Settings and limits, read from the environment or backend/.env."""

import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# These are read when the libraries are first imported, so they are set here.
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ["ANONYMIZED_TELEMETRY"] = "False"  # Chroma
for _name in ("LANGSMITH_TRACING", "LANGSMITH_TRACING_V2", "LANGCHAIN_TRACING", "LANGCHAIN_TRACING_V2"):
    os.environ[_name] = "false"
# Lets us show our own message when Git is missing, instead of failing on import.
os.environ.setdefault("GIT_PYTHON_REFRESH", "quiet")

BACKEND_DIR = Path(__file__).resolve().parent.parent

DEFAULT_EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"
# Pinned so that the downloaded files cannot change without a code change.
DEFAULT_EMBEDDING_REVISION = "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        hide_input_in_errors=True,
    )

    groq_api_key: SecretStr | None = None
    groq_chat_model: str = "openai/gpt-oss-120b"
    embedding_model: str = DEFAULT_EMBEDDING_MODEL

    repo_dir: Path = BACKEND_DIR / "repo"
    db_dir: Path = BACKEND_DIR / "db"

    max_python_files: int = Field(default=2_000, gt=0)
    max_file_bytes: int = Field(default=1_000_000, gt=0)
    max_chunks: int = Field(default=5_000, gt=0)
    clone_timeout_seconds: float = Field(default=120, gt=0)

    # The embedding model reads 512 tokens, two of which are its own markers.
    max_chunk_tokens: int = Field(default=450, gt=0, le=510)
    max_chunk_chars: int = Field(default=2_000, gt=0)
    embedding_batch_size: int = Field(default=16, gt=0)

    retrieval_k: int = Field(default=8, gt=0)
    max_message_chars: int = Field(default=4_000, gt=0)
    max_history_exchanges: int = Field(default=4, gt=0)
    max_sessions: int = Field(default=100, gt=0)
    # For a whole question: rewriting, history, code and answer. Groq's free
    # limit is 8,000 a minute.
    max_question_tokens: int = Field(default=7_000, ge=3_000)
    max_answer_tokens: int = Field(default=1_500, gt=0)
    max_rewrite_tokens: int = Field(default=300, gt=0)
    groq_timeout_seconds: float = Field(default=30, gt=0)

    @property
    def embedding_revision(self) -> str:
        if self.embedding_model == DEFAULT_EMBEDDING_MODEL:
            return DEFAULT_EMBEDDING_REVISION
        return "main"


@lru_cache
def get_settings() -> Settings:
    return Settings()
