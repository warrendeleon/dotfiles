#!/usr/bin/env python3
"""Rebuild the conversation index in place from the transcripts on disk.

Use it after a parser change, which renumbers turns, so rows written by the
old parser are replaced. For every transcript that exists, the turns are
parsed again, all of them are embedded (unchanged text included), and rows
that file once produced under ids the parser no longer emits are deleted, in
both the vector and keyword indexes. A transcript that is no longer on disk is
never read and its rows are never touched: those stored turns are the only
copy left.

Safe to interrupt and rerun. Each finished transcript is recorded in a
progress file, and a rerun skips them. Pass --restart to begin a new pass.
Stop the indexer first: two processes embedding at once only compete for the
GPU.

Usage:
    python -m scripts.rebuild_index conversations [--restart] [--limit N]
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.indexer import index_conversation
from src.store import Store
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

    counts = {"rebuilt": 0, "skipped": 0, "turns": 0}
    for path in _transcripts(projects_dir):
        if str(path) in done:
            counts["skipped"] += 1
            continue
        if limit is not None and counts["rebuilt"] >= limit:
            break
        counts["turns"] += index_conversation(store, path, force=True)
        with open(progress_path, "a", encoding="utf-8") as progress:
            progress.write(f"{path}\n")
        counts["rebuilt"] += 1
        logger.info("rebuilt %s", path.name)
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    conv = sub.add_parser("conversations", help="re-derive turns for transcripts on disk")
    conv.add_argument("--restart", action="store_true", help="ignore the progress file and start a new pass")
    conv.add_argument("--limit", type=int, help="rebuild at most N transcripts, then stop")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    if args.command == "conversations":
        counts = rebuild_conversations(Store(), restart=args.restart, limit=args.limit)
        print(
            f"rebuilt {counts['rebuilt']} transcripts ({counts['turns']} turns embedded), "
            f"skipped {counts['skipped']} already done. Rerun to resume; --restart for a new pass."
        )


if __name__ == "__main__":
    main()
