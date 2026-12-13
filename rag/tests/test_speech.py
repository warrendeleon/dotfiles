"""The marker MONDAY's speech server touches while it is in use."""

from __future__ import annotations

import os
from pathlib import Path

from src.speech import SPEECH_HOLD_SECONDS, speech_active


def test_speech_is_active_for_the_hold_time_after_a_request(tmp_path: Path) -> None:
    marker = tmp_path / "speech-active"
    assert speech_active(now=1000.0, path=marker) is False  # never used

    marker.touch()
    os.utime(marker, (1000.0, 1000.0))
    assert speech_active(now=1000.0 + SPEECH_HOLD_SECONDS - 1, path=marker) is True
    assert speech_active(now=1000.0 + SPEECH_HOLD_SECONDS, path=marker) is False
