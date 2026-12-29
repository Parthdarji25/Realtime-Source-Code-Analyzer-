"""Shapes of the requests the server accepts and the events it streams."""

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.ingestion import validate_repo_url


class IngestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repo_url: str

    @field_validator("repo_url")
    @classmethod
    def must_be_github_repo(cls, value: str) -> str:
        return validate_repo_url(value).url


class ChatRequest(BaseModel):
    """The message length limit is configurable, so the route checks it."""

    model_config = ConfigDict(extra="forbid")

    repo_id: str = Field(min_length=1, max_length=64)
    session_id: str = Field(min_length=1, max_length=64)
    message: str

    @field_validator("message")
    @classmethod
    def must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Enter a question")
        return value.strip()


# --- POST /chatbot events: progress, then done or error ---


class ProgressEvent(BaseModel):
    stage: str
    message: str
    current: int
    total: int


class IngestDoneEvent(BaseModel):
    repo_id: str
    files: int
    chunks: int
    skipped: int


# --- POST /get events: token, then sources, then done; or error ---


class TokenEvent(BaseModel):
    text: str


class Source(BaseModel):
    path: str
    start_line: int
    end_line: int


class ErrorEvent(BaseModel):
    message: str
    can_retry: bool = True
    wait_seconds: int = 0  # before trying again
