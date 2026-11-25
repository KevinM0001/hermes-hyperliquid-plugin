"""The alert sounds (hl_desk/alert_sound.py, the alert-sound route, the snapshot's alert_sound flag): check() and read()
share one hardened open and never disagree; only a regular file (not a symbolic link) with a supported extension and at
most 2 MB is served; every refusal is a 404 with the reason and never the path; never a 500; a FIFO never blocks. The
bundled clip (hl_desk/assets/alert.wav, served with builtin=1 whatever the setting says) goes through the same checks and
then its pinned size and sha256: a missing or altered asset is refused with one reason, never served and never a 500."""

from __future__ import annotations

import hashlib
import json
import os
import time
import wave
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hl_desk import alert_sound, runtime as rt_mod

from helpers import NS, build, make_desk, use_standalone_storage
from node_helpers import load_plugin_api

URL = "/api/plugins/hyperliquid-desk/alert-sound"
REASONS = {
    "empty": "empty file",
    "big": "larger than 2 MB (2,097,153 bytes)",
    "txt": "unsupported extension; one of .wav .mp3 .ogg .oga .m4a .flac .aac",
    "dir": "not a regular file",
    "missing": "the file can't be read (not found or no permission)",
    "relative": "alert_sound_file isn't an absolute path",
    "symlink": "a symbolic link isn't served; name the file itself",
    "dangling": "a symbolic link isn't served; name the file itself",
    "fifo": "not a regular file",
    "nul": "the file can't be read (not found or no permission)",      # a path the OS can't take (an embedded NUL character)
}


@pytest.fixture
def files(tmp_path):
    d = tmp_path / "snd"
    d.mkdir()
    valid = d / "ok.WAV"
    valid.write_bytes(bytes(range(256)) * 4)                  # 1024 bytes, the extension in upper case
    (d / "empty.wav").write_bytes(b"")
    (d / "big.wav").write_bytes(b"\0" * (2 * 1024 * 1024 + 1))
    (d / "note.txt").write_text("x")
    (d / "dir.wav").mkdir()
    out = {"valid": valid, "empty": d / "empty.wav", "big": d / "big.wav", "txt": d / "note.txt", "dir": d / "dir.wav",
           "missing": d / "missing.wav", "relative": Path("snd") / "ok.wav"}
    try:
        os.symlink(valid, d / "link.wav")
        os.symlink(d / "nowhere.wav", d / "dangling.wav")
        out["symlink"], out["dangling"] = d / "link.wav", d / "dangling.wav"
    except (OSError, NotImplementedError, AttributeError):
        pass
    if hasattr(os, "mkfifo"):
        os.mkfifo(d / "pipe.wav")                             # no writer is ever attached
        out["fifo"] = d / "pipe.wav"
    out["nul"] = str(d) + "/n\x00l.wav"                       # os.open raises ValueError, not OSError, on it
    return out


@pytest.fixture
def route(tmp_path, monkeypatch):
    use_standalone_storage(monkeypatch, tmp_path)
    rt_mod._slot.reset()
    rt = rt_mod.get_runtime()
    app = FastAPI()
    app.include_router(load_plugin_api().router, prefix="/api/plugins/hyperliquid-desk")
    yield TestClient(app), rt
    rt_mod._slot.reset()


def _configure(monkeypatch, path):
    monkeypatch.setattr(rt_mod, "_settings_getter", {"alert_sound_file": path}.get)


def _timed(fn):
    t0 = time.monotonic()
    out = fn()
    assert time.monotonic() - t0 < 2.0
    return out


# --- check() and read() ---------------------------------------------------------------------------------------------

def test_check_unset():
    unset = {"configured": False, "valid": False, "reason": "no alert_sound_file set", "media_type": None, "size_bytes": None}
    assert alert_sound.check("") == unset and alert_sound.check(None) == unset
    assert alert_sound.read("") == (None, None, "no alert_sound_file set")
    assert alert_sound.MEDIA_TYPES == {".wav": "audio/wav", ".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".oga": "audio/ogg",
                                       ".m4a": "audio/mp4", ".flac": "audio/flac", ".aac": "audio/aac"}
    assert alert_sound.MAX_BYTES == 2 * 1024 * 1024


@pytest.mark.parametrize("name", sorted(REASONS))
def test_check_and_read_refuse_the_same_way_and_never_name_the_path(files, name):
    if name not in files:
        pytest.skip(f"{name}: this platform can't make one")
    p = str(files[name])
    res = _timed(lambda: alert_sound.check(p))
    assert res == {"configured": True, "valid": False, "reason": REASONS[name], "media_type": None, "size_bytes": None}
    got = _timed(lambda: alert_sound.read(p))
    assert got == (None, None, REASONS[name])
    assert got[2] == res["reason"]
    dumped = json.dumps(res) + json.dumps(got)
    assert p not in dumped and os.path.basename(p) not in dumped


def test_valid_file_check_and_read(files):
    p = str(files["valid"])
    assert alert_sound.check(p) == {"configured": True, "valid": True, "reason": None, "media_type": "audio/wav", "size_bytes": 1024}
    assert alert_sound.read(p) == (files["valid"].read_bytes(), "audio/wav", None)
    exactly = files["valid"].parent / "max.mp3"
    exactly.write_bytes(b"\1" * alert_sound.MAX_BYTES)       # exactly the cap: served
    assert alert_sound.check(str(exactly))["valid"] is True
    data, media, err = alert_sound.read(str(exactly))
    assert err is None and media == "audio/mpeg" and len(data) == alert_sound.MAX_BYTES


def test_a_file_behind_a_symlinked_parent_directory_is_served(route, files, monkeypatch):
    """O_NOFOLLOW refuses a symbolic link only as the final path component: a link in a parent directory is followed, as
    macOS's /tmp and /var (links into /private) are, so a hardening by realpath comparison would refuse every path under
    them. The path is the operator's own setting, never the client's."""
    valid = files["valid"]
    linkdir = valid.parent.parent / "linkdir"
    try:
        os.symlink(valid.parent, linkdir, target_is_directory=True)
    except (OSError, NotImplementedError, AttributeError):
        pytest.skip("this platform can't make a directory symlink")
    p = str(linkdir / valid.name)
    assert alert_sound.check(p) == {"configured": True, "valid": True, "reason": None, "media_type": "audio/wav", "size_bytes": 1024}
    assert alert_sound.read(p) == (valid.read_bytes(), "audio/wav", None)
    client, rt = route
    _configure(monkeypatch, p)
    r = client.get(URL)
    assert r.status_code == 200 and r.content == valid.read_bytes()


def test_a_check_that_raises_never_fails_the_desk_start(monkeypatch):
    """DeskState runs check() inside Collector.__init__, inside Runtime.start() after the collector lock: an exception there
    becomes the plain unreadable refusal, not a failed start."""
    def boom(path):
        raise RuntimeError("x")
    monkeypatch.setattr(alert_sound, "check", boom)
    al = make_desk(alert_sound_file="/x.wav").alert_sound
    assert al["configured"] is True and al["valid"] is False and al["reason"] == alert_sound.R_UNREADABLE
    assert al["media_type"] is None and al["size_bytes"] is None and isinstance(al["checked_at"], str)


def test_read_refuses_a_file_that_grew_past_the_cap_while_read(files, monkeypatch):
    """The size looked fine at fstat; the bytes read exceed the cap: refused with the plain reason."""
    p = str(files["valid"])
    real = os.read
    state = {"n": 0}

    def grown(fd, n):
        state["n"] += 1
        return b"\2" * n if state["n"] == 1 else real(fd, n)
    monkeypatch.setattr(os, "read", grown)
    assert alert_sound.read(p) == (None, None, "larger than 2 MB")


# --- the route ------------------------------------------------------------------------------------------------------

def test_route_serves_a_valid_file(route, files, monkeypatch):
    client, rt = route
    _configure(monkeypatch, str(files["valid"]))
    r = client.get(URL)
    assert r.status_code == 200 and r.headers["content-type"].startswith("audio/wav")
    assert r.headers["cache-control"] == "no-store" and r.headers["x-content-type-options"] == "nosniff"
    assert r.content == files["valid"].read_bytes()
    r = client.get(URL, params={"path": "/nowhere/other.wav", "file": "x.wav"})     # the client names nothing
    assert r.status_code == 200 and r.content == files["valid"].read_bytes()


def test_route_unset(route, monkeypatch):
    client, rt = route
    _configure(monkeypatch, "")
    r = client.get(URL)
    assert r.status_code == 404 and r.json() == {"ok": False, "error": "no alert_sound_file set"}
    assert r.headers["cache-control"] == "no-store"
    assert rt.alert_sound() == {"ok": False, "error": "no alert_sound_file set"}


@pytest.mark.parametrize("name", sorted(REASONS))
def test_route_refusals_are_404_with_the_reason_never_the_path(route, files, monkeypatch, name):
    if name not in files:
        pytest.skip(f"{name}: this platform can't make one")
    client, rt = route
    p = str(files[name])
    _configure(monkeypatch, p)
    r = _timed(lambda: client.get(URL))
    assert r.status_code == 404 and r.json() == {"ok": False, "error": REASONS[name]}
    assert p not in r.text and os.path.basename(p) not in r.text
    assert r.headers["cache-control"] == "no-store"


def test_route_never_answers_500(route, monkeypatch):
    client, rt = route
    monkeypatch.setattr(rt, "alert_sound", lambda: {"ok": False, "error": "boom"})
    r = client.get(URL)
    assert r.status_code == 404 and r.json() == {"ok": False, "error": "boom"}

    def boom():
        raise RuntimeError("x")
    monkeypatch.setattr(rt, "alert_sound", boom)
    r = client.get(URL)
    assert r.status_code == 404 and r.json() == {"ok": False, "error": "the alert sound can't be served"}
    assert r.headers["cache-control"] == "no-store"


def test_runtime_alert_sound_with_a_failing_config_factory(tmp_path, monkeypatch):
    use_standalone_storage(monkeypatch, tmp_path)

    def bad():
        raise RuntimeError("no config")
    rt = rt_mod.Runtime(cfg_factory=bad)
    assert rt.alert_sound() == {"ok": False, "error": "no alert_sound_file set"}


def test_route_handler_does_no_blocking_work_on_the_loop():
    """The AST gate of tests/test_consistency.py, applied here as well: the handler is async and calls no open/resolve/
    read_text; os.open lives in hl_desk/alert_sound.py and runs through the runtime reference passed to to_thread."""
    import ast
    src = (Path(__file__).resolve().parent.parent / "dashboard" / "plugin_api.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn = next(n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "get_alert_sound")
    assert isinstance(fn, ast.AsyncFunctionDef)
    names = {(n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")) for n in ast.walk(fn) if isinstance(n, ast.Call)}
    assert not names & {"open", "resolve", "read_text", "read_bytes", "alert_sound", "read", "read_builtin", "sha256"}
    assert "to_thread" in names
    assert "Query(" not in ast.get_source_segment(src, fn)
    assert "builtin: str | None = None" in ast.get_source_segment(src, fn)     # the query is a plain parameter, read on the loop only as a flag


# --- the snapshot's flag --------------------------------------------------------------------------------------------

def test_snapshot_flag_follows_the_same_checks(files):
    desk = make_desk(alert_sound_file=str(files["valid"]))
    snap = build(desk, NS)
    al = snap["alert_sound"]
    assert al["configured"] is True and al["valid"] is True and al["reason"] is None
    assert al["media_type"] == "audio/wav" and al["size_bytes"] == 1024 and isinstance(al["checked_at"], str)
    dumped = json.dumps(snap)
    assert str(files["valid"]) not in dumped and files["valid"].name not in dumped
    if "symlink" in files:
        al2 = build(make_desk(alert_sound_file=str(files["symlink"])), NS)["alert_sound"]
        assert al2["valid"] is False and al2["reason"] == REASONS["symlink"] and al2["configured"] is True
    al3 = build(make_desk(alert_sound_file=str(files["big"])), NS)["alert_sound"]
    assert al3["valid"] is False and al3["reason"] == REASONS["big"] and al3["size_bytes"] is None


# --- the bundled clip -----------------------------------------------------------------------------------------------

SHA = "a3a6545b40b6b57731e136710d1c2ce39e0aeff5f7dd42dfa4ce71b7970e85cf"
SIZE = 19948
R_BUILTIN = "the bundled clip is missing or altered"


@pytest.fixture
def builtin_reset(monkeypatch):
    """The bundled clip's bytes are kept after the first successful read: start without them, so a test that points
    BUILTIN_PATH elsewhere is read, and leave none behind."""
    monkeypatch.setattr(alert_sound, "_builtin", None)
    yield
    alert_sound._builtin = None


def _altered(tmp_path, monkeypatch, how="altered"):
    """A stand-in for the asset: the clip with one bit flipped (same size), truncated, padded, or missing."""
    data = alert_sound.BUILTIN_PATH.read_bytes()
    bad = tmp_path / "alert.wav"
    if how == "altered":
        bad.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    elif how == "truncated":
        bad.write_bytes(data[:-1])
    elif how == "padded":
        bad.write_bytes(data + b"\0")
    monkeypatch.setattr(alert_sound, "BUILTIN_PATH", bad)
    monkeypatch.setattr(alert_sound, "_builtin", None)
    return bad


def test_the_bundled_clip_is_pinned_by_size_and_sha256(builtin_reset):
    p = alert_sound.BUILTIN_PATH
    assert p == Path(alert_sound.__file__).resolve().parent / "assets" / "alert.wav" and p.is_absolute() and p.is_file()
    data = p.read_bytes()
    assert len(data) == alert_sound.BUILTIN_BYTES == SIZE
    assert hashlib.sha256(data).hexdigest() == alert_sound.BUILTIN_SHA256 == SHA
    assert alert_sound.BUILTIN_MEDIA_TYPE == "audio/wav" and alert_sound.R_BUILTIN == R_BUILTIN
    with wave.open(str(p)) as w:                               # a real PCM WAV: mono, 16-bit, 22050 Hz, under half a second
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, 22050)
        assert 0.4 < w.getnframes() / w.getframerate() < 0.5
    assert alert_sound.read_builtin() == (data, "audio/wav", None)
    assert alert_sound.read_builtin()[0] is alert_sound.read_builtin()[0]          # kept after the first read
    assert alert_sound.check_builtin() == {"available": True, "reason": None, "media_type": "audio/wav", "size_bytes": SIZE}
    assert alert_sound.check(str(p)) == {"configured": True, "valid": True, "reason": None, "media_type": "audio/wav", "size_bytes": SIZE}


@pytest.mark.parametrize("how", ["altered", "truncated", "padded", "missing"])
def test_a_missing_or_altered_bundled_clip_is_refused_with_one_reason_and_never_a_path(tmp_path, monkeypatch, builtin_reset, how):
    bad = _altered(tmp_path, monkeypatch, how)
    assert alert_sound.read_builtin() == (None, None, R_BUILTIN)
    flag = alert_sound.check_builtin()
    assert flag == {"available": False, "reason": R_BUILTIN, "media_type": None, "size_bytes": None}
    dumped = json.dumps(flag)
    assert str(bad) not in dumped and "alert.wav" not in dumped and "assets" not in dumped
    assert alert_sound._builtin is None                        # nothing kept from a refusal


def test_route_builtin_serves_the_bundled_clip_whatever_the_setting_says(route, files, monkeypatch, builtin_reset):
    client, rt = route
    data = alert_sound.BUILTIN_PATH.read_bytes()
    for path in ("", str(files["valid"]), str(files["big"]), str(files["relative"])):
        _configure(monkeypatch, path)
        r = _timed(lambda: client.get(URL, params={"builtin": "1"}))
        assert r.status_code == 200 and r.headers["content-type"].startswith("audio/wav"), path
        assert r.headers["cache-control"] == "no-store" and r.headers["x-content-type-options"] == "nosniff"
        assert r.content == data and len(r.content) == SIZE and hashlib.sha256(r.content).hexdigest() == SHA
    assert rt.alert_sound(True) == {"ok": True, "data": data, "media_type": "audio/wav"}
    # without the query, or with any other value, the setting's file as before
    _configure(monkeypatch, str(files["valid"]))
    assert client.get(URL).content == files["valid"].read_bytes()
    assert client.get(URL, params={"builtin": "0"}).content == files["valid"].read_bytes()
    assert client.get(URL, params={"builtin": "yes"}).content == files["valid"].read_bytes()
    assert client.get(URL, params={"builtin": "1", "path": "/nowhere/other.wav"}).content == data       # the client still names nothing
    _configure(monkeypatch, "")
    r = client.get(URL, params={"builtin": "0"})
    assert r.status_code == 404 and r.json() == {"ok": False, "error": "no alert_sound_file set"}
    assert rt.alert_sound() == {"ok": False, "error": "no alert_sound_file set"}


def test_route_builtin_refuses_a_missing_or_altered_clip_and_never_answers_500(route, tmp_path, monkeypatch, builtin_reset):
    client, rt = route
    bad = _altered(tmp_path, monkeypatch)
    r = _timed(lambda: client.get(URL, params={"builtin": "1"}))
    assert r.status_code == 404 and r.json() == {"ok": False, "error": R_BUILTIN}
    assert r.headers["cache-control"] == "no-store" and str(bad) not in r.text and "alert.wav" not in r.text
    assert rt.alert_sound(True) == {"ok": False, "error": R_BUILTIN}
    bad.unlink()                                               # missing
    r = client.get(URL, params={"builtin": "1"})
    assert r.status_code == 404 and r.json() == {"ok": False, "error": R_BUILTIN}

    def boom():
        raise RuntimeError("x")
    monkeypatch.setattr(alert_sound, "read_builtin", boom)     # the read itself raising: the same refusal
    assert rt.alert_sound(True) == {"ok": False, "error": R_BUILTIN}
    r = client.get(URL, params={"builtin": "1"})
    assert r.status_code == 404 and r.json() == {"ok": False, "error": R_BUILTIN}


def test_runtime_builtin_alert_sound_needs_no_config(tmp_path, monkeypatch, builtin_reset):
    use_standalone_storage(monkeypatch, tmp_path)

    def bad():
        raise RuntimeError("no config")
    rt = rt_mod.Runtime(cfg_factory=bad)
    assert rt.alert_sound(True) == {"ok": True, "data": alert_sound.BUILTIN_PATH.read_bytes(), "media_type": "audio/wav"}
    assert rt.alert_sound() == {"ok": False, "error": "no alert_sound_file set"}


def test_snapshot_flag_carries_the_bundled_clip(files, tmp_path, monkeypatch, builtin_reset):
    al = build(make_desk(alert_sound_file=str(files["valid"])), NS)["alert_sound"]
    assert set(al) == {"configured", "valid", "reason", "media_type", "size_bytes", "checked_at", "builtin"}
    assert al["builtin"] == {"available": True, "reason": None, "media_type": "audio/wav", "size_bytes": SIZE}
    assert al["valid"] is True and al["size_bytes"] == 1024    # the custom file's own flag beside it, untouched
    unset = build(make_desk(), NS)["alert_sound"]
    assert unset["configured"] is False and unset["valid"] is False and unset["builtin"]["available"] is True
    assert alert_sound._builtin is not None                    # the check read the clip once and kept it for the route
    bad = _altered(tmp_path, monkeypatch)
    al2 = build(make_desk(), NS)["alert_sound"]
    assert al2["builtin"] == {"available": False, "reason": R_BUILTIN, "media_type": None, "size_bytes": None}
    assert str(bad) not in json.dumps(al2) and "alert.wav" not in json.dumps(al2)

    def boom():
        raise RuntimeError("x")
    monkeypatch.setattr(alert_sound, "check_builtin", boom)    # never a start failure over the bundled clip
    al3 = make_desk().alert_sound
    assert al3["builtin"] == {"available": False, "reason": R_BUILTIN, "media_type": None, "size_bytes": None}
