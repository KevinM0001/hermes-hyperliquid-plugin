"""Where the owner socket goes when the profile's data directory is too long for a Unix socket.

sock_path only computes a path, from the data directory and the environment, so every process of the profile (the
owner and its clients) arrives at the same one: owner.sock in the data directory when it fits (in bytes, as the kernel
counts), otherwise a per-profile name in the first short private directory of $XDG_RUNTIME_DIR/hl-desk,
/tmp/hl-desk-<uid>, the process's temp folder.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from hl_desk import owner

ROOT = Path(__file__).resolve().parent.parent
LONG = Path("/" + "y" * 120)                 # a data directory whose owner.sock can't fit
FAKE_UID = 424242                            # so the /tmp candidate is one no machine has


@pytest.fixture
def short_root():
    """A short directory under the system temp folder; pytest's own tmp_path is too long for these candidates."""
    d = Path(tempfile.mkdtemp(prefix="hd"))
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def no_runtime_dir(monkeypatch):
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(os, "getuid", lambda: FAKE_UID)


def test_a_short_data_dir_keeps_owner_sock_up_to_the_limit():
    assert str(owner.sock_path(Path("/hd"))) == "/hd/owner.sock"
    fits = Path("/" + "a" * (owner.MAX_SOCK_PATH - len("/owner.sock") - 1))
    assert len(str(fits / "owner.sock")) == owner.MAX_SOCK_PATH
    assert owner.sock_path(fits) == fits / "owner.sock"
    over = Path("/" + "a" * (owner.MAX_SOCK_PATH - len("/owner.sock")))
    assert owner.sock_path(over).name != "owner.sock" and len(str(owner.sock_path(over))) <= owner.MAX_SOCK_PATH


def test_a_long_data_dir_uses_the_runtime_dir_when_it_is_set_and_exists(short_root, monkeypatch):
    run = short_root / "run"
    run.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
    p = owner.sock_path(LONG)
    assert p.parent == run / "hl-desk" and len(p.name) == 25 and p.suffix == ".sock"
    assert len(str(p)) <= owner.MAX_SOCK_PATH
    assert not p.parent.exists()                         # computed, not created
    # set but missing, or relative: not a candidate
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(short_root / "gone"))
    assert owner.sock_path(LONG).parent != short_root / "gone" / "hl-desk"
    monkeypatch.setenv("XDG_RUNTIME_DIR", "run")
    assert owner.sock_path(LONG).parent != Path("run/hl-desk")


def test_without_a_runtime_dir_the_socket_goes_under_tmp(no_runtime_dir):
    p = owner.sock_path(LONG)
    assert p.parent == Path("/tmp") / f"hl-desk-{FAKE_UID}"
    assert len(str(p)) <= owner.MAX_SOCK_PATH


def test_a_long_tmpdir_is_ignored(short_root, no_runtime_dir, monkeypatch):
    long_tmp = short_root / ("t" * 120)
    long_tmp.mkdir()
    monkeypatch.setenv("TMPDIR", str(long_tmp))
    monkeypatch.setattr(tempfile, "tempdir", None)       # let gettempdir() read TMPDIR afresh
    assert Path(tempfile.gettempdir()) == long_tmp       # the process's temp folder really is the long one
    assert owner._fallback_dirs()[-1] == long_tmp / f"hl-desk-{FAKE_UID}"
    assert owner.sock_path(LONG).parent == Path("/tmp") / f"hl-desk-{FAKE_UID}"


def test_the_limit_holds_in_both_orders(short_root, no_runtime_dir, monkeypatch):
    # a runtime directory whose candidate would be too long is passed over for /tmp
    long_run = short_root / ("r" * 80)
    long_run.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(long_run))
    assert len(str(owner._fallback_dirs()[0] / ("x" * 25))) > owner.MAX_SOCK_PATH
    p = owner.sock_path(LONG)
    assert p.parent == Path("/tmp") / f"hl-desk-{FAKE_UID}" and len(str(p)) <= owner.MAX_SOCK_PATH
    # a short one is taken first
    run = short_root / "run"
    run.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
    assert owner.sock_path(LONG).parent == run / "hl-desk"


def test_the_same_path_in_two_calls_and_two_interpreters(short_root, monkeypatch):
    run = short_root / "run"
    run.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
    here = owner.sock_path(LONG)
    assert owner.sock_path(LONG) == here
    code = ("import sys; sys.path.insert(0, sys.argv[1]); from pathlib import Path; from hl_desk import owner; "
            "print(owner.sock_path(Path(sys.argv[2])))")
    env = {**os.environ, "XDG_RUNTIME_DIR": str(run), "PYTHONDONTWRITEBYTECODE": "1"}
    seen = [subprocess.run([sys.executable, "-c", code, str(ROOT), str(LONG)], env=env, cwd=str(short_root),
                           capture_output=True, text=True, check=True, timeout=60).stdout.strip() for _ in range(2)]
    assert seen == [str(here), str(here)]


def test_the_digest_differs_per_data_dir(short_root, monkeypatch):
    run = short_root / "run"
    run.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
    a, b = owner.sock_path(LONG), owner.sock_path(Path("/" + "z" * 120))
    assert a.parent == b.parent and a.name != b.name


def test_the_error_when_nothing_fits_names_the_shortest_length_and_no_path(short_root, monkeypatch):
    monkeypatch.setattr(os, "getuid", lambda: FAKE_UID)
    far = short_root / ("a" * 95) / f"hl-desk-{os.getuid()}"
    near = short_root / ("b" * 70) / f"hl-desk-{os.getuid()}"
    monkeypatch.setattr(owner, "_fallback_dirs", lambda: [far, near])
    p = owner.sock_path(LONG)
    assert p.parent == near and len(str(p)) > owner.MAX_SOCK_PATH
    srv = owner.OwnerServer(p, lambda req: {"ok": True})
    asyncio.run(srv.start())
    assert srv.server is None and srv.error
    assert f"({len(os.fsencode(p))} bytes" in srv.error            # measured as the kernel does
    assert "HERMES_HOME" in srv.error and "XDG_RUNTIME_DIR" in srv.error
    assert str(short_root) not in srv.error and srv.error[0].islower()
    assert not far.exists() and not near.exists()
    assert owner.request(p, {"op": "ping"}) is None      # a client finds no owner, with no traceback


def test_a_candidate_that_isnt_private_moves_every_process_to_the_next(short_root, monkeypatch):
    first = short_root / "first" / "hl-desk"
    second = short_root / "second" / f"hl-desk-{os.getuid()}"
    second.parent.mkdir()                                   # the parents of real candidates always exist
    monkeypatch.setattr(owner, "_fallback_dirs", lambda: [first, second])
    assert owner.sock_path(LONG).parent == first            # absent: the owner will create it
    first.mkdir(parents=True)
    os.chmod(first, 0o755)                                  # there, but open to others
    p = owner.sock_path(LONG)
    assert p.parent == second

    async def serve_once():
        srv = owner.OwnerServer(p, lambda req: {"ok": True, "echo": req.get("op")})
        await srv.start()
        assert srv.error is None and (second.stat().st_mode & 0o777) == 0o700
        reply = await asyncio.to_thread(owner.request, p, {"op": "ping"})
        await srv.close()
        return reply

    assert asyncio.run(serve_once()) == {"ok": True, "echo": "ping"}
    assert not p.exists()
    # the owner's own check on the directory it was handed stays: an open directory is refused with the reason
    refused = owner.OwnerServer(first / p.name, lambda req: {"ok": True})
    asyncio.run(refused.start())
    assert refused.server is None and "isn't private" in refused.error and "0700" in refused.error
    # a plain file in the way is passed over too
    shutil.rmtree(first)
    first.parent.mkdir(exist_ok=True)
    first.write_text("")
    assert owner.sock_path(LONG).parent == second
    first.unlink()
    assert owner.sock_path(LONG).parent == first
    # so is a symlink, even one to a private directory of the user's: the entry itself must be the directory
    private = short_root / "private"
    private.mkdir()
    os.chmod(private, 0o700)
    first.symlink_to(private)
    assert owner.sock_path(LONG).parent == second
    refused = owner.OwnerServer(first / p.name, lambda req: {"ok": True})
    asyncio.run(refused.start())
    assert refused.server is None and "isn't private" in refused.error
    first.unlink()
    assert owner.sock_path(LONG).parent == first


def test_the_limit_is_in_bytes_not_characters(short_root, monkeypatch):
    run = short_root / "run"
    run.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
    data = Path("/" + "\u00e9" * (owner.MAX_SOCK_PATH - len("/owner.sock") - 1))
    assert len(str(data / "owner.sock")) == owner.MAX_SOCK_PATH          # fits in characters...
    assert len(os.fsencode(data / "owner.sock")) > owner.MAX_SOCK_PATH    # ...not in bytes, which the kernel counts
    p = owner.sock_path(data)
    assert p.name != "owner.sock" and p.parent == run / "hl-desk"
    assert len(os.fsencode(p)) <= owner.MAX_SOCK_PATH

    async def serve_once():
        srv = owner.OwnerServer(p, lambda req: {"ok": True, "echo": req.get("op")})
        await srv.start()
        assert srv.error is None
        reply = await asyncio.to_thread(owner.request, p, {"op": "ping"})
        await srv.close()
        return reply

    assert asyncio.run(serve_once()) == {"ok": True, "echo": "ping"}
    # a candidate is measured the same way: a runtime directory whose name fits in characters only is passed over
    monkeypatch.setattr(os, "getuid", lambda: FAKE_UID)
    wide = short_root / ("\u00e9" * 30)
    wide.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(wide))
    q = owner._fallback_dirs()[0] / p.name
    assert len(str(q)) <= owner.MAX_SOCK_PATH < len(os.fsencode(q))
    assert owner.sock_path(LONG).parent == Path("/tmp") / f"hl-desk-{FAKE_UID}"


def test_a_bind_failure_is_reported_not_raised(short_root):
    p = short_root / "gone" / "owner.sock"                  # a data directory that isn't there
    srv = owner.OwnerServer(p, lambda req: {"ok": True})
    asyncio.run(srv.start())
    assert srv.server is None and srv.error.startswith("can't listen on the owner socket")
    assert owner.request(p, {"op": "ping"}) is None


def test_a_fitting_candidate_that_is_open_is_refused_with_a_way_out(short_root, monkeypatch):
    monkeypatch.setattr(os, "getuid", lambda: FAKE_UID)
    taken = short_root / f"hl-desk-{FAKE_UID}"               # another user got there first, say, in a sticky /tmp
    taken.mkdir()
    os.chmod(taken, 0o755)
    too_long = short_root / ("c" * 95) / f"hl-desk-{FAKE_UID}"
    monkeypatch.setattr(owner, "_fallback_dirs", lambda: [taken, too_long])
    p = owner.sock_path(LONG)
    assert p.parent == taken                                 # the shortest, for the owner to refuse with the reason
    srv = owner.OwnerServer(p, lambda req: {"ok": True})
    asyncio.run(srv.start())
    assert srv.server is None and "isn't private" in srv.error and "XDG_RUNTIME_DIR" in srv.error
    assert srv.error[0].islower() and not p.exists()
    assert owner.request(p, {"op": "ping"}) is None
