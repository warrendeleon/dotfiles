"""MCP tools return a message instead of raising when a backing service fails."""

from __future__ import annotations

import pytest

import src.server as server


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
