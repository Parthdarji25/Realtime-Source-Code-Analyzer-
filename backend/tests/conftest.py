import socket
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings  # noqa: E402


@pytest.fixture(autouse=True)
def no_network_or_keys(monkeypatch):
    """Tests may only reach this computer, and never see real settings."""
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    real_connect = socket.socket.connect

    def connect(self, address):
        if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "::1"):
            raise AssertionError(f"Test tried to use the network: {address}")
        return real_connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, repo_dir=tmp_path / "repo", db_dir=tmp_path / "db")


class GitFixture:
    """A real local Git repo. Files go straight into Git's database, so it can
    hold names and symlinks that Windows could not store as normal files."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.url = path.as_uri()
        subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)

    def commit(self, files: dict[str, bytes], links: dict[str, str] | None = None) -> str:
        """Replace the whole content with `files` and symlinks; return the SHA."""
        out = [b"commit refs/heads/main\ncommitter T <t@example.com> 0 +0000\ndata 1\nx\n"]
        has_parent = self._git("rev-parse", "-q", "--verify", "refs/heads/main")
        if has_parent:
            out.append(b"from refs/heads/main^0\n")
        out.append(b"deleteall\n")
        entries = [("100644", p, c) for p, c in files.items()]
        entries += [("120000", p, t.encode()) for p, t in (links or {}).items()]
        for mode, path, content in entries:
            quoted = path.replace("\\", "\\\\").replace("\n", "\\n")
            out.append(f'M {mode} inline "{quoted}"\ndata {len(content)}\n'.encode())
            out.append(content + b"\n")
        # Allow names that differ only by case, or that Windows reserves.
        options = ["-c", "core.protectNTFS=false", "-c", "core.ignorecase=false"]
        subprocess.run(
            ["git", "-C", str(self.path), *options, "fast-import", "--quiet"],
            input=b"".join(out),
            check=True,
        )
        return self._git("rev-parse", "refs/heads/main")

    def _git(self, *args: str) -> str:
        command = ["git", "-C", str(self.path), *args]
        return subprocess.run(command, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def git_repo(tmp_path):
    return GitFixture(tmp_path / "source")
