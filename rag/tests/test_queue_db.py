"""Job queue lifecycle: changes while a job runs, crashes and retries."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.queue_db import JobQueue


@pytest.fixture
def queue(tmp_path: Path) -> JobQueue:
    return JobQueue(db_path=tmp_path / "q.db")


def test_change_during_processing_is_queued_again(queue: JobQueue, tmp_path: Path) -> None:
    """A file that grows while its job runs must be indexed again."""
    convo = tmp_path / "s.jsonl"
    convo.write_text("v1\n")
    queue.enqueue(str(convo), "conversation", priority=10)
    job = queue.dequeue()[0]  # the indexer claims v1

    convo.write_text("v1\nv2\n")  # the session writes its last turn
    queue.enqueue(str(convo), "conversation", priority=10)  # watcher event, job in flight
    queue.complete(job.id, job.file_hash)  # the indexer finishes v1

    again = queue.dequeue()
    assert [j.id for j in again] == [job.id]
    assert again[0].attempts == 1  # a fresh run, not a retry of a failure


def test_unchanged_file_completes_and_is_not_queued_again(queue: JobQueue, tmp_path: Path) -> None:
    convo = tmp_path / "s.jsonl"
    convo.write_text("v1\n")
    queue.enqueue(str(convo), "conversation")
    job = queue.dequeue()[0]

    queue.complete(job.id, job.file_hash)

    assert queue.stats() == {"completed": 1}
    assert queue.enqueue(str(convo), "conversation") is None


def test_second_change_after_requeue_is_still_one_job(queue: JobQueue, tmp_path: Path) -> None:
    convo = tmp_path / "s.jsonl"
    convo.write_text("v1\n")
    queue.enqueue(str(convo), "conversation")
    job = queue.dequeue()[0]
    convo.write_text("v1\nv2\n")
    queue.enqueue(str(convo), "conversation")
    queue.complete(job.id, job.file_hash)

    second = queue.dequeue()[0]
    queue.complete(second.id, second.file_hash)

    assert queue.stats() == {"completed": 1}
    assert queue.dequeue() == []


def test_job_that_keeps_killing_the_process_ends_as_failed(queue: JobQueue, tmp_path: Path) -> None:
    """A crash never calls fail(); recover_stale must still count the attempt."""
    convo = tmp_path / "s.jsonl"
    convo.write_text("x\n")
    queue.enqueue(str(convo), "conversation")

    for _ in range(10):  # claim, die, restart
        if not queue.dequeue():
            break
        queue.recover_stale()

    assert queue.stats() == {"failed": 1}
    failed = queue.get_failed_jobs()[0]
    assert failed["attempts"] == failed["max_attempts"]
    assert "stale" in failed["error"]


def test_recover_stale_requeues_a_job_with_attempts_left(queue: JobQueue, tmp_path: Path) -> None:
    convo = tmp_path / "s.jsonl"
    convo.write_text("x\n")
    queue.enqueue(str(convo), "conversation")
    queue.dequeue()

    assert queue.recover_stale() == 1

    assert queue.stats() == {"pending": 1}
