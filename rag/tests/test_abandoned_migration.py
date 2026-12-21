"""An abandoned embedding copy is explained, and can be discarded without touching the original rows."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.store import Store
from tests.conftest import FakeEmbed, subprocess_env
from tests.test_embedding_default import _built, _interrupt_at_rename, _rows
from tests.test_embedding_model_change import Model, _built_client


def _abandoned(tmp_path: Path):
    """A copy started with model-b and stopped; the configuration then went back to FakeEmbed."""
    from scripts.rebuild_index import migrate_embedding

    client = _built(tmp_path / "chroma")
    with pytest.raises(RuntimeError, match="stopped"):
        migrate_embedding(client, Model("model-b", fail_after=3), batch=1, log=lambda *_: None)
    return client


def test_an_abandoned_copy_is_explained_not_a_raw_database_error(tmp_path: Path) -> None:
    from scripts.rebuild_index import MigrationRefused, migrate_embedding

    client = _abandoned(tmp_path)
    before = _rows(client)

    with pytest.raises(MigrationRefused) as err:
        migrate_embedding(client, FakeEmbed(), log=lambda *_: None)

    message = str(err.value)
    assert "conversations_migrating" in message and "model-b" in message
    assert "intact" in message
    assert "python -m scripts.rebuild_index discard-unfinished" in message
    assert _rows(client) == before


def test_a_different_function_name_is_explained_too(tmp_path: Path) -> None:
    from scripts.rebuild_index import MigrationRefused, migrate_embedding
    from tests.test_embedding_default import ThirdEmbed

    client = _abandoned(tmp_path)

    with pytest.raises(MigrationRefused, match="conversations_migrating"):
        migrate_embedding(client, ThirdEmbed(), log=lambda *_: None)


def test_discard_unfinished_deletes_only_the_copy_and_the_original_store_opens(tmp_path: Path) -> None:
    from scripts.rebuild_index import discard_unfinished, migrate_embedding

    db = tmp_path / "chroma"
    client = _abandoned(tmp_path)
    with pytest.raises(RuntimeError, match="rebuild_index embedding"):
        Store(db_path=db, embedding_fn=FakeEmbed())
    originals = {k: v for k, v in _rows(client).items() if not k.endswith("_migrating")}

    dropped = discard_unfinished(client, log=lambda *_: None)

    assert set(dropped) == {"conversations_migrating"}
    assert _rows(client) == originals
    assert Store(db_path=db, embedding_fn=FakeEmbed()).stats()["conversations"] == 5
    assert discard_unfinished(client, log=lambda *_: None) == {}  # nothing left: nothing changes

    counts = migrate_embedding(client, Model("model-a"), log=lambda *_: None)  # a fresh migration then works
    assert counts == {"conversations": 5, "wiki": 3}


def test_discard_unfinished_refuses_once_the_swap_has_begun(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.rebuild_index import MigrationRefused, discard_unfinished, migrate_embedding

    client = _built(tmp_path / "chroma")
    _interrupt_at_rename(monkeypatch, 2)  # conversations is renamed aside, its copy not yet in place
    with pytest.raises(KeyboardInterrupt):
        migrate_embedding(client, Model("model-a"), log=lambda *_: None)
    monkeypatch.undo()
    before = _rows(client)

    with pytest.raises(MigrationRefused, match="python -m scripts.rebuild_index embedding"):
        discard_unfinished(client, log=lambda *_: None)

    assert _rows(client) == before


def test_discard_unfinished_refuses_between_two_swaps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.rebuild_index import MigrationRefused, discard_unfinished, migrate_embedding

    client = _built(tmp_path / "chroma")
    _interrupt_at_rename(monkeypatch, 3)  # conversations is swapped, wiki is not
    with pytest.raises(KeyboardInterrupt):
        migrate_embedding(client, Model("model-a"), log=lambda *_: None)
    monkeypatch.undo()
    before = _rows(client)

    with pytest.raises(MigrationRefused):
        discard_unfinished(client, log=lambda *_: None)

    assert _rows(client) == before


def test_the_documented_discard_command_removes_an_abandoned_copy(tmp_path: Path) -> None:
    import subprocess
    import sys

    from scripts.rebuild_index import migrate_embedding

    client = _built(tmp_path / ".rag" / "chromadb")
    with pytest.raises(RuntimeError, match="stopped"):
        migrate_embedding(client, Model("model-b", fail_after=3), batch=1, log=lambda *_: None)
    del client
    rag_root = Path(__file__).resolve().parent.parent
    env = subprocess_env(tmp_path)

    result = subprocess.run(
        [sys.executable, "-m", "scripts.rebuild_index", "discard-unfinished"],
        cwd=rag_root, env=env, capture_output=True, text=True, timeout=120,
    )

    assert result.returncode == 0, result.stderr
    assert "conversations_migrating" in result.stdout
    names = {c.name for c in _built_client(tmp_path / ".rag" / "chromadb").list_collections()}
    assert names == {"conversations", "wiki"}


def test_discard_unfinished_keeps_a_copy_whose_original_collection_is_missing(tmp_path: Path) -> None:
    from scripts.rebuild_index import MigrationRefused, discard_unfinished

    client = _abandoned(tmp_path)
    client.delete_collection("conversations")  # by hand: the copy now holds the only conversations rows
    before = _rows(client)
    assert before["conversations_migrating"]

    with pytest.raises(MigrationRefused) as err:
        discard_unfinished(client, log=lambda *_: None)

    message = str(err.value)
    assert "conversations collection is missing" in message
    assert "only remaining rows" in message and "Nothing was deleted" in message
    assert "Restore the missing collection" in message
    assert _rows(client) == before


def test_copies_started_with_two_models_offer_only_a_way_out_that_can_be_followed(tmp_path: Path) -> None:
    from scripts.rebuild_index import MigrationRefused, migrate_embedding

    client = _built(tmp_path / "chroma")
    for name, model in (("conversations_migrating", "model-a"), ("wiki_migrating", "model-b")):
        copy = client.get_or_create_collection(name, embedding_function=Model(model), metadata={"hnsw:space": "cosine"})
        copy.add(ids=["x"], documents=["x"])
    before = _rows(client)

    with pytest.raises(MigrationRefused) as err:
        migrate_embedding(client, Model("model-c"), log=lambda *_: None)

    message = str(err.value)
    assert "conversations_migrating was started with same-backend (model-a)" in message
    assert "wiki_migrating was started with same-backend (model-b)" in message
    assert "python -m scripts.rebuild_index discard-unfinished" in message
    assert "back to that model" not in message and "set embedding_model" not in message  # no single model fits both
    assert _rows(client) == before


def test_copies_from_two_models_offer_no_set_back_when_the_configured_model_matches_one(tmp_path: Path) -> None:
    from scripts.rebuild_index import MigrationRefused, migrate_embedding

    client = _built(tmp_path / "chroma")
    for name, model in (("conversations_migrating", "model-b"), ("wiki_migrating", "model-c")):
        copy = client.get_or_create_collection(name, embedding_function=Model(model), metadata={"hnsw:space": "cosine"})
        copy.add(ids=["x"], documents=["x"])
    before = _rows(client)

    with pytest.raises(MigrationRefused) as err:
        migrate_embedding(client, Model("model-b"), log=lambda *_: None)  # matches the conversations copy only

    message = str(err.value)
    assert "conversations_migrating was started with same-backend (model-b)" in message
    assert "wiki_migrating was started with same-backend (model-c)" in message
    assert "python -m scripts.rebuild_index discard-unfinished" in message
    assert "back to that model" not in message and "set embedding_model" not in message  # either choice loops
    assert _rows(client) == before


def test_the_refusal_stops_offering_discard_once_the_swap_has_begun(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.rebuild_index import MigrationRefused, migrate_embedding

    client = _built(tmp_path / "chroma")
    _interrupt_at_rename(monkeypatch, 2)  # the swap to model-b has begun
    with pytest.raises(KeyboardInterrupt):
        migrate_embedding(client, Model("model-b"), log=lambda *_: None)
    monkeypatch.undo()

    with pytest.raises(MigrationRefused) as err:
        migrate_embedding(client, FakeEmbed(), log=lambda *_: None)

    message = str(err.value)
    assert "The swap has already begun" in message
    assert "discard-unfinished" not in message
    assert "python -m scripts.rebuild_index embedding" in message
