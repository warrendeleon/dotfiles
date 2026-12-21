"""The suite refuses every network connection, in the test process and in a command it starts."""

from __future__ import annotations

import socket
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import subprocess_env

OLLAMA = ("127.0.0.1", 11434)


def test_a_connection_to_the_local_model_service_is_refused(network_attempts) -> None:
    with socket.socket() as sock, pytest.raises(ConnectionRefusedError, match="may not open a network connection"):
        sock.connect(OLLAMA)

    assert network_attempts == [OLLAMA]
    network_attempts.clear()


def test_a_command_run_as_a_subprocess_cannot_connect_either(tmp_path: Path) -> None:
    code = (
        "import socket, sys\n"
        "s = socket.socket()\n"
        "try:\n"
        f"    s.connect({OLLAMA!r})\n"
        "except ConnectionRefusedError as e:\n"
        "    print(e); sys.exit(3)\n"
    )
    result = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=subprocess_env(tmp_path),
                            capture_output=True, text=True, timeout=60)

    assert result.returncode == 3, result.stdout + result.stderr
    assert "may not open a network connection" in result.stdout
