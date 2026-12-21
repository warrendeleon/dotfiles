"""The worker loop never leaves a claimed job stranded in 'processing'."""

from __future__ import annotations

from pathlib import Path

import pytest

import src.indexer as indexer_mod
from src.indexer import Indexer
from src.queue_db import JobQueue


@pytest.fixture
def queue(tmp_path: Path) -> JobQueue:
    q = JobQueue(db_path=tmp_path / "q.db")
    convo = tmp_path / "s.jsonl"
    convo.write_text("x\n")
    q.enqueue(str(convo), "conversation")
    return q


def _run_one_pass(indexer: Indexer, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the loop until its first sleep, with only the gates the test sets closed."""
    indexer._watchdog_started = True  # keep the watchdog thread out of the test
    monkeypatch.setattr(indexer, "_should_pause", lambda: False)
    monkeypatch.setattr(indexer, "_speech_active", lambda: False)
    monkeypatch.setattr(indexer, "_should_throttle", lambda: False)

    def stop(_seconds: float) -> None:
        indexer._running = False

    monkeypatch.setattr(indexer_mod.time, "sleep", stop)
    monkeypatch.setattr(indexer_mod.signal, "signal", lambda *args: None)
    indexer.run()


def test_gate_closing_after_dequeue_returns_the_job(queue: JobQueue, monkeypatch: pytest.MonkeyPatch) -> None:
    indexer = Indexer(store=object(), queue=queue)
    answers = iter([False, True])  # outer check open, inner check closed
    monkeypatch.setattr(indexer, "_session_active", lambda: next(answers, True))

    _run_one_pass(indexer, monkeypatch)

    assert queue.stats() == {"pending": 1}
    job = queue.dequeue()[0]
    assert job.attempts == 1  # the aborted claim did not use up an attempt


def test_release_gives_the_attempt_back(queue: JobQueue) -> None:
    job = queue.dequeue()[0]
    assert job.attempts == 1

    queue.release(job.id)

    assert queue.stats() == {"pending": 1}
    assert queue.dequeue()[0].attempts == 1


def test_release_leaves_a_finished_job_alone(queue: JobQueue) -> None:
    job = queue.dequeue()[0]
    queue.complete(job.id, job.file_hash)

    queue.release(job.id)

    assert queue.stats() == {"completed": 1}
