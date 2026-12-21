#!/usr/bin/env python3
"""Rebuild the index in place.

conversations: re-derive turns from the transcripts on disk.
embedding: re-embed every stored row after the embedding model or backend changed.

Conversations: use it after a parser change, which renumbers turns, so rows written by the
old parser are replaced. For every transcript that exists, the turns are
parsed again, all of them are embedded (unchanged text included), and rows
that file once produced under ids the parser no longer emits are deleted, in
both the vector and keyword indexes. Rows stored without file_path (an earlier
bulk re-embed dropped it) are matched by session and exact turn id instead,
and only for file names that occur once on disk. A transcript that is no
longer on disk is never read and its rows are never touched: those stored
turns are the only copy left.

Safe to interrupt and rerun. Each finished transcript is recorded in a
progress file, and a rerun skips them. Pass --restart to begin a new pass.
Stop the indexer first: two processes embedding at once only compete for the
GPU.

Embedding: the store refuses to open once the configured embedding differs
from the one it was built with. This copies every stored document and its
metadata, ids unchanged, into new collections embedded with the configured
model, then swaps them in and keeps the old ones as <name>_previous_embedding.
It reads the stored text, not the transcripts, so turns whose transcript is
gone are kept. Rerun after an interruption: rows already copied are skipped.
The keyword index holds only text, so it needs no rebuild.

Usage:
    python -m scripts.rebuild_index conversations [--restart] [--limit N]
    python -m scripts.rebuild_index embedding
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.indexer import index_conversation
from src.store import COLLECTIONS, DEFAULT_DB_PATH, Store, default_embedding_function
from src.watcher import EXCLUDED_PROJECT_SUFFIXES

logger = logging.getLogger(__name__)

CONVERSATION_DIR = Path.home() / ".claude" / "projects"
PROGRESS_PATH = Path.home() / ".rag" / "rebuild-conversations.progress"


def _transcripts(projects_dir: Path) -> list[Path]:
    return sorted(
        path for path in projects_dir.rglob("*.jsonl")
        if not any(suffix in str(path) for suffix in EXCLUDED_PROJECT_SUFFIXES)
    )


def rebuild_conversations(
    store: Store,
    projects_dir: Path = CONVERSATION_DIR,
    progress_path: Path = PROGRESS_PATH,
    *,
    restart: bool = False,
    limit: int | None = None,
) -> dict[str, int]:
    """Re-derive the turns of every transcript on disk. Returns counts."""
    progress_path.parent.mkdir(parents=True, exist_ok=True)
    if restart and progress_path.exists():
        progress_path.unlink()
    done = set(progress_path.read_text(encoding="utf-8").splitlines()) if progress_path.exists() else set()

    # Turn ids come from the file name alone, and subagent transcripts are often
    # copied into several sessions under one name, so rows stored without
    # file_path are matched only when the name occurs once on disk (excluded
    # projects included).
    names = Counter(path.stem for path in projects_dir.rglob("*.jsonl"))
    counts = {"rebuilt": 0, "skipped": 0, "turns": 0}
    for path in _transcripts(projects_dir):
        if str(path) in done:
            counts["skipped"] += 1
            continue
        if limit is not None and counts["rebuilt"] >= limit:
            break
        counts["turns"] += index_conversation(store, path, force=True, unique_name=names[path.stem] == 1)
        with open(progress_path, "a", encoding="utf-8") as progress:
            progress.write(f"{path}\n")
        counts["rebuilt"] += 1
        logger.info("rebuilt %s", path.name)
    return counts


def migrate_embedding(client, embedding_fn, *, batch: int = 64, log=print) -> dict[str, int]:
    """Copy every row into collections embedded by `embedding_fn`, then swap them in.

    Returns rows copied per collection. The old collections are renamed, not
    deleted, and only after every copy is complete.
    """
    names = [name for name in COLLECTIONS if name in {c.name for c in client.list_collections()}]
    for name in names:
        try:
            old = client.get_collection(name)
        except Exception:  # the stored embedding function cannot be rebuilt here: read rows without it
            old = client.get_collection(name, embedding_function=None)
        new = client.get_or_create_collection(
            name=f"{name}_migrating", embedding_function=embedding_fn, metadata={"hnsw:space": "cosine"},
        )
        total = old.count()
        for offset in range(0, total, batch):
            rows = old.get(limit=batch, offset=offset, include=["documents", "metadatas"])
            present = set(new.get(ids=rows["ids"], include=[])["ids"])
            keep = [i for i, row_id in enumerate(rows["ids"]) if row_id not in present]
            if keep:
                new.add(
                    ids=[rows["ids"][i] for i in keep],
                    documents=[rows["documents"][i] or "" for i in keep],
                    metadatas=[rows["metadatas"][i] or None for i in keep],
                )
            log(f"{name}: {min(offset + batch, total)}/{total}")
        if new.count() != total:
            raise RuntimeError(f"{name}: copied {new.count()} of {total} rows, not swapping")
    counts: dict[str, int] = {}
    for name in names:
        counts[name] = client.get_collection(f"{name}_migrating").count()
        client.get_collection(name).modify(name=f"{name}_previous_embedding")
        client.get_collection(f"{name}_migrating").modify(name=name)
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    conv = sub.add_parser("conversations", help="re-derive turns for transcripts on disk")
    conv.add_argument("--restart", action="store_true", help="ignore the progress file and start a new pass")
    conv.add_argument("--limit", type=int, help="rebuild at most N transcripts, then stop")
    sub.add_parser("embedding", help="re-embed every stored row with the configured model")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    if args.command == "conversations":
        counts = rebuild_conversations(Store(), restart=args.restart, limit=args.limit)
        print(
            f"rebuilt {counts['rebuilt']} transcripts ({counts['turns']} turns embedded), "
            f"skipped {counts['skipped']} already done. Rerun to resume; --restart for a new pass."
        )
    elif args.command == "embedding":
        import chromadb

        client = chromadb.PersistentClient(
            path=str(DEFAULT_DB_PATH), settings=chromadb.Settings(anonymized_telemetry=False),
        )
        counts = migrate_embedding(client, default_embedding_function(), log=lambda line: logger.info(line))
        print(f"re-embedded {counts}. Old collections kept as <name>_previous_embedding.")


if __name__ == "__main__":
    main()
