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


def test_change_during_a_job_with_no_processed_hash_is_queued_again(queue: JobQueue, tmp_path: Path) -> None:
    """Removal jobs target a missing file, so they are claimed with a None hash."""
    page = tmp_path / "page.md"
    queue.enqueue(str(page), "wiki")  # the file is absent: hash None
    job = queue.dequeue()[0]
    assert job.file_hash is None

    page.write_text("back again\n")  # the page reappears while the job runs
    queue.enqueue(str(page), "wiki")
    queue.complete(job.id, job.file_hash)

    assert [j.id for j in queue.dequeue()] == [job.id]


def test_job_with_no_hash_on_either_side_completes(queue: JobQueue, tmp_path: Path) -> None:
    queue.enqueue(str(tmp_path / "missing.md"), "wiki")
    job = queue.dequeue()[0]

    queue.complete(job.id, job.file_hash)

    assert queue.stats() == {"completed": 1}


def test_complete_reads_and_writes_in_one_statement(queue: JobQueue, tmp_path: Path, monkeypatch) -> None:
    """A watcher enqueue cannot slip between a read and a write that are one statement."""
    convo = tmp_path / "s.jsonl"
    convo.write_text("v1\n")
    queue.enqueue(str(convo), "conversation")
    job = queue.dequeue()[0]

    statements: list[str] = []
    real_conn = queue._conn

    class Spy:
        def __init__(self, conn) -> None:
            self._conn = conn

        def execute(self, sql, *args):
            statements.append(sql)
            return self._conn.execute(sql, *args)

    from contextlib import contextmanager

    @contextmanager
    def spying():
        with real_conn() as conn:
            yield Spy(conn)

    monkeypatch.setattr(queue, "_conn", spying)
    queue.complete(job.id, job.file_hash)

    assert len(statements) == 1


def test_change_racing_the_completion_is_never_lost(tmp_path: Path) -> None:
    import threading

    for round_number in range(25):
        q = JobQueue(db_path=tmp_path / f"q{round_number}.db")
        convo = tmp_path / f"s{round_number}.jsonl"
        convo.write_text("v1\n")
        q.enqueue(str(convo), "conversation")
        job = q.dequeue()[0]
        barrier = threading.Barrier(2)

        def writer() -> None:
            convo.write_text("v1\nv2\n")
            barrier.wait()
            q.enqueue(str(convo), "conversation")

        thread = threading.Thread(target=writer)
        thread.start()
        barrier.wait()
        q.complete(job.id, job.file_hash)
        thread.join()

        assert q.dequeue(), f"round {round_number}: the changed file is not queued"
