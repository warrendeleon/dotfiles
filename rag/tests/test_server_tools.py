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
    ("call", "lead"),
    [
        (lambda: server.search("anything"), "Search failed"),
        (lambda: server.get_chunks(["abc"]), "Failed to fetch chunks"),
        (lambda: server.get_context("anything"), "Context lookup failed"),
    ],
    ids=["search", "get_chunks", "get_context"],
)
def test_tool_returns_a_message_when_the_store_cannot_open(broken_store, call, lead) -> None:
    out = call()
    assert out.startswith(lead)
    assert "No module named 'torch'" in out  # the cause reaches the caller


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


@pytest.mark.parametrize("suffix", EXCLUDED_PROJECT_SUFFIXES)
def test_index_file_refuses_a_neutral_symlink_to_an_excluded_transcript(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, suffix: str
) -> None:
    root = tmp_path / ".claude"
    excluded = root / "projects" / f"-home-user-{suffix}" / "s.jsonl"
    excluded.parent.mkdir(parents=True)
    excluded.write_text("{}\n")
    ordinary = root / "projects" / "-home-user-app" / "s.jsonl"
    ordinary.parent.mkdir(parents=True)
    ordinary.write_text("{}\n")
    link = root / "projects" / "-home-user-notes" / "note.jsonl"
    link.parent.mkdir(parents=True)
    link.symlink_to(excluded)
    fine_link = root / "projects" / "-home-user-notes" / "fine.jsonl"
    fine_link.symlink_to(ordinary)
    queue = JobQueue(db_path=tmp_path / "q.db")
    monkeypatch.setattr(server, "_ALLOWED_ROOTS", (root.resolve(),))
    monkeypatch.setattr(server, "_queue", queue)

    out = server.index_file(str(link))

    assert not out.startswith("Queued")
    assert queue.stats() == {}
    assert server.index_file(str(fine_link)).startswith("Queued")  # a link to an ordinary transcript still works


def test_status_does_not_claim_that_no_jobs_were_submitted_after_pruning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transcript = tmp_path / ".claude" / "projects" / "-home-user-app" / "s.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text("{}\n")
    queue = JobQueue(db_path=tmp_path / "q.db")
    monkeypatch.setattr(server, "_queue", queue)
    job_id = queue.enqueue(str(transcript), "conversation", priority=10)
    (job,) = queue.dequeue()
    queue.complete(job.id, job.file_hash)
    with queue._conn() as conn:  # older than the indexer's 24-hour cleanup cut-off
        conn.execute("UPDATE jobs SET created_at = created_at - ?", (25 * 3600,))
    assert queue.clear_completed(older_than_hours=24) == 1

    out = server.get_indexing_status()

    assert job_id
    assert out.startswith("Queue is empty.")
    assert "No pending, processing, completed or failed jobs on record." in out
    assert "No jobs have been submitted" not in out


# --- the embedder is unreachable ----------------------------------------------

@pytest.fixture
def ollama_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A store on the default Ollama embedder whose server can be switched off."""
    import io
    import json
    import urllib.error

    import src.store as store_module
    from src.store import Store

    monkeypatch.setattr(store_module, "_load_embedding_model", lambda: "test-embed:1b")
    monkeypatch.setattr(store_module, "OLLAMA_RETRY_DELAY", 0)
    state = {"up": True}

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def urlopen(req, timeout=None):
        if not state["up"]:
            raise urllib.error.URLError("connection refused")
        return Response(json.dumps({"embeddings": [[1.0, 0.0, 0.0]]}).encode())

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    store = Store(db_path=tmp_path / "chroma")
    store.upsert("wiki", "page:0", "retry policy is four attempts", {"file_path": "/wiki/p.md"})
    monkeypatch.setattr(server, "_store", store)
    return state


def test_search_names_the_model_and_command_when_ollama_is_down(ollama_store) -> None:
    ollama_store["up"] = False

    out = server.search("completely unrelated words")

    assert out.startswith("Search failed")
    assert "test-embed:1b" in out
    assert "ollama pull test-embed:1b" in out


def test_get_context_names_the_model_and_command_when_ollama_is_down(ollama_store) -> None:
    ollama_store["up"] = False

    out = server.get_context("completely unrelated words")

    assert "test-embed:1b" in out and "ollama pull test-embed:1b" in out


def test_search_keeps_keyword_hits_and_says_semantic_search_is_off(ollama_store) -> None:
    ollama_store["up"] = False

    out = server.search("retry")

    assert "retry policy is four attempts" in out
    assert "keyword matches only" in out
    assert "ollama pull test-embed:1b" in out


def test_search_has_no_warning_when_ollama_is_up(ollama_store) -> None:
    out = server.search("retry")

    assert "keyword matches only" not in out
    assert "Search failed" not in out
