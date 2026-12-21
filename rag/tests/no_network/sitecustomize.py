"""Loaded first by every test subprocess (via PYTHONPATH): it may not open a network connection.

A command run as a subprocess does not inherit the suite's guard, and its default Ollama address is
http://localhost:11434, so a test that lets it embed would reach the real service.
"""

import socket

_INET = (socket.AF_INET, socket.AF_INET6)


def _refuse(self, address):
    if self.family in _INET:
        raise ConnectionRefusedError(f"tests may not open a network connection (tried {address!r})")


_connect, _connect_ex = socket.socket.connect, socket.socket.connect_ex


def connect(self, address):
    _refuse(self, address)
    return _connect(self, address)


def connect_ex(self, address):
    _refuse(self, address)
    return _connect_ex(self, address)


socket.socket.connect, socket.socket.connect_ex = connect, connect_ex
