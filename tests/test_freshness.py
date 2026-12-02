"""Freshness thresholds, frozen sources, quiet markets, disconnects and clock skew.

Each threshold comes from schema/metrics.v1.json and is tested at, just
inside and just past its limit, on the monotonic clock.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from hl_desk import schema

from helpers import A, B, NS, T0, book_msg, make_desk, open_segment, trade, build

FAST = [(100.0 - i * 0.1, 1.0, 1) for i in range(5)]
FAST_ASK = [(100.1 + i * 0.1, 1.0, 1) for i in range(5)]


def status(desk, now_ns, field, market="BTC"):
    snap = build(desk, now_ns)
    return snap, snap["markets"][market]["freshness"][field]


def test_thresholds_are_the_schema_values():
    l2 = schema.freshness_field("l2Book")["subscriptions"]
    assert l2["fast"]["max_age_s"] == 3.0 and l2["full"]["max_age_s"] == 15.0
    assert schema.freshness_field("trades")["max_age_s_by_market"]["BTC"] == 30.0
    assert schema.freshness_field("activeAssetCtx")["max_age_s_by_market"]["BTC"] == 20.0
    assert schema.freshness_field("bbo")["progress_signal"] == "none"


@pytest.mark.parametrize("age_s,expected", [(0.0, "fresh"), (3.0, "fresh"), (3.001, "stale")])
def test_fast_book_max_age(age_s, expected):
    desk = make_desk()
    ms = desk.markets["BTC"]
    ms.on_connect(1)
    ms.on_book(book_msg("BTC", T0, FAST, FAST_ASK), 5 * NS, T0)
    snap, f = status(desk, 5 * NS + int(age_s * NS), "book_fast")
    assert f["status"] == expected
    top = snap["markets"]["BTC"]["book"]["top"]
    if expected == "fresh":
        assert top["best_bid"]["value"] == 100.0
    else:
        assert top["best_bid"]["value"] is None and "stale" in top["best_bid"]["reason"]


def test_frozen_source_behind_a_live_connection_turns_stale():
    desk = make_desk()
    ms = desk.markets["BTC"]
    ms.on_connect(1)
    ms.on_book(book_msg("BTC", T0, FAST, FAST_ASK), 0, T0)
    # The socket keeps delivering pushes, but their source time never advances.
    for k in range(1, 20):
        ms.on_book(book_msg("BTC", T0, FAST, FAST_ASK), int(k * 0.5 * NS), T0)
    snap, f = status(desk, int(9.5 * NS), "book_fast")
    assert f["status"] == "stale"
    assert f["messages_without_progress"] == 19
    assert f["last_message_age_s"] == 0.0
    assert snap["markets"]["BTC"]["book"]["top"]["spread"]["value"] is None


def test_rechecked_without_any_new_message():
    desk = make_desk()
    ms = desk.markets["BTC"]
    ms.on_connect(1)
    ms.on_book(book_msg("BTC", T0, FAST, FAST_ASK), 0, T0)
    assert status(desk, 1 * NS, "book_fast")[1]["status"] == "fresh"
    assert status(desk, 4 * NS, "book_fast")[1]["status"] == "stale"   # same state, later clock


def test_quiet_market_values_are_null_not_zero():
    desk = make_desk()
    ms = desk.markets["BTC"]
    open_segment(ms, T0)
    ms.on_trades([trade("BTC", T0 + 1000, 100.0, 1.0, "B", A, B, 1)], 0, T0 + 1000)
    snap, f = status(desk, 30 * NS, "trades")
    assert f["status"] == "fresh"
    snap, f = status(desk, int(30.001 * NS), "trades")
    assert f["status"] == "unverified"
    assert "quiet market" in f["reason"]
    vals = snap["markets"]["BTC"]["flow"]["values"]
    assert all(v["value"] is None for v in vals.values())
    assert snap["markets"]["BTC"]["wallets"]["5m"]["buyers"] is None


def test_quiet_window_with_real_zero_selling_is_a_real_zero():
    desk = make_desk()
    ms = desk.markets["BTC"]
    open_segment(ms, T0)
    ms.on_trades([trade("BTC", T0 + 1000, 100.0, 1.0, "B", A, B, 1)], 0, T0 + 1000)
    snap, _ = status(desk, 1 * NS, "trades")
    vals = snap["markets"]["BTC"]["flow"]["values"]
    assert vals["sell_aggressive_notional"]["value"] == 0.0        # complete, fresh window with no selling
    assert vals["buy_aggressive_notional"]["value"] == 100.0


def test_bbo_is_never_fresh():
    desk = make_desk()
    ms = desk.markets["BTC"]
    ms.on_connect(1)
    ms.on_bbo({"coin": "BTC", "time": T0, "bbo": [{"px": "100.0", "sz": "1", "n": 1}, {"px": "100.1", "sz": "1", "n": 1}]}, 0, T0)
    snap, f = status(desk, 1, "bbo")
    assert f["status"] == "unverified"
    bbo = snap["markets"]["BTC"]["book"]["bbo"]
    assert bbo["value"] is None and "sent only if the bbo changes" in bbo["reason"]


def test_context_is_never_fresh_without_a_source_timestamp():
    desk = make_desk()
    ms = desk.markets["BTC"]
    ms.on_connect(1)
    ctx = {"markPx": "100.0", "oraclePx": "100.1", "funding": "0.0000125", "openInterest": "10",
           "dayNtlVlm": "5", "prevDayPx": "99", "midPx": "100.0"}
    ms.on_ctx({"coin": "BTC", "ctx": ctx}, 0, T0)
    for k in range(1, 30):                       # identical contexts once a second: not even receipt progress
        ms.on_ctx({"coin": "BTC", "ctx": dict(ctx)}, k * NS, T0)
    snap, f = status(desk, 1 * NS, "ctx")
    assert f["status"] == "unverified" and "no source timestamp" in f["reason"] and "1.0 s ago" in f["reason"]
    c = snap["markets"]["BTC"]["context"]
    # Schema 1.3.0: never fresh, but the values are served marked unverified with the receipt age, not withheld.
    assert c["mark"]["value"] == 100.0 and c["funding"]["value"] == 0.0000125 and c["funding_pct_per_hour"]["value"] == 0.00125
    assert all(c[k]["status"] == "unverified" and c[k]["received_age_s"] == 1.0 and "received 1.0 s ago" in c[k]["reason"]
               for k in ("mark", "funding", "funding_pct_per_hour"))
    assert c["funding"]["unit"] == "fraction per 1h" and c["open_interest"]["unit"] == "coin"
    snap, f = status(desk, int(20.001 * NS), "ctx")
    assert f["status"] == "unverified" and "no changed context" in f["reason"]
    c = snap["markets"]["BTC"]["context"]                              # past the max age: withheld, as before
    assert c["mark"]["value"] is None and "no changed context" in c["mark"]["reason"] and "status" not in c["mark"]
    ms.on_ctx({"coin": "BTC", "ctx": dict(ctx, markPx="100.5")}, 21 * NS, T0)
    snap, f = status(desk, 21 * NS, "ctx")
    assert f["status"] == "unverified" and "no source timestamp" in f["reason"]   # a change is receipt recency only
    c = snap["markets"]["BTC"]["context"]
    assert c["mark"]["value"] == 100.5 and c["mark"]["received_age_s"] == 0.0 and c["mark"]["status"] == "unverified"


def test_disconnect_makes_every_field_disconnected():
    desk = make_desk()
    ms = desk.markets["BTC"]
    ms.on_connect(1)
    ms.on_book(book_msg("BTC", T0, FAST, FAST_ASK), 0, T0)
    desk.link = "disconnected"
    snap, f = status(desk, 1, "book_fast")
    assert all(v["status"] == "disconnected" for v in snap["markets"]["BTC"]["freshness"].values())
    assert snap["markets"]["BTC"]["book"]["top"]["best_bid"]["value"] is None


def test_warming_up_before_the_first_message():
    desk = make_desk()
    desk.markets["BTC"].on_connect(1)
    snap, f = status(desk, 1, "book_fast")
    assert f["status"] == "warming_up"
    assert snap["markets"]["BTC"]["deck"]["card"]["regime"]["value"] is None


def test_a_clock_hour_ahead_reads_delayed_and_the_values_stay_shown():
    """The local clock an hour ahead of the venue's: the fast book reads delayed and clock skew is suspected, and the
    values stay shown under that label (1.1.0: an advancing feed labels, it doesn't withhold)."""
    for skew_ms, expected in ((0, "fresh"), (3_600_000, "delayed")):
        desk = make_desk()
        ms = desk.markets["BTC"]
        ms.on_connect(1)
        for k in range(5):     # local wall clock = source time + 200 ms + skew
            ms.on_book(book_msg("BTC", T0 + k * 500, FAST, FAST_ASK), k * NS // 2, T0 + k * 500 + 200 + skew_ms)
        snap = desk.build_snapshot(int(2.5 * NS), T0 + 2000 + 200 + skew_ms)
        m = snap["markets"]["BTC"]
        assert m["freshness"]["book_fast"]["status"] == expected
        assert m["freshness"]["book_fast"]["values"] == "shown" and m["book"]["top"]["best_bid"]["value"] == 100.0
        assert m["clock"]["offset_ms"] == 200 + skew_ms
        assert m["clock"]["clock_skew_suspected"] is (skew_ms != 0)


def test_delayed_backlog_advancing_an_hour_behind_is_never_fresh():
    """GPT review R11 finding 7: source times advance once per second, one message per second, an hour behind."""
    hour = 3_600_000
    for reconnect in (False, True):
        desk = make_desk()
        ms = desk.markets["BTC"]
        open_segment(ms, T0 - hour, mono_ns=0)
        if reconnect:
            ms.on_disconnect("test", T0)
            open_segment(ms, T0 - hour + 30_000, mono_ns=0, conn=2)
        base = T0 - hour + 60_000
        for k in range(1, 40):
            ms.on_book(book_msg("BTC", base + k * 1000, FAST, FAST_ASK), k * NS, T0 + k * 1000)
            ms.on_trades([trade("BTC", base + k * 1000, 100.0, 1.0, "B", A, B, k)], k * NS, T0 + k * 1000)
        snap = desk.build_snapshot(39 * NS, T0 + 39_000)
        m = snap["markets"]["BTC"]
        assert m["freshness"]["book_fast"]["status"] == "delayed"
        assert m["freshness"]["trades"]["status"] == "delayed"
        # 1.1.0: the values stay shown under the label; the fields are listed as labelled, not as unavailable
        assert m["book"]["top"]["best_bid"]["value"] == 100.0
        assert isinstance(m["flow"]["values"]["volume"]["value"], (int, float))
        assert "trades delayed" not in str(m["deck"]["card"]["regime"].get("reason") or "")   # computed as for fresh trades
        assert m["wallets"]["1m"]["buyers"] is not None and m["wallets"]["1m"]["buyers"]["total_usd"]["value"] is not None
        assert {l["field"] for l in m["labelled"]} == {m["freshness"]["book_fast"]["field"], m["freshness"]["trades"]["field"]}
        assert all(l["status"] == "delayed" for l in m["labelled"])
        assert not [u for u in m["unavailable"] if u["field"] in {l["field"] for l in m["labelled"]}]


@pytest.mark.parametrize("age_ms,expected", [(4950, "fresh"), (5000, "unverified"), (5051, "delayed")])
def test_source_age_limit_with_the_clock_bound(age_ms, expected):
    # fast book: source-age limit 5.0 s; test clock bound 0.05 s
    desk = make_desk()
    ms = desk.markets["BTC"]
    ms.on_connect(1)
    ms.on_book(book_msg("BTC", T0, FAST, FAST_ASK), 0, T0)
    assert desk.build_snapshot(1, T0 + age_ms)["markets"]["BTC"]["freshness"]["book_fast"]["status"] == expected


def test_unknown_clock_bound_means_unverified(monkeypatch):
    from hl_desk import clock
    monkeypatch.setattr(clock, "os_bound", lambda: (None, "the system clock isn't synchronized (adjtimex)"))
    desk = make_desk(clock_bound_s=None)
    ms = desk.markets["BTC"]
    ms.on_connect(1)
    ms.on_book(book_msg("BTC", T0, FAST, FAST_ASK), 0, T0)
    snap = desk.build_snapshot(1, T0 + 200)
    f = snap["markets"]["BTC"]["freshness"]["book_fast"]
    assert f["status"] == "unverified" and "isn't synchronized" in f["reason"]
    assert f["values"] == "shown" and snap["markets"]["BTC"]["book"]["top"]["best_bid"]["value"] == 100.0   # labelled, not withheld


def test_source_time_ahead_of_local_time_breaks_the_clock_relationship():
    desk = make_desk()
    ms = desk.markets["BTC"]
    ms.on_connect(1)
    ms.on_book(book_msg("BTC", T0 + 1100, FAST, FAST_ASK), 0, T0)
    snap = desk.build_snapshot(1, T0)
    f = snap["markets"]["BTC"]["freshness"]["book_fast"]
    assert f["status"] == "unverified" and f["values"] == "shown"
    assert f["reason"] == ("source time is 1.1 s ahead of local time, beyond the clock bound (0.050 s): this machine's "
                           "clock is at least 1.1 s behind the venue's")
    assert snap["markets"]["BTC"]["book"]["top"]["best_bid"]["value"] == 100.0           # labelled, not withheld (1.1.0)


# --- the clock bound's basis (release 1.0.1): macOS assumes 250 ms and says so; from 1.1.0 WSL (500 ms) and any other
# unsynchronized Linux clock (1000 ms) assume a labelled bound too (test_present_delayed has the WSL cases) --

MACOS_BASIS = ("assumed 250 ms: macOS doesn't report its clock error bound to this plugin (it keeps time with "
               "Apple's time servers); set clock_error_bound_ms to override")
UNSYNC_BASIS = ("assumed 1000 ms: the system clock isn't synchronized (adjtimex), so the kernel reports no error bound; "
                "run a time daemon or set clock_error_bound_ms to override")


def _forget_clock(clock):
    clock._CACHE.update(at=-1e9, value=None, basis=None)


def test_macos_assumes_a_250_ms_clock_bound_and_says_so(monkeypatch):
    from hl_desk import clock, tools
    monkeypatch.setattr(sys, "platform", "darwin")
    _forget_clock(clock)
    assert clock.os_bound() == (0.25, MACOS_BASIS)
    assert clock.ClockBound(None).get() == (0.25, MACOS_BASIS)
    # judged like a known bound: the fast book (source-age limit 5 s) is fresh at 4.7 s and delayed at 5.3 s; every
    # freshness field, the snapshot's clock_relationship and hl_status carry the basis, so the assumption is stated
    desk = make_desk(clock_bound_s=None)
    ms = desk.markets["BTC"]
    ms.on_connect(1)
    ms.on_book(book_msg("BTC", T0, FAST, FAST_ASK), 0, T0)
    snap = desk.build_snapshot(1, T0 + 4700)
    f = snap["markets"]["BTC"]["freshness"]["book_fast"]
    assert f["status"] == "fresh" and f["clock_bound_s"] == 0.25 and f["clock_bound_basis"] == MACOS_BASIS
    assert snap["clock_relationship"] == {"bound_s": 0.25, "basis": MACOS_BASIS}
    assert tools.hl_status(snap, {})["clock_relationship"] == {"bound_s": 0.25, "basis": MACOS_BASIS}
    assert desk.build_snapshot(2, T0 + 5300)["markets"]["BTC"]["freshness"]["book_fast"]["status"] == "delayed"


@pytest.mark.parametrize("state,status,maxerror_us,expected", [
    (5, 0x0040, 500_000, (1.0, UNSYNC_BASIS)),   # TIME_ERROR: an assumed, labelled 1000 ms (not WSL)
    (0, 0x0040, 500_000, (1.0, UNSYNC_BASIS)),   # STA_UNSYNC
    (0, 0, 123_456, (0.123456, "kernel maximum clock error (adjtimex maxerror, NTP-synchronized)")),
])
def test_linux_reads_adjtimex_and_assumes_a_labelled_bound_when_unsynchronized(monkeypatch, state, status, maxerror_us, expected):
    from hl_desk import clock
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(clock, "_is_wsl", lambda: False)
    if expected[0] == 1.0:
        assert expected[1].startswith("assumed") and expected[1] == clock.ASSUMED_UNSYNC_BASIS

    class Libc:
        def adjtimex(self, ref):        # ref is ctypes.byref(tx); the kernel fills the struct and returns the state
            ref._obj.status, ref._obj.maxerror = status, maxerror_us
            return state

    monkeypatch.setattr(clock, "_libc", Libc)
    _forget_clock(clock)
    try:
        assert clock.os_bound() == expected
        assert clock.ClockBound(None).get() == expected
    finally:
        _forget_clock(clock)            # the fake's answer must not sit in the 10 s cache for later tests


def test_another_os_has_no_bound_and_no_assumption(monkeypatch):
    from hl_desk import clock
    monkeypatch.setattr(sys, "platform", "win32")
    assert clock.os_bound() == (None, "the OS (win32) doesn't report a clock error bound to this plugin")
    assert clock.ClockBound(None).get()[0] is None


def test_the_setting_overrides_the_macos_assumption(monkeypatch):
    from hl_desk import clock
    from hl_desk.config import from_settings
    monkeypatch.setattr(sys, "platform", "darwin")
    cfg = from_settings({"clock_error_bound_ms": 100}.get)
    assert cfg.clock_bound_s == 0.1
    assert clock.ClockBound(cfg.clock_bound_s).get() == (0.1, "configured clock_error_bound_ms")
    assert from_settings({"clock_error_bound_ms": 0}.get).clock_bound_s is None          # 0 = ask the OS
    assert clock.ClockBound(None).get() == (0.25, MACOS_BASIS)
    desk = make_desk(clock_bound_s=cfg.clock_bound_s)
    ms = desk.markets["BTC"]
    ms.on_connect(1)
    ms.on_book(book_msg("BTC", T0, FAST, FAST_ASK), 0, T0)
    snap = desk.build_snapshot(1, T0 + 200)
    assert snap["clock_relationship"] == {"bound_s": 0.1, "basis": "configured clock_error_bound_ms"}
    assert snap["markets"]["BTC"]["freshness"]["book_fast"]["clock_bound_basis"] == "configured clock_error_bound_ms"


def test_the_basis_is_shown_in_the_tab_tooltip_and_named_in_the_docs():
    root = Path(__file__).resolve().parent.parent
    for rel in ("dashboard/src/app.js", "dashboard/dist/index.js"):
        src = (root / rel).read_text()
        assert '"clock bound: "' in src and "f.clock_bound_basis" in src, rel
    for rel in ("plugin.yaml", "README.md", "docs/REFERENCE.md", "schema/metrics.v1.json", "docs/SNAPSHOT.md"):
        text = (root / rel).read_text()
        assert "macOS" in text and "250 ms" in text and "clock_error_bound_ms" in text, rel
    for rel in ("plugin.yaml", "README.md", "docs/REFERENCE.md", "schema/metrics.v1.json"):
        text = (root / rel).read_text()
        assert "500 ms" in text and "1000 ms" in text, rel      # the WSL and unsynchronized-Linux assumptions (1.1.0)
