"""The watcher skips excluded projects, including when a neutrally named symlink points into one."""

from __future__ import annotations

from pathlib import Path

import pytest

import src.watcher as watcher
from src.queue_db import JobQueue
from src.watcher import EXCLUDED_PROJECT_SUFFIXES


@pytest.mark.parametrize("suffix", EXCLUDED_PROJECT_SUFFIXES)
def test_watcher_skips_a_neutral_symlink_to_an_excluded_transcript(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, suffix: str
) -> None:
    projects = tmp_path / ".claude" / "projects"
    excluded = projects / f"-home-user-{suffix}" / "s.jsonl"
    excluded.parent.mkdir(parents=True)
    excluded.write_text("{}\n")
    ordinary = projects / "-home-user-app" / "s.jsonl"
    ordinary.parent.mkdir(parents=True)
    ordinary.write_text("{}\n")
    link = projects / "-home-user-notes" / "note.jsonl"
    link.parent.mkdir(parents=True)
    link.symlink_to(excluded)
    fine_link = projects / "-home-user-notes" / "fine.jsonl"
    fine_link.symlink_to(ordinary)
    monkeypatch.setattr(watcher, "CLAUDE_PROJECTS_DIR", projects.resolve())
    queue = JobQueue(db_path=tmp_path / "q.db")
    w = watcher.Watcher(queue=queue)

    w._handle_event(str(link))
    assert queue.stats() == {}

    w._handle_event(str(fine_link))  # a link to an ordinary transcript is still queued
    assert queue.stats() == {"pending": 1}
