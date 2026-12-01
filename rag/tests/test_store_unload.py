"""Unloading the Store must release ChromaDB's cached System, not just the client."""

from __future__ import annotations

from chromadb.api.shared_system_client import SharedSystemClient


def _cached_systems() -> int:
    return len(SharedSystemClient._identifier_to_system)


def test_unload_clears_chromadb_system_cache(fake_store) -> None:
    fake_store.upsert("wiki", "page.md#1", "some wiki text", {"title": "T"})
    assert _cached_systems() >= 1

    fake_store.unload()

    assert _cached_systems() == 0


def test_reset_client_clears_cache_and_store_still_works(fake_store) -> None:
    fake_store.upsert("wiki", "page.md#1", "some wiki text", {"title": "T"})

    fake_store.reset_client()
    assert _cached_systems() == 0

    got = fake_store.get_documents([fake_store.upsert("wiki", "page.md#2", "more text", {"title": "U"})])
    assert len(got) == 1
    assert fake_store.collection("wiki").count() == 2
