"""The indexer can index a wiki page (WIKI job), reusing the one embedder."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.indexer import Indexer
from src.queue_db import JobQueue


def test_indexer_processes_wiki_page(fake_store, tmp_path: Path, monkeypatch) -> None:
    wiki_root = tmp_path / "wiki"
    (wiki_root / "personal" / "sessions").mkdir(parents=True)
    page = wiki_root / "personal" / "sessions" / "2026-06-07-note.md"
    page.write_text(
        "---\ntitle: Test note\ntype: session\nsession_id: abc\n---\n\n"
        "## Summary\n\nwork on the caching eviction path\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("RAG_WIKI_ROOT", str(wiki_root))

    idx = Indexer(store=fake_store, queue=JobQueue(db_path=tmp_path / "q.db"))
    idx._process_wiki_page(page)

    # The page's chunks are now in the wiki collection and the keyword index.
    assert fake_store.collection("wiki").count() >= 1
    assert fake_store._fts.search("caching")


def test_indexer_skips_wiki_page_outside_root(fake_store, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("RAG_WIKI_ROOT", str(tmp_path / "wiki"))
    stray = tmp_path / "elsewhere" / "note.md"
    stray.parent.mkdir(parents=True)
    stray.write_text("---\ntitle: X\n---\n\n## S\n\ntext\n", encoding="utf-8")

    idx = Indexer(store=fake_store, queue=JobQueue(db_path=tmp_path / "q.db"))
    idx._process_wiki_page(stray)  # must not raise

    assert fake_store.collection("wiki").count() == 0


def test_indexer_skips_excluded_policy_page(fake_store, tmp_path: Path, monkeypatch) -> None:
    """Pages on the do-not-index list produce no chunks, so search never surfaces them."""
    wiki_root = tmp_path / "wiki"
    (wiki_root / "news-uk" / "governance").mkdir(parents=True)
    page = wiki_root / "news-uk" / "governance" / "some-policy.md"
    page.write_text("---\ntitle: Some policy\n---\n\n## Rules\n\nnever do the thing\n", encoding="utf-8")
    monkeypatch.setenv("RAG_WIKI_ROOT", str(wiki_root))

    idx = Indexer(store=fake_store, queue=JobQueue(db_path=tmp_path / "q.db"))
    idx._process_wiki_page(page)

    assert fake_store.collection("wiki").count() == 0
    assert not fake_store._fts.search("thing")


def test_indexer_drops_the_chunks_of_a_deleted_wiki_page(fake_store, tmp_path: Path, monkeypatch) -> None:
    wiki_root = tmp_path / "wiki"
    (wiki_root / "sessions" / "mac").mkdir(parents=True)
    page = wiki_root / "sessions" / "mac" / "2026-06-07-old-title.md"
    page.write_text(
        "---\ntitle: Old title\ntype: session\nsession_id: abc\n---\n\n"
        "## Summary\n\nwork on the caching eviction path\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("RAG_WIKI_ROOT", str(wiki_root))
    idx = Indexer(store=fake_store, queue=JobQueue(db_path=tmp_path / "q.db"))
    idx._process_wiki_page(page)
    assert fake_store.collection("wiki").count() >= 1

    page.unlink()  # the sweep replaced it with a page under a new title
    idx._process_wiki_page(page)

    assert fake_store.collection("wiki").count() == 0
    assert not fake_store._fts.search("caching")


def test_indexer_keeps_other_pages_when_one_is_deleted(fake_store, tmp_path: Path, monkeypatch) -> None:
    wiki_root = tmp_path / "wiki"
    (wiki_root / "sessions" / "mac").mkdir(parents=True)
    gone = wiki_root / "sessions" / "mac" / "gone.md"
    kept = wiki_root / "sessions" / "mac" / "kept.md"
    gone.write_text("---\ntitle: Gone\n---\n\n## S\n\nalpha topic text\n", encoding="utf-8")
    kept.write_text("---\ntitle: Kept\n---\n\n## S\n\nbeta topic text\n", encoding="utf-8")
    monkeypatch.setenv("RAG_WIKI_ROOT", str(wiki_root))
    idx = Indexer(store=fake_store, queue=JobQueue(db_path=tmp_path / "q.db"))
    idx._process_wiki_page(gone)
    idx._process_wiki_page(kept)

    gone.unlink()
    idx._process_wiki_page(gone)

    assert fake_store.collection("wiki").count() >= 1
    assert fake_store._fts.search("beta")
    assert not fake_store._fts.search("alpha")


def _indexed_page(fake_store, tmp_path: Path, monkeypatch):
    wiki_root = tmp_path / "wiki"
    (wiki_root / "sessions" / "mac").mkdir(parents=True)
    page = wiki_root / "sessions" / "mac" / "note.md"
    page.write_text("---\ntitle: Note\n---\n\n## S\n\nkeep this text searchable\n", encoding="utf-8")
    monkeypatch.setenv("RAG_WIKI_ROOT", str(wiki_root))
    idx = Indexer(store=fake_store, queue=JobQueue(db_path=tmp_path / "q.db"))
    idx._process_wiki_page(page)
    assert fake_store.collection("wiki").count() >= 1
    return idx, wiki_root, page


def test_missing_wiki_root_does_not_deindex(fake_store, tmp_path: Path, monkeypatch) -> None:
    import shutil

    idx, wiki_root, page = _indexed_page(fake_store, tmp_path, monkeypatch)
    shutil.move(str(wiki_root), str(tmp_path / "moved"))  # the wiki is being moved or synced

    with pytest.raises(RuntimeError, match="wiki folder"):
        idx._process_wiki_page(page)

    assert fake_store.collection("wiki").count() >= 1
    assert fake_store._fts.search("searchable")


def test_missing_parent_folder_does_not_deindex(fake_store, tmp_path: Path, monkeypatch) -> None:
    import shutil

    idx, wiki_root, page = _indexed_page(fake_store, tmp_path, monkeypatch)
    shutil.rmtree(page.parent)  # a checkout is rewriting the folder

    with pytest.raises(RuntimeError, match="folder"):
        idx._process_wiki_page(page)

    assert fake_store.collection("wiki").count() >= 1


def test_page_outside_the_wiki_root_is_never_deindexed(fake_store, tmp_path: Path, monkeypatch) -> None:
    idx, wiki_root, page = _indexed_page(fake_store, tmp_path, monkeypatch)
    stray = tmp_path / "elsewhere" / "ghost.md"
    stray.parent.mkdir()
    fake_store.upsert("wiki", "ghost:0", "ghost text", {"file_path": str(stray)})

    idx._process_wiki_page(stray)

    assert fake_store._fts.search("ghost")
