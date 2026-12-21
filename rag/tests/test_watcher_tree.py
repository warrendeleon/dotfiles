"""The watcher only queues transcripts that resolve to a place inside the projects folder."""

from __future__ import annotations

from pathlib import Path

import pytest

import src.watcher as watcher
from src.queue_db import JobQueue


@pytest.fixture
def tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    projects = tmp_path / ".claude" / "projects"
    files = {
        "inside": projects / "-home-user-app" / "a.jsonl",
        "sibling": tmp_path / ".claude" / "projects-old" / "-home-user-app" / "a.jsonl",
        "elsewhere": tmp_path / "elsewhere" / "a.jsonl",
    }
    for path in files.values():
        path.parent.mkdir(parents=True)
        path.write_text("{}\n")
    links = projects / "-home-user-notes"
    links.mkdir()
    for name, target in files.items():
        (links / f"to-{name}.jsonl").symlink_to(target)
    monkeypatch.setattr(watcher, "CLAUDE_PROJECTS_DIR", projects.resolve())
    return {**files, "projects": projects, **{f"link-{n}": links / f"to-{n}.jsonl" for n in files}}


@pytest.mark.parametrize(
    ("which", "queued"),
    [
        ("inside", True),
        ("link-inside", True),
        ("sibling", False),  # a folder whose name only begins like the projects folder
        ("link-sibling", False),
        ("elsewhere", False),
        ("link-elsewhere", False),
        ("projects", False),  # the projects folder itself is not a transcript
    ],
)
def test_watcher_queues_only_paths_that_resolve_inside_the_projects_folder(
    tree: dict[str, Path], tmp_path: Path, which: str, queued: bool
) -> None:
    queue = JobQueue(db_path=tmp_path / "q.db")

    watcher.Watcher(queue=queue)._handle_event(str(tree[which]))

    assert (queue.stats() == {"pending": 1}) is queued
