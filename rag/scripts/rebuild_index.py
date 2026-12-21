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
gone are kept. Rerun after an interruption at any point: rows already copied
are skipped, and a swap left half done is finished. While a migration is
unfinished the store refuses to open. A rerun after it finished does nothing.
The keyword index holds only text, so it needs no rebuild.

A later model change is refused while <name>_previous_embedding exists. Once
the migrated store has been checked, drop-previous deletes those collections.
A copy started with another model than the configured one is never resumed:
the command refuses and names it. discard-unfinished deletes that copy, and
only before the swap has begun; the live collections are not touched.

Usage:
    python -m scripts.rebuild_index conversations [--restart] [--limit N]
    python -m scripts.rebuild_index embedding
    python -m scripts.rebuild_index drop-previous
    python -m scripts.rebuild_index discard-unfinished
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.indexer import index_conversation
from src.store import (
    COLLECTIONS, DEFAULT_DB_PATH, Store, configured_model, default_embedding_function, model_changed, recorded_model,
)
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


class MigrationRefused(RuntimeError):
    """The store is in a state the command will not change. The message says what to run."""


DROP_COMMAND = "python -m scripts.rebuild_index drop-previous"
MIGRATE_COMMAND = "python -m scripts.rebuild_index embedding"
DISCARD_COMMAND = "python -m scripts.rebuild_index discard-unfinished"


def _states(client) -> dict[str, tuple[bool, bool, bool]]:
    """(live, migrating, previous) collection present, for each collection in any form."""
    present = {c.name for c in client.list_collections()}
    states = {}
    for name in COLLECTIONS:
        state = (name in present, f"{name}_migrating" in present, f"{name}_previous_embedding" in present)
        if any(state):
            states[name] = state
    return states


def _mid_swap(states: dict[str, tuple[bool, bool, bool]]) -> bool:
    """True once a run has begun swapping collections in and has not finished."""
    swapping = any(state == (True, False, True) for state in states.values()) and any(
        state == (True, True, False) for state in states.values())
    return swapping or any(previous and not live for live, _migrating, previous in states.values())


def _read(client, name: str):
    try:
        return client.get_collection(name)
    except Exception:  # the stored embedding function cannot be rebuilt here: read rows without it
        return client.get_collection(name, embedding_function=None)


def _built_with(client, name: str, embedding_fn) -> bool:
    """True when the collection was embedded by this function and, where it records one, this model."""
    try:
        collection = client.get_collection(name, embedding_function=embedding_fn)
    except ValueError as e:
        if "embedding function" in str(e).lower():
            return False
        raise
    return not model_changed(collection, embedding_fn)


def _describe(embedding_fn) -> str:
    return f"{embedding_fn.name()} ({configured_model(embedding_fn) or 'model not recorded'})"


def _recorded(client, name: str) -> str:
    """Name and model a collection was built with, as text."""
    collection = _read(client, name)
    try:
        persisted = collection.configuration["embedding_function"]
        return f"{persisted.name()} ({recorded_model(collection) or 'model not recorded'})"
    except Exception:
        return "an unknown embedding"


def migrate_embedding(client, embedding_fn, *, batch: int = 64, log=print) -> dict[str, int]:
    """Copy every row into collections embedded by `embedding_fn`, then swap them in.

    Returns the rows in each collection swapped in by this run, or {} when an
    earlier run already finished. The old collections are renamed, not deleted,
    and only after every copy is complete. A run interrupted anywhere resumes:
    copied rows are not embedded again, and a half-done swap is finished. Raises
    MigrationRefused, before changing anything, while <name>_previous_embedding
    exists from a finished migration and the configured model differs again.
    """
    # Per collection: (live, migrating, previous). A run copies every collection
    # (T,F,F -> T,T,F), then swaps each in turn (-> F,T,T -> T,F,T), so a
    # finished collection only ever sits beside one still copying or swapping.
    states = _states(client)
    for name, (live, migrating, previous) in states.items():
        if live and migrating and previous:
            raise MigrationRefused(
                f"{name}_previous_embedding is left from an earlier migration and {name}_migrating exists. "
                f"Run `{DROP_COMMAND}`, then `{MIGRATE_COMMAND}` again to finish the new copy."
            )
        if not live and not (migrating and previous):
            raise MigrationRefused(
                f"The {name} collection is missing, and there is no {name}_migrating and "
                f"{name}_previous_embedding pair to finish it from. Nothing was changed."
            )
    leftovers = [name for name, state in states.items() if state[1] and not _built_with(client, f"{name}_migrating", embedding_fn)]
    if leftovers:
        # Every copy counts, including one built with the configured model: if the others differ,
        # setting the model back to either would be refused by the other.
        started_with = {name: _recorded(client, f"{name}_migrating") for name, state in states.items() if state[1]}
        details = "; ".join(f"{name}_migrating was started with {model}" for name, model in started_with.items())
        way_out = (
            f"Either set embedding_model in ~/.rag/config.yaml back to that model and run `{MIGRATE_COMMAND}` to "
            f"finish the copy, or run `{DISCARD_COMMAND}` to delete the copy and then `{MIGRATE_COMMAND}` to start "
            f"again with the configured model."
        )
        if len(set(started_with.values())) > 1:
            # No single model finishes every copy, so setting one back would only refuse on the other.
            way_out = (
                f"The copies were started with different models, so none can be finished. Run `{DISCARD_COMMAND}` "
                f"to delete them, then `{MIGRATE_COMMAND}` to start again with the configured model."
            )
            if _mid_swap(states):
                way_out = (
                    "The copies were started with different models and the swap has begun, so none can be finished "
                    "or discarded here. Restore the store from a backup."
                )
        elif _mid_swap(states):
            way_out = (
                f"The swap has already begun, so the copy cannot be discarded: set embedding_model in "
                f"~/.rag/config.yaml back to that model and run `{MIGRATE_COMMAND}` to finish it."
            )
        raise MigrationRefused(
            f"{details}, but the configured embedding is {_describe(embedding_fn)}, and a copy must not mix vectors "
            f"from two models. Nothing was changed, and the original rows are intact. {way_out}"
        )
    finished = [name for name, state in states.items() if state == (True, False, True)]
    pending = [name for name in states if name not in finished]
    if finished and not pending and all(_built_with(client, name, embedding_fn) for name in finished):
        log("The migration already finished; nothing to do.")
        return {}
    if finished and (not pending or any(states[name] == (True, False, False) for name in pending)):
        names = ", ".join(f"{name}_previous_embedding" for name in finished)
        raise MigrationRefused(
            f"{names} already exist from an earlier migration, so another one cannot keep the current "
            f"collections. Check that search works, then run `{DROP_COMMAND}` to delete them, and run "
            f"`{MIGRATE_COMMAND}` again."
        )

    for name in pending:
        live, _migrating, _previous = states[name]
        old = _read(client, name if live else f"{name}_previous_embedding")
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
    for name in pending:
        counts[name] = client.get_collection(f"{name}_migrating").count()
        if states[name][0]:
            client.get_collection(name).modify(name=f"{name}_previous_embedding")
        client.get_collection(f"{name}_migrating").modify(name=name)
    return counts


def drop_previous(client, *, log=print) -> dict[str, int]:
    """Delete the <name>_previous_embedding collections of a finished migration.

    Returns the rows each deleted collection held. Raises MigrationRefused,
    before deleting anything, while any migration is unfinished.
    """
    if _mid_swap(_states(client)):
        raise MigrationRefused(
            f"The embedding migration is unfinished, so nothing was deleted. Run `{MIGRATE_COMMAND}` to "
            f"finish it first."
        )
    dropped: dict[str, int] = {}
    for name, (_live, _migrating, previous) in _states(client).items():
        if previous:
            old = f"{name}_previous_embedding"
            dropped[old] = _read(client, old).count()
            client.delete_collection(name=old)
            log(f"deleted {old} ({dropped[old]} rows)")
    return dropped


def discard_unfinished(client, *, log=print) -> dict[str, int]:
    """Delete the <name>_migrating copies of an embedding migration that was stopped and abandoned.

    Returns the rows each deleted copy held. The live collections are not touched. Raises
    MigrationRefused, before deleting anything, once the swap has begun (from then on a copy
    holds rows the live collections do not) and when a copy has no original collection.
    """
    states = _states(client)
    if _mid_swap(states):
        raise MigrationRefused(
            f"The swap of the new collections has begun, so nothing was deleted. Run `{MIGRATE_COMMAND}` to "
            f"finish it."
        )
    orphans = [name for name, (live, migrating, _previous) in states.items() if migrating and not live]
    if orphans:
        details = "; ".join(f"The {name} collection is missing, so {name}_migrating may hold the only remaining rows" for name in orphans)
        raise MigrationRefused(
            f"{details}. Nothing was deleted. Restore the missing collection from a backup of the store, then run "
            f"`{DISCARD_COMMAND}` again if the copy is still unwanted."
        )
    dropped: dict[str, int] = {}
    for name, (_live, migrating, _previous) in states.items():
        if migrating:
            copy = f"{name}_migrating"
            dropped[copy] = _read(client, copy).count()
            client.delete_collection(name=copy)
            log(f"deleted {copy} ({dropped[copy]} rows)")
    return dropped


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    conv = sub.add_parser("conversations", help="re-derive turns for transcripts on disk")
    conv.add_argument("--restart", action="store_true", help="ignore the progress file and start a new pass")
    conv.add_argument("--limit", type=int, help="rebuild at most N transcripts, then stop")
    sub.add_parser("embedding", help="re-embed every stored row with the configured model")
    sub.add_parser("drop-previous", help="delete the <name>_previous_embedding collections of a finished migration")
    sub.add_parser("discard-unfinished", help="delete the <name>_migrating copy of an abandoned embedding migration")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    if args.command == "conversations":
        counts = rebuild_conversations(Store(), restart=args.restart, limit=args.limit)
        print(
            f"rebuilt {counts['rebuilt']} transcripts ({counts['turns']} turns embedded), "
            f"skipped {counts['skipped']} already done. Rerun to resume; --restart for a new pass."
        )
        return
    import chromadb

    client = chromadb.PersistentClient(
        path=str(DEFAULT_DB_PATH), settings=chromadb.Settings(anonymized_telemetry=False),
    )
    try:
        if args.command == "embedding":
            counts = migrate_embedding(client, default_embedding_function(), log=lambda line: logger.info(line))
            if counts:
                print(f"re-embedded {counts}. Old collections kept as <name>_previous_embedding.")
            else:
                print("Nothing to do: the store is already embedded with the configured model.")
        elif args.command == "discard-unfinished":
            dropped = discard_unfinished(client, log=lambda line: logger.info(line))
            print(f"deleted {dropped}." if dropped else "Nothing to delete: no <name>_migrating collection.")
        else:
            dropped = drop_previous(client, log=lambda line: logger.info(line))
            print(f"deleted {dropped}." if dropped else "Nothing to delete: no <name>_previous_embedding collection.")
    except MigrationRefused as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
