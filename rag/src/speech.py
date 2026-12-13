"""Whether MONDAY's speech server on this Mac is in use.

The speech server touches SPEECH_FILE on every transcription and synthesis
request (its TTS_BUSY_FILE setting). Speech and the embedder share one GPU, so
the indexer and the summary sweep wait while the file is fresh.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

SPEECH_FILE = Path(os.environ.get("RAG_SPEECH_FILE") or (Path.home() / ".rag" / "speech-active"))
# A spoken conversation has gaps between turns; hold for this long after the last request.
SPEECH_HOLD_SECONDS = 300


def speech_active(now: float | None = None, path: Path | None = None) -> bool:
    """True when the speech server took a request in the last SPEECH_HOLD_SECONDS."""
    try:
        age = (now if now is not None else time.time()) - (path or SPEECH_FILE).stat().st_mtime
    except OSError:
        return False
    return age < SPEECH_HOLD_SECONDS
