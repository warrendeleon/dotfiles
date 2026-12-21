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
