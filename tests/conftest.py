"""Test setup: the engine is imported as the top-level package 'hl_desk' from the repo root.

The tests use recorded public data (tests/fixtures/recorded) and synthetic
inputs only. A guard fails any test that tries to reach a non-local address,
so the suite runs with the network off.
"""

from __future__ import annotations

import socket
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_real_connect = socket.socket.connect
_real_create_connection = socket.create_connection


def _is_local(addr) -> bool:
    host = addr[0] if isinstance(addr, tuple) else addr
    return isinstance(host, str) and (host in ("127.0.0.1", "::1", "localhost") or host.startswith("/"))


def _guard_connect(self, addr):
    if self.family == socket.AF_UNIX or _is_local(addr):
        return _real_connect(self, addr)
    raise AssertionError(f"test tried to reach the network: {addr!r}")


def _guard_create_connection(addr, *a, **k):
    if _is_local(addr):
        return _real_create_connection(addr, *a, **k)
    raise AssertionError(f"test tried to reach the network: {addr!r}")


@pytest.fixture(autouse=True)
def network_off(monkeypatch):
    monkeypatch.setattr(socket.socket, "connect", _guard_connect)
    monkeypatch.setattr(socket, "create_connection", _guard_create_connection)
    yield

@pytest.fixture
def short_root():
    """A short private directory for the owner-socket tests: under /tmp when it exists, so the candidates built on it
    fit the socket-path limit whatever TMPDIR is (pytest's tmp_path and a TMPDIR under a long Hermes home are too
    long; macOS's default TMPDIR is about 49 characters). Skips when no root short enough exists."""
    import os
    import shutil
    import tempfile

    from hl_desk import owner

    base = "/tmp" if os.path.isdir("/tmp") else None
    d = Path(tempfile.mkdtemp(prefix="hd", dir=base))
    try:
        if len(os.fsencode(d)) + len("/run/hl-desk/") + 25 > owner.MAX_SOCK_PATH:
            pytest.skip(f"no temp root short enough for a socket path under {owner.MAX_SOCK_PATH} bytes: {d}")
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)

