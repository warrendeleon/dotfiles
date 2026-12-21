"""Make the ``src`` package importable when running pytest from anywhere."""

import socket
import sys
from pathlib import Path

import pytest

RAG_ROOT = Path(__file__).resolve().parent.parent
if str(RAG_ROOT) not in sys.path:
    sys.path.insert(0, str(RAG_ROOT))


from chromadb.api.types import EmbeddingFunction


class FakeEmbed(EmbeddingFunction):
    """Deterministic, model-free embedding so Store tests need no GPU/model.

    Vector quality is irrelevant for the retrieval-plumbing tests (fetch by id,
    keyword search, fusion); only consistent dimensions and non-zero norm matter.
    """

    def __call__(self, input):  # noqa: A002 - chromadb's parameter name
        out = []
        for text in input:
            vec = [0.1] * 8
            for j, ch in enumerate(text[:64]):
                vec[j % 8] += (ord(ch) % 16) / 16.0
            out.append(vec)
        return out

    def __init__(self):
        pass

    @staticmethod
    def name() -> str:
        return "fake-embed"

    def get_config(self) -> dict:
        return {}

    @staticmethod
    def build_from_config(config: dict) -> "FakeEmbed":
        return FakeEmbed()


@pytest.fixture
def fake_store(tmp_path):
    """A Store backed by ChromaDB on a tmp path with the fake embedder."""
    from src.store import Store
    return Store(db_path=tmp_path / "chroma", embedding_fn=FakeEmbed())


@pytest.fixture(autouse=True)
def _no_live_speech_marker(tmp_path, monkeypatch):
    """Tests never read this Mac's real speech marker."""
    monkeypatch.setattr("src.speech.SPEECH_FILE", tmp_path / "no-speech-marker")


NO_NETWORK_DIR = Path(__file__).resolve().parent / "no_network"


def subprocess_env(home: Path) -> dict[str, str]:
    """Environment for a command a test runs as a subprocess: a scratch HOME and no network."""
    return {"HOME": str(home), "PATH": "/usr/bin:/bin", "PYTHONPATH": str(NO_NETWORK_DIR)}


@pytest.fixture(autouse=True)
def network_attempts(monkeypatch):
    """No test may open a network connection, least of all to the real Ollama on localhost:11434.

    The connection is refused at once, and the test fails even if the code under test swallows the error.
    The yielded list holds the refused addresses; a test of the guard itself clears it.
    """
    attempts: list[object] = []

    def refuse(original):
        def guarded(self, address):
            if self.family in (socket.AF_INET, socket.AF_INET6):
                attempts.append(address)
                raise ConnectionRefusedError(f"tests may not open a network connection (tried {address!r})")
            return original(self, address)
        return guarded

    monkeypatch.setattr(socket.socket, "connect", refuse(socket.socket.connect))
    monkeypatch.setattr(socket.socket, "connect_ex", refuse(socket.socket.connect_ex))
    yield attempts
    assert not attempts, f"a test tried to open a network connection: {attempts}"
