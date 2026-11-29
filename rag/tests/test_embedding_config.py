"""The embedding functions meet ChromaDB 1.x's interface, and a store written
before they had one still opens with them."""

import warnings

import chromadb

from src.store import OllamaEmbeddingFunction, SentenceTransformersEmbeddingFunction, Store
from tests.conftest import FakeEmbed


def test_ollama_config_round_trip():
    ef = OllamaEmbeddingFunction(model="qwen3-embedding:8b", base_url="http://localhost:11434/", keep_alive="5m")
    rebuilt = OllamaEmbeddingFunction.build_from_config(ef.get_config())
    assert rebuilt.get_config() == ef.get_config() == {
        "model": "qwen3-embedding:8b", "base_url": "http://localhost:11434", "keep_alive": "5m"}
    assert OllamaEmbeddingFunction.name() == "rag-ollama"
    assert not ef.is_legacy()


def test_sentence_transformers_config_round_trip():
    ef = SentenceTransformersEmbeddingFunction(model="Qwen/Qwen3-Embedding-8B", device="cpu")
    rebuilt = SentenceTransformersEmbeddingFunction.build_from_config(ef.get_config())
    assert rebuilt.get_config() == ef.get_config() == {"model": "Qwen/Qwen3-Embedding-8B", "device": "cpu"}
    assert ef._model is None  # building from config does not load the model
    assert not ef.is_legacy()


def test_store_written_without_embedding_config_still_opens(tmp_path):
    """A store converted from ChromaDB 0.6 records no embedding function in its
    collection config. ChromaDB 1.x cannot write that state, so strip it by hand."""
    import json
    import sqlite3

    db = tmp_path / "chroma"
    old = chromadb.PersistentClient(path=str(db), settings=chromadb.Settings(anonymized_telemetry=False))
    col = old.get_or_create_collection("conversations", metadata={"hnsw:space": "cosine"})
    col.add(ids=["a", "b"], documents=["first", "second"], embeddings=[[0.1] * 8, [0.2] * 8])
    del old, col
    # The config exactly as ChromaDB 0.6.3 wrote it in ~/.rag/chromadb (read 2026-11-29)
    config_06 = {"hnsw_configuration": {"space": "l2", "ef_construction": 100, "ef_search": 100,
                                        "num_threads": 18, "M": 16, "resize_factor": 1.2, "batch_size": 100,
                                        "sync_threshold": 1000, "_type": "HNSWConfigurationInternal"},
                 "_type": "CollectionConfigurationInternal"}
    with sqlite3.connect(db / "chroma.sqlite3") as conn:
        # 1.x keeps the embedding function in schema_str, which a converted 0.6 store leaves empty
        conn.execute("update collections set config_json_str = ?, schema_str = NULL where name = 'conversations'",
                     (json.dumps(config_06),))

    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        store = Store(db_path=db, embedding_fn=FakeEmbed())
    assert store._collections["conversations"].count() == 2
    assert store._collections["conversations"].get(ids=["a"])["documents"] == ["first"]
