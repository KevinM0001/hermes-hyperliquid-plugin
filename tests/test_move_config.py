"""The move alert settings (schema alerts.move; plugin.yaml, hl_desk/config.py): the parsing discipline, the per-market
threshold with its default entry and the schema fallback, and the four manifest entries."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from hl_desk import schema
from hl_desk.config import MOVE_COOLDOWN_MAX_S, MOVE_PCT_MAX, DeskConfig, from_settings

ROOT = Path(__file__).resolve().parent.parent
KEYS = ("move_alert_5m_pct", "move_alert_1h_pct", "move_alert_cooldown_s", "alert_sound_file")


def _manifest_block(text: str, key: str) -> dict:
    """The flat `key: value` lines of one config_schema entry (the manifest is plain YAML; no parser needed)."""
    lines = text.splitlines()
    i = lines.index(f"  {key}:")
    out = {}
    for ln in lines[i + 1:]:
        if not ln.startswith("    "):
            break
        k, _, v = ln.strip().partition(": ")
        out[k] = v
    return out


def test_pct_dicts_keep_finite_numbers_from_0_to_100_and_numeric_text():
    # a threshold above 100% can't be meant (a 100% move doubles the price): dropped like a bad value, the default applies
    assert MOVE_PCT_MAX == 100.0 and MOVE_COOLDOWN_MAX_S == 86_400
    raw = {"BTC": 1, "HYPE": "0.5", "SOL": 0, "ETH": "inf", "X": True, "Y": "garbage", "Z": -1, "default": 3,
           "ONE": 100, "OVER": 100.01, "HUGE": 1e300, "TEXTHUGE": "1e400", "TEXTNAN": "nan"}
    want = {"BTC": 1.0, "HYPE": 0.5, "SOL": 0.0, "default": 3.0, "ONE": 100.0}
    cfg = from_settings({"move_alert_5m_pct": dict(raw), "move_alert_1h_pct": dict(raw)}.get)
    assert cfg.move_alert_5m_pct == want and cfg.move_alert_1h_pct == want
    assert all(type(v) is float for v in cfg.move_alert_5m_pct.values())
    assert from_settings({"move_alert_5m_pct": "BTC=1"}.get).move_alert_5m_pct == {}      # not a dict: ignored
    empty = from_settings({}.get)
    assert empty.move_alert_5m_pct == {} and empty.move_alert_1h_pct == {}
    assert empty.move_alert_cooldown_s == 1800 and empty.alert_sound_file == ""
    assert DeskConfig().move_alert_cooldown_s == 1800 and DeskConfig().alert_sound_file == ""


@pytest.mark.parametrize("raw, want", [("x", 1800), (True, 1800), (-5, 1800), (float("nan"), 1800), (float("inf"), 1800),
                                       (900.0, 900), (0, 0), (1799.6, 1800), (60, 60),
                                       # numeric text is accepted as the pct dicts accept it; above a day it is dropped
                                       ("900", 900), ("1e3", 1000), ("nan", 1800), ("-5", 1800), (86400, 86400),
                                       (86400.4, 1800), (86401, 1800), (1e15, 1800), (1e300, 1800), ("1e300", 1800)])
def test_cooldown_parsing(raw, want):
    cfg = from_settings({"move_alert_cooldown_s": raw}.get)
    assert cfg.move_alert_cooldown_s == want and type(cfg.move_alert_cooldown_s) is int


def test_alert_sound_file_parsing():
    assert from_settings({"alert_sound_file": "  ~/a.wav "}.get).alert_sound_file == os.path.expanduser("~/a.wav")
    assert from_settings({"alert_sound_file": 123}.get).alert_sound_file == ""
    assert from_settings({"alert_sound_file": None}.get).alert_sound_file == ""
    assert from_settings({"alert_sound_file": "/abs/x.mp3"}.get).alert_sound_file == "/abs/x.mp3"
    assert from_settings({"alert_sound_file": "   "}.get).alert_sound_file == ""


def test_threshold_per_market_and_default_both_windows():
    s = schema.load()["alerts"]["move"]["threshold"]
    assert s["pct_by_market_5m"] == {"BTC": 2, "SOL": 2.5, "HYPE": 2, "xyz:SP500": 0.75, "xyz:XYZ100": 1, "default": 2}
    assert s["pct_by_market_1h"] == {"BTC": 3.5, "SOL": 4, "HYPE": 4, "xyz:SP500": 1.75, "xyz:XYZ100": 2.5, "default": 3.5}
    cfg = DeskConfig()
    for w in ("5m", "1h"):
        table = s[f"pct_by_market_{w}"]
        for m, v in table.items():
            if m != "default":
                assert cfg.move_threshold_pct(m, w) == float(v), (m, w)
        assert cfg.move_threshold_pct("ETH", w) == float(table["default"])
        assert cfg.move_threshold_pct("DOGE", w) == float(table["default"])
    cfg = DeskConfig(move_alert_5m_pct={"BTC": 1, "default": 0.5}, move_alert_1h_pct={"default": 0})
    assert cfg.move_threshold_pct("BTC", "5m") == 1.0 and cfg.move_threshold_pct("ETH", "5m") == 0.5
    assert cfg.move_threshold_pct("BTC", "1h") == 0.0 and cfg.move_threshold_pct("HYPE", "1h") == 0.0
    assert type(cfg.move_threshold_pct("BTC", "5m")) is float


def test_manifest_entries():
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for key, typ in zip(KEYS, ("dict", "dict", "int", "str")):
        b = _manifest_block(text, key)
        assert b["type"] == typ and b["label"] and b["description"], key
    assert _manifest_block(text, "move_alert_cooldown_s")["default"] == "1800"
    assert _manifest_block(text, "alert_sound_file")["default"] == '""'
    s = schema.load()["alerts"]["move"]["threshold"]
    assert json.loads(_manifest_block(text, "move_alert_5m_pct")["default"]) == s["pct_by_market_5m"]
    assert json.loads(_manifest_block(text, "move_alert_1h_pct")["default"]) == s["pct_by_market_1h"]
    assert "built-in throwback two-note uh-oh clip" in _manifest_block(text, "alert_sound_file")["description"]
    assert "uh-oh chime" not in _manifest_block(text, "alert_sound_file")["description"]
    assert "0 turns the 5-minute rule off" in _manifest_block(text, "move_alert_5m_pct")["description"]
    assert "0 to 100" in _manifest_block(text, "move_alert_5m_pct")["description"]
    assert "0 to 100" in _manifest_block(text, "move_alert_1h_pct")["description"]
    cooldown = _manifest_block(text, "move_alert_cooldown_s")["description"]
    assert "0 to 86400" in cooldown and "starts the rule afresh" in cooldown
    assert "click or key press" in _manifest_block(text, "alert_sound_file")["description"]
    # the plain-YAML scalar rule (tests/test_lifecycle.py) still holds for every line
    for n, ln in enumerate(text.splitlines(), 1):
        m = re.match(r"^\s*(?:- )?[A-Za-z_][\w-]*: (.+)$", ln)
        if m and m.group(1)[0] not in "\"'[{|>":
            assert ": " not in m.group(1) and " #" not in m.group(1), f"plugin.yaml line {n}: {ln.strip()}"
