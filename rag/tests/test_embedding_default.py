"""A fresh install, with no config, embeds through Ollama and needs no torch."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

import src.store as store
from src.store import OllamaEmbeddingFunction, SentenceTransformersEmbeddingFunction, Store
from tests.conftest import FakeEmbed


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _fake_machine(monkeypatch: pytest.MonkeyPatch, system: str, chip: str, ram_gb: int) -> None:
    monkeypatch.setattr("platform.system", lambda: system)

    def run(cmd, **kwargs):
        out = {"hw.memsize": str(ram_gb * 1024**3), "machdep.cpu.brand_string": chip}[cmd[-1]]
        return subprocess.CompletedProcess(cmd, 0, stdout=out + "\n", stderr="")

    monkeypatch.setattr(subprocess, "run", run)


@pytest.mark.parametrize(
    ("system", "chip", "ram_gb", "expected"),
    [
        ("Darwin", "Apple M5 Max", 64, "qwen3-embedding:8b"),
        ("Darwin", "Apple M2", 16, "mxbai-embed-large"),
        ("Darwin", "Intel Core", 64, "mxbai-embed-large"),
    ],
)
def test_auto_detect_names_an_ollama_model(monkeypatch, system, chip, ram_gb, expected) -> None:
    """The names match the config template and the models setup.sh pulls."""
    _fake_machine(monkeypatch, system, chip, ram_gb)
    assert store._detect_embedding_model() == expected


def test_auto_detect_on_linux_names_an_ollama_model(monkeypatch) -> None:
    monkeypatch.setattr("platform.system", lambda: "Linux")
    assert "/" not in store._detect_embedding_model()


def test_store_with_no_config_embeds_through_ollama_without_torch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "DEFAULT_CONFIG_PATH", tmp_path / "missing.yaml")
    monkeypatch.setitem(sys.modules, "torch", None)  # import torch now raises ImportError
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)
    requests: list[dict] = []

    def fake_urlopen(req, timeout=None):
        requests.append(json.loads(req.data))
        return _Response(json.dumps({"embeddings": [[1.0, 0.0, 0.0]]}).encode())

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    s = Store(db_path=tmp_path / "chroma")
    s.upsert("conversations", "a:turn:1", "hello world", {"file_path": "/x"})

    assert isinstance(s._embed_fn, OllamaEmbeddingFunction)
    assert s.collection("conversations").count() == 1
    assert requests and requests[0]["input"] == "hello world"


def test_sentence_transformers_without_torch_says_how_to_fix_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "torch", None)

    with pytest.raises(RuntimeError) as err:
        SentenceTransformersEmbeddingFunction(model="org/model")

    message = str(err.value)
    assert "[local]" in message
    assert "Ollama" in message


def test_ollama_failure_says_how_to_fix_it(monkeypatch: pytest.MonkeyPatch) -> None:
    ef = OllamaEmbeddingFunction(model="qwen3-embedding:8b")
    monkeypatch.setattr(ef, "_embed_chunk", lambda text: None)

    with pytest.raises(RuntimeError) as err:
        ef(["text"])

    message = str(err.value)
    assert "ollama pull qwen3-embedding:8b" in message
    assert "ollama" in message.lower()


# --- an existing store built with another embedding ---------------------------

class OtherEmbed(FakeEmbed):
    """A second embedding function: another name, another vector size."""

    def __call__(self, input):  # noqa: A002 - chromadb's parameter name
        return [[0.5] * 4 for _ in input]

    @staticmethod
    def name() -> str:
        return "other-embed"

    @staticmethod
    def build_from_config(config: dict) -> "OtherEmbed":
        return OtherEmbed()


def test_store_built_with_another_embedding_explains_the_conflict(tmp_path: Path) -> None:
    old = Store(
        db_path=tmp_path / "chroma",
        embedding_fn=SentenceTransformersEmbeddingFunction(model="org/old-model", device="cpu"),
    )
    del old

    with pytest.raises(RuntimeError) as err:
        Store(db_path=tmp_path / "chroma", embedding_fn=OllamaEmbeddingFunction(model="new-model:1b"))

    message = str(err.value)
    assert "org/old-model" in message  # the model the store was built with
    assert "new-model:1b" in message  # the configured model
    assert "rag-sentence-transformers" in message
    assert "python -m scripts.rebuild_index embedding" in message
    assert "conversations" in message


def test_unrelated_value_errors_are_not_rewritten(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import chromadb

    def broken(self, *args, **kwargs):
        raise ValueError("something else entirely")

    monkeypatch.setattr(chromadb.api.client.Client, "get_or_create_collection", broken)
    with pytest.raises(ValueError, match="something else entirely"):
        Store(db_path=tmp_path / "chroma", embedding_fn=OtherEmbed())


def test_embedding_migration_re_embeds_every_stored_row_and_the_store_reopens(tmp_path: Path) -> None:
    from scripts.rebuild_index import migrate_embedding
    import chromadb

    db = tmp_path / "chroma"
    old = Store(db_path=db, embedding_fn=FakeEmbed())
    for number in (1, 2):  # rows of a transcript that is gone: the only copy
        old.upsert("conversations", f"gone:turn:{number}", f"stored text {number}",
                   {"file_path": "/gone.jsonl", "turn_number": number})
    old.upsert("wiki", "page:0", "wiki chunk", {"file_path": "/wiki/p.md"})
    del old

    client = chromadb.PersistentClient(path=str(db), settings=chromadb.Settings(anonymized_telemetry=False))
    counts = migrate_embedding(client, OtherEmbed(), log=lambda *_: None)

    assert counts == {"conversations": 2, "wiki": 1}
    reopened = Store(db_path=db, embedding_fn=OtherEmbed())
    docs = reopened.collection("conversations").get(include=["documents", "metadatas"])
    assert sorted(docs["documents"]) == ["stored text 1", "stored text 2"]
    assert {m["file_path"] for m in docs["metadatas"]} == {"/gone.jsonl"}
    assert reopened.collection("conversations").query(query_texts=["x"], n_results=1)["ids"][0]
    assert {c.name for c in client.list_collections()} == {
        "conversations", "wiki", "conversations_previous_embedding", "wiki_previous_embedding"}


def test_embedding_migration_resumes_and_keeps_the_old_collection_until_it_finishes(tmp_path: Path) -> None:
    from scripts.rebuild_index import migrate_embedding
    import chromadb

    db = tmp_path / "chroma"
    old = Store(db_path=db, embedding_fn=FakeEmbed())
    for number in range(5):
        old.upsert("conversations", f"s:turn:{number}", f"text {number}", {"file_path": "/s.jsonl"})
    del old
    client = chromadb.PersistentClient(path=str(db), settings=chromadb.Settings(anonymized_telemetry=False))

    class FailsOnFourth(OtherEmbed):
        calls = 0

        def __call__(self, input):  # noqa: A002
            FailsOnFourth.calls += len(input)
            if FailsOnFourth.calls > 3:
                raise RuntimeError("Ollama is down")
            return super().__call__(input)

    with pytest.raises(RuntimeError):
        migrate_embedding(client, FailsOnFourth(), batch=1, log=lambda *_: None)
    assert client.get_collection("conversations").count() == 5  # untouched so far

    migrate_embedding(client, OtherEmbed(), batch=1, log=lambda *_: None)

    assert Store(db_path=db, embedding_fn=OtherEmbed()).collection("conversations").count() == 5


# --- an interrupted or repeated embedding migration ---------------------------

class CountingOther(OtherEmbed):
    def __init__(self) -> None:
        self.seen = 0

    def __call__(self, input):  # noqa: A002 - chromadb's parameter name
        self.seen += len(input)
        return super().__call__(input)


class ThirdEmbed(CountingOther):
    """A third model, for a second change after a finished migration."""

    def __call__(self, input):  # noqa: A002 - chromadb's parameter name
        self.seen += len(input)
        return [[0.25] * 6 for _ in input]

    @staticmethod
    def name() -> str:
        return "third-embed"

    @staticmethod
    def build_from_config(config: dict) -> "ThirdEmbed":
        return ThirdEmbed()


def _built(db: Path):
    import chromadb

    old = Store(db_path=db, embedding_fn=FakeEmbed())
    for number in range(5):
        old.upsert("conversations", f"s:turn:{number}", f"text {number}", {"file_path": "/s.jsonl"})
    for number in range(3):
        old.upsert("wiki", f"p.md#{number}", f"chunk {number}", {"file_path": "/wiki/p.md"})
    del old
    return chromadb.PersistentClient(path=str(db), settings=chromadb.Settings(anonymized_telemetry=False))


def _rows(client) -> dict[str, set[tuple[str, str]]]:
    """Every row of every collection, as (id, document), by collection name."""
    out = {}
    for col in client.list_collections():
        got = client.get_collection(col.name, embedding_function=None).get(include=["documents"])
        out[col.name] = set(zip(got["ids"], got["documents"]))
    return out


def _interrupt_at_rename(monkeypatch: pytest.MonkeyPatch, which: int) -> None:
    """Raise KeyboardInterrupt in place of the which-th collection rename."""
    from chromadb.api.models.Collection import Collection

    real = Collection.modify
    calls = {"n": 0}

    def modify(self, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] == which:
            raise KeyboardInterrupt(f"rename {which}")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Collection, "modify", modify)


@pytest.mark.parametrize(
    "which",
    [1, 2, 3, 4],
    ids=["before-any-rename", "between-conversations-renames", "between-collections", "between-wiki-renames"],
)
def test_an_interrupted_swap_loses_nothing_and_a_rerun_finishes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, which: int,
) -> None:
    from scripts.rebuild_index import migrate_embedding

    db = tmp_path / "chroma"
    client = _built(db)
    original = _rows(client)
    _interrupt_at_rename(monkeypatch, which)
    with pytest.raises(KeyboardInterrupt):
        migrate_embedding(client, OtherEmbed(), log=lambda *_: None)
    monkeypatch.undo()

    for name in ("conversations", "wiki"):  # every row is still in one of the collections
        kept = set().union(*(rows for col, rows in _rows(client).items() if col.startswith(name)))
        assert original[name] <= kept
    names = {c.name for c in client.list_collections()}
    with pytest.raises(RuntimeError, match="rebuild_index embedding"):
        Store(db_path=db, embedding_fn=OtherEmbed())  # never opens with a collection missing or empty
    assert {c.name for c in client.list_collections()} == names  # and creates none

    embed = CountingOther()
    migrate_embedding(client, embed, log=lambda *_: None)

    assert embed.seen == 0  # every copy was complete before the first rename
    after = _rows(client)
    assert set(after) == {"conversations", "wiki", "conversations_previous_embedding", "wiki_previous_embedding"}
    for name in ("conversations", "wiki"):
        assert after[name] == original[name]
        assert after[f"{name}_previous_embedding"] == original[name]
    reopened = Store(db_path=db, embedding_fn=OtherEmbed())
    assert reopened.stats()["conversations"] == 5 and reopened.stats()["wiki"] == 3


def test_a_rerun_after_a_finished_migration_does_nothing(tmp_path: Path) -> None:
    from scripts.rebuild_index import migrate_embedding

    client = _built(tmp_path / "chroma")
    migrate_embedding(client, OtherEmbed(), log=lambda *_: None)
    before = _rows(client)
    embed = CountingOther()

    counts = migrate_embedding(client, embed, log=lambda *_: None)

    assert counts == {}
    assert embed.seen == 0
    assert _rows(client) == before


def test_a_second_model_change_is_refused_until_the_old_collections_are_dropped(tmp_path: Path) -> None:
    from scripts.rebuild_index import MigrationRefused, drop_previous, migrate_embedding

    db = tmp_path / "chroma"
    client = _built(db)
    migrate_embedding(client, OtherEmbed(), log=lambda *_: None)
    before = _rows(client)
    third = ThirdEmbed()

    with pytest.raises(MigrationRefused) as err:
        migrate_embedding(client, third, log=lambda *_: None)

    message = str(err.value)
    assert "conversations_previous_embedding" in message
    assert "python -m scripts.rebuild_index drop-previous" in message
    assert third.seen == 0
    assert _rows(client) == before  # nothing re-embedded, nothing left behind

    assert drop_previous(client, log=lambda *_: None) == {
        "conversations_previous_embedding": 5, "wiki_previous_embedding": 3}
    migrate_embedding(client, third, log=lambda *_: None)

    assert third.seen == 5 + 3
    assert Store(db_path=db, embedding_fn=ThirdEmbed()).stats()["conversations"] == 5


def test_drop_previous_refuses_while_a_migration_is_unfinished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.rebuild_index import MigrationRefused, drop_previous, migrate_embedding

    client = _built(tmp_path / "chroma")
    _interrupt_at_rename(monkeypatch, 2)  # conversations is renamed aside, its copy not yet in place
    with pytest.raises(KeyboardInterrupt):
        migrate_embedding(client, OtherEmbed(), log=lambda *_: None)
    monkeypatch.undo()
    before = _rows(client)

    with pytest.raises(MigrationRefused, match="python -m scripts.rebuild_index embedding"):
        drop_previous(client, log=lambda *_: None)

    assert _rows(client) == before


def test_drop_previous_with_nothing_to_drop_changes_nothing(tmp_path: Path) -> None:
    from scripts.rebuild_index import drop_previous

    client = _built(tmp_path / "chroma")
    before = _rows(client)

    assert drop_previous(client, log=lambda *_: None) == {}
    assert _rows(client) == before


def test_a_copy_left_beside_a_finished_migration_is_refused_until_dropped(tmp_path: Path) -> None:
    """An earlier version left <name>_migrating behind when rerun after a finished migration."""
    from scripts.rebuild_index import MigrationRefused, drop_previous, migrate_embedding

    db = tmp_path / "chroma"
    client = _built(db)
    migrate_embedding(client, OtherEmbed(), log=lambda *_: None)
    client.create_collection("conversations_migrating", embedding_function=OtherEmbed())
    before = _rows(client)

    with pytest.raises(MigrationRefused, match="drop-previous"):
        migrate_embedding(client, CountingOther(), log=lambda *_: None)
    with pytest.raises(RuntimeError, match="rebuild_index embedding"):
        Store(db_path=db, embedding_fn=OtherEmbed())
    assert _rows(client) == before

    drop_previous(client, log=lambda *_: None)
    migrate_embedding(client, OtherEmbed(), log=lambda *_: None)

    reopened = Store(db_path=db, embedding_fn=OtherEmbed())
    assert reopened.stats()["conversations"] == 5 and reopened.stats()["wiki"] == 3


def test_a_missing_collection_with_nothing_to_finish_it_from_is_refused(tmp_path: Path) -> None:
    from scripts.rebuild_index import MigrationRefused, migrate_embedding

    client = _built(tmp_path / "chroma")
    migrate_embedding(client, OtherEmbed(), log=lambda *_: None)
    client.delete_collection("conversations")  # only conversations_previous_embedding is left
    before = _rows(client)

    with pytest.raises(MigrationRefused, match="conversations collection is missing"):
        migrate_embedding(client, CountingOther(), log=lambda *_: None)

    assert _rows(client) == before


def test_the_documented_drop_previous_command_deletes_the_old_collections(tmp_path: Path) -> None:
    from scripts.rebuild_index import migrate_embedding

    client = _built(tmp_path / ".rag" / "chromadb")
    migrate_embedding(client, OtherEmbed(), log=lambda *_: None)
    del client
    rag_root = Path(__file__).resolve().parent.parent
    env = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}

    def run():
        return subprocess.run(
            [sys.executable, "-m", "scripts.rebuild_index", "drop-previous"],
            cwd=rag_root, env=env, capture_output=True, text=True, timeout=120,
        )

    first, second = run(), run()

    assert first.returncode == 0, first.stderr
    assert "conversations_previous_embedding" in first.stdout and "wiki_previous_embedding" in first.stdout
    assert second.returncode == 0 and "Nothing to delete" in second.stdout
    import chromadb

    names = {c.name for c in chromadb.PersistentClient(
        path=str(tmp_path / ".rag" / "chromadb"), settings=chromadb.Settings(anonymized_telemetry=False),
    ).list_collections()}
    assert names == {"conversations", "wiki"}
