"""File watcher: fswatch subprocess -> enqueue conversation JSONL changes."""

from __future__ import annotations

import logging
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

from .queue_db import JobQueue, JobType

logger = logging.getLogger(__name__)

CLAUDE_PROJECTS_DIR = Path.home() / ".claude" / "projects"

EXCLUDED_PROJECT_SUFFIXES = [
    "-dotfiles-rag",
    # The session summariser runs `claude -p` from ~/.rag/summariser-workdir.
    # Its transcripts land in a project dir whose path contains this string;
    # excluding them stops the summariser's own I/O feeding back into the index.
    "summariser-workdir",
]


def is_excluded_project(path: str | Path) -> bool:
    """True if the path lies inside an excluded project.

    Every entry point that indexes or queues transcripts asks this one question.
    The excluded names are matched as substrings of the whole path, ignoring
    case (macOS volumes do), on the path as given and on its resolved target.
    That covers a path in other capitals, a link to an excluded file and a link
    to an excluded parent folder. A folder that merely contains an excluded name
    counts as excluded. A hard link or a copy looks like any other file by path
    and is not caught.
    """
    given = str(path)
    try:
        resolved = str(Path(path).resolve())
    except (OSError, RuntimeError):  # unreadable or looping link: judge the path as given
        resolved = given
    texts = (given.casefold(), resolved.casefold())
    return any(suffix.casefold() in text for suffix in EXCLUDED_PROJECT_SUFFIXES for text in texts)


class Watcher:
    """Watch for new/changed conversation JSONLs and enqueue indexing jobs."""

    def __init__(self, queue: JobQueue | None = None) -> None:
        self.queue = queue or JobQueue()
        self._process: subprocess.Popen | None = None
        self._running = False

    def _build_fswatch_cmd(self) -> list[str]:
        return [
            "fswatch",
            "--recursive",
            "--event", "Created",
            "--event", "Updated",
            "--event", "Renamed",
            "--event", "MovedTo",
            "--include", r"\.jsonl$",
            "--exclude", r".*",
            str(CLAUDE_PROJECTS_DIR),
        ]

    def _handle_event(self, path_str: str) -> None:
        path_str = path_str.strip()
        if not path_str:
            return

        path = Path(path_str)
        if not path.is_file() or path.suffix != ".jsonl":
            return

        if not str(path.resolve()).startswith(str(CLAUDE_PROJECTS_DIR)):
            return

        if is_excluded_project(path):
            return

        job_id = self.queue.enqueue(
            str(path), JobType.CONVERSATION.value, priority=10,
        )
        if job_id:
            logger.debug("Enqueued %s (job %d)", path.name, job_id)

    def run(self) -> None:
        """Run the watcher. Blocks until SIGINT/SIGTERM."""
        self._running = True

        def _stop(signum: int, frame: Any) -> None:
            logger.info("Received signal %d, stopping watcher...", signum)
            self._running = False
            if self._process:
                self._process.terminate()

        signal.signal(signal.SIGINT, _stop)
        signal.signal(signal.SIGTERM, _stop)

        watch_path = str(CLAUDE_PROJECTS_DIR)
        if not CLAUDE_PROJECTS_DIR.exists():
            logger.error("Watch path does not exist: %s", watch_path)
            return

        logger.info("Watching: %s", watch_path)

        cmd = self._build_fswatch_cmd()

        try:
            self._process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            )

            for line in self._process.stdout:
                if not self._running:
                    break
                try:
                    self._handle_event(line)
                except Exception:
                    logger.exception("Error handling event: %s", line.strip()[:100])

        except FileNotFoundError:
            logger.error("fswatch not found. Install with: brew install fswatch")
            sys.exit(1)
        except Exception:
            logger.exception("Watcher failed")
        finally:
            if self._process:
                self._process.terminate()
                self._process.wait()

        logger.info("Watcher stopped")


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    watcher = Watcher()
    watcher.run()


if __name__ == "__main__":
    main()
