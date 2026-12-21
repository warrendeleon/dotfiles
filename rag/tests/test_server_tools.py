"""MCP tools answer with a message when a service fails, and index_file applies the watcher's exclusions."""

from __future__ import annotations

from pathlib import Path

import pytest

import src.server as server
from src.queue_db import JobQueue
from src.watcher import EXCLUDED_PROJECT_SUFFIXES


@pytest.fixture
def broken_store(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Store() that cannot open, for example because the embedder is missing."""
    monkeypatch.setattr(server, "_store", None)

    def cannot_open() -> None:
        raise ImportError("No module named 'torch'")

    monkeypatch.setattr(server, "Store", cannot_open)


@pytest.mark.parametrize(
    "call",
    [
        lambda: server.search("anything"),
        lambda: server.get_chunks(["abc"]),
        lambda: server.get_context("anything"),
    ],
    ids=["search", "get_chunks", "get_context"],
)
def test_tool_returns_a_message_when_the_store_cannot_open(broken_store, call) -> None:
    out = call()
    assert isinstance(out, str)
    assert out


@pytest.mark.parametrize(
    "call",
    [server.get_indexing_status, server.get_failed_jobs],
    ids=["get_indexing_status", "get_failed_jobs"],
)
def test_queue_tools_return_a_message_when_the_queue_fails(monkeypatch: pytest.MonkeyPatch, call) -> None:
    class BrokenQueue:
        def stats(self):
            raise RuntimeError("database is locked")

        def get_failed_jobs(self, limit: int = 20):
            raise RuntimeError("database is locked")

    monkeypatch.setattr(server, "_queue", BrokenQueue())
    out = call()
    assert out == "Job queue unavailable."


@pytest.mark.parametrize("suffix", EXCLUDED_PROJECT_SUFFIXES)
def test_index_file_refuses_every_project_the_watcher_excludes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, suffix: str
) -> None:
    root = tmp_path / ".claude"
    project = root / "projects" / f"-home-user-{suffix}"
    project.mkdir(parents=True)
    transcript = project / "s.jsonl"
    transcript.write_text("{}\n")
    queue = JobQueue(db_path=tmp_path / "q.db")
    monkeypatch.setattr(server, "_ALLOWED_ROOTS", (root.resolve(),))
    monkeypatch.setattr(server, "_queue", queue)

    out = server.index_file(str(transcript))

    assert not out.startswith("Queued")
    assert queue.stats() == {}


def test_index_file_still_queues_an_ordinary_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / ".claude"
    project = root / "projects" / "-home-user-app"
    project.mkdir(parents=True)
    transcript = project / "s.jsonl"
    transcript.write_text("{}\n")
    queue = JobQueue(db_path=tmp_path / "q.db")
    monkeypatch.setattr(server, "_ALLOWED_ROOTS", (root.resolve(),))
    monkeypatch.setattr(server, "_queue", queue)

    assert server.index_file(str(transcript)).startswith("Queued")
