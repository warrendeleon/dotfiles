"""Reprocessing a transcript leaves no orphan turns; the rebuild touches only files on disk."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.indexer import Indexer, index_conversation
from src.queue_db import JobQueue
from src.store import Store, _doc_id
from tests.conftest import FakeEmbed


def _record(role: str, content) -> dict:
    return {"type": role, "message": {"role": role, "content": content}}


def _write(path: Path, records: list[dict]) -> None:
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


def _tool_result() -> dict:
    return _record("user", [{"type": "tool_result", "tool_use_id": "t", "content": "out"}])


def _text(text: str) -> dict:
    return _record("assistant", [{"type": "text", "text": text}])


OLD_SHAPE = [  # the shape the old parser numbered as three turns
    _record("user", "first question"),
    _record("assistant", [{"type": "tool_use", "id": "t", "name": "Read", "input": {}}]),
    _tool_result(),
    _text("first answer"),
    _record("user", "second question"),
    _text("second answer"),
]


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(db_path=tmp_path / "chroma", embedding_fn=FakeEmbed())


def _old_rows(store: Store, path: Path) -> None:
    """Rows as the old parser wrote them: the answer after a tool result was turn 2."""
    rows = [
        ("User: first question", 1),
        ("User: \n\nAssistant: first answer", 2),
        ("User: second question\n\nAssistant: second answer", 3),
    ]
    for text, number in rows:
        store.upsert(
            "conversations", f"{path.stem}:turn:{number}", text,
            {"file_path": str(path), "turn_number": number, "session_id": path.stem},
        )


def _ids(store: Store) -> set[str]:
    return set(store.collection("conversations").get(include=[])["ids"])


def test_reprocessing_a_session_whose_numbering_shifted_leaves_no_orphan(store: Store, tmp_path: Path) -> None:
    path = tmp_path / "sess.jsonl"
    _write(path, OLD_SHAPE)
    _old_rows(store, path)

    index_conversation(store, path)

    assert _ids(store) == {_doc_id("conversations", "sess:turn:1"), _doc_id("conversations", "sess:turn:2")}
    texts = store.collection("conversations").get(include=["documents"])["documents"]
    assert sorted(texts) == [
        "User: first question\n\nAssistant: first answer",
        "User: second question\n\nAssistant: second answer",
    ]
    assert store._fts.count() == 2  # the keyword rows follow the vector rows


def test_stale_rows_leave_the_keyword_index_too(store: Store, tmp_path: Path) -> None:
    path = tmp_path / "sess.jsonl"
    _write(path, OLD_SHAPE)
    _old_rows(store, path)
    assert store._fts.search("first")  # the fragment row is in the keyword index

    index_conversation(store, path)

    assert store._fts.count() == 2


def test_rows_of_an_absent_transcript_survive_a_reprocess(store: Store, tmp_path: Path) -> None:
    gone = tmp_path / "gone.jsonl"  # deleted from disk; its stored turns are the only copy
    _old_rows(store, gone)
    present = tmp_path / "sess.jsonl"
    _write(present, OLD_SHAPE)
    _old_rows(store, present)

    index_conversation(store, present)

    for number in (1, 2, 3):
        assert _doc_id("conversations", f"gone:turn:{number}") in _ids(store)
    assert store._fts.count() == 3 + 2  # the absent file's three rows plus the two live turns


def test_a_shrinking_transcript_drops_only_its_own_extra_turns(store: Store, tmp_path: Path) -> None:
    path = tmp_path / "sess.jsonl"
    _write(path, [_record("user", "q1"), _text("a1"), _record("user", "q2"), _text("a2")])
    index_conversation(store, path)
    assert len(_ids(store)) == 2

    _write(path, [_record("user", "q1"), _text("a1")])
    index_conversation(store, path)

    assert len(_ids(store)) == 1


def test_indexer_job_uses_the_same_cleanup(store: Store, tmp_path: Path) -> None:
    path = tmp_path / "sess.jsonl"
    _write(path, OLD_SHAPE)
    _old_rows(store, path)
    indexer = Indexer(store=store, queue=JobQueue(db_path=tmp_path / "q.db"))

    indexer._process_conversation(path)

    assert len(_ids(store)) == 2


# --- the rebuild command ----------------------------------------------------

class CountingEmbed(FakeEmbed):
    def __init__(self) -> None:
        self.seen: list[str] = []

    def __call__(self, input):  # noqa: A002 - chromadb's parameter name
        self.seen.extend(input)
        return super().__call__(input)


def _projects(tmp_path: Path) -> Path:
    projects = tmp_path / "projects" / "-home-user-app"
    projects.mkdir(parents=True)
    return projects


def test_rebuild_replaces_old_rows_and_keeps_absent_transcripts(tmp_path: Path) -> None:
    from scripts.rebuild_index import rebuild_conversations

    store = Store(db_path=tmp_path / "chroma", embedding_fn=FakeEmbed())
    project = _projects(tmp_path)
    present = project / "sess.jsonl"
    _write(present, OLD_SHAPE)
    _old_rows(store, present)
    gone = project / "gone.jsonl"  # not on disk
    _old_rows(store, gone)

    counts = rebuild_conversations(store, tmp_path / "projects", tmp_path / "progress")

    assert counts == {"rebuilt": 1, "skipped": 0, "turns": 2}
    ids = _ids(store)
    assert len(ids) == 2 + 3
    for number in (1, 2, 3):
        assert _doc_id("conversations", f"gone:turn:{number}") in ids
    assert store._fts.count() == 5


def test_rebuild_embeds_unchanged_turns_again(tmp_path: Path) -> None:
    from scripts.rebuild_index import rebuild_conversations

    embed = CountingEmbed()
    store = Store(db_path=tmp_path / "chroma", embedding_fn=embed)
    project = _projects(tmp_path)
    _write(project / "sess.jsonl", [_record("user", "q"), _text("a")])
    index_conversation(store, project / "sess.jsonl")
    embed.seen.clear()

    rebuild_conversations(store, tmp_path / "projects", tmp_path / "progress")

    assert embed.seen == ["User: q\n\nAssistant: a"]


def test_rebuild_resumes_after_an_interruption(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import scripts.rebuild_index as rebuild

    embed = CountingEmbed()
    store = Store(db_path=tmp_path / "chroma", embedding_fn=embed)
    project = _projects(tmp_path)
    for name in ("a", "b", "c"):
        _write(project / f"{name}.jsonl", [_record("user", f"question {name}"), _text("answer")])
    real = rebuild.index_conversation

    def interrupted(store_, path, **kwargs):
        if path.stem == "b":
            raise KeyboardInterrupt
        return real(store_, path, **kwargs)

    monkeypatch.setattr(rebuild, "index_conversation", interrupted)
    with pytest.raises(KeyboardInterrupt):
        rebuild.rebuild_conversations(store, tmp_path / "projects", tmp_path / "progress")
    monkeypatch.setattr(rebuild, "index_conversation", real)
    embed.seen.clear()

    counts = rebuild.rebuild_conversations(store, tmp_path / "projects", tmp_path / "progress")

    assert counts["skipped"] == 1 and counts["rebuilt"] == 2
    assert sorted(embed.seen) == ["User: question b\n\nAssistant: answer", "User: question c\n\nAssistant: answer"]
    assert len(_ids(store)) == 3


def test_rebuild_skips_projects_the_watcher_excludes(tmp_path: Path) -> None:
    from scripts.rebuild_index import rebuild_conversations

    store = Store(db_path=tmp_path / "chroma", embedding_fn=FakeEmbed())
    excluded = tmp_path / "projects" / "-home-user-summariser-workdir"
    excluded.mkdir(parents=True)
    _write(excluded / "s.jsonl", [_record("user", "q"), _text("a")])

    counts = rebuild_conversations(store, tmp_path / "projects", tmp_path / "progress")

    assert counts["rebuilt"] == 0
    assert _ids(store) == set()


# --- rows written without file_path ------------------------------------------
# An earlier bulk re-embed stored turns with session_id and turn_number only,
# under the id "<session>:<turn>". Rows of that shape are matched by session
# and exact turn id, and only when the file name is unique on disk.

def _rows_without_file_path(store: Store, stem: str, turns: range, *, hashed: bool = False) -> list[str]:
    ids = [
        _doc_id("conversations", f"{stem}:turn:{number}") if hashed else f"{stem}:{number}"
        for number in turns
    ]
    docs = [f"old text of {stem} turn {number}" for number in turns]
    metas = [{"session_id": stem, "turn_number": number, "project": "-home-user-app"} for number in turns]
    store.collection("conversations").add(ids=ids, documents=docs, metadatas=metas)
    store._fts.upsert_many((i, "conversations", d, m) for i, d, m in zip(ids, docs, metas))
    return ids


THREE_TURNS = [
    _record("user", "q1"), _text("a1"),
    _record("user", "q2"), _text("a2"),
    _record("user", "q3"), _text("a3"),
]


@pytest.mark.parametrize("hashed", [False, True], ids=["session-turn-id", "hashed-id"])
def test_rebuild_removes_rows_written_without_file_path(tmp_path: Path, hashed: bool) -> None:
    from scripts.rebuild_index import rebuild_conversations

    store = Store(db_path=tmp_path / "chroma", embedding_fn=FakeEmbed())
    project = _projects(tmp_path)
    _write(project / "sess.jsonl", THREE_TURNS)
    _rows_without_file_path(store, "sess", range(1, 7), hashed=hashed)
    unrelated = "note-about-sess"  # same session_id, but not an id the session's turns ever had
    store.collection("conversations").add(
        ids=[unrelated], documents=["a note"], metadatas=[{"session_id": "sess", "turn_number": 9}],
    )

    rebuild_conversations(store, tmp_path / "projects", tmp_path / "progress")

    assert _ids(store) == {_doc_id("conversations", f"sess:turn:{n}") for n in (1, 2, 3)} | {unrelated}
    metas = store.collection("conversations").get(ids=[_doc_id("conversations", "sess:turn:1")])["metadatas"]
    assert metas[0]["file_path"] == str(project / "sess.jsonl")
    assert store._fts.count() == 3  # the keyword rows of the old turns are gone too


def test_rebuild_leaves_rows_of_a_shared_file_name_alone(tmp_path: Path) -> None:
    from scripts.rebuild_index import rebuild_conversations

    store = Store(db_path=tmp_path / "chroma", embedding_fn=FakeEmbed())
    project = _projects(tmp_path)
    first = project / "s1" / "subagents"
    second = project / "s2" / "subagents"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    _write(first / "agent-x.jsonl", [_record("user", "q1"), _text("a1")])  # one turn
    _write(second / "agent-x.jsonl", THREE_TURNS)                           # three turns
    shared = _rows_without_file_path(store, "agent-x", range(1, 7))

    rebuild_conversations(store, tmp_path / "projects", tmp_path / "progress")

    assert set(shared) <= _ids(store)  # which copy wrote them cannot be told, so none is removed


def test_rebuild_keeps_rows_without_file_path_of_a_vanished_transcript(tmp_path: Path) -> None:
    from scripts.rebuild_index import rebuild_conversations

    store = Store(db_path=tmp_path / "chroma", embedding_fn=FakeEmbed())
    project = _projects(tmp_path)
    _write(project / "sess.jsonl", THREE_TURNS)
    _rows_without_file_path(store, "sess", range(1, 7))
    gone = _rows_without_file_path(store, "gone", range(1, 5))  # no transcript on disk
    gone_hashed = _rows_without_file_path(store, "gone2", range(1, 3), hashed=True)

    rebuild_conversations(store, tmp_path / "projects", tmp_path / "progress")

    ids = _ids(store)
    assert set(gone) | set(gone_hashed) <= ids
    assert len(ids) == 3 + 4 + 2
    assert store._fts.count() == 3 + 4 + 2


def test_rebuild_removes_both_kinds_of_stale_row_together(tmp_path: Path) -> None:
    from scripts.rebuild_index import rebuild_conversations

    store = Store(db_path=tmp_path / "chroma", embedding_fn=FakeEmbed())
    project = _projects(tmp_path)
    present = project / "sess.jsonl"
    _write(present, OLD_SHAPE)
    _old_rows(store, present)                                  # with file_path, old numbering
    _rows_without_file_path(store, "sess", range(1, 5))        # without file_path

    rebuild_conversations(store, tmp_path / "projects", tmp_path / "progress")

    assert _ids(store) == {_doc_id("conversations", "sess:turn:1"), _doc_id("conversations", "sess:turn:2")}
    assert store._fts.count() == 2


def test_an_indexer_job_leaves_rows_without_file_path_alone(store: Store, tmp_path: Path) -> None:
    """A single job cannot tell whether the file name is unique on disk, so it never guesses."""
    path = tmp_path / "sess.jsonl"
    _write(path, THREE_TURNS)
    old = _rows_without_file_path(store, "sess", range(1, 7))

    index_conversation(store, path)

    assert set(old) <= _ids(store)
