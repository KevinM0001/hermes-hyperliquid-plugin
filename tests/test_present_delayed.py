"""Present delayed data (the owner's rule of Nov 24, release 1.1.0): one test per decision.

Lateness and clock uncertainty are labels on shown data, never a reason to withhold. Node side: a family that just
became valid reads STALE "measuring" until its first timed watermark (then a plain missing watermark), a plateau at
connect never reads LIVE first, clock skew is a label (node_status.live.skew) and a correction counted into the delay
(clock_skew_ms), UNKNOWN is reserved, and a dropped feed connection is named on every family. Public side: delayed and
clock-relationship unverified values stay shown and labelled (freshness.<field>.values, market.labelled), only no
progress withholds, a lapse to delayed at serving time relabels while a lapse to stale withholds, and an unsynchronized
Linux clock gets an assumed, labelled bound (WSL 500 ms, otherwise 1000 ms). The schema and the docs say so.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

import hl_desk
from hl_desk import clock, schema, tools
from hl_desk.node import panels
from hl_desk.serving_public import age_market

from helpers import A, B, NS, T0, SnapRT, book_msg, make_desk, open_segment, trade
from node_helpers import FIX, OPTS, XYZ, by_market, client, hello_from, jsonable, read_recording, surfaces  # noqa: F401
from test_ladders import grouped

ROOT = Path(hl_desk.__file__).resolve().parent.parent
SP = "xyz:SP500"
MS = 1_000_000
PROD = {"delay_window_ms": 5_000, "delayed_after_ms": 10_000, "stale_after_ms": 30_000}   # the client's defaults
HAND = FIX / "owner-pos-handmade.jsonl.gz"
LIVE_REC = FIX / "owner-pos-HYPE-live-120s.jsonl.gz"
SERVED = "by the time this was served"
FAST = [(100.0 - i * 0.1, 1.0, 1) for i in range(5)]
FAST_ASK = [(100.1 + i * 0.1, 1.0, 1) for i in range(5)]
FULL = [(100.0 - i * 0.1, 1.0, 2) for i in range(20)]
FULL_ASK = [(100.1 + i * 0.1, 1.0, 3) for i in range(20)]


def _feed_sp(c, offset_ms, skew_ms=0, after_line=None):
    """The recorded SP500 lines received offset_ms after their blocks (published at 300 ms); skew_ms puts this
    machine's clock behind the producer's (negative: ahead). after_line(now) runs after every market line."""
    h, msgs = read_recording(XYZ)
    ms = by_market(msgs, SP)
    start = ms[0][1]["block_time_ms"]
    c.on_line(dict(hello_from(h), pub_ms=start + 300), start + offset_ms - skew_ms, (start + offset_ms) * MS)
    now = start + offset_ms
    for _, m in ms:
        now = m["block_time_ms"] + offset_ms
        c.on_line(dict(m, pub_ms=m["block_time_ms"] + 300), now - skew_ms, now * MS)
        if after_line is not None:
            after_line(now)
    return ms, now


def _states(statuses):
    """The sequence of states with consecutive repeats folded."""
    out = []
    for st in statuses:
        if not out or out[-1] != st["state"]:
            out.append(st["state"])
    return out


# --- A.1 ------------------------------------------------------------------------------------------------------------

def test_a_plateau_at_connect_never_reads_live_first():
    """A feed 72.4 s behind the chain from the first line (the Nov 21 plateau): each family is INVALID, then STALE
    measuring its delay from the moment it became valid (the swap for the book, the first depth or bands line), then
    STALE with the measured 72.4 s at the first timed watermark that covers it; LIVE never appears. The flow family
    gets its watermark as it becomes valid and never measures. With a 400 ms feed the same sequence ends LIVE. The
    market's delay block waits for the first watermark before any family is valid and measures after the swap. The
    owner position stream measures like the others, from its snapshot to its first timed watermark."""
    for offset, final in ((72_400, "STALE"), (400, "LIVE")):
        c = client(cfg=PROD)
        seen = {f: [] for f in ("book", "depth", "bands", "flow")}
        delays = []
        h = read_recording(XYZ)[0]
        start = by_market(read_recording(XYZ)[1], SP)[0][1]["block_time_ms"]
        c.on_line(dict(hello_from(h), pub_ms=start + 300), start + offset, (start + offset) * MS)
        waiting = panels.node_delay(c, SP, (start + offset) * MS)
        assert waiting["available"] is False and waiting["reason"] == "waiting for the first watermark from this source"
        assert "measuring" not in waiting

        def record(now):
            for f in seen:
                seen[f].append(c.family_status(SP, f, now, now * MS))
            delays.append(panels.node_delay(c, SP, now * MS))

        ms = by_market(read_recording(XYZ)[1], SP)
        for _, m in ms[:12]:                                    # the snapshots, the first views and watermarks
            now = m["block_time_ms"] + offset
            c.on_line(dict(m, pub_ms=m["block_time_ms"] + 300), now, now * MS)
            record(now)
        for f in ("book", "depth", "bands"):
            sts = seen[f]
            states = [s["state"] for s in sts]
            assert "LIVE" not in states or final == "LIVE", (f, states)
            assert states[0] == "INVALID" and sts[0]["reason"] in ("no snapshot yet", "no data for this market from this source yet")
            first_valid = next(s for s in sts if s["state"] != "INVALID")
            assert first_valid["state"] == "STALE" and first_valid["measuring"] is True and "delay_ms" not in first_valid, (f, first_valid)
            assert first_valid["reason"].startswith("measuring the delay: no timed watermark since this family became valid"), first_valid
            measured = next(s for s in sts if isinstance(s.get("delay_ms"), int))
            assert abs(measured["delay_ms"] - offset) <= 1 and measured["state"] == final and "measuring" not in measured, (f, measured)
            assert _states(sts) in (["INVALID", "STALE"], ["INVALID", "STALE", "LIVE"]), (f, _states(sts))
            assert (_states(sts)[-1] == "LIVE") is (final == "LIVE")
        assert all(not s.get("measuring") for s in seen["flow"]) and seen["flow"][-1]["state"] == final
        # the delay block: waiting until the first family is valid, measuring until the first watermark, then the figure
        before = [d for d in delays if d["available"] is False]
        waiting = [d for d in before if "measuring" not in d]
        measuring = [d for d in before if "measuring" in d]
        assert waiting and all(d["reason"] == "waiting for the first watermark from this source" for d in waiting), waiting
        assert measuring and all(d["measuring"] is True and d["reason"] == "measuring the delay: no timed watermark from this source yet" for d in measuring), measuring
        assert before == waiting + measuring                    # waiting first, then measuring, never back
        after = [d for d in delays if d["available"] is True]
        assert after and abs(after[0]["delay_ms"] - offset) <= 1 and after[0]["state"] == final and after[-1]["clock_skew_ms"] is None
    # the owner position stream: measuring from its snapshot, measured at its first timed watermark
    h, msgs = read_recording(HAND)
    c = client(cfg=PROD)
    c.on_line(hello_from(h), msgs[0][0] - 1, 0)
    snap_i = next(i for i, (_, m) in enumerate(msgs) if m.get("kind") == "opos_snapshot")
    for i, (rx, m) in enumerate(msgs[: snap_i + 1]):
        c.on_line(m, rx, (i + 1) * 10 ** 9)
    st = c.family_status("BTC", "owner_pos", msgs[snap_i][0], (snap_i + 1) * 10 ** 9)
    assert st["state"] == "STALE" and st["measuring"] is True and "delay_ms" not in st, st
    wm_i = next(i for i, (_, m) in enumerate(msgs) if i > snap_i and m.get("market") == "BTC.owner_pos" and m["kind"] == "watermark")
    for i, (rx, m) in enumerate(msgs[snap_i + 1: wm_i + 1], snap_i + 1):
        c.on_line(m, rx, (i + 1) * 10 ** 9)
    st = c.family_status("BTC", "owner_pos", msgs[wm_i][0], (wm_i + 1) * 10 ** 9)
    assert isinstance(st["delay_ms"], int) and "measuring" not in st and st["state"] in ("LIVE", "BEHIND", "STALE")


# --- A.2 ------------------------------------------------------------------------------------------------------------

def test_measuring_expires_into_no_watermark():
    """A swapped-in book no watermark has covered: STALE measuring inside the window (max(2 s, 4 watermark intervals);
    the fixture's hello says 250 ms, so 2 s), then STALE with no_watermark_ms and a plain reason; the delay block
    measures inside the window, and after a gap says the watermark is missing since the gap. Nothing is withheld: the
    ladder is served with freshness STALE and the family's reason alone as its note."""
    h, msgs = read_recording(XYZ)
    ms = by_market(msgs, SP)
    c = client(cfg=PROD)
    c.on_line(hello_from(h), h["producer"]["started_ms"], 0)
    assert c._measuring_max_ms() == 2_000
    parts = [m for _, m in ms if m["kind"] == "book_snapshot" and m["seq"] <= 2]
    t0_ms = ms[0][0]
    for m in parts:                                              # the book snapshot alone: valid, no watermark
        c.on_line(m, t0_ms, t0_ms * MS)
    assert c.markets[SP].fam["book"].valid and c.markets[SP].fam["book"].valid_since_mono_ns == t0_ms * MS
    st = c.family_status(SP, "book", t0_ms + 1_000, (t0_ms + 1_000) * MS)
    assert st["state"] == "STALE" and st["measuring"] is True and "delay_ms" not in st and not st.get("catching_up")
    assert st["reason"] == "measuring the delay: no timed watermark since this family became valid 1.0 s ago"
    d = panels.node_delay(c, SP, (t0_ms + 1_000) * MS)
    assert d["available"] is False and d["measuring"] is True and d["reason"] == "measuring the delay: no timed watermark from this source yet"
    v = panels.market_view(c, SP, OPTS, t0_ms + 1_000, (t0_ms + 1_000) * MS)
    assert v["book"]["valid"] is True and v["ladder"].get("available") is not False and v["ladder"]["bids"]
    assert v["ladder"]["freshness"] == "STALE" and v["ladder"]["as_of_note"] == v["families"]["book"]["reason"]
    assert "as of" not in v["ladder"]["as_of_note"] and "STALE:" not in v["ladder"]["as_of_note"]
    late = t0_ms + 2_001
    st = c.family_status(SP, "book", late, late * MS)
    assert st["state"] == "STALE" and "measuring" not in st and abs(st["no_watermark_ms"] - 2_001) <= 1 and "delay_ms" not in st
    assert st["reason"] == "no timed watermark for 2.0 s since this family became valid"
    v = panels.market_view(c, SP, OPTS, late, late * MS)
    assert v["ladder"]["bids"] and v["ladder"]["freshness"] == "STALE" and v["ladder"]["as_of_note"] == st["reason"]
    d = panels.node_delay(c, SP, late * MS)
    assert d["available"] is False and "measuring" not in d and d["reason"] == "waiting for the first watermark from this source"
    # a sequence gap: the depth line that follows re-validates depth; past the window the block names the gap
    depth = next(m for _, m in ms if m["kind"] == "depth")
    c.on_line(depth, late, late * MS)                            # seq 4 after seq 2: a gap, then depth valid again
    assert c.markets[SP].invalidations == 1 and c.markets[SP].fam["depth"].valid and not c.markets[SP].fam["book"].valid
    d = panels.node_delay(c, SP, (late + 1_000) * MS)
    assert d["available"] is False and d["measuring"] is True
    d = panels.node_delay(c, SP, (late + 3_000) * MS)
    assert d["available"] is False and "measuring" not in d and d["reason"] == "no timed watermark from this source since the last gap"


# --- A.3 to A.6: clock skew -------------------------------------------------------------------------------------------

def _skewed(plugin, skew_ms=2_500):
    plugin.desk.collector = {"state": "connected", "note": "offline recorded feed"}
    c = plugin.attach(client(cfg=PROD))
    ms, now = _feed_sp(c, 400, skew_ms=skew_ms)
    return c, ms, now


def test_clock_skew_is_a_label_and_a_correction_never_unknown(surfaces):
    """Lines received on a clock 2.5 s behind the producer's (the offsets read 2.4 s behind): every family LIVE with
    clock_skew_ms, the delay and source age corrected by it, every block served with freshness LIVE and no note, and
    node_status.live.skew saying so through chat and the tab; UNKNOWN appears nowhere."""
    plugin = surfaces([SP])
    c, _, now = _skewed(plugin)
    v = plugin.read(SP, now)
    fam = v["families"]
    skew_ms = c.skew["behind_ms"]
    assert c.skew["suspected"] is True and c.skew["bad"] is True and skew_ms == -c.skew["worst_offset_ms"] == 2_400
    raw = c.delay(SP, now * MS)
    for f in ("book", "triggers", "depth", "bands", "flow"):
        st = fam[f]
        assert st["state"] == "LIVE" and st["clock_skew_ms"] == skew_ms, (f, st)
        assert st["delay_ms"] == raw["delay_ms"] + skew_ms and raw["clock_skew_ms"] is None, (f, st, raw)
        fam_obj = c.markets[SP].fam[f]
        raw_age = (fam_obj.wm_recv_wall_ms - fam_obj.wm_block_time_ms) + (now * MS - fam_obj.wm_recv_mono_ns) / 1e6
        assert st["source_age_ms"] == round(raw_age) + skew_ms, (f, st["source_age_ms"], raw_age)
    assert "UNKNOWN" not in json.dumps(jsonable(fam))
    for key in ("ladder", "walls", "thinning", "tape", "flow_map"):
        assert v[key].get("available") is not False, key
        assert (v[key]["freshness"] if key != "flow_map" else v[key]["freshness"]["state"]) == "LIVE" and v[key]["as_of_note"] is None, key
    assert v["stops"].get("available") is not False and v["stops"]["freshness"] == "LIVE" and v["stops"]["as_of_note"] is None
    assert v["delay"]["state"] == "LIVE" and v["delay"]["clock_skew_ms"] == skew_ms and v["delay"]["delay_ms"] == fam["book"]["delay_ms"]
    skew = plugin.last["snapshot"]["node_status"]["live"]["skew"]
    assert skew["suspected"] is True and skew["bad"] is True and skew["behind_ms"] == skew_ms and skew["window_ms"] == 10_000
    assert skew["samples"] > 0 and isinstance(skew["last_sample_age_ms"], int) and skew["ahead_ms"] is None
    assert "last_sample_mono_ns" not in skew
    assert skew["note"].startswith("this machine's clock read at least 2.4 s behind")
    assert "over the last 10 s" in skew["note"] and "assuming the producer's stamps are accurate" in skew["note"]
    assert skew["ahead_note"] is None
    assert plugin.last["node_book"]["ladder"].get("available") is not False and plugin.last["node_book"]["ladder"]["bids"]
    assert plugin.last["node_status"]["node"]["live"]["skew"] == jsonable(skew)


def test_a_quiet_feed_keeps_the_skew_correction_and_says_how_old_its_evidence_is(surfaces, monkeypatch):
    """No line for 60 s after the skewed lines: the family reads STALE from the corrected delay, the correction stands
    (the two clocks don't change because the feed is quiet), and the status note says the evidence is 60 to 70 s old."""
    from hl_desk.node import manager as manager_mod
    plugin = surfaces([SP])
    c, _, now = _skewed(plugin)
    skew_ms = c.skew["behind_ms"]
    later = now + 60_000
    st = c.family_status(SP, "book", later, later * MS)
    assert st["state"] == "STALE" and st["clock_skew_ms"] == skew_ms == 2_400 and c.skew["suspected"] is True
    assert st["delay_ms"] == c.delay(SP, later * MS)["delay_ms"] + skew_ms
    monkeypatch.setattr(manager_mod.time, "monotonic_ns", lambda: later * MS)
    skew = plugin.mgr.status()["live"]["skew"]
    assert abs(skew["last_sample_age_ms"] - 60_000) <= 100 and skew["suspected"] is True
    assert "between 60 s and 70 s ago" in skew["note"] and "over the last 10 s" not in skew["note"]


def test_a_window_of_well_clocked_lines_clears_the_label(surfaces):
    """Heartbeats published 30 ms before receipt for a whole window: the skew stays while the window still holds a
    skewed line and clears once it has passed; the delay reads the raw figure again and the note is gone."""
    plugin = surfaces([SP])
    c, _, now = _skewed(plugin)
    hb = lambda t: c.on_line({"v": 2, "control": "heartbeat", "epoch": c.epoch, "session": c.session, "pub_ms": t - 30}, t, t * MS)
    for k in range(1, 11):
        hb(now + k * 1_000)
    assert c.skew["suspected"] is True                             # the last skewed line is exactly 10 s old: still inside
    t = now + 10_001
    hb(t)
    st = c.family_status(SP, "book", t, t * MS)
    assert c.skew["suspected"] is False and c.skew["bad"] is False and c.skew["behind_ms"] == 0
    assert st["clock_skew_ms"] is None and st["delay_ms"] == c.delay(SP, t * MS)["delay_ms"]
    assert plugin.mgr.status()["live"]["skew"]["note"] is None


def test_a_clock_ahead_is_not_a_skew(surfaces):
    """The receipt wall clock 30 s ahead of the producer's: no skew is suspected (a positive offset is transit,
    buffering or a clock ahead, which can't be told apart), the delay counts the 30 s (STALE on the default limits),
    the family is served labelled, and the status carries ahead_ms with its note. A steady feed carries neither."""
    plugin = surfaces([SP])
    c, _, now = _skewed(plugin, skew_ms=-30_000)
    assert c.skew["suspected"] is False and c.skew["behind_ms"] == 0
    assert c.skew["ahead_ms"] == c.skew["worst_offset_ms"] > 2_000
    v = plugin.read(SP, now)
    st = v["families"]["book"]
    assert st["state"] == "STALE" and st["clock_skew_ms"] is None and 30_000 < st["delay_ms"] < 31_000
    assert v["ladder"].get("available") is not False and v["ladder"]["freshness"] == "STALE"
    assert v["ladder"]["as_of_note"].startswith("as of the node's book at ") and v["ladder"]["as_of_note"].endswith(" s behind")
    skew = plugin.mgr.status()["live"]["skew"]
    assert skew["ahead_note"].startswith("every line received over the last 10 s arrived at least 30.")
    assert "this machine's clock is ahead" in skew["ahead_note"] and skew["note"] is None
    plugin2 = surfaces([SP])
    c2, _, now2 = _skewed(plugin2, skew_ms=0)
    assert c2.skew["ahead_ms"] is None and c2.skew["suspected"] is False
    assert plugin2.mgr.status()["live"]["skew"]["ahead_note"] is None


# --- A.7 ------------------------------------------------------------------------------------------------------------

def test_the_catching_up_claim_judges_raw_offsets_and_gates_on_the_corrected_delay():
    """The replay slope is judged on the raw offsets (a correction appearing or disappearing never reads as block time
    outrunning the clock), the gate on the corrected average: a falling history whose raw average is under the delayed
    limit reads LIVE with no claim, and BEHIND catching up once the skew correction lifts it over. Through the family
    status the catching-up reason quotes the corrected figure."""
    c = client(cfg=PROD)
    mf = c._market("X")
    mf.wm_hist.extend([(0, 28_000), (1_000 * MS, 20_000), (2_000 * MS, 12_000)])
    behind = panels.node_delay(c, "X", 2_100 * MS)
    assert behind["state"] == "BEHIND" and behind["catching_up"] is True and behind["clock_skew_ms"] is None
    c.skew = dict(c.skew, suspected=True, bad=True, behind_ms=2_500, worst_offset_ms=-2_500)
    d = panels.node_delay(c, "X", 2_100 * MS)
    assert d["state"] == "BEHIND" and d["catching_up"] is True and d["delay_ms"] == behind["delay_ms"] + 2_500
    assert d["clock_skew_ms"] == 2_500 and d["reason"].startswith("the node feed's delay is")
    # raw average about 9.2 s: LIVE without the correction, BEHIND and catching up with it
    mf.wm_hist.clear()
    mf.wm_hist.extend([(0, 11_000), (1_000 * MS, 7_000), (2_000 * MS, 3_000)])
    c.skew = dict(c.skew, suspected=False, bad=False, behind_ms=0, worst_offset_ms=0)
    live = panels.node_delay(c, "X", 2_100 * MS)
    assert live["state"] == "LIVE" and live["catching_up"] is False and 9_000 < live["delay_ms"] < 10_000, live
    c.skew = dict(c.skew, suspected=True, bad=True, behind_ms=2_500, worst_offset_ms=-2_500)
    lifted = panels.node_delay(c, "X", 2_100 * MS)
    assert lifted["state"] == "BEHIND" and lifted["catching_up"] is True and lifted["delay_ms"] == live["delay_ms"] + 2_500
    # the live recording opens by catching up: with a skew the family's reason quotes the corrected delay
    h, msgs = read_recording(LIVE_REC)
    c = client(cfg=PROD)
    c.on_line(hello_from(h), msgs[0][0] - 1, 0)
    t0 = msgs[0][0]
    checked = False
    for rx, m in msgs:
        c.on_line(m, rx, rx * MS)
        if m.get("market") != "HYPE" or m.get("kind") != "watermark" or not 800 <= rx - t0 <= 2_500:
            continue
        c.skew = dict(c.skew, suspected=True, bad=True, behind_ms=2_500, worst_offset_ms=-2_500)
        st = c.family_status("HYPE", "book", rx, rx * MS)
        assert st["catching_up"] is True and st["clock_skew_ms"] == 2_500
        assert st["delay_ms"] == c.delay("HYPE", rx * MS)["delay_ms"] + 2_500
        assert f"the delay is {st['delay_ms'] / 1000:.1f} s, 5 s average, and falling" in st["reason"], st["reason"]
        assert panels.as_of_note("book", st).endswith(f"{st['delay_ms'] / 1000:.1f} s behind and falling")
        checked = True
        break
    assert checked


# --- A.8 to A.11: the public path -------------------------------------------------------------------------------------

def _hour_ahead_desk(**cfg):
    """Five fast books and a full book with the local clock an hour ahead of the venue's (test_freshness's case)."""
    desk = make_desk(**cfg)
    ms = desk.markets["BTC"]
    ms.on_connect(1)
    hour = 3_600_000
    for k in range(5):
        ms.on_book(book_msg("BTC", T0 + k * 500, FAST, FAST_ASK), k * NS // 2, T0 + k * 500 + 200 + hour)
    ms.on_book(book_msg("BTC", T0 + 2000, FULL, FULL_ASK), 2 * NS, T0 + 2000 + 200 + hour)
    return desk, desk.build_snapshot(int(2.5 * NS), T0 + 2000 + 200 + hour)


def test_public_delayed_values_are_shown_labelled(monkeypatch):
    """A fast book whose source time is an hour old (the local clock an hour ahead): status delayed, values shown and
    labelled (freshness.book_fast.values, market.labelled), the top of book and the ladder present, nothing of it in
    unavailable; under an assumed bound the reason names the other cause. The hour-behind backlog: both fields delayed,
    the flow, card and wallets computed as for fresh data, the watch's price carrying price_status, and hl_market,
    hl_flow and hl_status carrying labelled beside unavailable."""
    _, snap = _hour_ahead_desk()
    m = snap["markets"]["BTC"]
    f = m["freshness"]["book_fast"]
    assert f["status"] == "delayed" and f["values"] == "shown" and f["feed_advancing"] is True
    assert f["field"] == "l2Book fast (5 levels)" and f["reason"].endswith("the feed is advancing but behind")
    assert m["book"]["top"]["best_bid"]["value"] == 100.0 and m["book"]["ladder"]["bids"]
    assert m["freshness"]["book_full"]["status"] == "delayed" and m["freshness"]["book_full"]["values"] == "shown"
    assert not [u for u in m["unavailable"] if u["field"] in (f["field"], m["freshness"]["book_full"]["field"])]
    assert {"field": f["field"], "status": "delayed", "reason": f["reason"]} in m["labelled"]
    assert all(l["field"] != "activeAssetCtx" for l in m["labelled"])
    monkeypatch.setattr(clock, "os_bound", lambda: (0.5, clock.ASSUMED_WSL_BASIS))
    _, snap2 = _hour_ahead_desk(clock_bound_s=None)
    f2 = snap2["markets"]["BTC"]["freshness"]["book_fast"]
    assert f2["status"] == "delayed" and f2["clock_bound_basis"] == clock.ASSUMED_WSL_BASIS
    assert f2["reason"].endswith("the feed is advancing but behind, or this machine's clock is ahead of the venue's by more than its assumed bound")
    assert snap2["markets"]["BTC"]["book"]["top"]["best_bid"]["value"] == 100.0
    # the hour-behind backlog, advancing once a second
    hour = 3_600_000
    desk = make_desk()
    ms = desk.markets["BTC"]
    open_segment(ms, T0 - hour, mono_ns=0)
    base = T0 - hour + 60_000
    for k in range(1, 40):
        ms.on_book(book_msg("BTC", base + k * 1000, FAST, FAST_ASK), k * NS, T0 + k * 1000)
        ms.on_trades([trade("BTC", base + k * 1000, 100.0, 1.0, "B", A, B, k)], k * NS, T0 + k * 1000)
    snap = desk.build_snapshot(39 * NS, T0 + 39_000)
    m = snap["markets"]["BTC"]
    fr = m["freshness"]
    assert fr["book_fast"]["status"] == fr["trades"]["status"] == "delayed"
    assert isinstance(m["flow"]["values"]["volume"]["value"], (int, float))
    assert "trades delayed" not in str(m["deck"]["card"]["regime"].get("reason") or "")
    assert m["wallets"]["1m"]["buyers"] is not None
    w = m["deck"]["watch"]
    assert w["price"] == m["book"]["top"]["mid"]["value"] and w["price_from"] == "book_fast"
    assert w["price_status"] == "delayed" and w["price_status_reason"] == fr["book_fast"]["reason"]
    assert {l["field"] for l in m["labelled"]} == {fr["book_fast"]["field"], fr["trades"]["field"]}
    rt = SnapRT(snap)
    market = json.loads(tools.run_tool("hl_market", {"market": "BTC"}, rt))
    assert market["ok"] and [l["field"] for l in market["labelled"]] == [fr["book_fast"]["field"]]
    assert not [u for u in market["unavailable"] if u["field"] == fr["book_fast"]["field"]]
    assert market["top_of_book"]["best_bid"]["value"] == 100.0
    flow = json.loads(tools.run_tool("hl_flow", {"market": "BTC"}, rt))
    assert flow["ok"] and [l["field"] for l in flow["labelled"]] == [fr["trades"]["field"]] and flow["values"]["volume"]["value"] is not None
    status = json.loads(tools.run_tool("hl_status", {"market": "BTC"}, rt))
    assert status["markets"]["BTC"]["labelled"] == m["labelled"] and status["markets"]["BTC"]["unavailable"] == m["unavailable"]
    watch = json.loads(tools.run_tool("hl_watch", {"market": "BTC"}, rt))
    assert json.dumps(watch).count('"price_status": "delayed"') >= 1


def test_public_clock_relationship_failures_are_shown_labelled(monkeypatch):
    """The three clock-relationship failures read unverified with the values shown: no known bound, a source time
    ahead of local time beyond the bound (the reason names the cause), and a source age within the bound of the limit."""
    monkeypatch.setattr(clock, "os_bound", lambda: (None, "the system clock isn't synchronized (adjtimex)"))
    desk = make_desk(clock_bound_s=None)
    ms = desk.markets["BTC"]
    ms.on_connect(1)
    ms.on_book(book_msg("BTC", T0, FAST, FAST_ASK), 0, T0)
    m = desk.build_snapshot(1, T0 + 200)["markets"]["BTC"]
    f = m["freshness"]["book_fast"]
    assert f["status"] == "unverified" and f["values"] == "shown" and "source recency can't be established" in f["reason"]
    assert m["book"]["top"]["best_bid"]["value"] == 100.0 and m["labelled"][0]["field"] == f["field"]
    desk = make_desk()
    ms = desk.markets["BTC"]
    ms.on_connect(1)
    ms.on_book(book_msg("BTC", T0 + 1100, FAST, FAST_ASK), 0, T0)
    m = desk.build_snapshot(1, T0)["markets"]["BTC"]
    f = m["freshness"]["book_fast"]
    assert f["status"] == "unverified" and f["values"] == "shown" and m["book"]["top"]["best_bid"]["value"] == 100.0
    assert f["reason"] == ("source time is 1.1 s ahead of local time, beyond the clock bound (0.050 s): this machine's "
                           "clock is at least 1.1 s behind the venue's")
    desk = make_desk()
    ms = desk.markets["BTC"]
    ms.on_connect(1)
    ms.on_book(book_msg("BTC", T0, FAST, FAST_ASK), 0, T0)
    m = desk.build_snapshot(1, T0 + 5000)["markets"]["BTC"]
    f = m["freshness"]["book_fast"]
    assert f["status"] == "unverified" and f["values"] == "shown" and "within the clock bound" in f["reason"]
    assert m["book"]["top"]["best_bid"]["value"] == 100.0


def test_no_progress_still_withholds():
    """A stale fast book, a quiet trades feed past its receipt limit, bbo, and every disconnected, stopped or
    warming-up field are withheld (values: withheld), listed in unavailable and never in labelled; ctx stays listed in
    unavailable as 1.3.0 lists it, never in labelled."""
    desk = make_desk()
    ms = desk.markets["BTC"]
    ms.on_connect(1)
    ms.on_book(book_msg("BTC", T0, FAST, FAST_ASK), 5 * NS, T0)
    m = desk.build_snapshot(5 * NS + int(3.001 * NS), T0 + 3_001)["markets"]["BTC"]
    f = m["freshness"]["book_fast"]
    assert f["status"] == "stale" and f["values"] == "withheld" and f["feed_advancing"] is False
    assert m["book"]["top"]["best_bid"]["value"] is None and "stale" in m["book"]["top"]["best_bid"]["reason"]
    assert any(u["field"] == f["field"] for u in m["unavailable"]) and not any(l["field"] == f["field"] for l in m["labelled"])
    assert m["freshness"]["bbo"]["values"] == "withheld" and m["book"]["bbo"]["value"] is None
    desk = make_desk()
    ms = desk.markets["BTC"]
    open_segment(ms, T0)
    ms.on_trades([trade("BTC", T0 + 1000, 100.0, 1.0, "B", A, B, 1)], 0, T0 + 1000)
    m = desk.build_snapshot(int(30.001 * NS), T0 + 31_001)["markets"]["BTC"]
    f = m["freshness"]["trades"]
    assert f["status"] == "unverified" and f["values"] == "withheld" and f["feed_advancing"] is False and "quiet market" in f["reason"]
    assert all(v["value"] is None for v in m["flow"]["values"].values())
    assert any(u["field"] == f["field"] for u in m["unavailable"]) and not any(l["field"] == f["field"] for l in m["labelled"])
    ctx = m["freshness"]["ctx"]
    assert any(u["field"] == ctx["field"] for u in m["unavailable"]) and not any(l["field"] == ctx["field"] for l in m["labelled"])
    desk = make_desk()
    ms = desk.markets["BTC"]
    ms.on_connect(1)
    ms.on_book(book_msg("BTC", T0, FAST, FAST_ASK), 0, T0)
    for link in ("disconnected", "stopped"):
        desk.link = link
        m = desk.build_snapshot(1, T0 + 100)["markets"]["BTC"]
        assert all(v["status"] == link and v["values"] == "withheld" and v["feed_advancing"] is False for v in m["freshness"].values())
        assert m["book"]["top"]["best_bid"]["value"] is None and m["labelled"] == []
    desk = make_desk()
    desk.markets["BTC"].on_connect(1)
    m = desk.build_snapshot(1, T0)["markets"]["BTC"]
    assert all(v["status"] == "warming_up" and v["values"] == "withheld" for k, v in m["freshness"].items() if k != "bbo")
    assert m["labelled"] == [] and len(m["unavailable"]) == len(m["freshness"])


def _sf4_desk(source_age_ms, progress_age_ms=200):
    """A desk whose nSigFigs=4 book (max age 15 s, source max age 20 s) was polled progress_age_ms before the build
    with a source time source_age_ms old at the build, which happens at mono 30 s."""
    desk = make_desk()
    ms = desk.markets["BTC"]
    ms.on_connect(1)
    build_mono, build_wall = 30 * NS, T0 + 30_000
    ms.on_book(book_msg("BTC", build_wall - 200, FULL, FULL_ASK), build_mono - 200 * MS, build_wall - 200)
    ms.on_depth_poll(4, grouped(4, build_wall - source_age_ms)[0], build_mono - progress_age_ms * MS, build_wall - progress_age_ms)
    return desk.build_snapshot(build_mono, build_wall)["markets"]["BTC"]


def test_serving_time_lapse_to_delayed_relabels_and_to_stale_withholds():
    """(a) A grouped book fresh at build (progress 0.2 s, source age 6 s) served 14.5 s later has lapsed to delayed:
    relabelled, its rows kept, listed in labelled and not in unavailable. (b) Served 15.0 s later it has lapsed to
    stale: withheld as today. (c) A grouped book delayed at build (source age 25 s) stays shown and labelled at 14 s and
    is withheld, moved from labelled to unavailable, at 15 s. (The ctx unverified lapse keeps withholding:
    test_context_unverified.)"""
    m = _sf4_desk(source_age_ms=6_000)
    f0 = m["freshness"]["book_sf4"]
    label = "nSigFigs=4"
    assert f0["status"] == "fresh" and f0["values"] == "shown" and abs(f0["progress_age_s"] - 0.2) < 1e-6 and abs(f0["source_age_s"] - 6.0) < 1e-6
    assert m["book"]["ladders"][label]["bids"]
    a = age_market(m, 14.5, SERVED)
    fa = a["freshness"]["book_sf4"]
    assert fa["status"] == "delayed" and fa["values"] == "shown" and fa["reason"].endswith(", " + SERVED)
    entry = a["book"]["ladders"][label]
    assert entry["bids"] == m["book"]["ladders"][label]["bids"] and entry["freshness"]["status"] == "delayed"
    assert {"field": fa["field"], "status": "delayed", "reason": fa["reason"]} in a["labelled"]
    assert not [u for u in a["unavailable"] if u["field"] == fa["field"]]
    b = age_market(m, 15.0, SERVED)
    fb = b["freshness"]["book_sf4"]
    assert fb["status"] == "stale" and fb["values"] == "withheld" and set(b["book"]["ladders"][label]) == {"reason"}
    assert SERVED in b["book"]["ladders"][label]["reason"]
    assert any(u["field"] == fb["field"] and u["status"] == "stale" for u in b["unavailable"]) and not [l for l in b["labelled"] if l["field"] == fb["field"]]
    # (c) delayed at build
    m = _sf4_desk(source_age_ms=25_000)
    f0 = m["freshness"]["book_sf4"]
    assert f0["status"] == "delayed" and f0["values"] == "shown" and m["book"]["ladders"][label]["bids"]
    assert any(l["field"] == f0["field"] for l in m["labelled"]) and not [u for u in m["unavailable"] if u["field"] == f0["field"]]
    c = age_market(m, 14.0, SERVED)
    fc = c["freshness"]["book_sf4"]
    assert fc["status"] == "delayed" and fc["values"] == "shown" and c["book"]["ladders"][label]["bids"]
    assert any(l["field"] == fc["field"] for l in c["labelled"]) and not [u for u in c["unavailable"] if u["field"] == fc["field"]]
    d = age_market(m, 15.0, SERVED)
    fd = d["freshness"]["book_sf4"]
    assert fd["status"] == "stale" and fd["values"] == "withheld" and set(d["book"]["ladders"][label]) == {"reason"}
    assert any(u["field"] == fd["field"] and u["status"] == "stale" for u in d["unavailable"])
    assert not [l for l in d["labelled"] if l["field"] == fd["field"]]


# --- A.12 and A.13: the assumed bounds ---------------------------------------------------------------------------------

def _forget_clock():
    clock._CACHE.update(at=-1e9, value=None, basis=None)


@pytest.mark.parametrize("state,status,maxerror_us,wsl,expected", [
    (0, 0x0040, 500_000, True, (0.5, clock.ASSUMED_WSL_BASIS)),       # STA_UNSYNC on WSL
    (5, 0x0040, 500_000, True, (0.5, clock.ASSUMED_WSL_BASIS)),       # TIME_ERROR on WSL
    (0, 0x0040, 500_000, False, (1.0, clock.ASSUMED_UNSYNC_BASIS)),   # STA_UNSYNC elsewhere
    (0, 0, 123_456, True, (0.123456, "kernel maximum clock error (adjtimex maxerror, NTP-synchronized)")),
])
def test_assumed_bounds_for_wsl_and_unsynchronized_linux(monkeypatch, state, status, maxerror_us, wsl, expected):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(clock, "_is_wsl", lambda: wsl)

    class Libc:
        def adjtimex(self, ref):
            ref._obj.status, ref._obj.maxerror = status, maxerror_us
            return state

    monkeypatch.setattr(clock, "_libc", Libc)
    _forget_clock()
    try:
        assert clock.os_bound() == expected
        assert clock.ClockBound(None).get() == expected
        if expected[0] in (0.5, 1.0):
            assert expected[1].startswith("assumed") and "clock_error_bound_ms" in expected[1]
    finally:
        _forget_clock()


def test_is_wsl_reads_proc_version_once(monkeypatch):
    cases = (("Linux version 5.15.90.1-microsoft-standard-WSL2", True), ("Linux version 4.4.0-19041-Microsoft", True),
             ("Linux version 6.8.0", False), (None, False))

    class _F:
        def __init__(self, text):
            self.text = text

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return self.text

    try:
        for text, want in cases:
            calls = []

            def fake_open(path, *a, _text=text, **k):
                calls.append(path)
                if _text is None:
                    raise OSError("no such file")
                return _F(_text)

            monkeypatch.setattr(clock, "open", fake_open, raising=False)
            clock._WSL["value"] = None
            assert clock._is_wsl() is want and calls == ["/proc/version"], (text, calls)
            assert clock._is_wsl() is want and len(calls) == 1          # cached after the first read
    finally:
        clock._WSL["value"] = None
        monkeypatch.delattr(clock, "open", raising=False)


def test_the_assumed_basis_reaches_the_snapshot_hl_status_and_the_fields(monkeypatch):
    """As the macOS case: on WSL with an unsynchronized clock the fast book is judged under the assumed 500 ms and every
    freshness field, the snapshot's clock_relationship and hl_status carry the basis, so the assumption is stated."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(clock, "_is_wsl", lambda: True)

    class Libc:
        def adjtimex(self, ref):
            ref._obj.status, ref._obj.maxerror = 0x0040, 500_000
            return 0

    monkeypatch.setattr(clock, "_libc", Libc)
    _forget_clock()
    try:
        assert clock.os_bound() == (0.5, clock.ASSUMED_WSL_BASIS)
        desk = make_desk(clock_bound_s=None)
        ms = desk.markets["BTC"]
        ms.on_connect(1)
        ms.on_book(book_msg("BTC", T0, FAST, FAST_ASK), 0, T0)
        snap = desk.build_snapshot(1, T0 + 4_400)
        f = snap["markets"]["BTC"]["freshness"]["book_fast"]
        assert f["status"] == "fresh" and f["clock_bound_s"] == 0.5 and f["clock_bound_basis"] == clock.ASSUMED_WSL_BASIS
        assert snap["clock_relationship"] == {"bound_s": 0.5, "basis": clock.ASSUMED_WSL_BASIS}
        assert tools.hl_status(snap, {})["clock_relationship"] == {"bound_s": 0.5, "basis": clock.ASSUMED_WSL_BASIS}
        late = desk.build_snapshot(2, T0 + 5_600)["markets"]["BTC"]
        f = late["freshness"]["book_fast"]
        assert f["status"] == "delayed" and f["values"] == "shown" and f["reason"].endswith("by more than its assumed bound")
        assert late["book"]["top"]["best_bid"]["value"] == 100.0
    finally:
        _forget_clock()


# --- A.14 -----------------------------------------------------------------------------------------------------------

def test_the_schema_and_docs_say_so():
    s = schema.load()
    assert schema.version() == "1.5.0"
    assert "shown" in s["freshness"]["statuses"]["delayed"] and "shown" in s["freshness"]["statuses"]["unverified"]
    formula = s["metrics"]["node.family_state"]["formula"]
    assert "clock_skew_ms" in formula and "measuring" in formula and "disconnected:" in formula and "UNKNOWN when" not in formula
    assert "UNKNOWN is reserved" in formula
    assert "still withholds a field that lapses to delayed" in s["freshness"]["in_the_tab"]
    assert "lapse to delayed relabels" in s["freshness"]["served_latest"]
    assert "500 ms" in s["freshness"]["clock_relationship"]["local_clock_bound"] and "1000 ms" in s["freshness"]["clock_relationship"]["local_clock_bound"]
    assert any(c.startswith("1.5.0 (decision of Nov 24") and "present delayed data" in c for c in s["changes"])
    texts = {rel: (ROOT / rel).read_text(encoding="utf-8") for rel in ("schema/metrics.v1.json", "README.md", "plugin.yaml", "docs/SNAPSHOT.md")}
    py = {str(p.relative_to(ROOT)): p.read_text(encoding="utf-8") for p in (ROOT / "hl_desk").rglob("*.py")}
    docs = {str(p.relative_to(ROOT)): p.read_text(encoding="utf-8") for p in (ROOT / "docs").glob("*.md")}
    skills = {str(p.relative_to(ROOT)): p.read_text(encoding="utf-8") for p in (ROOT / "skills").rglob("*.md")}
    for rel, text in {**texts, **py, **docs}.items():
        assert "revision 2.2" not in text, rel
    c = client(cfg=PROD)
    c.on_line(hello_from(read_recording(XYZ)[0]), 0, 0)
    assert panels.provenance(c, SP)["protocol"] == "l4-livefeed v2 (document revision 2.3)"
    readme = texts["README.md"]
    for word in ("WSL2", "500 ms", "1000 ms", "hermes plugins enable hyperliquid-desk", "sidebar", "revision 2.3", "c4919342",
                 "1.1.0", "Hermes Desktop", "fcntl", "v0.23.4", "clock is ahead", "labelled"):
        assert word in readme, word
    for rel in ("README.md", "schema/metrics.v1.json", "plugin.yaml", "docs/SNAPSHOT.md"):
        assert "500 ms" in texts[rel], rel
    me = Path(__file__).read_text(encoding="utf-8")
    forbidden = ("/" + "home/", "~/" + "contest", "/" + "srv/", "/" + "mnt/")
    for rel, text in {**texts, **py, **docs, **skills, "tests/test_present_delayed.py": me}.items():
        for bad in forbidden:
            assert bad not in text, (rel, bad)


# --- A.15 -----------------------------------------------------------------------------------------------------------

def test_a_dropped_connection_is_named_on_every_family():
    """After the feed connection drops every valid family's status names it: LIVE with connection "disconnected" and its
    reason unchanged while the delay is still within the limit; STALE with a reason beginning "disconnected: ..." once
    it isn't, the ladder served with "; the feed is disconnected" in its note. Reconnecting removes both."""
    c = client(cfg=PROD)
    _, now = _feed_sp(c, 400)
    assert c.family_status(SP, "book", now, now * MS)["state"] == "LIVE" and "connection" not in c.family_status(SP, "book", now, now * MS)
    c.on_disconnect("relay closed the socket", now)
    t1 = now + 1_000
    for fam in ("book", "triggers", "depth", "bands", "flow"):
        st = c.family_status(SP, fam, t1, t1 * MS)
        assert st["state"] == "LIVE" and st["connection"] == "disconnected" and st["reason"] is None, (fam, st)
    t2 = now + 35_000
    st = c.family_status(SP, "book", t2, t2 * MS)
    assert st["state"] == "STALE" and st["connection"] == "disconnected"
    assert st["reason"].startswith("disconnected: the feed connection is disconnected (relay closed the socket); the node feed's delay is")
    v = panels.market_view(c, SP, OPTS, t2, t2 * MS)
    assert v["ladder"].get("available") is not False and v["ladder"]["bids"] and v["ladder"]["freshness"] == "STALE"
    assert v["ladder"]["as_of_note"].startswith("as of the node's book at ") and v["ladder"]["as_of_note"].endswith("; the feed is disconnected")
    assert v["connection"]["state"] == "disconnected"
    c.on_connect(t2 + 1_000)
    st = c.family_status(SP, "book", t2 + 1_000, (t2 + 1_000) * MS)
    assert "connection" not in st and st["state"] == "STALE" and not st["reason"].startswith("disconnected:")
    assert panels.market_view(c, SP, OPTS, t2 + 1_000, (t2 + 1_000) * MS)["ladder"]["as_of_note"].endswith(" s behind")
