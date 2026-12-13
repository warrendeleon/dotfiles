"""The indexer embeds only new or changed turns, and pauses for app sessions."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from src.indexer import Indexer
from src.queue_db import JobQueue
from src.store import Store, _doc_id
from tests.conftest import FakeEmbed


class CountingEmbed(FakeEmbed):
    """FakeEmbed that records every text it is asked to embed."""

    def __init__(self) -> None:
        self.seen: list[str] = []

    def __call__(self, input):  # noqa: A002 - chromadb's parameter name
        self.seen.extend(input)
        return super().__call__(input)


def _write(path: Path, messages: list[tuple[str, str]]) -> None:
    lines = [
        json.dumps({"type": role, "message": {"role": role, "content": text}})
        for role, text in messages
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


@pytest.fixture
def counting(tmp_path: Path) -> tuple[Indexer, CountingEmbed, Store]:
    embed = CountingEmbed()
    store = Store(db_path=tmp_path / "chroma", embedding_fn=embed)
    return Indexer(store=store, queue=JobQueue(db_path=tmp_path / "q.db")), embed, store


def test_reindex_embeds_only_new_turns(counting, tmp_path: Path) -> None:
    idx, embed, store = counting
    convo = tmp_path / "sess.jsonl"
    first = [("user", "q one"), ("assistant", "a one"), ("user", "q two"), ("assistant", "a two")]
    _write(convo, first)
    idx._process_conversation(convo)
    assert len(embed.seen) == 2

    embed.seen.clear()
    _write(convo, first + [("user", "q three"), ("assistant", "a three")])
    idx._process_conversation(convo)

    assert embed.seen == ["User: q three\n\nAssistant: a three"]
    assert store.collection("conversations").count() == 3


def test_reindex_embeds_a_turn_whose_text_changed(counting, tmp_path: Path) -> None:
    """The last turn is first seen without its answer; the answer must not be lost."""
    idx, embed, store = counting
    convo = tmp_path / "sess.jsonl"
    _write(convo, [("user", "q one"), ("assistant", "a one"), ("user", "q two")])
    idx._process_conversation(convo)

    embed.seen.clear()
    _write(convo, [("user", "q one"), ("assistant", "a one"), ("user", "q two"), ("assistant", "a two")])
    idx._process_conversation(convo)

    assert embed.seen == ["User: q two\n\nAssistant: a two"]
    stored = store.collection("conversations").get(ids=[_doc_id("conversations", "sess:turn:2")])
    assert stored["documents"] == ["User: q two\n\nAssistant: a two"]


@pytest.mark.parametrize(
    ("comm", "expected"),
    [
        ("claude", True),
        ("/Users/x/Library/Application Support/Claude/claude-code-fixed/a/claude.app/Contents/MacOS/claude", True),
        ("/Applications/Claude.app/Contents/MacOS/Claude", False),
    ],
)
def test_session_active_matches_by_process_basename(counting, monkeypatch, comm: str, expected: bool) -> None:
    idx, _, _ = counting
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=f"COMM\n/sbin/launchd\n{comm}\n", stderr=""),
    )
    assert idx._session_active() is expected


def test_indexing_waits_while_speech_is_in_use(counting, monkeypatch) -> None:
    idx, _, _ = counting
    monkeypatch.setattr("src.indexer.speech_active", lambda: True)
    assert idx._speech_active() is True
    monkeypatch.setattr("src.indexer.speech_active", lambda: False)
    assert idx._speech_active() is False
