"""The optional alert sound file (setting alert_sound_file) the dashboard tab can play on a new move alert: one hardened
open shared by the snapshot's alert_sound flag (check) and the alert-sound route (read), so the two can never disagree.
Only a regular file (itself not a symbolic link: O_NOFOLLOW refuses a link as the final path component, while links in
its parent directories are followed, as macOS's /tmp and /var are) with a supported extension and at most 2 MB is
served; no reason string ever names the path."""

from __future__ import annotations

import errno
import os
import stat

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
