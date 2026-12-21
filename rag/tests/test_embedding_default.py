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
