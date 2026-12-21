"""A change of model inside one backend (same embedding function name) is noticed."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.store import Store
from tests.conftest import FakeEmbed
from tests.test_embedding_default import _built, _interrupt_at_rename, _rows


class Model(FakeEmbed):
    """Every model of one backend reports the same name; only the recorded model differs, as with Ollama."""

    def __init__(self, model: str, fail_after: int | None = None) -> None:
        self.model = model
        self.seen = 0
        self.fail_after = fail_after

    def __call__(self, input):  # noqa: A002 - chromadb's parameter name
        self.seen += len(input)
        if self.fail_after is not None and self.seen > self.fail_after:
            raise RuntimeError("the embedding service stopped")
        shift = float(ord(self.model[-1]) % 7)
        return [[float(v) + shift for v in vec] for vec in super().__call__(input)]

    @staticmethod
    def name() -> str:
        return "same-backend"

    def get_config(self) -> dict:
        return {"model": self.model}

    @staticmethod
    def build_from_config(config: dict) -> "Model":
        return Model(config["model"])


def _migrated_to(db: Path, model: str):
    from scripts.rebuild_index import migrate_embedding

    client = _built(db)
    migrate_embedding(client, Model(model), log=lambda *_: None)
    return client


def test_the_store_refuses_to_open_after_a_change_of_model_within_one_backend(tmp_path: Path) -> None:
    db = tmp_path / "chroma"
    _migrated_to(db, "model-a")
    before = _rows(_built_client(db))

    with pytest.raises(RuntimeError) as err:
        Store(db_path=db, embedding_fn=Model("model-b"))

    assert "model-a" in str(err.value) and "model-b" in str(err.value)
    assert "python -m scripts.rebuild_index embedding" in str(err.value)
    assert _rows(_built_client(db)) == before
    assert Store(db_path=db, embedding_fn=Model("model-a")).stats()["conversations"] == 5


def _built_client(db: Path):
    import chromadb

    return chromadb.PersistentClient(path=str(db), settings=chromadb.Settings(anonymized_telemetry=False))


def test_the_store_reopens_a_dropped_client_and_still_refuses_another_model(tmp_path: Path) -> None:
    db = tmp_path / "chroma"
    _migrated_to(db, "model-a")
    store = Store(db_path=db, embedding_fn=Model("model-a"))
    store._release_client()
    store._embed_fn = Model("model-b")  # the configuration changed while the process ran

    with pytest.raises(RuntimeError, match="rebuild_index embedding"):
        store._ensure_client()


def test_embedding_does_not_say_nothing_to_do_after_a_change_of_model(tmp_path: Path) -> None:
    from scripts.rebuild_index import MigrationRefused, drop_previous, migrate_embedding

    db = tmp_path / "chroma"
    client = _migrated_to(db, "model-a")
    assert migrate_embedding(client, Model("model-a"), log=lambda *_: None) == {}  # same model: still nothing to do
    before = _rows(client)

    with pytest.raises(MigrationRefused, match="drop-previous"):
        migrate_embedding(client, Model("model-b"), log=lambda *_: None)
    assert _rows(client) == before

    drop_previous(client, log=lambda *_: None)
    b = Model("model-b")
    counts = migrate_embedding(client, b, log=lambda *_: None)

    assert counts == {"conversations": 5, "wiki": 3} and b.seen == 8
    assert Store(db_path=db, embedding_fn=Model("model-b")).stats()["conversations"] == 5
    with pytest.raises(RuntimeError):
        Store(db_path=db, embedding_fn=Model("model-a"))


def test_a_copy_started_with_one_model_is_never_resumed_with_another_of_the_same_backend(tmp_path: Path) -> None:
    from scripts.rebuild_index import MigrationRefused, migrate_embedding

    client = _built(tmp_path / "chroma")
    with pytest.raises(RuntimeError, match="stopped"):
        migrate_embedding(client, Model("model-b", fail_after=3), batch=1, log=lambda *_: None)
    before = _rows(client)
    resumed = Model("model-a")

    with pytest.raises(MigrationRefused) as err:
        migrate_embedding(client, resumed, batch=1, log=lambda *_: None)

    assert resumed.seen == 0  # nothing was embedded into the copy
    assert _rows(client) == before
    assert "conversations_migrating" in str(err.value) and "model-b" in str(err.value)

    done = Model("model-b")  # the model the copy started with: it resumes and finishes
    migrate_embedding(client, done, batch=1, log=lambda *_: None)
    assert done.seen == 5 + 3 - 3


def test_a_store_with_no_recorded_model_is_not_refused(tmp_path: Path) -> None:
    """Nothing says which model built it, so the store cannot be checked; it opens as before."""
    import chromadb

    db = tmp_path / "chroma"
    client = chromadb.PersistentClient(path=str(db), settings=chromadb.Settings(anonymized_telemetry=False))
    for name in ("conversations", "wiki"):
        client.create_collection(name, embedding_function=None, metadata={"hnsw:space": "cosine"})
    del client

    assert Store(db_path=db, embedding_fn=Model("model-a")).stats()["wiki"] == 0
