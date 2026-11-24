"""The owner service: how other Hermes processes of the same profile reach the state owner.

Hermes can serve one profile from several processes (the gateway or dashboard
process and a plugin host). Only one of them owns the collector (it holds
collector.lock). That process also listens on a Unix socket, owner.sock, in
the plugin's profile-scoped data directory, created with mode 0600 so only
the same OS user can connect. Any other process asks the owner for a
snapshot by ID, the owner's status, a wallet's executions from a retained
snapshot, or a stop or restart. There is no network listener and no copy of
the snapshots on disk, so a process can never mistake an old copy for
current data: when no owner answers, nothing is running.

Protocol: one JSON object per line in each direction, one request per
connection. Requests: {"op": "ping"|"status"|"snapshot"|"wallet_trades"|
"candles"|"replay"|"stop"|"restart", ...}. Replies are JSON objects with "ok".
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import socket
import stat
import tempfile
from pathlib import Path

SOCK_NAME = "owner.sock"
MAX_LINE = 64 * 1024 * 1024
CLIENT_TIMEOUT_S = 5.0
MAX_SOCK_PATH = 100          # in bytes: Unix socket paths are limited to 104 (macOS) or 108 (Linux) bytes with the NUL


def _fallback_dirs() -> list[Path]:
    """Where a socket too long for the data directory may live instead, in order of preference: the user's runtime
    directory ($XDG_RUNTIME_DIR, private and kept in memory), the system temp folder, then the process's temp folder
    (TMPDIR may itself be long: Hermes points it under its own home)."""
    uid = os.getuid()
    dirs: list[Path] = []
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    if os.path.isabs(runtime) and os.path.isdir(runtime):
        dirs.append(Path(runtime) / "hl-desk")
    if os.path.isdir("/tmp"):
        dirs.append(Path("/tmp") / f"hl-desk-{uid}")
    dirs.append(Path(tempfile.gettempdir()) / f"hl-desk-{uid}")
    return dirs


def _nbytes(p: Path) -> int:
    """The length the kernel limits: the encoded path, in bytes, not characters."""
    return len(os.fsencode(p))


def _fits(p: Path) -> bool:
    return _nbytes(p) <= MAX_SOCK_PATH


def _private(st: os.stat_result) -> bool:
    """A directory of the current user's that nobody else can enter."""
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not (st.st_mode & 0o077)


def _usable_fallback_dir(d: Path) -> bool:
    """A fallback directory every process of the profile may settle on without creating anything: not there yet (the
    owner creates it) or private already. One that exists and isn't private, or a symlink in its place, is passed over
    by all of them alike."""
    try:
        return _private(d.lstat())
    except FileNotFoundError:
        return True
    except OSError:
        return False


def sock_path(data_dir: Path) -> Path:
    """owner.sock in the profile's data directory, or, when that path is too long for a Unix socket (measured in bytes,
    as the kernel does), a short per-profile name in the first fallback directory (see _fallback_dirs) where it fits.
    Computed, never created, from the data directory and the environment alone, so every process of the profile
    arrives at the same path. Every process must see the same XDG_RUNTIME_DIR (set or unset); one started without it
    looks in the next place and reports the collector as stopped. When nothing fits, the shortest candidate, which the
    owner refuses with the reason."""
    p = Path(data_dir) / SOCK_NAME
    if _fits(p):
        return p
    digest = hashlib.sha256(str(Path(data_dir).resolve()).encode("utf-8")).hexdigest()[:20]
    candidates = [d / f"{digest}.sock" for d in _fallback_dirs()]
    for q in candidates:
        if _fits(q) and _usable_fallback_dir(q.parent):
            return q
    return min(candidates, key=_nbytes)


def _secure_fallback_dir(d: Path) -> str | None:
    """Create the fallback directory 0700 if it isn't there and check it is private; an error message otherwise."""
    try:
        d.mkdir(mode=0o700, exist_ok=True)
        st = d.lstat()                  # the entry itself: a symlink to a private directory doesn't count
    except OSError as exc:
        return f"can't create the owner socket directory {d}: {exc}"
    if not _private(st):
        return (f"the owner socket directory {d} isn't private to the user running Hermes; remove it, make it mode "
                "0700, or set XDG_RUNTIME_DIR to a short private directory")
    return None


class OwnerServer:
    """Runs on the collector's own event loop; `api(request) -> reply` must be quick and non-blocking."""

    def __init__(self, path: Path, api) -> None:
        self.path = Path(path)
        self.api = api
        self.server: asyncio.AbstractServer | None = None
        self.error: str | None = None

    async def start(self) -> None:
        n = _nbytes(self.path)
        if n > MAX_SOCK_PATH:
            self.error = (f"owner socket path is too long for a Unix socket ({n} bytes at its shortest, the limit is "
                          f"{MAX_SOCK_PATH}); use a shorter HERMES_HOME, or set XDG_RUNTIME_DIR to a short private "
                          "directory")
            return
        if self.path.name != SOCK_NAME:                 # a fallback directory, not the profile's data directory
            self.error = _secure_fallback_dir(self.path.parent)
            if self.error:
                return
        try:
            self.path.unlink()   # a socket left by a dead owner; this process holds the lock now
        except FileNotFoundError:
            pass
        old = os.umask(0o177)
        try:
            self.server = await asyncio.start_unix_server(self._handle, path=str(self.path), limit=MAX_LINE)
        except OSError as exc:          # surfaced as owner_service_error; the collector itself goes on
            self.error = f"can't listen on the owner socket: {exc}"
            return
        finally:
            os.umask(old)
        os.chmod(self.path, 0o600)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = await asyncio.wait_for(reader.readline(), CLIENT_TIMEOUT_S)
            try:
                req = json.loads(line or b"{}")
                reply = self.api(req if isinstance(req, dict) else {})
            except Exception as exc:
                reply = {"ok": False, "error": f"owner error: {type(exc).__name__}: {exc}"}
            writer.write(json.dumps(reply, separators=(",", ":"), default=str).encode("utf-8") + b"\n")
            await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()

    async def close(self) -> None:
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()
            self.server = None
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


def request(path: Path, req: dict, timeout: float = CLIENT_TIMEOUT_S) -> dict | None:
    """Ask the owner. Returns None when no owner is listening; a plain answer with the reason when the owner can't be
    asked at all (a host that forbids Unix sockets), so a route or a tool answers as for a missing collector, never
    with a traceback. Blocking: call off the event loop."""
    s = None
    try:
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        except OSError as exc:
            return {"ok": False, "error": f"the owner can't be asked: can't open a Unix socket "
                                          f"({type(exc).__name__}: {exc})"}
        s.settimeout(timeout)
        try:
            s.connect(str(path))
        except (FileNotFoundError, ConnectionRefusedError, OSError):
            return None
        s.sendall(json.dumps(req).encode("utf-8") + b"\n")
        chunks, total = [], 0
        while True:
            b = s.recv(1 << 20)
            if not b:
                break
            chunks.append(b)
            total += len(b)
            if b.endswith(b"\n") or total > MAX_LINE:
                break
        data = b"".join(chunks)
        if not data:
            return None
        return json.loads(data)
    except (socket.timeout, ValueError, OSError) as exc:
        return {"ok": False, "error": f"the owner didn't answer: {type(exc).__name__}: {exc}"}
    finally:
        if s is not None:
            s.close()
