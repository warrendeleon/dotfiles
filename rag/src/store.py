"""ChromaDB wrapper with typed collections and local embeddings."""

from __future__ import annotations

import hashlib
import logging
import re
from pathlib import Path
from typing import Any

import chromadb
import yaml
from chromadb.api.types import EmbeddingFunction, Documents, Embeddings
from chromadb.api.shared_system_client import SharedSystemClient
from chromadb.utils.embedding_functions import register_embedding_function

from .fts import FtsIndex, rrf_fuse

logger = logging.getLogger(__name__)

COLLECTIONS = ("conversations", "wiki")
DEFAULT_DB_PATH = Path.home() / ".rag" / "chromadb"
DEFAULT_CONFIG_PATH = Path.home() / ".rag" / "config.yaml"
DEFAULT_OLLAMA_MODEL = "mxbai-embed-large"
OLLAMA_BASE_URL = "http://localhost:11434"
OLLAMA_KEEP_ALIVE = "60s"  # unload the model 60s after the last embed, so it does not sit in RAM
OLLAMA_CHUNK_SIZE = 1800       # chars; the qwen3-embedding runner EOFs on long single inputs
OLLAMA_CHUNK_OVERLAP = 200
OLLAMA_EMBED_RETRIES = 2
OLLAMA_RETRY_DELAY = 3.0       # seconds between retries, lets a crashed runner respawn


def _chunk_text(text: str, size: int = OLLAMA_CHUNK_SIZE, overlap: int = OLLAMA_CHUNK_OVERLAP) -> list[str]:
    """Split text into overlapping chunks. Most turns fit in a single chunk.

    Ollama's qwen3-embedding runner crashes (EOF) on long single inputs, so long
    turns are split and their chunk vectors mean-pooled into one vector per turn.
    """
    if len(text) <= size:
        return [text]
    chunks, start = [], 0
    while start < len(text):
        chunks.append(text[start:start + size])
        start += size - overlap
    return chunks


def _detect_embedding_model() -> str:
    """Pick the Ollama embedding model that suits this machine.

    Mirrors the models setup.sh pulls and config.yaml.template describes:
      Apple Silicon, 32GB+ RAM: qwen3-embedding:8b
      anything else:            mxbai-embed-large

    A HuggingFace path (contains '/') selects the optional sentence-transformers
    backend instead, but only when set explicitly in config.yaml.
    """
    import platform
    import subprocess

    is_apple_silicon = False
    ram_gb = 0

    if platform.system() == "Darwin":
        try:
            result = subprocess.run(
                ["sysctl", "-n", "hw.memsize"],
                capture_output=True, text=True, timeout=5,
            )
            if result.returncode == 0:
                ram_gb = int(result.stdout.strip()) / (1024 ** 3)
            chip = subprocess.run(
                ["sysctl", "-n", "machdep.cpu.brand_string"],
                capture_output=True, text=True, timeout=5,
            )
            if chip.returncode == 0 and "Apple" in chip.stdout:
                is_apple_silicon = True
        except Exception:
            pass
    else:
        try:
            with open("/proc/meminfo") as f:
                for line in f:
                    if line.startswith("MemTotal:"):
                        ram_gb = int(line.split()[1]) / (1024 ** 2)
                        break
        except Exception:
            pass

    if is_apple_silicon and ram_gb >= 32:
        return "qwen3-embedding:8b"

    return DEFAULT_OLLAMA_MODEL


def _load_config() -> dict:
    """Read ~/.rag/config.yaml, returning an empty dict on failure."""
    try:
        if DEFAULT_CONFIG_PATH.exists():
            with open(DEFAULT_CONFIG_PATH) as f:
                return yaml.safe_load(f) or {}
    except Exception:
        logger.debug("Failed to read config")
    return {}


def _load_embedding_model() -> str:
    """Read embedding_model from config.yaml, or auto-detect from machine specs."""
    config = _load_config()
    model = config.get("embedding_model")
    if model and model != "auto":
        return str(model)

    model = _detect_embedding_model()
    logger.info("Auto-detected embedding model: %s (based on system RAM)", model)
    return model


def _load_embedding_device() -> str | None:
    """Read embedding_device from config.yaml (cpu, mps, cuda, or auto-detect)."""
    config = _load_config()
    device = config.get("embedding_device")
    if device and device != "auto":
        return str(device)
    return None


def _require_torch() -> Any:
    """Import torch for the optional sentence-transformers backend, or say how to get it."""
    try:
        import torch
    except ImportError as e:
        raise RuntimeError(
            "The sentence-transformers embedding backend needs torch and sentence-transformers. "
            "Install them with `pip install -e '.[local]'` in the rag directory, or set "
            "embedding_model in ~/.rag/config.yaml to an Ollama model such as qwen3-embedding:8b."
        ) from e
    return torch


# chromadb rebuilds the embedding function a collection records only for registered classes, and
# registers a class only when a collection is created with it. Registered here, a process that merely
# opens an existing store can still read which model built it.
@register_embedding_function
class SentenceTransformersEmbeddingFunction(EmbeddingFunction[Documents]):
    """Embed text via a local sentence-transformers model.

    Auto-selects MPS (Apple Silicon), CUDA (NVIDIA), or CPU. Model is
    lazy-loaded on first call so startup stays fast.
    """

    def __init__(self, model: str | None = None, device: str | None = None) -> None:
        self.model_name = model or _load_embedding_model()

        if device is None:
            torch = _require_torch()
            if torch.backends.mps.is_available():
                device = "mps"
            elif torch.cuda.is_available():
                device = "cuda"
            else:
                device = "cpu"
        self.device = device
        self._model = None

    # ChromaDB 1.x embedding-function interface: a name and a config it can
    # store with the collection and rebuild the function from.
    @staticmethod
    def name() -> str:
        return "rag-sentence-transformers"

    def get_config(self) -> dict:
        return {"model": self.model_name, "device": self.device}

    @staticmethod
    def build_from_config(config: dict) -> "SentenceTransformersEmbeddingFunction":
        return SentenceTransformersEmbeddingFunction(model=config.get("model"), device=config.get("device"))

    def _ensure_loaded(self) -> None:
        if self._model is None:
            _require_torch()
            from sentence_transformers import SentenceTransformer
            logger.info(
                "Loading sentence-transformers model: %s (device=%s)",
                self.model_name, self.device,
            )
            self._model = SentenceTransformer(
                self.model_name,
                device=self.device,
                trust_remote_code=True,
            )

    def unload(self) -> None:
        """Release model weights from memory. Reloads lazily on next embed call."""
        if self._model is None:
            return
        import gc
        torch = _require_torch()
        del self._model
        self._model = None
        gc.collect()
        if torch.backends.mps.is_available():
            torch.mps.empty_cache()
        logger.info("Unloaded embedding model %s", self.model_name)

    def __call__(self, input: Documents) -> Embeddings:
        torch = _require_torch()

        self._ensure_loaded()
        assert self._model is not None
        with torch.no_grad():
            embeddings = self._model.encode(
                list(input),
                convert_to_numpy=True,
                normalize_embeddings=True,
                show_progress_bar=False,
            )
        result = embeddings.tolist()
        del embeddings
        # MUST call empty_cache() per batch on MPS. Without it the Metal
        # allocator pool grows unbounded across batches — observed 123 GB
        # graphics footprint in <1h on Qwen3-Embedding-8B. The sync cost is
        # real but tolerable; the leak is not.
        if torch.backends.mps.is_available():
            torch.mps.empty_cache()
        return result


@register_embedding_function
class OllamaEmbeddingFunction(EmbeddingFunction[Documents]):
    """Embed text via a local Ollama instance."""

    def __init__(
        self,
        model: str | None = None,
        base_url: str = OLLAMA_BASE_URL,
        keep_alive: str = OLLAMA_KEEP_ALIVE,
    ) -> None:
        model = model or _load_embedding_model()
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.keep_alive = keep_alive

    @staticmethod
    def name() -> str:
        return "rag-ollama"

    def get_config(self) -> dict:
        return {"model": self.model, "base_url": self.base_url, "keep_alive": self.keep_alive}

    @staticmethod
    def build_from_config(config: dict) -> "OllamaEmbeddingFunction":
        return OllamaEmbeddingFunction(**config)

    def _embed_chunk(self, text: str) -> list[float] | None:
        """Embed one chunk via a single Ollama request, with retry on crashes.

        Ollama's qwen3-embedding runner intermittently EOFs on a request and
        dies; it respawns on the next request, so a short sleep plus retry
        recovers. Returns None only if every retry fails.
        """
        import json
        import time
        import urllib.error
        import urllib.request

        url = f"{self.base_url}/api/embed"
        payload = json.dumps({
            "model": self.model,
            "input": text,
            "keep_alive": self.keep_alive,
        }).encode()

        for attempt in range(OLLAMA_EMBED_RETRIES + 1):
            try:
                req = urllib.request.Request(
                    url, data=payload,
                    headers={"Content-Type": "application/json"}, method="POST",
                )
                with urllib.request.urlopen(req, timeout=120) as resp:
                    return json.loads(resp.read())["embeddings"][0]
            except (urllib.error.URLError, OSError, KeyError, IndexError) as e:
                if attempt < OLLAMA_EMBED_RETRIES:
                    time.sleep(OLLAMA_RETRY_DELAY)
                    continue
                logger.error("Ollama embed failed after %d retries: %s", OLLAMA_EMBED_RETRIES, e)
                return None
        return None

    def __call__(self, input: Documents) -> Embeddings:
        """One vector per input. Long inputs are chunked and mean-pooled.

        Per-item requests because Ollama's embed runner 400s on a batched input
        array. Each input is chunked (most are one chunk), each chunk embedded,
        and the chunk vectors mean-pooled then L2-normalised into one vector.
        """
        import numpy as np

        out: Embeddings = []
        for text in input:
            text = text or ""
            vecs = [v for v in (self._embed_chunk(c) for c in _chunk_text(text)) if v is not None]
            if not vecs:
                raise RuntimeError(
                    f"Ollama embedding failed for every chunk of a {len(text)}-char input. "
                    f"Check that Ollama is running at {self.base_url} and the model is pulled "
                    f"(`ollama pull {self.model}`)."
                )
            mean = np.asarray(vecs, dtype=np.float32).mean(axis=0)
            norm = float(np.linalg.norm(mean)) or 1.0
            out.append((mean / norm).tolist())
        return out


def _doc_id(collection_name: str, identifier: str) -> str:
    """Deterministic document ID from collection name + identifier."""
    raw = f"{collection_name}:{identifier}"
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def default_embedding_function() -> EmbeddingFunction:
    """The embedding function config.yaml selects (Ollama unless a HuggingFace path is set)."""
    model_name = _load_embedding_model()
    # Bare names (e.g. "qwen3-embedding:8b") use Ollama, the default.
    # HuggingFace paths (e.g. "Qwen/Qwen3-Embedding-8B") use the optional
    # sentence-transformers backend.
    if "/" in model_name:
        return SentenceTransformersEmbeddingFunction(model=model_name, device=_load_embedding_device())
    return OllamaEmbeddingFunction(model=model_name)


def recorded_model(collection) -> str | None:
    """The model a collection records for its embedding function, or None when it records none.

    chromadb compares embedding functions by name alone, and every Ollama model
    has the same name, so the model has to be read and compared separately.
    """
    try:
        persisted = collection.configuration["embedding_function"]
        model = persisted.get_config().get("model") if persisted is not None else None
    except Exception:  # nothing recorded, or a function this install cannot rebuild
        return None
    return model if isinstance(model, str) else None


def configured_model(embedding_fn) -> str | None:
    """The model `embedding_fn` is configured with, or None for a function with no model setting."""
    try:
        model = embedding_fn.get_config().get("model")
    except Exception:
        return None
    return model if isinstance(model, str) else None


def model_changed(collection, embedding_fn) -> bool:
    """True when the collection records a model and `embedding_fn` is set to another one.

    A collection that records no model cannot be checked, so it counts as unchanged.
    """
    recorded, configured = recorded_model(collection), configured_model(embedding_fn)
    return recorded is not None and configured is not None and recorded != configured


class Store:
    """Thin wrapper around ChromaDB with typed collections."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        embedding_fn: EmbeddingFunction | None = None,
    ) -> None:
        db_path = Path(db_path) if db_path else DEFAULT_DB_PATH
        db_path.mkdir(parents=True, exist_ok=True, mode=0o700)
        db_path.chmod(0o700)

        self._db_path = db_path
        self._client = chromadb.PersistentClient(
            path=str(db_path),
            settings=chromadb.Settings(anonymized_telemetry=False),
        )
        if embedding_fn is None:
            embedding_fn = default_embedding_function()
        self._embed_fn = embedding_fn
        # Set by each search: why the vector leg returned nothing, or None.
        self.vector_error: str | None = None
        self._collections: dict[str, chromadb.Collection] = {}

        self._refuse_during_migration()
        for name in COLLECTIONS:
            self._collections[name] = self._open_collection(name)

        # Keyword mirror lives beside the vector DB. Best-effort: a failure here
        # never blocks a vector upsert, and search falls back to vectors alone.
        self._fts = FtsIndex(db_path.parent / "fts.db")

    def _open_collection(self, name: str) -> chromadb.Collection:
        """Open `name`, refusing a store built with another embedding function or another model of it."""
        assert self._client is not None
        try:
            collection = self._client.get_or_create_collection(
                name=name,
                embedding_function=self._embed_fn,
                metadata={"hnsw:space": "cosine"},
            )
        except ValueError as e:
            if "embedding function" not in str(e).lower():
                raise
            raise RuntimeError(self._conflict_message(name, e)) from e
        if model_changed(collection, self._embed_fn):
            raise RuntimeError(self._conflict_message(name))
        return collection

    def _refuse_during_migration(self) -> None:
        """Raise while `rebuild_index embedding` is unfinished, before any collection is created.

        Mid-swap a collection is missing, and get_or_create would replace it
        with an empty one: search would then silently lose that collection.
        """
        assert self._client is not None
        present = {c.name for c in self._client.list_collections()}
        for name in COLLECTIONS:
            if f"{name}_migrating" in present or (name not in present and f"{name}_previous_embedding" in present):
                raise RuntimeError(
                    f"An embedding migration of the {name} collection is unfinished. Finish it before using the "
                    f"store: stop the indexer, then run `python -m scripts.rebuild_index embedding` from the rag "
                    f"directory. It resumes where it stopped."
                )

    def _conflict_message(self, collection_name: str, error: ValueError | None = None) -> str:
        """Say which model the store was built with, which is configured, and how to fix it."""
        built_with = "an unknown embedding"
        try:
            persisted = self._client.get_collection(collection_name).configuration["embedding_function"]
            config = persisted.get_config()
            built_with = f"{persisted.name()} ({config.get('model', 'model not recorded')})"
        except Exception:
            found = re.search(r"persisted: (\S+)", str(error)) if error is not None else None
            if found:
                built_with = found.group(1)
        configured = f"{self._embed_fn.name()} ({getattr(self._embed_fn, 'model', None) or getattr(self._embed_fn, 'model_name', 'unknown model')})"
        return (
            f"The {collection_name} collection was built with {built_with}, but the configured embedding is "
            f"{configured}. Vectors from different models cannot be mixed. Either set embedding_model in "
            f"~/.rag/config.yaml back to the model the store was built with, or re-embed every stored row with "
            f"the configured one: stop the indexer, then run `python -m scripts.rebuild_index embedding` from "
            f"the rag directory. It keeps the old collections as <name>_previous_embedding."
        )

    def _ensure_client(self) -> None:
        """Rebuild the ChromaDB client and collections if they were unloaded."""
        if self._client is not None:
            return
        self._client = chromadb.PersistentClient(
            path=str(self._db_path),
            settings=chromadb.Settings(anonymized_telemetry=False),
        )
        self._refuse_during_migration()
        for name in COLLECTIONS:
            self._collections[name] = self._open_collection(name)
        logger.info("ChromaDB client reloaded")

    def _release_client(self) -> None:
        """Drop the ChromaDB client and the system ChromaDB caches behind it.

        ChromaDB keeps one System per path in a class-level cache, so deleting
        the client alone frees nothing: the HNSW indexes stay in memory and the
        next PersistentClient gets the same System back.
        """
        import gc

        self._collections.clear()
        self._client = None
        SharedSystemClient.clear_system_cache()
        gc.collect()

    def reset_client(self) -> None:
        """Drop the ChromaDB client to flush cached HNSW indexes.

        The client is rebuilt lazily by _ensure_client on next use.
        """
        self._release_client()

    def unload(self) -> None:
        """Release embedding model and ChromaDB client to free memory."""
        if hasattr(self._embed_fn, 'unload'):
            self._embed_fn.unload()

        self._release_client()
        logger.info("Store unloaded, memory released")

    def collection(self, name: str) -> chromadb.Collection:
        if name not in COLLECTIONS:
            raise ValueError(f"Unknown collection: {name}. Use one of {COLLECTIONS}")
        self._ensure_client()
        return self._collections[name]

    def upsert(
        self,
        collection_name: str,
        identifier: str,
        document: str,
        metadata: dict[str, Any] | None = None,
    ) -> str | None:
        """Add or update a single document. Returns the document ID, or None if skipped."""
        if not document or not document.strip():
            logger.debug("Skipping empty document for %s", identifier)
            return None

        doc_id = _doc_id(collection_name, identifier)
        meta = metadata or {}
        clean_meta = {
            k: v for k, v in meta.items()
            if isinstance(v, (str, int, float, bool))
        }

        col = self.collection(collection_name)
        col.upsert(
            ids=[doc_id],
            documents=[document],
            metadatas=[clean_meta],
        )
        try:
            self._fts.upsert_many([(doc_id, collection_name, document, clean_meta)])
        except Exception:
            logger.exception("FTS upsert failed for %s (vector upsert kept)", identifier)
        return doc_id

    def upsert_batch(
        self,
        collection_name: str,
        identifiers: list[str],
        documents: list[str],
        metadatas: list[dict[str, Any]],
    ) -> None:
        """Add or update multiple documents in a single embedding call."""
        if not documents:
            return

        ids = [_doc_id(collection_name, ident) for ident in identifiers]
        clean_metas = [
            {k: v for k, v in meta.items() if isinstance(v, (str, int, float, bool))}
            for meta in metadatas
        ]

        col = self.collection(collection_name)
        col.upsert(ids=ids, documents=documents, metadatas=clean_metas)
        try:
            self._fts.upsert_many(
                zip(ids, [collection_name] * len(ids), documents, clean_metas)
            )
        except Exception:
            logger.exception("FTS batch upsert failed (vector upsert kept)")

    def stored_documents(self, collection_name: str, identifiers: list[str]) -> dict[str, str]:
        """Map each identifier already in the collection to its stored text."""
        if not identifiers:
            return {}
        by_id = {_doc_id(collection_name, ident): ident for ident in identifiers}
        res = self.collection(collection_name).get(ids=list(by_id), include=["documents"])
        return {by_id[i]: doc for i, doc in zip(res["ids"], res["documents"])}

    def search(
        self,
        query: str,
        collection_names: list[str] | None = None,
        n_results: int = 10,
        where: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Hybrid search: vector recall fused with FTS keyword recall.

        Both legs over-fetch, then reciprocal-rank fusion merges them so exact
        identifiers and error strings (the keyword leg's strength) and semantic
        matches (the vector leg's) both surface. Falls back to vectors alone when
        a metadata filter is set, when FTS is disabled, or when it returns nothing.
        """
        n_results = max(1, n_results)
        candidates = n_results * 2
        vector = self._vector_search(query, collection_names, candidates, where)

        if where or not self._fts.enabled:
            return vector[:n_results]
        keyword = self._fts.search(query, n_results=candidates, collections=collection_names)
        if not keyword:
            return vector[:n_results]
        return rrf_fuse(vector, keyword, n_results)

    def _vector_search(
        self,
        query: str,
        collection_names: list[str] | None = None,
        n_results: int = 10,
        where: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Vector-only search across one or more collections, ranked by distance."""
        n_results = max(1, n_results)
        targets = collection_names or list(COLLECTIONS)
        all_results: list[dict[str, Any]] = []

        per_collection = n_results
        self._ensure_client()
        self.vector_error = None
        failures: list[Exception] = []
        queried = 0

        for name in targets:
            if name not in self._collections:
                continue

            col = self._collections[name]

            try:
                count = col.count()
                if count == 0:
                    continue

                kwargs: dict[str, Any] = {
                    "query_texts": [query],
                    "n_results": min(per_collection, count),
                }
                if where:
                    kwargs["where"] = where

                results = col.query(**kwargs)
            except Exception as e:
                logger.exception("Search failed on collection %s", name)
                failures.append(e)
                continue
            queried += 1

            if not results or not results["ids"] or not results["ids"][0]:
                continue

            ids = results["ids"][0]
            docs = results["documents"][0] if results["documents"] else [""] * len(ids)
            metas = results["metadatas"][0] if results["metadatas"] else [{}] * len(ids)
            dists = results["distances"][0] if results["distances"] else [1.0] * len(ids)

            for i, doc_id in enumerate(ids):
                all_results.append({
                    "id": doc_id,
                    "collection": name,
                    "document": docs[i],
                    "metadata": metas[i],
                    "distance": dists[i],
                })

        if failures and not queried:
            # Every collection that had rows failed to embed the query. Keep the
            # cause, which names the model and the command to run, for the caller.
            first = failures[0]
            self.vector_error = f"{type(first).__name__}: {str(first)[:400]}"

        # Sort by distance (lower = better for cosine)
        all_results.sort(key=lambda r: r["distance"])
        return all_results[:n_results]

    def get_documents(self, ids: list[str]) -> list[dict[str, Any]]:
        """Fetch documents by their doc id, across all collections.

        Backs progressive disclosure: search returns ids and short snippets, and
        this returns the full text for the ids the caller chooses to open. Ids
        not present in any collection are silently skipped.
        """
        if not ids:
            return []
        self._ensure_client()
        found: list[dict[str, Any]] = []
        for name in COLLECTIONS:
            col = self._collections[name]
            try:
                res = col.get(ids=ids)
            except Exception:
                logger.exception("get failed on collection %s", name)
                continue
            got = res.get("ids") or []
            docs = res.get("documents") or []
            metas = res.get("metadatas") or []
            for i, doc_id in enumerate(got):
                found.append({
                    "id": doc_id,
                    "collection": name,
                    "document": docs[i] if i < len(docs) else "",
                    "metadata": metas[i] if i < len(metas) else {},
                })
        return found

    def delete(self, collection_name: str, identifier: str) -> None:
        """Delete a document by its identifier."""
        doc_id = _doc_id(collection_name, identifier)
        col = self.collection(collection_name)
        col.delete(ids=[doc_id])

    def delete_page(self, collection_name: str, file_path: str) -> None:
        """Delete every chunk indexed from one file, in both legs.

        A removed wiki page otherwise stays searchable forever: nothing
        watches for deletions, and chunk ids are derived from the path and a
        section index that the caller cannot know.
        """
        col = self.collection(collection_name)
        col.delete(where={"file_path": file_path})
        try:
            self._fts.delete_by_file_path(file_path)
        except Exception:
            logger.exception("FTS delete failed for %s (vector delete kept)", file_path)

    def delete_stale(
        self,
        collection_name: str,
        file_path: str,
        keep_identifiers: list[str],
        session_id: str | None = None,
    ) -> int:
        """Delete this file's rows whose identifiers are not in keep_identifiers.

        Only rows whose file_path metadata is exactly `file_path` are considered,
        in both legs, so rows from any other file, including a transcript that no
        longer exists on disk, are never touched. Returns rows removed.

        With `session_id`, rows that have no file_path metadata (an earlier bulk
        re-embed wrote turns with session_id and turn_number only) are also
        considered, but only when their id is exactly the id of that session's
        turn_number: "<session>:<turn>" as that re-embed stored it, or the id the
        parser gives the turn. Pass it only when the file name is unique on disk,
        as those rows cannot otherwise be told apart from another file's.
        """
        keep = {_doc_id(collection_name, ident) for ident in keep_identifiers}
        col = self.collection(collection_name)
        stored = col.get(where={"file_path": file_path}, include=[])["ids"]
        if session_id is not None:
            found = col.get(where={"session_id": session_id}, include=["metadatas"])
            for doc_id, meta in zip(found["ids"], found["metadatas"]):
                meta = meta or {}
                turn = meta.get("turn_number")
                if "file_path" in meta or not isinstance(turn, int) or isinstance(turn, bool):
                    continue
                if doc_id in (f"{session_id}:{turn}", _doc_id(collection_name, f"{session_id}:turn:{turn}")):
                    stored.append(doc_id)
        stale = [doc_id for doc_id in dict.fromkeys(stored) if doc_id not in keep]
        for start in range(0, len(stale), 500):
            col.delete(ids=stale[start:start + 500])
        if stale:
            try:
                self._fts.delete_ids(stale)
            except Exception:
                logger.exception("FTS delete failed for stale rows of %s (vector delete kept)", file_path)
        return len(stale)

    def clear_collection(self, collection_name: str) -> None:
        """Drop and recreate a single collection. Used for a clean full reindex.

        Only touches the named collection, so reindexing the wiki never affects
        the conversations collection.
        """
        if collection_name not in COLLECTIONS:
            raise ValueError(f"Unknown collection: {collection_name}. Use one of {COLLECTIONS}")
        self._ensure_client()
        assert self._client is not None
        self._client.delete_collection(name=collection_name)
        self._collections[collection_name] = self._client.get_or_create_collection(
            name=collection_name,
            embedding_function=self._embed_fn,
            metadata={"hnsw:space": "cosine"},
        )
        # The keyword leg has to be cleared too. Dropping only the vector
        # collection left its FTS rows behind, so search kept returning pages at
        # paths that had moved or been deleted (2,844 such rows had built up).
        removed = self._fts.clear_collection(collection_name)
        if removed:
            logger.info("Cleared %d keyword rows for collection %s", removed, collection_name)

    def stats(self) -> dict[str, int]:
        """Return document counts per collection, plus the keyword index."""
        counts = {name: col.count() for name, col in self._collections.items()}
        counts["fts"] = self._fts.count()
        return counts

    def rebuild_fts(self) -> int:
        """Repopulate the FTS keyword index from every document in Chroma.

        Backfills the keyword leg over data indexed before FTS existed. Clears
        then rebuilds, so it is safe to re-run.
        """
        if not self._fts.enabled:
            return 0
        self._ensure_client()
        self._fts.clear()
        total = 0
        for name in COLLECTIONS:
            col = self._collections[name]
            got = col.get()
            ids = got.get("ids") or []
            docs = got.get("documents") or []
            metas = got.get("metadatas") or []
            self._fts.upsert_many(
                ((ids[i], name, docs[i] or "", metas[i] or {}) for i in range(len(ids))),
                replace=False,
            )
            total += len(ids)
        logger.info("Rebuilt FTS index: %d documents", total)
        return total
