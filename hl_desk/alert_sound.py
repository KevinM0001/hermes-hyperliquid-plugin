"""The alert sounds the dashboard tab can play on a new move alert: the optional custom file (setting alert_sound_file)
and the plugin's bundled clip (BUILTIN_PATH, the built-in throwback two-note uh-oh clip, the plugin's own synthesized sound). One hardened open shared by
the snapshot's alert_sound flag (check, check_builtin) and the alert-sound route (read, read_builtin), so the flag and
the route can never disagree. Only a regular file (itself not a symbolic link: O_NOFOLLOW refuses a link as the final
path component, while links in its parent directories are followed, as macOS's /tmp and /var are) with a supported
extension and at most 2 MB is served; the bundled clip also only while its size and sha256 are the pinned ones; no
reason string ever names a path."""

from __future__ import annotations

import errno
import hashlib
import os
import stat
from pathlib import Path

MAX_BYTES = 2 * 1024 * 1024
MEDIA_TYPES = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".oga": "audio/ogg", ".m4a": "audio/mp4",
               ".flac": "audio/flac", ".aac": "audio/aac"}
R_UNSET = "no alert_sound_file set"
R_RELATIVE = "alert_sound_file isn't an absolute path"
R_EXT = "unsupported extension; one of .wav .mp3 .ogg .oga .m4a .flac .aac"
R_UNREADABLE = "the file can't be read (not found or no permission)"
R_SYMLINK = "a symbolic link isn't served; name the file itself"
R_NOT_REGULAR = "not a regular file"
R_EMPTY = "empty file"
R_TOO_LARGE = "larger than 2 MB"
R_BUILTIN = "the bundled clip is missing or altered"
_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOCTTY", 0)


def _inspect(path):
    """(fd, media_type, size, None) with the file open, or (None, None, None, reason). One open, no lstat-then-open
    window: the final component can't be swapped for a symlink (O_NOFOLLOW -> ELOOP) or a FIFO (O_NONBLOCK, then refused
    by fstat) between a check and the read."""
    if not isinstance(path, str) or not path:
        return None, None, None, R_UNSET
    if not os.path.isabs(path):
        return None, None, None, R_RELATIVE
    media = MEDIA_TYPES.get(os.path.splitext(path)[1].lower())
    if media is None:
        return None, None, None, R_EXT
    try:
        fd = os.open(path, _FLAGS)
    except OSError as exc:
        return None, None, None, (R_SYMLINK if exc.errno == errno.ELOOP else R_UNREADABLE)
    except ValueError:              # a path the OS can't take, such as one with an embedded NUL character
        return None, None, None, R_UNREADABLE
    try:
        st = os.fstat(fd)
    except (OSError, ValueError):
        os.close(fd)
        return None, None, None, R_UNREADABLE
    reason = (R_NOT_REGULAR if not stat.S_ISREG(st.st_mode) else R_EMPTY if st.st_size == 0
              else f"{R_TOO_LARGE} ({st.st_size:,} bytes)" if st.st_size > MAX_BYTES else None)
    if reason:
        os.close(fd)
        return None, None, None, reason
    return fd, media, st.st_size, None


def check(path) -> dict:
    """The snapshot's alert_sound block (without checked_at): whether a file is configured and whether it would be served,
    with the reason when not, its media type and size when it would. The file isn't read."""
    fd, media, size, reason = _inspect(path)
    if fd is not None:
        os.close(fd)
    return {"configured": bool(path), "valid": reason is None, "reason": reason, "media_type": media, "size_bytes": size}


def read(path) -> tuple[bytes | None, str | None, str | None]:
    """(data, media_type, None) or (None, None, reason): the file's bytes through the same open and checks as check(),
    read in bounded pieces on the caller's thread."""
    fd, media, _size, reason = _inspect(path)
    if reason is not None:
        return None, None, reason
    buf = bytearray()
    try:
        while len(buf) <= MAX_BYTES:
            chunk = os.read(fd, MAX_BYTES + 1 - len(buf))
            if not chunk:
                break
            buf += chunk
    except OSError:
        return None, None, R_UNREADABLE
    finally:
        os.close(fd)
    if len(buf) > MAX_BYTES:
        return None, None, R_TOO_LARGE
    if not buf:
        return None, None, R_EMPTY
    return bytes(buf), media, None


# The bundled clip: the dashboard's built-in alert sound, packaged with the plugin and served by the alert-sound route
# with builtin=1. It goes through read()'s open and checks like a custom file, and is served only while its size and
# sha256 are the pinned ones: a missing, replaced or altered asset is refused with one plain reason (never its path).
# The bytes are kept after the first successful read (one tuple, assigned once; a concurrent first read reads twice).
BUILTIN_PATH = Path(__file__).resolve().parent / "assets" / "alert.wav"
BUILTIN_MEDIA_TYPE = "audio/wav"
BUILTIN_SHA256 = "91820b9006a2a6af8e630519d1532f3f7fd2cae2578e8a6bb6813bf3290a0661"
BUILTIN_BYTES = 40616
_builtin: tuple[bytes, str] | None = None


def read_builtin() -> tuple[bytes | None, str | None, str | None]:
    """(data, media_type, None) or (None, None, R_BUILTIN): the bundled clip's bytes through read()'s open and checks,
    then its pinned size and sha256; read once per process and kept. Every refusal is the one reason."""
    global _builtin
    kept = _builtin
    if kept is not None:
        return kept[0], kept[1], None
    try:
        data, media, reason = read(str(BUILTIN_PATH))
    except Exception:
        return None, None, R_BUILTIN
    if (reason is not None or data is None or media != BUILTIN_MEDIA_TYPE or len(data) != BUILTIN_BYTES
            or hashlib.sha256(data).hexdigest() != BUILTIN_SHA256):
        return None, None, R_BUILTIN
    _builtin = (data, media)
    return data, media, None


def check_builtin() -> dict:
    """The snapshot's alert_sound.builtin block: whether the bundled clip would be served (read_builtin, so the file is
    read once and kept for the route), with the reason when not and its media type and size when it would."""
    data, media, reason = read_builtin()
    return {"available": reason is None, "reason": reason, "media_type": media,
            "size_bytes": len(data) if data is not None else None}
