"""One question, "is this path inside an excluded project", asked the same way at every entry point."""

from __future__ import annotations

from pathlib import Path

import pytest

import scripts.bulk_index as bulk_index
import src.server as server
import src.watcher as watcher
from scripts.rebuild_index import _transcripts
from src.queue_db import JobQueue
from src.recover_from_chroma import is_real_session
from src.summarise_sweep import iter_transcripts
from src.watcher import is_excluded_project

# Transcripts that must be left alone, and the ones that must still be indexed.
EXCLUDED = [
    "-home-user-x-dotfiles-rag/e.jsonl",  # plain excluded path
    "-home-user-Z-DOTFILES-RAG/e.jsonl",  # in other capitals
    "-home-user-Y-SUMMARISER-WORKDIR/e.jsonl",  # in other capitals
    "-home-user-x-dotfiles-rag-notes/e.jsonl",  # a folder that merely contains the name
    "-home-user-notes/file-link.jsonl",  # neutral link to an excluded file
    "-home-user-dirlink/e.jsonl",  # neutral link to an excluded parent folder
]
ORDINARY = [
    "-home-user-app/a.jsonl",
    "-home-user-dotfilesrag/n.jsonl",  # resembles an excluded name, does not contain it
    "-home-user-notes/ok-link.jsonl",  # link to an ordinary transcript
]


def _write(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}\n")


@pytest.fixture
def projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / ".claude"
    projects = root / "projects"
    for name in (
        "-home-user-x-dotfiles-rag/e.jsonl",
        "-home-user-Z-DOTFILES-RAG/e.jsonl",
        "-home-user-Y-SUMMARISER-WORKDIR/e.jsonl",
        "-home-user-x-dotfiles-rag-notes/e.jsonl",
        "-home-user-app/a.jsonl",
        "-home-user-dotfilesrag/n.jsonl",
    ):
        _write(projects / name)
    (projects / "-home-user-notes").mkdir()
    (projects / "-home-user-notes" / "file-link.jsonl").symlink_to(projects / "-home-user-x-dotfiles-rag" / "e.jsonl")
    (projects / "-home-user-notes" / "ok-link.jsonl").symlink_to(projects / "-home-user-app" / "a.jsonl")
    (projects / "-home-user-dirlink").symlink_to(projects / "-home-user-x-dotfiles-rag")
    monkeypatch.setattr(server, "_ALLOWED_ROOTS", (root.resolve(),))
    monkeypatch.setattr(watcher, "CLAUDE_PROJECTS_DIR", projects.resolve())
    monkeypatch.setattr(bulk_index, "CONVERSATION_DIR", projects)
    return projects


def _names(paths, projects: Path) -> set[str]:
    return {str(Path(p).relative_to(projects)) for p in paths}


@pytest.mark.parametrize("name", EXCLUDED)
def test_predicate_flags_every_excluded_route(projects: Path, name: str) -> None:
    assert is_excluded_project(projects / name)


@pytest.mark.parametrize("name", ORDINARY)
def test_predicate_accepts_ordinary_paths_and_links(projects: Path, name: str) -> None:
    assert not is_excluded_project(projects / name)


def test_predicate_flags_a_link_whose_target_is_spelt_in_other_capitals(tmp_path: Path) -> None:
    (tmp_path / "case-probe").mkdir()
    if not (tmp_path / "CASE-PROBE").exists():
        pytest.skip("the temporary directory's filesystem is case-sensitive")
    _write(tmp_path / "-home-user-x-dotfiles-rag" / "e.jsonl")
    link = tmp_path / "-home-user-notes" / "n.jsonl"
    link.parent.mkdir()
    link.symlink_to(tmp_path / "-home-user-x-DOTFILES-RAG" / "e.jsonl")
    assert is_excluded_project(link)


def test_predicate_survives_a_looping_link(tmp_path: Path) -> None:
    loop = tmp_path / "-home-user-notes" / "loop.jsonl"
    loop.parent.mkdir()
    loop.symlink_to(loop)
    assert not is_excluded_project(loop)


@pytest.mark.parametrize("name", EXCLUDED + ORDINARY)
def test_index_file_follows_the_predicate(projects: Path, tmp_path: Path, monkeypatch, name: str) -> None:
    queue = JobQueue(db_path=tmp_path / "q.db")
    monkeypatch.setattr(server, "_queue", queue)

    out = server.index_file(str(projects / name))

    assert out.startswith("Queued") is (name in ORDINARY)
    assert (queue.stats() == {}) is (name in EXCLUDED)


@pytest.mark.parametrize("name", EXCLUDED + ORDINARY)
def test_watcher_follows_the_predicate(projects: Path, tmp_path: Path, name: str) -> None:
    queue = JobQueue(db_path=tmp_path / "q.db")

    watcher.Watcher(queue=queue)._handle_event(str(projects / name))

    assert (queue.stats() == {}) is (name in EXCLUDED)


def test_summary_sweep_lists_only_ordinary_transcripts(projects: Path) -> None:
    assert _names(iter_transcripts(projects), projects) == set(ORDINARY)


def test_rebuild_lists_only_ordinary_transcripts(projects: Path) -> None:
    assert _names(_transcripts(projects), projects) == set(ORDINARY)


def test_bulk_index_queues_only_ordinary_transcripts(projects: Path, tmp_path: Path) -> None:
    queue = JobQueue(db_path=tmp_path / "q.db")

    bulk_index._enqueue_conversations(queue)

    with queue._conn() as conn:
        queued = [row["file_path"] for row in conn.execute("SELECT file_path FROM jobs")]
    assert _names(queued, projects) == set(ORDINARY)


@pytest.mark.parametrize(
    ("project", "real"),
    [
        ("-home-user-app", True),
        ("-home-user-dotfilesrag", True),
        ("-home-user-x-dotfiles-rag", False),
        ("-home-user-Z-DOTFILES-RAG", False),
        ("-home-user-Y-SUMMARISER-WORKDIR", False),
    ],
)
def test_recovery_judges_a_project_name_by_the_predicate(project: str, real: bool) -> None:
    session = "0123abcd-0123-4abc-8abc-0123456789ab"
    assert is_real_session(session, project) is real
