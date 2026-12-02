"""Move alerts (schema alerts.move, hl_desk/move.py): the rule at, below and above its threshold, the latch and the cooldown,
both windows, a gap and a boundary inside a connection, late trades, ids, node mode, the snapshot and hl_alerts, serving
time, the schema and the docs. Synthetic desks: T0 is a multiple of 15 s; open_segment's one trade at T0 is the uncounted
subscription snapshot, so the first complete 5m window has its watermark in the bucket T0 + 300 s (oldest bucket T0 + 15 s).
"""

from __future__ import annotations

import copy
import itertools
import json
import re
from collections import deque
from pathlib import Path

import pytest

from hl_desk import move as move_mod, schema, tools
from hl_desk.config import DeskConfig
from hl_desk.replay import Replayer
from hl_desk.runtime import _served
from hl_desk.trades import TradeStore
from hl_desk.util import iso_ms

from helpers import A, B, CLOCK_BOUND_S, NS, T0, WS, SnapRT, build, make_desk, open_segment, registry, trade

ROOT = Path(__file__).resolve().parent.parent
ID_RE = re.compile(r"^move:[0-9a-z]+:BTC:(5m|1h):(up|down):\d+:\d+$")
W1 = T0 + 300_000          # the first watermark with a complete 5m window: its oldest bucket starts at T0 + 15 s
_TIDS = itertools.count(1)


def _move_desk(thr5=2.0, thr1h=0, cooldown=1800, **cfg):
    desk = make_desk(move_alert_5m_pct={"BTC": thr5}, move_alert_1h_pct={"BTC": thr1h}, move_alert_cooldown_s=cooldown, **cfg)
    ms = desk.markets["BTC"]
    open_segment(ms, T0)
    return desk, ms


def _s(w, n=20):
    """The window rule: the oldest of the n whole 15 s buckets ending at the bucket that contains w."""
    return (w // 15_000) * 15_000 - (n - 1) * 15_000


def _step(ms, w, px, ref_px=100.0, wall_ms=None):
    """One message: a reference trade at px 100 inside the 5m window's oldest bucket, then the move trade at w. The
    reference is a late trade whenever its time is below the watermark; returns how many trades the store counted late."""
    before = ms.store.counters["late"]
    msg = [trade("BTC", _s(w) + 1, ref_px, 1, "B", A, B, next(_TIDS)), trade("BTC", w, px, 1, "B", A, B, next(_TIDS))]
    ms.on_trades(msg, 0, wall_ms if wall_ms is not None else w)
    return ms.store.counters["late"] - before


def _moves(ms):
    return [e for e in ms.deck.events if e["type"] == "move"]


def _w5(desk, now_ns=1 * NS, **kw):
    return build(desk, now_ns, **kw)["markets"]["BTC"]["deck"]["move"]["windows"]["5m"]


def _check_alert(a):
    assert "from" not in a and "to" not in a
    assert a["from_ms"] >= a["window_start_ms"]
    assert a["basis"]["segment_start_ms"] < a["window_start_ms"]
    assert a["window_start_ms"] == _s(a["raised_ms"], a["basis"]["buckets_wanted"])
    assert a["to_ms"] == a["raised_ms"] == a["at_ms"] == a["window_end_ms"]
    assert a["basis"]["complete"] is True
    assert a["basis"]["receipt_delay_ms"] == a["received_ms"] - a["raised_ms"]
    assert ID_RE.match(a["id"]), a["id"]
    assert a["from_time"] == iso_ms(a["from_ms"]) and a["to_time"] == iso_ms(a["to_ms"])
    assert a["received"] == iso_ms(a["received_ms"]) and a["raised"] == iso_ms(a["raised_ms"]) == a["at"]
    assert a["type"] == "move" and a["stream"] == a["basis"]["stream"] == "public trades"
    assert a["basis"]["segment_start"] == iso_ms(a["basis"]["segment_start_ms"])
    assert (a["direction"] == "up") == (a["move_pct"] > 0)
    json.dumps(a)


# --- 1, 2: the threshold and the direction --------------------------------------------------------------------------

@pytest.mark.parametrize("px, fires", [(101.99, False), (102.0, True), (102.01, True)])
def test_fires_at_the_threshold_not_below(px, fires):
    desk, ms = _move_desk(thr5=2.0)
    ms.on_trades([trade("BTC", T0 + 15_001, 100.0, 1, "B", A, B, 1)], 0, T0 + 15_001)
    ms.on_trades([trade("BTC", W1, px, 1, "B", A, B, 2)], 0, W1 + 7000)      # the wall clock 7 s after venue time
    alerts = _moves(ms)
    assert bool(alerts) is fires
    if not fires:
        w5 = _w5(desk)
        assert w5["move_pct"]["value"] == pytest.approx(1.99) and w5["armed"] == {"up": True, "down": True}
        assert w5["last_fired_ms"] == {"up": None, "down": None} and w5["cooldown_remaining_s"] == {"up": 0, "down": 0}
        return
    a, = alerts
    _check_alert(a)
    sel = ms.store.window(T0 + 15_000, W1, start_inclusive=False)
    assert a["move_pct"] == pytest.approx((px - 100) / 100 * 100, abs=1e-4)
    assert a["move_pct"] == pytest.approx((sel[-1].px - sel[0].px) / sel[0].px * 100, abs=1e-4)
    assert a["direction"] == "up" and a["window"] == "5m" and a["window_s"] == 300
    assert a["price_from"] == 100.0 and a["from_ms"] == T0 + 15_001 and a["price_to"] == px and a["to_ms"] == W1
    assert a["window_start_ms"] == T0 + 15_000 and a["raised_ms"] == W1 and a["received_ms"] == W1 + 7000
    b = a["basis"]
    assert b["receipt_delay_ms"] == 7000 and b["late_trades_in_message"] == 0 and b["segment_start_ms"] == T0
    assert b["buckets_wanted"] == 20 and b["buckets_with_trades"] == 2 and b["samples"] == 2 and b["bucket_s"] == 15
    assert a["threshold_pct"] == 2.0 and a["setting"] == "move_alert_5m_pct" and a["cooldown_s"] == 1800
    assert a["text"] == f"BTC up {a['move_pct']:.2f}% in 5 min: 100 -> {move_mod._fmt_px(px)} (threshold 2%)"
    if px == 102.0:
        assert a["text"] == "BTC up 2.00% in 5 min: 100 -> 102 (threshold 2%)"


@pytest.mark.parametrize("px, pct", [(97.0, -3.0), (98.0, -2.0)])      # 98.0: exactly the 2% threshold on the down side
def test_down_direction(px, pct):
    desk, ms = _move_desk(thr5=2.0)
    ms.on_trades([trade("BTC", T0 + 15_001, 100.0, 1, "B", A, B, 1)], 0, T0 + 15_001)
    ms.on_trades([trade("BTC", W1, px, 1, "A", A, B, 2)], 0, W1)
    a, = _moves(ms)
    _check_alert(a)
    assert a["direction"] == "down" and a["move_pct"] == pct
    assert a["text"] == f"BTC down {abs(pct):.2f}% in 5 min: 100 -> {move_mod._fmt_px(px)} (threshold 2%)"
    assert _w5(desk)["armed"] == {"up": True, "down": False}
    assert move_mod._fmt_px(103538.5) == "103,538.5" and move_mod._fmt_px(101200.0) == "101,200"


def test_the_hour_rule_fires_at_exactly_its_threshold_in_both_directions():
    w = T0 + 3_600_000
    for px, side, below in ((103.5, "up", 103.49), (96.5, "down", 96.51)):
        desk, ms = _move_desk(thr5=50, thr1h=3.5)
        ms.on_trades([trade("BTC", T0 + 15_001, 100.0, 1, "B", A, B, 1)], 0, T0 + 15_001)
        ms.on_trades([trade("BTC", w, px, 1, "B" if side == "up" else "A", A, B, 2)], 0, w)
        a, = _moves(ms)
        _check_alert(a)
        assert a["window"] == "1h" and a["direction"] == side and abs(a["move_pct"]) == 3.5 and a["threshold_pct"] == 3.5
        desk, ms = _move_desk(thr5=50, thr1h=3.5)
        ms.on_trades([trade("BTC", T0 + 15_001, 100.0, 1, "B", A, B, 1)], 0, T0 + 15_001)
        ms.on_trades([trade("BTC", w, below, 1, "B", A, B, 2)], 0, w)
        assert _moves(ms) == []


# --- 3: once per cooldown, the latch, the move at firing ------------------------------------------------------------

def test_once_per_cooldown_the_latch_and_the_move_at_firing():
    desk, ms = _move_desk(thr5=2.0, thr1h=0)
    late = _step(ms, W1, 102.0)
    assert len(_moves(ms)) == 1 and late == 0 and _moves(ms)[0]["basis"]["late_trades_in_message"] == 0
    late = _step(ms, W1 + 10_000, 103.0)
    assert len(_moves(ms)) == 1 and late == 1                 # disarmed: a sustained move never refires
    _step(ms, W1 + 20_000, 106.0)
    assert len(_moves(ms)) == 1                               # a continuation to +6% inside the cooldown raises nothing more
    assert _moves(ms)[0]["move_pct"] == 2.0                   # the alert keeps the move at firing
    w5 = _w5(desk)
    assert w5["move_pct"]["value"] == 6.0 and w5["direction"] == "up" and w5["armed"]["up"] is False   # the current move
    _step(ms, W1 + 59_000, 100.5)                             # below the threshold: re-arms, no alert
    assert len(_moves(ms)) == 1
    w5 = _w5(desk, 2 * NS)
    assert w5["armed"]["up"] is True and w5["move_pct"]["value"] == 0.5
    _step(ms, W1 + 60_000, 102.0)                             # armed but inside the cooldown: waits
    assert len(_moves(ms)) == 1
    w5 = _w5(desk, 3 * NS)
    assert w5["armed"]["up"] is True and w5["cooldown_remaining_s"] == {"up": 1740.0, "down": 0}
    assert w5["move_pct"]["value"] == 2.0 and w5["last_fired_ms"] == {"up": W1, "down": None}
    late = _step(ms, W1 + 1_800_000, 102.0)                   # the cooldown exactly elapsed
    alerts = _moves(ms)
    assert len(alerts) == 2 and alerts[0]["raised_ms"] == W1 + 1_800_000 and alerts[1]["raised_ms"] == W1
    assert alerts[0]["basis"]["late_trades_in_message"] == late == 0
    for a in alerts:
        _check_alert(a)
    assert alerts[0]["id"] != alerts[1]["id"] and alerts[0]["move_pct"] == alerts[1]["move_pct"] == 2.0
    w5 = _w5(desk, 4 * NS)
    assert w5["armed"]["up"] is False and w5["cooldown_remaining_s"]["up"] == 1800.0


def test_the_cooldown_one_millisecond_short_waits():
    desk, ms = _move_desk(thr5=2.0)
    _step(ms, W1, 102.0)
    _step(ms, W1 + 59_000, 100.5)                             # below the threshold: re-armed
    _step(ms, W1 + 1_799_999, 102.0)                          # 1 ms inside the cooldown: waits
    assert len(_moves(ms)) == 1
    w5 = _w5(desk)
    assert w5["armed"]["up"] is True and w5["last_fired_ms"]["up"] == W1
    assert w5["cooldown_remaining_s"]["up"] == 0.0           # one decimal; the rule itself compares whole milliseconds
    _step(ms, W1 + 1_800_000, 102.0)                          # exactly elapsed: fires
    alerts = _moves(ms)
    assert len(alerts) == 2 and alerts[0]["raised_ms"] == W1 + 1_800_000


def test_cooldown_zero_is_the_plain_latch():
    desk, ms = _move_desk(thr5=2.0, cooldown=0)
    _step(ms, W1, 102.0)
    assert len(_moves(ms)) == 1
    _step(ms, W1 + 59_000, 100.5)
    _step(ms, W1 + 60_000, 102.0)
    assert len(_moves(ms)) == 2                               # re-armed by the dip: refires at once
    _step(ms, W1 + 70_000, 103.0)
    assert len(_moves(ms)) == 2                               # a sustained move never refires
    for a in _moves(ms):
        _check_alert(a)
        assert a["cooldown_s"] == 0
    assert _w5(desk)["cooldown_remaining_s"] == {"up": 0, "down": 0}


# --- 4: the two windows ---------------------------------------------------------------------------------------------

def test_both_windows_are_independent():
    desk, ms = _move_desk(thr5=50, thr1h=3.5)
    ms.on_trades([trade("BTC", T0 + 15_001, 100.0, 1, "B", A, B, 1)], 0, T0 + 15_001)
    w = T0 + 3_600_000
    ms.on_trades([trade("BTC", w, 104.0, 1, "B", A, B, 2)], 0, w)
    a, = _moves(ms)
    _check_alert(a)
    assert a["window"] == "1h" and a["window_s"] == 3600 and a["basis"]["buckets_wanted"] == 240
    assert a["window_start_ms"] == T0 + 15_000 and a["from_ms"] == T0 + 15_001 and a["setting"] == "move_alert_1h_pct"
    assert a["move_pct"] == 4.0 and a["text"] == "BTC up 4.00% in 1 h: 100 -> 104 (threshold 3.5%)"
    wins = build(desk, 1 * NS)["markets"]["BTC"]["deck"]["move"]["windows"]
    # the 5m window holds one bucket with trades: from == to, a 0% move, no alert against its 50% threshold
    assert wins["5m"]["complete"] is True and wins["5m"]["buckets_with_trades"] == 1 and wins["5m"]["samples"] == 1
    assert wins["5m"]["move_pct"]["value"] == 0.0 and wins["5m"]["direction"] == "flat" and wins["5m"]["threshold_pct"] == 50.0
    assert wins["1h"]["armed"] == {"up": False, "down": True} and wins["1h"]["buckets_with_trades"] == 2
    # the reverse: the hour rule off, the 5m rule fires
    desk, ms = _move_desk(thr5=2.0, thr1h=0)
    ms.on_trades([trade("BTC", T0 + 15_001, 100.0, 1, "B", A, B, 1)], 0, T0 + 15_001)
    ms.on_trades([trade("BTC", W1, 102.0, 1, "B", A, B, 2)], 0, W1)
    a, = _moves(ms)
    assert a["window"] == "5m"
    w1h = build(desk, 1 * NS)["markets"]["BTC"]["deck"]["move"]["windows"]["1h"]
    assert w1h["enabled"] is False and w1h["threshold_pct"] is None
    assert w1h["disabled_reason"] == "move_alert_1h_pct is 0 for this market"
    # at W1 the hour window reaches before the segment: measured as incomplete, 20 of its 240 buckets inside
    assert w1h["complete"] is False and w1h["buckets_covered"] == 20 and w1h["buckets_with_trades"] == 2
    assert w1h["move_pct"]["value"] is None and w1h["move_pct"]["reason"].startswith("window incomplete: 20 of 240 15 s buckets")
    assert w1h["armed"] == {"up": True, "down": True}


def test_both_windows_fire_on_one_message_with_their_own_latches_and_ids():
    desk, ms = _move_desk(thr5=2.0, thr1h=3.5)
    w = T0 + 3_600_000
    ms.on_trades([trade("BTC", T0 + 15_001, 100.0, 1, "B", A, B, 1)], 0, T0 + 15_001)     # the hour window's oldest bucket
    ms.on_trades([trade("BTC", _s(w) + 1, 100.0, 1, "B", A, B, 2)], 0, _s(w) + 1)          # the 5m window's oldest bucket
    ms.on_trades([trade("BTC", w, 104.0, 1, "B", A, B, 3)], 0, w)
    alerts = _moves(ms)
    assert [a["window"] for a in alerts] == ["1h", "5m"]      # newest first: the 5m rule is evaluated first, the 1h alert raised second
    for a in alerts:
        _check_alert(a)
        assert a["move_pct"] == 4.0 and a["raised_ms"] == w and a["direction"] == "up"
    assert alerts[1]["id"].endswith(f":{w}:1") and alerts[0]["id"].endswith(f":{w}:2") and alerts[0]["id"] != alerts[1]["id"]
    assert alerts[1]["threshold_pct"] == 2.0 and alerts[0]["threshold_pct"] == 3.5
    assert alerts[1]["basis"]["samples"] == 2 and alerts[0]["basis"]["samples"] == 3
    wins = build(desk, 1 * NS)["markets"]["BTC"]["deck"]["move"]["windows"]
    assert wins["5m"]["armed"] == {"up": False, "down": True} and wins["1h"]["armed"] == {"up": False, "down": True}
    assert wins["5m"]["last_fired_ms"]["up"] == wins["1h"]["last_fired_ms"]["up"] == w


def test_a_reversal_rearms_the_up_side_and_fires_the_down_side():
    desk, ms = _move_desk(thr5=2.0)
    _step(ms, W1, 102.0)
    assert len(_moves(ms)) == 1
    w = W1 + 60_000
    ms.on_trades([trade("BTC", _s(w) + 1, 100.0, 1, "B", A, B, next(_TIDS)), trade("BTC", w, 97.0, 1, "A", A, B, next(_TIDS))], 0, w)
    alerts = _moves(ms)
    assert len(alerts) == 2 and alerts[0]["direction"] == "down" and alerts[0]["move_pct"] == -3.0 and alerts[0]["raised_ms"] == w
    for a in alerts:
        _check_alert(a)
    w5 = _w5(desk)
    assert w5["armed"] == {"up": True, "down": False} and w5["last_fired_ms"] == {"up": W1, "down": w}
    assert w5["cooldown_remaining_s"] == {"up": 1740.0, "down": 1800.0}


# --- 5, 6: thresholds per market, the default and 0 -----------------------------------------------------------------

def test_per_market_thresholds_and_the_default():
    desk = make_desk(markets=("BTC", "ETH"), move_alert_5m_pct={"BTC": 1})
    assert desk.cfg.move_threshold_pct("ETH", "5m") == 2.0 and desk.cfg.move_threshold_pct("BTC", "5m") == 1.0
    assert desk.markets["ETH"].move.thresholds == {"5m": 2.0, "1h": 3.5}
    assert desk.markets["BTC"].move.thresholds == {"5m": 1.0, "1h": 3.5}
    assert DeskConfig(move_alert_5m_pct={"default": 0.5}).move_threshold_pct("ETH", "5m") == 0.5
    assert DeskConfig().move_threshold_pct("xyz:SP500", "1h") == 1.75
    assert desk.markets["BTC"].move.cooldown_s == 1800 and desk.markets["BTC"].move.run_id == desk.run_id


def test_a_threshold_of_zero_turns_the_rule_off_but_the_move_is_still_measured():
    desk, ms = _move_desk(thr5=0)
    ms.on_trades([trade("BTC", T0 + 15_001, 100.0, 1, "B", A, B, 1)], 0, T0 + 15_001)
    ms.on_trades([trade("BTC", W1, 110.0, 1, "B", A, B, 2)], 0, W1)
    assert _moves(ms) == []
    w5 = _w5(desk)
    assert w5["enabled"] is False and w5["threshold_pct"] is None
    assert w5["disabled_reason"] == "move_alert_5m_pct is 0 for this market"
    assert w5["move_pct"] == {"value": 10.0, "unit": "%"} and w5["direction"] == "up"
    assert w5["armed"] == {"up": True, "down": True} and w5["complete"] is True


# --- 7, 7b: a gap and a boundary ------------------------------------------------------------------------------------

def test_a_gap_empties_the_window_rearms_and_keeps_the_cooldown_clock():
    desk, ms = _move_desk(thr5=2.0)
    _step(ms, W1, 102.0)
    assert len(_moves(ms)) == 1
    ms.on_disconnect("gap", T0 + 310_000)
    mv = build(desk, 1 * NS, wall_ms=T0 + 310_200)["markets"]["BTC"]["deck"]["move"]
    assert mv["segment_start_ms"] is None and mv["segment_start"] is None and mv["as_of_ms"] is None and mv["as_of"] is None
    for w in ("5m", "1h"):
        win = mv["windows"][w]
        assert win["complete"] is False and win["buckets_covered"] == 0 and win["buckets_with_trades"] == 0 and win["samples"] == 0
        assert win["window_start_ms"] is None and win["window_end_ms"] is None
        for k, unit in (("move_pct", "%"), ("price_from", "USD"), ("price_to", "USD")):
            assert win[k]["value"] is None and win[k]["unit"] == unit
            assert win[k]["reason"] == "no coverage segment yet" or win[k]["reason"].startswith("trades ")
        assert win["direction"] is None and win["from_ms"] is None and win["from_time"] is None
        assert win["to_ms"] is None and win["to_time"] is None
        assert win["cooldown_remaining_s"] == {"up": None, "down": None}
    assert mv["windows"]["5m"]["last_fired_ms"]["up"] == W1 and mv["windows"]["5m"]["armed"]["up"] is False
    t2 = T0 + 600_000
    open_segment(ms, t2, conn=2)
    _step(ms, t2 + 100_000, 103.0)                            # the window reaches before t2: nothing
    assert len(_moves(ms)) == 1
    mv = build(desk, 2 * NS)["markets"]["BTC"]["deck"]["move"]
    w5 = mv["windows"]["5m"]
    assert mv["segment_start_ms"] == t2 and w5["complete"] is False and w5["buckets_covered"] == 6
    assert w5["buckets_with_trades"] == 1 and w5["move_pct"]["reason"].startswith("window incomplete: 6 of 20 15 s buckets")
    assert w5["armed"] == {"up": True, "down": True}          # the new segment re-armed both sides
    assert w5["last_fired_ms"]["up"] == W1                    # the cooldown clock is kept
    _step(ms, t2 + 300_000, 103.0)                            # a complete window inside the new segment, inside the cooldown
    assert len(_moves(ms)) == 1
    w5 = _w5(desk, 3 * NS)
    assert w5["complete"] is True and w5["move_pct"]["value"] == 3.0 and w5["armed"]["up"] is True
    _step(ms, W1 + 1_800_000, 103.0)
    alerts = _moves(ms)
    assert len(alerts) == 2 and alerts[0]["basis"]["segment_start_ms"] == t2 and alerts[1]["basis"]["segment_start_ms"] == T0
    for a in alerts:
        _check_alert(a)


def test_a_boundary_inside_a_connection_shows_in_the_very_next_build():
    desk, ms = _move_desk(thr5=2.0)
    _step(ms, W1, 102.0)
    assert len(_moves(ms)) == 1
    t = T0 + 320_000
    # no px: a malformed trade, which opens a new segment at t inside the same message and returns no trades
    ms.on_trades([{"coin": "BTC", "side": "B", "sz": "1", "time": t, "tid": 777, "users": [A, B]}], 0, t)
    assert ms.store.segment_start_ms == t and ms.store.segment_no == 2
    mv = build(desk, 1 * NS, wall_ms=t + 200)["markets"]["BTC"]["deck"]["move"]
    w5 = mv["windows"]["5m"]
    assert w5["complete"] is False and w5["buckets_covered"] == 0 and w5["buckets_with_trades"] == 0 and w5["samples"] == 0
    assert w5["armed"] == {"up": True, "down": True} and w5["last_fired_ms"]["up"] == W1
    assert mv["segment_start_ms"] == t and mv["as_of_ms"] == t and w5["move_pct"]["value"] is None
    assert ms.move.segment_no == 2 and ms.move.prices.buckets == {} and ms.move.prices.last is None
    assert len(_moves(ms)) == 1
    # the next trades start the new segment's buckets from nothing
    ms.on_trades([trade("BTC", t + 1000, 150.0, 1, "B", A, B, 778)], 0, t + 1000)
    assert len(_moves(ms)) == 1 and ms.move.prices.last[2] == 150.0 and len(ms.move.prices.buckets) == 1


# --- 7c, 7d: a collector restart, an unaligned segment start --------------------------------------------------------

def test_a_collector_restart_starts_the_rule_afresh():
    """Runtime.restart() stops and starts the collector, which builds a new DeskState and new detectors: the buckets, the
    latches, the cooldown clocks and the alert count start over under a new run id (a reconnect inside one run keeps the
    clocks: test_a_gap_empties_the_window_rearms_and_keeps_the_cooldown_clock). So a move still at or above its threshold
    fires again at the first complete window after the restart, inside the old run's cooldown."""
    desk, ms = _move_desk(thr5=2.0)
    _step(ms, W1, 102.0)
    first, = _moves(ms)
    assert ms.move.state["5m"]["up"] == {"armed": False, "fired_at_ms": W1}
    t_restart = T0 + 310_000
    desk2 = make_desk(move_alert_5m_pct={"BTC": 2.0}, move_alert_1h_pct={"BTC": 0}, move_alert_cooldown_s=1800)    # the start after the restart
    ms2 = desk2.markets["BTC"]
    det = ms2.move
    assert det.state == {w: {s: {"armed": True, "fired_at_ms": None} for s in ("up", "down")} for w in ("5m", "1h")}
    assert det.n == 0 and det.prices.buckets == {} and det.prices.last is None and det.run_id == desk2.run_id != desk.run_id
    open_segment(ms2, t_restart)
    w = t_restart + 300_000                                   # the first complete 5m window after the restart
    _step(ms, w, 102.0)
    _step(ms2, w, 102.0)
    assert _moves(ms) == [first]                              # the running desk: disarmed by the sustained move, nothing new
    second, = _moves(ms2)
    _check_alert(second)
    assert second["raised_ms"] == w and W1 < w < W1 + 1_800_000 and second["id"].split(":")[1] == desk2.run_id
    assert second["id"].endswith(":1") and second["basis"]["segment_start_ms"] == t_restart and second["move_pct"] == 2.0
    w5 = _w5(desk2)
    assert w5["last_fired_ms"] == {"up": w, "down": None} and w5["cooldown_remaining_s"] == {"up": 1800.0, "down": 0}


def test_an_unaligned_segment_start_excludes_the_straddling_buckets_counted_trades():
    """The window is whole 15 s buckets that start after the segment start: a counted trade in the bucket the segment start
    falls into is in the store's window (hl_desk.trades) but enters neither samples nor price_from, so the alert's from_ms
    is at or after window_start_ms, which is after segment_start_ms (the reference's 'oldest whole 15 s bucket inside the
    current coverage segment')."""
    desk = make_desk(move_alert_5m_pct={"BTC": 2.0}, move_alert_1h_pct={"BTC": 0})
    ms = desk.markets["BTC"]
    seg = T0 + 7_000
    open_segment(ms, seg)
    ms.on_trades([trade("BTC", T0 + 8_000, 90.0, 1, "B", A, B, next(_TIDS))], 0, T0 + 8_000)       # counted, in the straddling bucket
    ms.on_trades([trade("BTC", T0 + 15_001, 100.0, 1, "B", A, B, next(_TIDS))], 0, T0 + 15_001)
    ms.on_trades([trade("BTC", W1, 102.0, 1, "B", A, B, next(_TIDS))], 0, W1)
    counted = ms.store.window(seg, W1, start_inclusive=False)
    assert len(counted) == 3 and counted[0].px == 90.0        # the store counted all three
    a, = _moves(ms)
    _check_alert(a)
    assert a["price_from"] == 100.0 and a["from_ms"] == T0 + 15_001 and a["move_pct"] == 2.0 and a["basis"]["samples"] == 2
    assert a["basis"]["segment_start_ms"] == seg < a["window_start_ms"] == T0 + 15_000 <= a["from_ms"]
    w5 = _w5(desk)
    assert w5["samples"] == 2 and w5["buckets_with_trades"] == 2 and w5["price_from"]["value"] == 100.0 and w5["from_ms"] == T0 + 15_001
    assert w5["window_start_ms"] == T0 + 15_000 and w5["complete"] is True and w5["buckets_covered"] == 20


# --- 8: late trades -------------------------------------------------------------------------------------------------

def test_a_late_trade_never_withdraws_or_edits_an_alert():
    desk, ms = _move_desk(thr5=2.0)
    ms.on_trades([trade("BTC", T0 + 15_001, 100.0, 1, "B", A, B, 1)], 0, T0 + 15_001)
    ms.on_trades([trade("BTC", W1, 102.0, 1, "B", A, B, 2)], 0, W1)
    before = copy.deepcopy(_moves(ms)[0])
    # a late trade earlier than from_ms in the same bucket: it becomes the bucket's first and lowers price_from
    ms.on_trades([trade("BTC", T0 + 15_000, 99.0, 1, "B", A, B, 3)], 0, W1 + 1000)
    assert ms.store.counters["late"] == 1
    assert _moves(ms) == [before]                             # the up side is disarmed: nothing new, the alert unchanged
    w5 = _w5(desk)
    assert w5["price_from"]["value"] == 99.0 and w5["from_ms"] == T0 + 15_000 and w5["move_pct"]["value"] == pytest.approx(3.0303, abs=1e-4)


def test_a_late_trade_can_raise_an_alert_at_the_unchanged_watermark():
    desk, ms = _move_desk(thr5=2.0)
    ms.on_trades([trade("BTC", T0 + 15_001, 101.0, 1, "B", A, B, 1)], 0, T0 + 15_001)
    ms.on_trades([trade("BTC", W1, 102.5, 1, "B", A, B, 2)], 0, W1)
    assert _moves(ms) == []                                   # +1.485%, under the threshold
    ms.on_trades([trade("BTC", T0 + 15_000, 100.0, 1, "B", A, B, 9)], 0, W1 + 7000)   # becomes the oldest bucket's first
    a, = _moves(ms)
    _check_alert(a)
    assert a["raised_ms"] == W1 and a["received_ms"] == W1 + 7000 and a["basis"]["receipt_delay_ms"] == 7000
    assert a["basis"]["late_trades_in_message"] == 1 and ms.store.counters["late"] == 1
    assert a["price_from"] == 100.0 and a["from_ms"] == T0 + 15_000 and a["move_pct"] == 2.5 and a["price_to"] == 102.5
    assert a["basis"]["samples"] == 3 and a["basis"]["buckets_with_trades"] == 2


# --- 9: ids ---------------------------------------------------------------------------------------------------------

def test_ids_are_unique_and_stable():
    desk, ms = _move_desk(thr5=2.0)
    _step(ms, W1, 102.0)
    _step(ms, W1 + 59_000, 100.5)
    _step(ms, W1 + 1_800_000, 102.0)
    alerts = _moves(ms)
    assert len(alerts) == 2 and alerts[0]["id"] != alerts[1]["id"]
    for a in alerts:
        assert ID_RE.match(a["id"]) and a["id"].split(":")[1] == desk.run_id
    assert alerts[1]["id"] == f"move:{desk.run_id}:BTC:5m:up:{W1}:1" and alerts[0]["id"].endswith(f":{W1 + 1_800_000}:2")
    first = copy.deepcopy(alerts[1])
    _step(ms, W1 + 1_810_000, 103.0)
    assert _moves(ms)[-1] == first
    desk2, ms2 = _move_desk(thr5=2.0)                         # the same recipe on another desk: another run id
    _step(ms2, W1, 102.0)
    assert desk2.run_id != desk.run_id and _moves(ms2)[0]["id"] != first["id"]
    # a bare detector without a run id
    det = move_mod.MoveDetector("BTC", {"5m": 2.0, "1h": 3.5}, 1800)
    store = TradeStore("BTC")
    store.begin(1)
    store.on_message([trade("BTC", T0, 100.0, 1, "B", A, B, 1)])
    new = store.on_message([trade("BTC", T0 + 15_001, 100.0, 1, "B", A, B, 2), trade("BTC", W1, 102.0, 1, "B", A, B, 3)])
    events = deque()
    raised = det.on_trades(store, new, events, W1 + 5)
    assert len(raised) == 1 and raised[0]["id"] == f"move:0:BTC:5m:up:{W1}:1" and list(events) == raised
    _check_alert(raised[0])


# --- 10: node mode --------------------------------------------------------------------------------------------------

def test_node_mode_keeps_move_alerts_and_drops_public_bursts():
    desk, ms = _move_desk(thr5=2.0, burst_min_usd={"BTC": 1.0})
    ms.node_bursts = True
    ms.on_trades([trade("BTC", T0 + 15_001, 100.0, 1, "B", A, B, 1)], 0, T0 + 15_001)
    ms.on_trades([trade("BTC", W1, 102.0, 1, "B", A, B, 2)], 0, W1)
    types = [e["type"] for e in ms.deck.events]
    assert "move" in types and "burst" not in types
    a, = _moves(ms)
    out = ms._node_events(ms.deck.events_list(), None, None, (W1, 0))
    assert [e for e in out if e["type"] == "move"] == [a]


def test_node_mode_keeps_move_alerts_beside_node_bursts_sorted_by_time(monkeypatch):
    """_node_events with a node client: the move alert (unchanged) and the node bursts from the client's rule, re-sorted by
    at_ms. The client is a stand-in with one burst; the flow family's meta comes from a stub judged UNKNOWN, so the burst
    carries node_activity unavailable with the reason (the shape hl_desk.node.panels gives a family that isn't usable)."""
    import types
    from hl_desk.node import panels
    desk, ms = _move_desk(thr5=2.0, burst_min_usd={"BTC": 1.0})
    ms.node_bursts = True
    _step(ms, W1, 102.0)
    a, = _moves(ms)
    burst_at = W1 + 10_000                                    # after the move alert: sorted first although appended after it
    meta = {"provenance": {"source": "stand-in"}, "freshness": {"state": "UNKNOWN", "reason": "stand-in"}}
    burst = {"type": "burst", "market": "BTC", "at_ms": burst_at, "at": iso_ms(burst_at), "side": "buying", "stream": "node fills",
             "text": "BTC buying burst", "window_start_ms_exclusive": burst_at - 60_000, "window_end_ms": burst_at, "executions": 3,
             "activity": {"dropped": True}}
    client = types.SimpleNamespace(markets={"BTC": types.SimpleNamespace(flow=types.SimpleNamespace(bursts=types.SimpleNamespace(events=[burst])))})
    monkeypatch.setattr(panels, "flow_meta", lambda c, m, *now: dict(meta))
    out = ms._node_events(ms.deck.events_list(), client, None, (W1, 0))
    kinds = [(e["type"], e["at_ms"]) for e in out if e["type"] in ("burst", "move")]
    assert kinds == [("burst", burst_at), ("move", W1)]
    assert [e for e in out if e["type"] == "move"] == [a]
    nb, = [e for e in out if e["type"] == "burst"]
    assert "activity" not in nb and nb["text"] == "BTC buying burst"
    assert nb["node_activity"] == {"stream": "node fills", "available": False, "reason": "node fills UNKNOWN: stand-in"} | meta
    assert [e["at_ms"] for e in out] == sorted((e["at_ms"] for e in out), reverse=True)
    json.dumps(out)


# --- 11, 12: the snapshot, hl_alerts and serving time ---------------------------------------------------------------

def test_snapshot_and_hl_alerts_carry_the_alert_and_the_move_block():
    desk, ms = _move_desk(thr5=2.0)
    ms.on_trades([trade("BTC", T0 + 15_001, 100.0, 1, "B", A, B, 1)], 0, T0 + 15_001)
    ms.on_trades([trade("BTC", W1, 102.0, 1, "B", A, B, 2)], 0, W1 + 7000)
    snap = build(desk, 1 * NS)
    deck = snap["markets"]["BTC"]["deck"]
    assert deck["events"][0]["type"] == "move" and deck["events"][0] == _moves(ms)[0]
    mv = deck["move"]
    assert mv["market"] == "BTC" and mv["stream"] == "public trades" and mv["cooldown_s"] == 1800 and mv["bucket_s"] == 15
    assert mv["rule"] == schema.load()["alerts"]["move"]["formula"]
    assert mv["settings"] == {"5m": "move_alert_5m_pct", "1h": "move_alert_1h_pct", "cooldown": "move_alert_cooldown_s"}
    assert mv["segment_start_ms"] == T0 and mv["segment_start"] == iso_ms(T0) and mv["as_of_ms"] == W1 and mv["as_of"] == iso_ms(W1)
    w5 = mv["windows"]["5m"]
    assert w5["window_s"] == 300 and w5["buckets_wanted"] == 20 and w5["enabled"] is True and w5["threshold_pct"] == 2.0
    assert w5["complete"] is True and w5["buckets_covered"] == 20 and w5["buckets_with_trades"] == 2 and w5["samples"] == 2
    assert w5["window_start_ms"] == T0 + 15_000 and w5["window_end_ms"] == W1
    assert w5["move_pct"] == {"value": 2.0, "unit": "%"} and w5["direction"] == "up"
    assert w5["price_from"] == {"value": 100.0, "unit": "USD"} and w5["from_ms"] == T0 + 15_001 and w5["from_time"] == iso_ms(T0 + 15_001)
    assert w5["price_to"] == {"value": 102.0, "unit": "USD"} and w5["to_ms"] == W1 and w5["to_time"] == iso_ms(W1)
    assert w5["armed"] == {"up": False, "down": True} and w5["last_fired_ms"] == {"up": W1, "down": None}
    assert w5["cooldown_remaining_s"] == {"up": 1800.0, "down": 0}
    assert mv["windows"]["1h"]["window_s"] == 3600 and mv["windows"]["1h"]["buckets_wanted"] == 240
    al = snap["alert_sound"]
    assert isinstance(al["checked_at"], str)
    assert al == {"configured": False, "valid": False, "reason": "no alert_sound_file set", "media_type": None,
                  "size_bytes": None, "checked_at": al["checked_at"], "builtin": al["builtin"]}
    assert al["builtin"]["available"] is True and al["builtin"]["media_type"] == "audio/wav"     # the bundled clip (tests/test_alert_sound.py)
    r = json.loads(tools.run_tool("hl_alerts", {"market": "BTC"}, SnapRT(snap)))
    assert r["ok"] and [e for e in r["events"] if e["type"] == "move"] == [deck["events"][0]]
    assert r["cards"]["BTC"]["move"] == mv
    assert set(r["definitions"]["move"]) == {"formula", "reset_rule", "completeness_rule"}
    assert r["definitions"]["move"]["formula"] == mv["rule"]
    every = json.loads(tools.run_tool("hl_alerts", {}, SnapRT(snap)))
    assert every["cards"]["BTC"]["move"] == mv and "move" in tools.SCHEMAS["hl_alerts"]["description"]
    json.loads(json.dumps(snap))


def test_serving_time_withholds_the_measurement_and_keeps_the_alert():
    desk, ms = _move_desk(thr5=2.0)
    ms.on_trades([trade("BTC", T0 + 15_001, 100.0, 1, "B", A, B, 1)], 0, T0 + 15_001)
    ms.on_trades([trade("BTC", W1, 102.0, 1, "B", A, B, 2)], 0, W1)
    snap = build(desk, 1 * NS)
    ev = snap["markets"]["BTC"]["deck"]["events"][0]
    assert ev["type"] == "move"
    aged = _served(snap, snap["built_at_ms"] + 31_000, latest=True, age_s=31.0)
    r = json.loads(tools.run_tool("hl_alerts", {"market": "BTC"}, SnapRT(aged)))
    assert [e for e in r["events"] if e["type"] == "move"] == [ev]
    w5 = r["cards"]["BTC"]["move"]["windows"]["5m"]
    assert w5["move_pct"]["value"] is None and w5["move_pct"]["reason"].startswith("trades stale:") and w5["direction"] is None
    assert w5["price_from"] == {"value": None, "unit": "USD", "reason": w5["move_pct"]["reason"]}
    assert w5["price_to"] == {"value": None, "unit": "USD", "reason": w5["move_pct"]["reason"]}
    assert w5["armed"] == {"up": False, "down": True} and w5["complete"] is True and w5["buckets_with_trades"] == 2
    assert w5["from_ms"] == T0 + 15_001 and w5["last_fired_ms"]["up"] == W1
    hist = json.loads(tools.run_tool("hl_alerts", {"market": "BTC"}, SnapRT(_served(snap, snap["built_at_ms"] + 120_000, latest=False))))
    assert hist["cards"]["BTC"]["move"]["windows"]["5m"]["move_pct"]["value"] == 2.0
    # at build time with trades unverified (no trade for longer than BTC's 30 s max age)
    snap2 = build(desk, 40 * NS)
    w5 = snap2["markets"]["BTC"]["deck"]["move"]["windows"]["5m"]
    assert w5["move_pct"]["value"] is None and w5["move_pct"]["reason"].startswith("trades unverified:")
    assert w5["price_from"]["value"] is None and w5["direction"] is None and w5["armed"]["up"] is False
    assert snap2["markets"]["BTC"]["deck"]["events"][0] == ev
    # withhold_move keeps every other key and the unit
    block = snap["markets"]["BTC"]["deck"]["move"]
    held = move_mod.withhold_move(block, "trades stale: test")
    assert set(held["windows"]["5m"]) == set(block["windows"]["5m"]) and held["windows"]["5m"]["move_pct"]["unit"] == "%"
    assert block["windows"]["5m"]["move_pct"]["value"] == 2.0       # the input is never edited


# --- 13, 14: the schema and the docs --------------------------------------------------------------------------------

def test_schema_defines_the_move_alert():
    s = schema.load()
    assert s["version"] == "1.6.0"
    m = s["alerts"]["move"]
    assert {"formula", "threshold", "units", "inputs", "side_convention", "window", "reset_rule", "completeness_rule",
            "event", "state", "evidence", "config"} <= set(m)
    assert m["source"] == "plugin" and m["plugin_addition"] is True
    thr = m["threshold"]
    assert thr["pct_by_market_5m"]["BTC"] == 2 and thr["pct_by_market_5m"]["xyz:SP500"] == 0.75 and thr["cooldown_s"] == 1800
    assert thr["pct_by_market_1h"]["BTC"] == 3.5 and thr["pct_by_market_1h"]["default"] == 3.5
    assert "at the moment it fired" in m["reset_rule"] and "late trade" in m["reset_rule"]
    assert "from_time" in m["event"] and "received_ms" in m["event"] and "receipt_delay_ms" in m["event"]
    assert "late_trades_in_message" in m["event"] and "never the keys from or to" in m["event"]
    assert "no coverage segment yet" in m["completeness_rule"] and "window incomplete:" in m["completeness_rule"]
    assert "no counted trade in the window yet" in m["completeness_rule"]       # the block's third reason (move.py block)
    assert "starts the rule afresh" in m["reset_rule"] and "new run id" in m["reset_rule"]   # a collector restart
    assert "0 to 100 percent" in m["config"] and "0 to 86400 s" in m["config"]
    assert any(c.startswith("1.4.0 (decision of Nov 24): alerts.move") for c in s["changes"])
    assert any(c.startswith("1.5.0 (decision of Nov 24") for c in s["changes"])     # present delayed data (1.1.0)
    assert move_mod.WINDOWS == (("5m", 300_000), ("1h", 3_600_000)) and move_mod.BUCKET_MS == 15_000
    assert move_mod.RETAIN_MS == 3_615_000 and move_mod.NO_SEGMENT == "no coverage segment yet"


def test_docs_name_the_settings_the_route_and_the_words():
    texts = {rel: (ROOT / rel).read_text(encoding="utf-8") for rel in
             ("plugin.yaml", "README.md", "docs/REFERENCE.md", "docs/SNAPSHOT.md", "schema/metrics.v1.json", "docs/ENDPOINTS.md",
              "skills/hyperliquid-commentary/SKILL.md")}      # docs/REFERENCE.md: the README's long form (the split of Dec 2)
    for key in ("move_alert_5m_pct", "move_alert_1h_pct", "move_alert_cooldown_s", "alert_sound_file"):
        for rel in ("plugin.yaml", "README.md", "docs/REFERENCE.md", "docs/SNAPSHOT.md", "schema/metrics.v1.json"):
            assert key in texts[rel], (key, rel)
    for rel in ("README.md", "docs/REFERENCE.md", "docs/SNAPSHOT.md", "docs/ENDPOINTS.md"):
        assert "alert-sound" in texts[rel], rel
    for rel in ("README.md", "docs/REFERENCE.md", "plugin.yaml"):
        assert "throwback two-note uh-oh clip" in texts[rel] and "uh-oh chime" not in texts[rel], rel
    for rel in ("docs/SNAPSHOT.md", "skills/hyperliquid-commentary/SKILL.md"):
        assert "from_time" in texts[rel], rel
    for rel in ("docs/REFERENCE.md", "skills/hyperliquid-commentary/SKILL.md"):
        assert "when it fired" in texts[rel], rel
    assert "click the page to enable" in texts["docs/REFERENCE.md"] and "background" in texts["docs/REFERENCE.md"] and "background" in texts["README.md"]
    assert "hyperliquid-desk.sound" in texts["docs/REFERENCE.md"]
    skill = texts["skills/hyperliquid-commentary/SKILL.md"]
    assert "| move (public trades) |" in skill and "- Move alert:" in skill and "or a move alert" in skill
    assert "`deck.move`" in texts["docs/SNAPSHOT.md"] and "| move" in texts["docs/SNAPSHOT.md"]
    assert "`schema/metrics.v1.json` (v" + schema.load()["version"] + ")" in texts["README.md"]
    for rel in ("docs/REFERENCE.md", "docs/SNAPSHOT.md", "plugin.yaml", "schema/metrics.v1.json"):
        assert "starts the rule afresh" in texts[rel], rel        # what a collector restart does to the cooldown
    for rel in ("docs/SNAPSHOT.md", "schema/metrics.v1.json"):
        assert "no counted trade in the window yet" in texts[rel], rel
    for rel in ("docs/REFERENCE.md", "plugin.yaml"):
        assert "click or key press" in texts[rel], rel
    for rel in ("docs/REFERENCE.md", "docs/ENDPOINTS.md"):
        assert "final path component" in texts[rel] and "parent directories are followed" in texts[rel], rel
    for rel in ("README.md", "docs/REFERENCE.md"):
        assert "a bundled throwback two-note uh-oh clip" in texts[rel] and "no audio file is bundled" not in texts[rel], rel
    assert "`builtin=1`" in texts["docs/REFERENCE.md"] and "synthesized in the browser is the fallback" in texts["docs/REFERENCE.md"]
    assert "already has focus is never prefixed" in texts["docs/REFERENCE.md"]
    assert "oldest whole 15 s bucket inside the current coverage segment" in texts["docs/REFERENCE.md"]
    # the move rows (a re-check of Dec 2): a delayed or clock-unverified measurement is shown with the trades status as its label,
    # at serving and on screen; only withheld trades values (stale, a quiet feed, warming up, disconnected, stopped) withhold it
    for rel in ("README.md", "docs/REFERENCE.md"):
        assert "withheld with the reason while the trades feed isn't fresh" not in texts[rel], rel
    assert texts["docs/REFERENCE.md"].count("withheld with the reason only while the trades values are withheld (stale, a quiet feed, warming up, disconnected, stopped)") == 2
    assert "shown under a delayed or clock-unverified trades status (the trades status beside it is its label)" in texts["docs/REFERENCE.md"]
    assert "a delayed or clock-unverified measurement with the trades status beside it and the reason in its hover" in texts["docs/REFERENCE.md"]
    assert "when trades aren't fresh" not in texts["docs/SNAPSHOT.md"] and "while trades aren't fresh" not in texts["schema/metrics.v1.json"]
    assert "under a delayed or clock-unverified trades status they are shown, that status their label" in texts["docs/SNAPSHOT.md"]
    assert "shown under a delayed or clock-unverified trades status, that status their label" in schema.load()["alerts"]["move"]["completeness_rule"]


# --- 15: replay -----------------------------------------------------------------------------------------------------

def test_replay_blocks_have_the_contract_keys_and_no_alert_spans_the_reconnect():
    rp = Replayer.from_file(WS, DeskConfig(markets=["BTC"], clock_bound_s=CLOCK_BOUND_S, move_alert_5m_pct={"BTC": 0.0001}),
                            registry())
    keys = {"market", "stream", "rule", "settings", "cooldown_s", "bucket_s", "as_of_ms", "as_of", "segment_start_ms",
            "segment_start", "windows"}
    wkeys = {"window_s", "buckets_wanted", "enabled", "threshold_pct", "complete", "buckets_covered", "buckets_with_trades",
             "samples", "window_start_ms", "window_end_ms", "move_pct", "direction", "price_from", "from_ms", "from_time",
             "price_to", "to_ms", "to_time", "armed", "last_fired_ms", "cooldown_remaining_s"}
    n = 0
    for snap in rp.run_all_with_snapshots(every_s=5.0):
        n += 1
        mv = snap["markets"]["BTC"]["deck"]["move"]
        assert keys <= set(mv) and set(mv["windows"]) == {"5m", "1h"}
        for win in mv["windows"].values():
            assert wkeys <= set(win)
            assert (win["move_pct"]["value"] is None) == ("reason" in win["move_pct"])
        json.dumps(snap)
        for a in snap["markets"]["BTC"]["deck"]["events"]:
            if a["type"] == "move":
                _check_alert(a)
    assert n > 0
