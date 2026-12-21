"""The commands read the recorded embedding model in a fresh process, as they really run.

chromadb rebuilds a collection's recorded embedding function only for classes registered with it,
and registers a class only as a side effect of creating a collection with it. A test that builds the
store and checks it in one process therefore hides a store whose model cannot be read. Each test
here seeds a store in this process and runs the command in a new one, with the model service
unreachable: every refusal must come before anything is embedded.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import subprocess_env

RAG_ROOT = Path(__file__).resolve().parent.parent
VECTORS = {"ids": ["1", "2"], "documents": ["a", "b"], "embeddings": [[0.1] * 4, [0.2] * 4]}
UNREACHABLE = "http://127.0.0.1:9"


def _client(home: Path):
    import chromadb

    return chromadb.PersistentClient(
        path=str(home / ".rag" / "chromadb"), settings=chromadb.Settings(anonymized_telemetry=False),
    )


def _ollama(model: str):
    from src.store import OllamaEmbeddingFunction

    return OllamaEmbeddingFunction(model=model, base_url=UNREACHABLE)


def _collection(client, name: str, embedding_fn):
    collection = client.get_or_create_collection(name, embedding_function=embedding_fn, metadata={"hnsw:space": "cosine"})
    collection.add(**VECTORS)
    return collection


def _built_with(home: Path, model: str, *, previous: bool = False, copy_model: str | None = None) -> None:
    """A store built with `model`; optionally with its previous collections, or a copy started with another model."""
    client = _client(home)
    for name in ("conversations", "wiki"):
        _collection(client, name, _ollama(model))
        if previous:
            _collection(client, f"{name}_previous_embedding", _ollama("model-old"))
    if copy_model:
        _collection(client, "conversations_migrating", _ollama(copy_model))


def _run(home: Path, model: str, *command: str) -> subprocess.CompletedProcess:
    (home / ".rag").mkdir(parents=True, exist_ok=True)
    (home / ".rag" / "config.yaml").write_text(f"embedding_model: {model}\n", encoding="utf-8")
    return subprocess.run(
        [sys.executable, *command], cwd=RAG_ROOT, env=subprocess_env(home), capture_output=True, text=True, timeout=120,
    )


def _names(home: Path) -> dict[str, int]:
    return {c.name: c.count() for c in _client(home).list_collections()}


def test_a_fresh_embedding_process_refuses_after_a_change_of_ollama_model(tmp_path: Path) -> None:
    _built_with(tmp_path, "model-a", previous=True)
    before = _names(tmp_path)

    result = _run(tmp_path, "model-b", "-m", "scripts.rebuild_index", "embedding")

    assert result.returncode == 1, result.stdout + result.stderr
    assert "Nothing to do" not in result.stdout
    assert "python -m scripts.rebuild_index drop-previous" in result.stderr
    assert _names(tmp_path) == before


def test_a_fresh_embedding_process_never_resumes_a_copy_of_another_ollama_model(tmp_path: Path) -> None:
    _built_with(tmp_path, "model-a", copy_model="model-b")
    before = _names(tmp_path)

    result = _run(tmp_path, "model-a", "-m", "scripts.rebuild_index", "embedding")

    assert result.returncode == 1, result.stdout + result.stderr
    assert "conversations_migrating was started with rag-ollama (model-b)" in result.stderr
    assert "configured embedding is rag-ollama (model-a)" in result.stderr
    assert "intact" in result.stderr
    assert _names(tmp_path) == before


def test_setting_the_old_model_back_does_not_resume_the_abandoned_copy(tmp_path: Path) -> None:
    """The README's way to give up a copy was to set the old model back and run `embedding`."""
    _built_with(tmp_path, "model-a", copy_model="model-b")

    refused = _run(tmp_path, "model-a", "-m", "scripts.rebuild_index", "embedding")
    discarded = _run(tmp_path, "model-a", "-m", "scripts.rebuild_index", "discard-unfinished")

    assert refused.returncode == 1 and "discard-unfinished" in refused.stderr
    assert discarded.returncode == 0, discarded.stderr
    assert _names(tmp_path) == {"conversations": 2, "wiki": 2}


def test_a_copy_from_another_backend_is_named_with_its_model(tmp_path: Path) -> None:
    from src.store import SentenceTransformersEmbeddingFunction

    _built_with(tmp_path, "model-a")
    _collection(_client(tmp_path), "conversations_migrating",
                SentenceTransformersEmbeddingFunction(model="org/other-model", device="cpu"))

    result = _run(tmp_path, "model-a", "-m", "scripts.rebuild_index", "embedding")

    assert result.returncode == 1, result.stdout + result.stderr
    assert "rag-sentence-transformers (org/other-model)" in result.stderr
    assert "unknown embedding" not in result.stderr


# Every other command line that opens the store goes through Store().
STORE_COMMANDS = {
    "rebuild conversations": ["-m", "scripts.rebuild_index", "conversations"],
    "index wiki": ["-m", "scripts.index_wiki", "--wiki-root", "{home}"],
    "mcp server store": ["-c", "from src.server import _get_store; _get_store()"],
    "health check": ["-c", "import sys; from scripts.health_check import check_chromadb; sys.exit(not check_chromadb())"],
}


@pytest.mark.parametrize("command", STORE_COMMANDS.values(), ids=STORE_COMMANDS.keys())
def test_every_command_that_opens_the_store_refuses_after_a_change_of_ollama_model(tmp_path: Path, command) -> None:
    _built_with(tmp_path, "model-a")
    before = _names(tmp_path)

    result = _run(tmp_path, "model-b", *[part.format(home=tmp_path) for part in command])

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "model-a" in output and "model-b" in output, output
    assert _names(tmp_path) == before


def test_a_store_refuses_another_backend_naming_the_model_it_was_built_with(tmp_path: Path) -> None:
    from src.store import SentenceTransformersEmbeddingFunction

    client = _client(tmp_path)
    for name in ("conversations", "wiki"):
        _collection(client, name, SentenceTransformersEmbeddingFunction(model="org/built-model", device="cpu"))

    result = _run(tmp_path, "model-a", "-m", "scripts.rebuild_index", "conversations")

    assert result.returncode != 0
    assert "rag-sentence-transformers (org/built-model)" in result.stdout + result.stderr
