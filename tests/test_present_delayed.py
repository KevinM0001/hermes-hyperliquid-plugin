"""Present delayed data (the owner's rule of Nov 24, release 1.1.0): one test per decision.

Lateness and clock uncertainty are labels on shown data, never a reason to withhold. Node side: a family that just
became valid reads STALE "measuring" until its first timed watermark (then a plain missing watermark), a plateau at
connect never reads LIVE first, clock skew is a label (node_status.live.skew) and a correction counted into the delay
(clock_skew_ms), UNKNOWN is reserved, and a dropped feed connection is named on every family. Public side: delayed and
clock-relationship unverified values stay shown and labelled (freshness.<field>.values, market.labelled), only no
progress withholds, a lapse to delayed at serving time relabels while a lapse to stale withholds, and an unsynchronized
Linux clock gets an assumed, labelled bound (WSL 500 ms, otherwise 1000 ms). The schema and the docs say so.

The follow-up of Nov 25 (sections B): a connected feed that stops sending is said as silent (silent_ms, "feed silent:"),
apart from a node that is behind; an awaited snapshot reads loading on every surface (family, delay block, market view,
every withheld block) under the connection rule, a fault never; the connection is named on INVALID statuses too and a
served LIVE status re-judged past a limit keeps the "disconnected:" prefix; the start sequence's words never go
backwards past one refinement; the paused feed says "resuming" while a node panel is on screen; every delay block but
the replay stub carries its limits; schema 1.6.0.
"""

from __future__ import annotations

import json
import sys
from decimal import Decimal
from pathlib import Path

import pytest

import hl_desk
from hl_desk import clock, schema, tools
from hl_desk.freshness import FieldTracker
from hl_desk.node import panels
from hl_desk.node.client import EXECS_ONLY_REASON, WAITING_REASON
from hl_desk.node.serving import aged_status
from hl_desk.node.transport import IDLE_REASON, RESUMING_REASON
from hl_desk.serving_public import age_market

from helpers import A, B, NS, T0, SnapRT, book_msg, build, make_desk, open_segment, trade
from node_helpers import FIX, OPTS, XYZ, by_market, check_late, client, hello_from, jsonable, read_recording, surfaces  # noqa: F401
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
    assert d["available"] is False and "measuring" not in d and "loading" not in d
    assert abs(d["no_watermark_ms"] - 2_001) <= 1 and d["reason"] == "no timed watermark from this source for 2.0 s since its first family became valid"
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


def test_one_line_after_a_silence_never_clears_a_suspected_skew(surfaces):
    """Skewed lines, 60 s of quiet, then one heartbeat whose offset reads +5 s (a buffered line on a clock still 2.5 s
    behind): the window holds that one sample, so the skew stands (suspected, behind_ms, the family's clock_skew_ms and its
    corrected delay unchanged; the judgement keeps the evidence it rests on, so the status note still says how old it is);
    five well-clocked lines a second apart still don't fill the window, a window of them clears it, as A.5 says."""
    plugin = surfaces([SP])
    c, _, now = _skewed(plugin)
    skew_ms = c.skew["behind_ms"]
    before = dict(c.skew)
    later = now + 60_000
    hb = lambda t, off: c.on_line({"v": 2, "control": "heartbeat", "epoch": c.epoch, "session": c.session, "pub_ms": t - off}, t, t * MS)
    hb(later, 5_000)
    assert c.skew["suspected"] is True and c.skew["bad"] is True and c.skew["behind_ms"] == skew_ms == 2_400
    assert c.skew["last_offset_ms"] == 5_000 and c.skew["samples"] == before["samples"] and c.skew["last_sample_mono_ns"] == before["last_sample_mono_ns"]
    st = c.family_status(SP, "book", later, later * MS)
    assert st["clock_skew_ms"] == skew_ms and st["delay_ms"] == c.delay(SP, later * MS)["delay_ms"] + skew_ms
    for k in range(1, 6):
        hb(later + k * 1_000, 30)
    assert c.skew["suspected"] is True and c.skew["behind_ms"] == skew_ms and c.skew["samples"] == before["samples"]
    for k in range(6, 11):
        hb(later + k * 1_000, 30)
    assert c.skew["suspected"] is False and c.skew["bad"] is False and c.skew["behind_ms"] == 0 and c.skew["samples"] == 11
    st = c.family_status(SP, "book", later + 10_000, (later + 10_000) * MS)
    assert st["clock_skew_ms"] is None
    # a line that shows the skew again is judged at once, whatever the window holds; a skew judged on that single line is
    # provisional, so once it has left the window the next well-clocked line re-judges it (only a judgement that rested on
    # several lines is held)
    c2, _, now2 = _skewed(surfaces([SP]))
    hb2 = lambda t, off: c2.on_line({"v": 2, "control": "heartbeat", "epoch": c2.epoch, "session": c2.session, "pub_ms": t - off}, t, t * MS)
    hb2(now2 + 60_000, -3_100)
    assert c2.skew["suspected"] is True and c2.skew["behind_ms"] == 3_100 and c2.skew["samples"] == 1
    hb2(now2 + 70_500, 30)
    assert c2.skew["suspected"] is False and c2.skew["behind_ms"] == 0 and c2.skew["samples"] == 1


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
    assert f["field"] == "l2Book fast (5 levels)"
    # under a configured bound (the tests' fixed 50 ms) the plugin can't rule out a clock ahead either: the reason says so
    assert f["reason"].endswith("the feed is advancing but behind, or this machine's clock is ahead of the venue's by more than its configured bound")
    assert f["clock_bound_basis"] == "configured clock_error_bound_ms"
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
    # only the kernel's bound (NTP-synchronized) vouches for the clock: the reason then names the feed alone
    monkeypatch.setattr(clock, "os_bound", lambda: (0.05, "kernel maximum clock error (adjtimex maxerror, NTP-synchronized)"))
    f3 = _hour_ahead_desk(clock_bound_s=None)[1]["markets"]["BTC"]["freshness"]["book_fast"]
    assert f3["status"] == "delayed" and f3["reason"].endswith("the feed is advancing but behind")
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
    # served once the fast book's progress has lapsed (its max age passed, the trades' not): the price is withheld and
    # carries no label, in age_market and through hl_watch alike (a review of Nov 25)
    bf, tr_f = fr["book_fast"], fr["trades"]
    age = bf["max_age_s"] - bf["progress_age_s"] + 0.5
    assert tr_f["progress_age_s"] + age < tr_f["max_age_s"]
    aged = age_market(m, age, SERVED)
    assert aged["freshness"]["book_fast"]["status"] == "stale" and aged["freshness"]["trades"]["status"] == "delayed"
    aw = aged["deck"]["watch"]
    assert aw["price"] is None and aw["price_reason"].startswith(f"{bf['field']} stale:")
    assert "price_status" not in aw and "price_status_reason" not in aw
    late_rt = SnapRT(dict(snap, served={"latest": True, "age_s": age}))
    late_watch = json.loads(tools.run_tool("hl_watch", {"market": "BTC"}, late_rt))["markets"]["BTC"]["watch"]
    assert late_watch["price"] is None and "price_status" not in late_watch and "price_status_reason" not in late_watch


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


def test_a_withhold_at_serving_marks_the_block_withheld_and_not_advancing():
    """A field shown at build (delayed) whose progress age passes its max age by the time it is served (31.0 s past a 30 s
    limit) reads stale with values 'withheld' AND feed_advancing false, so the block agrees with the values it comes with
    (a review of Dec 1); the context block says the same once its receipt age passes the max age (its values null); a
    relabel (trades, fresh to delayed) keeps feed_advancing true with values 'shown'; within the limits only the ages move."""
    bf = {"field": "l2Book fast (5 levels)", "status": "delayed", "values": "shown", "feed_advancing": True, "progress_age_s": 29.5,
          "max_age_s": 30.0, "source_age_s": 40.0, "source_max_age_s": 5.0, "clock_bound_s": 0.05, "reason": "d"}
    tr = {"field": "trades", "status": "fresh", "values": "shown", "feed_advancing": True, "progress_age_s": 0.5, "max_age_s": 60.0,
          "source_age_s": 64.5, "source_max_age_s": 65.0, "clock_bound_s": 0.05}
    ctx = {"field": "activeAssetCtx", "status": "unverified", "values": "shown", "feed_advancing": True, "progress_age_s": 19.5, "max_age_s": 20.0}
    m = {"market": "BTC", "freshness": {"book_fast": bf, "trades": tr, "ctx": ctx},
         "book": {"top": {"best_bid": {"value": 100.0, "unit": "USD"}, "book_time_ms": 1}},
         "context": {"mark": {"value": 1.0, "unit": "USD", "status": "unverified", "received_age_s": 19.5}},
         "labelled": [{"field": bf["field"], "status": "delayed", "reason": "d"}],
         "unavailable": [{"field": "activeAssetCtx", "status": "unverified", "reason": "x"}]}
    flags = lambda fr: {k: (v["status"], v["values"], v["feed_advancing"]) for k, v in fr.items()}      # noqa: E731
    same = age_market(m, 0.4, SERVED)
    assert flags(same["freshness"]) == {"book_fast": ("delayed", "shown", True), "trades": ("fresh", "shown", True), "ctx": ("unverified", "shown", True)}
    assert same["freshness"]["book_fast"]["progress_age_s"] == 29.9 and same["context"]["mark"]["value"] == 1.0
    out = age_market(m, 1.5, SERVED)
    fr = out["freshness"]
    assert flags(fr) == {"book_fast": ("stale", "withheld", False), "trades": ("delayed", "shown", True), "ctx": ("unverified", "withheld", False)}
    assert fr["book_fast"]["progress_age_s"] == 31.0 and fr["book_fast"]["max_age_s"] == 30.0
    assert fr["book_fast"]["reason"] == "no progress for 31.0 s (max 30 s), " + SERVED
    assert fr["ctx"]["progress_age_s"] == 21.0 and fr["ctx"]["reason"].endswith("(no progress for 21.0 s, max age 20 s), " + SERVED)
    assert out["book"]["top"]["best_bid"]["value"] is None and out["context"]["mark"]["value"] is None
    assert [l["field"] for l in out["labelled"]] == ["trades"]
    assert sorted(u["field"] for u in out["unavailable"]) == sorted([bf["field"], "activeAssetCtx"])
    assert all(u["status"] == fr[k]["status"] for k in ("book_fast", "ctx") for u in out["unavailable"] if u["field"] == fr[k]["field"])


def test_an_all_null_context_is_withheld_at_serving_as_a_context_with_numbers_is():
    """A context of nulls (the build after on_ctx({"ctx": {}}), a re-check of Dec 2): the build's ctx block says values
    'shown' (a changed context arrived within the max age) beside null values with their own reasons. Served within the max
    age, the block's reason and its unavailable entry restate the receipt age and the nulls keep their reasons; past it the
    block reads values 'withheld', feed_advancing false, the nulls carry the lapse reason and the entry is replaced, exactly
    as a context with numbers is withheld. The tab applies the same rule on screen (test_tab_screen_lag, the 31 s case)."""
    desk = make_desk(markets=("BTC",))
    ms = desk.markets["BTC"]
    ms.on_connect(1)
    ms.on_ctx({"coin": "BTC", "ctx": {}}, 0, T0)
    m = build(desk, int(0.4 * NS))["markets"]["BTC"]
    f0 = m["freshness"]["ctx"]
    assert (f0["status"], f0["values"], f0["feed_advancing"], f0["progress_age_s"], f0["max_age_s"]) == ("unverified", "shown", True, 0.4, 20.0)
    assert m["context"]["mark"] == {"value": None, "unit": "USD", "reason": "unavailable"} and m["context"]["mid"]["reason"] == "midPx absent"
    assert [u for u in m["unavailable"] if u["field"] == "activeAssetCtx"] == [{"field": "activeAssetCtx", "status": "unverified", "reason": f0["reason"]}]
    same = age_market(m, 5.0, SERVED)
    f = same["freshness"]["ctx"]
    assert (f["status"], f["values"], f["feed_advancing"], f["progress_age_s"]) == ("unverified", "shown", True, 5.4)
    assert f["reason"] == "activeAssetCtx carries no source timestamp, so its source age is unknown (a changed value was received 5.4 s ago)"
    assert [u for u in same["unavailable"] if u["field"] == "activeAssetCtx"] == [{"field": "activeAssetCtx", "status": "unverified", "reason": f["reason"]}]
    assert same["context"]["mark"] == {"value": None, "unit": "USD", "reason": "unavailable"} and same["context"]["mid"]["reason"] == "midPx absent"
    out = age_market(m, 31.0, SERVED)
    f = out["freshness"]["ctx"]
    assert (f["status"], f["values"], f["feed_advancing"], f["progress_age_s"]) == ("unverified", "withheld", False, 31.4)
    assert f["reason"] == "no changed context for longer than the max age (no source time; cadence undocumented) (no progress for 31.4 s, max age 20 s), " + SERVED
    assert [u for u in out["unavailable"] if u["field"] == "activeAssetCtx"] == [{"field": "activeAssetCtx", "status": "unverified", "reason": f["reason"]}]
    assert out["context"]["mark"] == {"value": None, "unit": "USD", "reason": "activeAssetCtx unverified: " + f["reason"]}
    assert all(v["value"] is None and v["reason"] == out["context"]["mark"]["reason"] for k, v in out["context"].items() if k != "units_note")
    assert not any(l["field"] == "activeAssetCtx" for l in out["labelled"]) and out["chart"]["price_lines"] == []


class _Bound:
    def __init__(self, s):
        self.s = s

    def get(self):
        return (self.s, "configured clock_error_bound_ms")


@pytest.mark.parametrize("age_s", [4.4, 4.6, 5.0, 5.4, 5.6, 7.0])
def test_a_serving_time_lapse_on_the_source_time_is_labelled_as_the_build_labels_it(age_s):
    """The serving gate's label for a source age around the limit (35 s, clock bound 0.5 s) is the one FieldTracker.evaluate
    gives at the same instant (a review of Dec 1): fresh while the age plus the bound is within the limit, 'unverified' with
    the clock reason while the age is within the bound of the limit, 'delayed' past it by more than the bound; values shown
    and the feed advancing under every one of them, never 'delayed' for an age the build calls unverified."""
    tr = FieldTracker("trades", "source_time_progress", 60.0, "stale", "a trade with a later time", source_max_age_s=35.0)
    tr.on_progress(0, source_ms=0)
    f0 = tr.evaluate(int(0.5 * NS), "connected", now_wall_ms=30_000, clock=_Bound(0.5))
    assert f0["status"] == "fresh" and f0["values"] == "shown"
    m = {"market": "BTC", "freshness": {"trades": f0}, "flow": {"values": {"volume": {"value": 1.0, "unit": "USD"}}}}
    aged = age_market(m, age_s, SERVED)
    f = aged["freshness"]["trades"]
    now = tr.evaluate(int((0.5 + age_s) * NS), "connected", now_wall_ms=int(round((30 + age_s) * 1000)), clock=_Bound(0.5))
    assert f["status"] == now["status"], (age_s, f["reason"], now["reason"])
    assert f["values"] == now["values"] == "shown" and f["feed_advancing"] is True and now["feed_advancing"] is True
    assert aged["flow"]["values"]["volume"]["value"] == 1.0
    est = f"{30 + age_s:.1f}"
    if now["status"] == "unverified":
        assert f["reason"] == f"source age {est} s is within the clock bound (0.500 s) of its 35.0 s limit, " + SERVED
        assert now["reason"].startswith(f"source age {est} s is within the clock bound (0.500 s) of its 35")
        assert [l["field"] for l in aged["labelled"]] == ["trades"]
    elif now["status"] == "delayed":
        assert f["reason"] == f"source time {est} s old (max 35 s with a 0.5 s clock bound), " + SERVED
        assert now["reason"].startswith(f"source time is {est} s old (limit 35")
        assert [l["field"] for l in aged["labelled"]] == ["trades"]
    else:
        assert now["status"] == "fresh" and "labelled" not in aged and f["reason"] is None


# --- A.12 and A.13: the assumed bounds ---------------------------------------------------------------------------------

def _forget_clock():
    clock._CACHE.update(at=-1e9, value=None, basis=None)


@pytest.mark.parametrize("state,status,maxerror_us,wsl,expected", [
    (0, 0x0040, 500_000, True, (0.5, clock.ASSUMED_WSL_BASIS)),       # STA_UNSYNC on WSL
    (5, 0x0040, 500_000, True, (0.5, clock.ASSUMED_WSL_BASIS)),       # TIME_ERROR on WSL
    (0, 0x0040, 500_000, False, (1.0, clock.ASSUMED_UNSYNC_BASIS)),   # STA_UNSYNC elsewhere
    (0, 0, 123_456, True, (0.123456, "kernel maximum clock error (adjtimex maxerror, NTP-synchronized)")),
    (-1, 0, 123_456, False, (None, "the clock error bound couldn't be read: adjtimex failed (errno ")),   # a failed call assumes nothing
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
        if expected[0] is None:
            got = clock.os_bound()
            assert got[0] is None and got[1].startswith(expected[1]) and "assumed" not in got[1], got
            assert clock.ClockBound(None).get() == got
            return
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
    assert schema.version() == "1.6.0"
    assert "shown" in s["freshness"]["statuses"]["delayed"] and "shown" in s["freshness"]["statuses"]["unverified"]
    formula = s["metrics"]["node.family_state"]["formula"]
    assert "clock_skew_ms" in formula and "measuring" in formula and "disconnected:" in formula and "UNKNOWN when" not in formula
    assert "UNKNOWN is reserved" in formula
    for word in ("under 5 s old", "held 10 s", "catching_up_hold_ms", "feed silent:", "loading", "never beside catching_up"):
        assert word in formula, word
    assert "older than 3 s" not in formula and "under 2 s old" not in formula
    assert "loading marks an INVALID family" in s["metrics"]["node.family_state"]["completeness_rule"]
    tab = s["freshness"]["in_the_tab"]
    for word in ("no new snapshot for N s", "relabelled (listed in labelled)", "screen_lag_ms", "nothing is greyed",
                 "Start/Stop buttons at the top of the page"):
        assert word in tab, word
    assert "still withholds a field that lapses to delayed" not in tab and "with its node values withheld" not in tab
    assert "lapse to delayed relabels" in s["freshness"]["served_latest"]
    assert "500 ms" in s["freshness"]["clock_relationship"]["local_clock_bound"] and "1000 ms" in s["freshness"]["clock_relationship"]["local_clock_bound"]
    assert any(c.startswith("1.5.0 (decision of Nov 24") and "present delayed data" in c for c in s["changes"])
    new = [c for c in s["changes"] if c.startswith("1.6.0 (decision of Nov 25")]
    assert len(new) == 1 and all(w in new[0] for w in ("catching_up_hold_ms", "silent_ms", "loading", "no new snapshot for N s"))
    texts = {rel: (ROOT / rel).read_text(encoding="utf-8") for rel in ("schema/metrics.v1.json", "README.md", "docs/REFERENCE.md", "plugin.yaml", "docs/SNAPSHOT.md")}
    py = {str(p.relative_to(ROOT)): p.read_text(encoding="utf-8") for p in (ROOT / "hl_desk").rglob("*.py")}
    docs = {str(p.relative_to(ROOT)): p.read_text(encoding="utf-8") for p in (ROOT / "docs").glob("*.md")}
    skills = {str(p.relative_to(ROOT)): p.read_text(encoding="utf-8") for p in (ROOT / "skills").rglob("*.md")}
    for rel, text in {**texts, **py, **docs}.items():
        assert "revision 2.2" not in text, rel
    c = client(cfg=PROD)
    c.on_line(hello_from(read_recording(XYZ)[0]), 0, 0)
    assert panels.provenance(c, SP)["protocol"] == "l4-livefeed v2 (document revision 2.3)"
    readme = texts["README.md"]
    reference = texts["docs/REFERENCE.md"]      # the long form (the README split of Dec 2): a sentence that left the README is read here
    for word in ("WSL2", "500 ms", "1000 ms", "hermes plugins enable hyperliquid-desk", "sidebar", "1.1.0", "Hermes Desktop", "fcntl",
                 "v0.23.4", "labelled", "(v1.6.0)"):
        assert word in readme, word
    for word in ("WSL2", "500 ms", "1000 ms", "hermes plugins enable hyperliquid-desk", "sidebar", "revision 2.3", "c4919342",
                 "1.1.0", "Hermes Desktop", "fcntl", "v0.23.4", "clock is ahead", "labelled", "(v1.6.0)"):
        assert word in reference, word
    assert "(v1.5.0)" not in readme and "(v1.5.0)" not in reference
    chips = next(l for l in reference.splitlines() if l.startswith("  - Each family's chip says"))
    for word in ('"feed silent 35 s"', '"catching up, 40 s behind"', '"loading"', "or a view the relay doesn't send in full here"):
        assert word in chips, word
    assert "CATCHING UP (" not in readme and "CATCHING UP (" not in reference
    screen = next(l for l in reference.splitlines() if "The screen has a 30 s allowance" in l)
    for word in ('"no new snapshot for N s"', 'relabelled "delayed"', "Start/Stop buttons at the top of the page"):
        assert word in screen, word
    assert "check the plugin's Start/Stop on the Desk" not in readme and "check the plugin's Start/Stop on the Desk" not in reference
    # the review of Nov 25: the tab re-judges every shown field, the install comment matches Hermes's consent step
    for text in (readme, reference):
        assert "is withheld on screen while the tools relabel it" not in text and "re-judges fields that were fresh when the snapshot was built" not in text
    assert "re-judges a held snapshot as the tools do at serving" in reference and "values that lapse to stale turn unavailable in place" in reference
    assert "Besides that, the two files it reads outside its data" in readme and "Besides that, the two files it reads outside its data" in reference
    # the install sentences (a review of Dec 1): `hermes plugins enable` admits a plugin's Python dependency through
    # Hermes's package manager with no prompt (the y/N consent gate is `hermes plugins install`'s, and an update's that
    # declares new dependencies); the Quickstart and the install block say the same thing, and neither says Hermes asks
    assert readme.count("through Hermes's package manager, with no prompt") == 2
    assert "enabling it installs its single dependency (`websockets`) through Hermes's package manager, with no prompt." in readme
    assert "# installs its one dependency (websockets>=13.0,<16) through Hermes's package manager, with no prompt" in readme
    for text in (readme, reference):
        assert "asks once" not in text and "--yes-deps" not in text and "answer yes" not in text
    # the 1.0.0 sentences corrected (a review of Dec 1): the tab's allowance is 30 s, a grouped ladder is withheld only when
    # its book has stopped progressing, the serving relabel takes the build's label (delayed or unverified)
    for text in (readme, reference):
        assert "the delay bar says when the snapshot is past 5 s" not in text and "five seconds" not in text and "as for node results" not in text
        assert "whose book isn't fresh is withheld whole" not in text
    assert "once the snapshot has been on screen past the tab's 30 s allowance (below), values that lapse to stale turn unavailable in place" in reference
    lad = s["metrics"]["book.grouped_ladder"]["completeness_rule"]
    assert "a book that isn't fresh at build time" not in lad
    assert "whose book has stopped progressing (stale" in lad and "keeps its rows and carries the book's status beside them" in lad
    assert ("a grouped ladder whose book has stopped progressing (stale) is withheld whole, with the reason, while one whose book is delayed "
            "or clock-unverified keeps its rows and carries the book's status beside them (`freshness`)") in reference
    assert "relabelled, \"delayed\" past the limit by more than the clock bound, \"unverified\" within the bound of it" in reference
    assert "is relabelled \"delayed\" or \"unverified\" (listed in `labelled`, values kept)" in reference
    assert "(its block reads `values: withheld`, `feed_advancing: false`)" in reference
    # the schema's unverified text no longer says the context is the only family served; the serving rule is the build's
    unv = s["freshness"]["statuses"]["unverified"]
    assert "the one family" not in unv and "the only family" not in unv
    assert "Context values, never fresh, are served marked with the receipt age" in unv and "Every other field's values are shown (values: shown)" in unv
    assert "relabelled unverified by the same rule" in unv
    sl = s["freshness"]["served_latest"]
    assert "source_age + age - clock bound > source_max_age reads delayed" in sl and "(within the bound of the limit) reads unverified" in sl
    assert "and so does a lapse to unverified" in sl and "marks the block values 'withheld', feed_advancing false" in sl
    assert "one within the bound of the limit reads unverified, either relabelled (listed in labelled)" in tab
    assert "its block marked values 'withheld' and feed_advancing false (the context block too)" in tab
    dec1 = [c for c in s["changes"] if c.startswith("1.6.0 also (a review of Dec 1")]
    assert len(dec1) == 1 and all(w in dec1[0] for w in ("'unverified'", "feed_advancing false", "move rule row", "grouped ladders"))
    assert "shown as DELAYED" not in formula and "shown as 'delayed' with the figure" in formula
    for word in ("last_watermark_age_ms", "current_ms", "covered_ms", "no_watermark_ms", "ahead_note", "last_sample_age_ms",
                 "re-ages a LIVE block only", "never made while the connection isn't up", "refilled with well-clocked lines"):
        assert word in formula, word
    assert "last_watermark_age_ms" in new[0]
    also = [c for c in s["changes"] if c.startswith("1.6.0 also (a review of Nov 25")]
    assert len(also) == 1 and "price_status" in also[0] and "no_watermark_ms" in also[0]
    assert "feed_advancing" in s["freshness"]["block"] and "'withheld'" in s["freshness"]["block"]
    assert "a field shown delayed or unverified at build is withheld once its progress age passes its max age, as served_latest does" in tab
    assert "the connection block, node_status.live.connection, as well" in tab and "every status whose values it shows is re-judged" in tab
    assert "every valid family's status" in next(c for c in s["changes"] if c.startswith("1.5.0 (decision of Nov 24"))
    skill = skills["skills/hyperliquid-commentary/SKILL.md"]
    assert "a late family without `connection` is behind, never disconnected" in skill and "means the feed is down" not in skill
    assert "shown as DELAYED" not in skill and 'shown as "delayed" with the figure' in skill
    snap_doc = texts["docs/SNAPSHOT.md"]
    assert "shown as DELAYED" not in snap_doc and "(INVALID or UNKNOWN)" not in snap_doc
    for word in ("refused?", "no_watermark_ms?", "silent_ms?", "triggers loading: no snapshot yet", "a BEHIND or STALE block is served as judged",
                 "since its first family became valid", "the tab shows the status as a dot beside the price", "never claimed while the connection isn't up"):
        assert word in snap_doc, word
    for word in ("catching_up_hold_ms", "silent_ms", "last_line_age_ms", "screen_lag_ms", "book loading:"):
        assert word in snap_doc, word
    assert "re-judges it only after 30 s on screen (the screen allowance, Nov 10); tools re-judge" not in snap_doc
    assert "no node panel on screen for 60 s" not in snap_doc
    # late node panels are served labelled, at build and at serving alike (a review of Dec 1): the 1.0.0 sentences that
    # withheld the stops and the flow map on a lapse are gone, and the lapse rule names the build's labels
    for gone in ("When the book lapses by serving time", "when the triggers lapse, the whole `stops` is withheld",
                 "when it has lapsed by the time a latest snapshot is served", "while the flow family isn't LIVE or REPLAY"):
        assert gone not in snap_doc, gone
    assert "A book, bands or trigger family that is BEHIND or STALE, at build or by the time a latest snapshot is served, keeps all of this" in snap_doc
    assert "while the triggers are INVALID the whole `stops` is `{available: false, reason}`" in snap_doc
    assert "a BEHIND or STALE flow family keeps the map, at build and when a latest snapshot is served alike" in snap_doc
    assert "`delayed` (source time past its limit by more than the clock bound) or `unverified` (within the bound of the limit)" in snap_doc
    assert "its block `values: withheld`, `feed_advancing: false`" in snap_doc
    assert "silent_ms" in skills["skills/hyperliquid-commentary/SKILL.md"]
    for rel in ("README.md", "docs/REFERENCE.md", "schema/metrics.v1.json", "plugin.yaml", "docs/SNAPSHOT.md"):
        assert "500 ms" in texts[rel], rel
    me = Path(__file__).read_text(encoding="utf-8")
    forbidden = ("/" + "home/", "~/" + "contest", "/" + "srv/", "/" + "mnt/")
    for rel, text in {**texts, **py, **docs, **skills, "tests/test_present_delayed.py": me}.items():
        for bad in forbidden:
            assert bad not in text, (rel, bad)
        assert "or this machine " + "was asleep" not in text, rel                 # no sleep clause: the clocks can't see one
    # the Codex re-check of 1.1.0 (Dec 2): no doc or schema sentence withholds a delayed or non-fresh value any more; each
    # says the implemented rule: shown under a delayed or clock-unverified label, withheld only while the values are withheld
    # (stale, a quiet feed, warming up, disconnected, stopped); the tab's lapse rule names both labels; a late node family keeps its blocks
    schema_text = texts["schema/metrics.v1.json"]
    for rel, text in (("README.md", readme), ("docs/REFERENCE.md", reference), ("docs/SNAPSHOT.md", snap_doc), ("schema/metrics.v1.json", schema_text), ("plugin.yaml", texts["plugin.yaml"]),
                      ("docs/ENDPOINTS.md", docs["docs/ENDPOINTS.md"]), ("skills/hyperliquid-commentary/SKILL.md", skill)):
        for gone in ("isn't fresh at build time", "while the trades feed isn't fresh", "when those aren't fresh", "while trades aren't fresh",
                     "when trades aren't fresh", "trades not fresh", "trades freshness isn't fresh", "l2Book isn't fresh", "book isn't fresh",
                     "withheld when it isn't fresh", "lapses by serving time", "has lapsed by then", "gates on that field is withheld",
                     "relabelled delayed (market.labelled)", "withheld again when the book lapses"):
            assert gone not in text, (rel, gone)
    assert ("A grouped ladder whose book has stopped progressing (stale, at build time or by the time it is served or shown) is withheld whole, with the reason: "
            "`{reason}` in place of the ladder, never a stale grouped ladder; one whose book is delayed or clock-unverified keeps its rows and carries the book's "
            "status beside them (`freshness`).") in snap_doc
    assert ("relabelled, `delayed` past the limit by more than the clock bound, `unverified` within the bound of it (market.labelled, values kept), and only a lapse "
            "to stale withholds (a field shown delayed or unverified at build is withheld once its progress age passes its max age") in snap_doc
    assert snap_doc.count("while the trades values are withheld (stale, a quiet feed, warming up, disconnected, stopped") == 3     # flow.cvd, deck.move, deck.watch
    assert "under a delayed or clock-unverified trades status they are shown, that status their label (the tab prints it beside the measurement)" in snap_doc
    assert reference.count("withheld with the reason only while the trades values are withheld (stale, a quiet feed, warming up, disconnected, stopped)") == 2
    assert "while those fields' values are withheld (stale, a quiet feed, warming up, disconnected, stopped), at build time and while a snapshot is served or on screen" in reference
    assert 'relabelled "delayed" or "unverified" (past the limit by more than the clock bound, or within the bound of it), and only a field with no progress' in reference
    assert "every value the build gates on a field that has lapsed to stale is withheld as the build withholds it (" in sl
    met = s["metrics"]
    for key, phrase in (("book.best_bid", "null with the reason while the fast book's values are withheld (stale, warming up, disconnected, stopped), shown under a delayed or clock-unverified status"),
                        ("book.best_ask", "null with the reason while the fast book's values are withheld (stale, warming up, disconnected, stopped), shown under a delayed or clock-unverified status"),
                        ("book.largest_level", "withheld with the ladder while the 20-level book's values are withheld (stale, warming up, disconnected, stopped), kept under a delayed or clock-unverified status"),
                        ("flow.cvd_bucket", "any bucket while the trades values are withheld (stale, a quiet feed, warming up, disconnected, stopped), has null"),
                        ("flow.large_print", "while the trades values are withheld (stale, a quiet feed, warming up, disconnected, stopped; the prints themselves are listed as timed trades)"),
                        ("deck.watch", "while the trades values are withheld (stale, a quiet feed, warming up, disconnected, stopped) at build time, and at the served or shown age when trades lapse to stale"),
                        ("deck.watch", "withheld while its values are withheld or when it lapses to stale (under a delayed or clock-unverified status the price stays, with price_status)"),
                        ("deck.path", "when the window is incomplete or the trades values are withheld (stale, a quiet feed, warming up, disconnected, stopped; the card's regime reason covers it)"),
                        ("deck.dominated_by", "(absent when the window is incomplete or the trades values are withheld: stale, a quiet feed, warming up, disconnected, stopped)"),
                        ("node.stop_walk_ratio", "a book BEHIND or STALE by the time a latest snapshot is served keeps it: late node data is labelled, never withheld"),
                        ("node.stop_clusters", "without a valid book (a book BEHIND or STALE by the time a latest snapshot is served keeps them)"),
                        ("node.stop_census", "(one BEHIND or STALE by the time a latest snapshot is served keeps them; only a view no longer usable by then withholds them)")):
        assert phrase in met[key]["completeness_rule"], (key, phrase)
    assert "(the trades values withheld: stale, a quiet feed, warming up, disconnected, stopped), it is null with that reason, never 0" in met["flow.cvd_bucket"]["slice"]
    assert "a flow family BEHIND or STALE by then keeps the map, its freshness the aged status (aged_by_ms) and its as_of_note re-stated at the served delay" in met["node.flow_map"]["served_latest"]
    assert ("withheld with the reason while the trades values are withheld (stale, a quiet feed, warming up, disconnected, stopped), at build time, when a latest snapshot "
            "is served (serving_public) and on screen (the tab reads the aged trades block), and shown under a delayed or clock-unverified trades status, that status "
            "their label") in s["alerts"]["move"]["completeness_rule"]
    # the tool's own glossary names the new fields
    rt = SnapRT({"snapshot_id": "hd-x-1", "built_at": "2026-11-25T00:00:00Z", "built_at_ms": 0, "mode": "LIVE",
                 "served": {"latest": True, "age_s": 0.0}, "markets": {"BTC": {"market": "BTC", "node": None}}})
    status = json.loads(tools.run_tool("node_status", {}, rt))
    assert status["ok"] and {"silent_ms", "loading", "catching_up_hold_ms", "connection", "catching_up"} <= set(status["states"])
    assert "feed silent:" in status["states"]["silent_ms"] and "not a fault" in status["states"]["loading"]
    assert "INVALID included" in status["states"]["connection"] and "catching_up_hold_ms" in status["states"]["catching_up"]


# --- A.15 -----------------------------------------------------------------------------------------------------------

def test_a_dropped_connection_is_named_on_every_family():
    """After the feed connection drops every family's status names it, INVALID ones included: LIVE with connection
    "disconnected" and its reason unchanged while the delay is still within the limit; STALE with a reason beginning
    "disconnected: ..." once it isn't, the ladder served with "; the feed is disconnected" in its note; an INVALID status
    with the connection and its own reason, never the prefix. "never connected" (a client whose transport hasn't
    reported, as here before on_connect) isn't labelled: every transport reports connected before a line can flow.
    Reconnecting removes it everywhere. A LIVE status served with the connection and re-judged past a limit at serving
    time gets the prefix back, so its note says the feed is disconnected too."""
    c = client(cfg=PROD)
    assert c.connection["state"] == "never connected"
    _, now = _feed_sp(c, 400)
    live_st = c.family_status(SP, "book", now, now * MS)
    assert live_st["state"] == "LIVE" and "connection" not in live_st
    for st in (c.family_status(SP, "owner_pos", now, now * MS), c.family_status("ZZZ", "book", now, now * MS)):
        assert st["state"] == "INVALID" and "connection" not in st and st["loading"] is True, st
    c.on_disconnect("relay closed the socket", now)
    t1 = now + 1_000
    for fam in ("book", "triggers", "depth", "bands", "flow"):
        st = c.family_status(SP, fam, t1, t1 * MS)
        assert st["state"] == "LIVE" and st["connection"] == "disconnected" and st["reason"] is None, (fam, st)
    absent = c.family_status("ZZZ", "book", t1, t1 * MS)
    assert absent == {"state": "INVALID", "reason": "no data for this market from this source yet", "loading": True,
                      "connection": "disconnected"}
    opos = c.family_status(SP, "owner_pos", t1, t1 * MS)
    assert opos["state"] == "INVALID" and opos["connection"] == "disconnected" and opos["loading"] is True
    assert opos["reason"] == "no owner position stream yet"                 # never the "disconnected:" prefix on INVALID
    t2 = now + 35_000
    st = c.family_status(SP, "book", t2, t2 * MS)
    assert st["state"] == "STALE" and st["connection"] == "disconnected" and "silent_ms" not in st
    assert st["reason"].startswith("disconnected: the feed connection is disconnected (relay closed the socket); the node feed's delay is")
    v = panels.market_view(c, SP, OPTS, t2, t2 * MS)
    assert v["ladder"].get("available") is not False and v["ladder"]["bids"] and v["ladder"]["freshness"] == "STALE"
    assert v["ladder"]["as_of_note"].startswith("as of the node's book at ") and v["ladder"]["as_of_note"].endswith("; the feed is disconnected")
    assert v["connection"]["state"] == "disconnected"
    c.on_connect(t2 + 1_000)
    st = c.family_status(SP, "book", t2 + 1_000, (t2 + 1_000) * MS)
    assert "connection" not in st and st["state"] == "STALE" and not st["reason"].startswith("disconnected:")
    # connected again with nothing arriving for 36 s: the connection's words give way to the feed's silence
    assert st["reason"].startswith("feed silent:") and abs(st["silent_ms"] - 36_000) <= 100
    note = panels.market_view(c, SP, OPTS, t2 + 1_000, (t2 + 1_000) * MS)["ladder"]["as_of_note"]
    assert " s behind; the feed has been silent for 36.0 s" in note and "disconnected" not in note, note
    assert "connection" not in c.family_status("ZZZ", "book", t2 + 1_000, (t2 + 1_000) * MS)
    # the served copy (review point i): a LIVE status carrying the connection, re-judged past the stale limit
    served = aged_status(dict(live_st, connection="disconnected"), 35_000)
    assert served["state"] == "STALE" and served["connection"] == "disconnected"
    assert served["reason"].startswith("disconnected: the feed connection is disconnected; the node feed's delay is")
    assert served["reason"].endswith(", by the time this was served")
    assert panels.as_of_note("book", served).endswith("; the feed is disconnected")
    plain = aged_status(live_st, 35_000)
    assert plain["state"] == "STALE" and not plain["reason"].startswith("disconnected:") and plain["reason"].endswith(", by the time this was served")


# --- A.16 -----------------------------------------------------------------------------------------------------------

def test_every_served_node_key_is_documented():
    """Every key of a real market view's delay and connection blocks and of its family statuses (the first frame, a
    healthy feed, a silent one, a disconnected one) is named in the schema's node.family_state text or in
    docs/SNAPSHOT.md, so no served field goes undocumented; the fields a review found missing are in the schema itself."""
    s = schema.load()
    fam_text = s["metrics"]["node.family_state"]["formula"] + s["metrics"]["node.family_state"]["completeness_rule"]
    doc = (ROOT / "docs" / "SNAPSHOT.md").read_text(encoding="utf-8")
    c1, _, start = _fresh()
    views = [panels.market_view(c1, SP, OPTS, start + 1, (start + 1) * MS)]
    c2 = client(cfg=PROD)
    c2.on_connect(0)
    _, now = _feed_sp(c2, 400)
    views.append(panels.market_view(c2, SP, OPTS, now, now * MS))
    views.append(panels.market_view(c2, SP, OPTS, now + 35_000, (now + 35_000) * MS))          # a silent feed
    c2.on_disconnect("relay closed the socket", now + 36_000)
    views.append(panels.market_view(c2, SP, OPTS, now + 37_000, (now + 37_000) * MS))          # a dropped connection
    keys = set()
    for v in views:
        keys |= set(v["delay"]) | set(v["connection"])
        for st in v["families"].values():
            keys |= set(st)
    undocumented = sorted(k for k in keys if k not in fam_text and k not in doc)
    assert not undocumented, undocumented
    for k in ("last_watermark_age_ms", "current_ms", "covered_ms", "silent_ms", "connection", "loading"):
        assert k in keys and k in fam_text, k
    assert "last_line_age_ms" in keys and "last_line_age_ms" in doc                 # the connection block's field, in the snapshot contract


# --- B.1: a silent feed -----------------------------------------------------------------------------------------------------------

def test_a_silent_feed_is_said_as_silent_not_as_a_node_behind():
    """The recorded SP500 feed at 400 ms, then nothing (the connection stays connected): LIVE without silent_ms at 9, 10.5
    and 12 s (the 5 s average is 9.9 s at 12 s; a LIVE family never carries silent_ms), BEHIND with silent_ms at 13 s and
    a reason beginning "feed silent:", STALE at 35 s; the delay block says the same; the ladder's note ends with the
    silence; a heartbeat changes the clause to lines still arriving and sets the connection block's last_line_age_ms;
    the relay's waiting sentence names the publisher; a drop takes the connection's words instead. The claim and the
    silence never coexist (the hold ends at the threshold), and the threshold scales with the watermark interval."""
    c = client(cfg=PROD)
    c.on_connect(0)
    _, now = _feed_sp(c, 400)
    mf = c.markets[SP]
    assert mf.wm_hist[-1][0] == now * MS                                 # the recording ends on a watermark
    assert c._silence_threshold_ms() == 10_000
    for dt in (9_000, 10_500, 12_000):
        st = c.family_status(SP, "book", now + dt, (now + dt) * MS)
        assert st["state"] == "LIVE" and "silent_ms" not in st and st["reason"] is None, (dt, st)
    t = now + 13_000
    st = c.family_status(SP, "book", t, t * MS)
    assert st["state"] == "BEHIND" and abs(st["silent_ms"] - 13_000) <= 100 and st["catching_up"] is False
    assert st["reason"].startswith("feed silent: no watermark from the node feed for 13.") and "while the connection is up (" in st["reason"]
    assert "no line of any kind has arrived either, the last one 13.0 s ago" in st["reason"]
    assert f"the node feed's delay is {st['delay_ms'] / 1000:.1f} s (5 s average; delayed above 10 s)" in st["reason"]
    assert st["reason"].endswith("the feed's producer or its relay may have stopped sending; it recovers by itself when lines resume")
    assert "catching_up_hold_ms" not in st and "connection" not in st
    t = now + 35_000
    st = c.family_status(SP, "book", t, t * MS)
    assert st["state"] == "STALE" and abs(st["silent_ms"] - 35_000) <= 100 and "stale above 30 s" in st["reason"]
    d = panels.node_delay(c, SP, t * MS)
    assert d["available"] is True and d["state"] == "STALE" and d["silent_ms"] == st["silent_ms"] and d["reason"] == st["reason"]
    assert d["last_watermark_age_ms"] == st["silent_ms"] and d["catching_up"] is False
    v = panels.market_view(c, SP, OPTS, t, t * MS)
    note = v["ladder"]["as_of_note"]
    assert note.startswith("as of the node's book at ") and f"{st['delay_ms'] / 1000:.1f} s behind; the feed has been silent for {st['silent_ms'] / 1000:.1f} s" in note
    assert note.endswith(f"; the feed has been silent for {st['silent_ms'] / 1000:.1f} s")
    check_late(v["ladder"], v["families"]["book"], "book")
    assert v["connection"]["state"] == "connected" and v["connection"]["last_line_age_ms"] == 35_000
    # the served copy keeps the silent words: a BEHIND or STALE delay block isn't re-aged (only a LIVE one is, as a LIVE
    # family), so the block, the family and the ladder's note say the same on the copy a tool serves 2 s later
    from hl_desk.node import serving
    aged = serving.aged_view(v, 2_000)
    assert aged["delay"]["reason"].startswith("feed silent:") and aged["delay"]["silent_ms"] == v["delay"]["silent_ms"]
    assert aged["delay"]["delay_ms"] == v["delay"]["delay_ms"] and "aged_by_ms" not in aged["delay"] and aged["delay"]["state"] == "STALE"
    assert aged["families"]["book"]["reason"].startswith("feed silent:") and aged["ladder"]["as_of_note"] == note
    copy = serving.age_snapshot_for_serving({"served": {"latest": True, "age_s": 2.0}, "markets": {SP: {"node": {"live": v}}}})
    assert copy["markets"][SP]["node"]["live"]["delay"] == v["delay"]
    live_v = panels.market_view(c, SP, OPTS, now, now * MS)
    assert live_v["delay"]["state"] == "LIVE"
    live_aged = serving.aged_view(live_v, 12_000)["delay"]
    assert live_aged["state"] == "BEHIND" and live_aged["delay_ms"] == live_v["delay"]["delay_ms"] + 12_000 and live_aged["aged_by_ms"] == 12_000
    # a session heartbeat: a line of some kind arrives, the node's data still doesn't
    t = now + 36_000
    c.on_line({"v": 2, "control": "heartbeat", "epoch": c.epoch, "session": c.session, "pub_ms": t - 30}, t, t * MS)
    st = c.family_status(SP, "book", t, t * MS)
    assert "(lines still arrive, the last 0.0 s ago, so the connection is up and the node's data isn't flowing)" in st["reason"]
    assert abs(st["silent_ms"] - 36_000) <= 100
    assert panels.connection_block(c, None, t * MS)["last_line_age_ms"] == 0
    assert panels.connection_block(c, None, (t + 1_000) * MS)["last_line_age_ms"] == 1_000
    assert panels.market_view(c, SP, OPTS, t + 1_000, (t + 1_000) * MS)["connection"]["last_line_age_ms"] == 1_000
    c.connection["reason"] = WAITING_REASON                             # the relay says it waits for its publisher
    st = c.family_status(SP, "book", t + 1_000, (t + 1_000) * MS)
    assert "while the connection is up (the relay reports it is waiting for its publisher); " in st["reason"]
    c.on_disconnect("relay closed the socket", t + 1_000)
    st = c.family_status(SP, "book", t + 2_000, (t + 2_000) * MS)
    assert "silent_ms" not in st and st["connection"] == "disconnected" and st["reason"].startswith("disconnected:")
    assert "silent_ms" not in panels.node_delay(c, SP, (t + 2_000) * MS)
    # the threshold scales with the producer's watermark interval: a 13 s silence under a 4 s interval isn't silence
    c.on_connect(t + 2_000)
    c.limits["watermark_interval_ms"] = 4_000
    assert c._silence_threshold_ms() == 16_000
    st = c.family_status(SP, "book", now + 13_000, (now + 13_000) * MS)
    assert st["state"] == "BEHIND" and "silent_ms" not in st and st["reason"].startswith("the node feed's delay is")
    st = c.family_status(SP, "book", now + 17_000, (now + 17_000) * MS)
    assert "silent_ms" in st and st["reason"].startswith("feed silent:")
    # precedence with the hold: a burst that ends at t, read at t + 8 s and t + 12 s
    c2 = client(cfg=PROD)
    c2.on_connect(0)
    c2._market("X").wm_hist.extend([(0, 177_000), (1_000 * MS, 120_000), (2_000 * MS, 72_000)])
    assert panels.node_delay(c2, "X", 2_100 * MS)["catching_up"] is True
    d8 = panels.node_delay(c2, "X", 10_000 * MS)
    assert d8["catching_up"] is True and "silent_ms" not in d8 and 0 <= d8["catching_up_hold_ms"] <= 2_000, d8
    d12 = panels.node_delay(c2, "X", 14_000 * MS)
    assert d12["catching_up"] is False and d12["silent_ms"] == 12_000 and "catching_up_hold_ms" not in d12
    assert d12["reason"].startswith("feed silent: no watermark from the node feed for 12.0 s")


# --- B.2: the loading flag --------------------------------------------------------------------------------------------------------

def _fresh(connected=True):
    """A client with the recording's hello alone: every family awaits its first snapshot."""
    h, msgs = read_recording(XYZ)
    ms = by_market(msgs, SP)
    start = ms[0][1]["block_time_ms"]
    c = client(cfg=PROD)
    if connected:
        c.on_connect(start)
    c.on_line(dict(hello_from(h), pub_ms=start + 300), start, start * MS)
    return c, ms, start


def test_an_awaited_snapshot_reads_loading_and_a_fault_does_not():
    """The first frame (the hello alone): every INVALID family carries loading, the absent market too, the market view
    and every withheld block carry loading and name the family with that word ("book loading: no snapshot yet"), the
    Flow Deck, taker-flow and wallet builders likewise, and the delay block reads waiting with loading, then measuring
    without it after the swap. A gap, a crossed book and a snapshot that never completed read INVALID without the flag
    and the blocks say "book INVALID: ..."; a restart from a snapshot (a view switch, a reconnect without a resume) and a
    snapshot interrupted by a disconnect keep it."""
    c, ms, start = _fresh()
    t = start + 1
    st = c.family_status(SP, "book", t, t * MS)
    assert st["state"] == "INVALID" and st["reason"] == "no snapshot yet" and st["loading"] is True and "connection" not in st
    fl = c.family_status(SP, "flow", t, t * MS)
    assert fl["state"] == "INVALID" and fl["reason"] == "no watermark yet" and fl["loading"] is True
    assert c.family_status("ZZZ", "book", t, t * MS) == {"state": "INVALID", "reason": "no data for this market from this source yet", "loading": True}
    v = panels.market_view(c, "ZZZ", OPTS, t, t * MS)
    assert v["available"] is False and v["loading"] is True and v["reason"] == "no data for this market from this source yet"
    v = panels.market_view(c, SP, OPTS, t, t * MS)
    assert "available" not in v and v["book"] == {"valid": False, "reason": "book loading: no snapshot yet", "crossed": None, "book_time_ms": None}
    for key, name in (("ladder", "book"), ("walls", "book"), ("thinning", "book"), ("history", "book"), ("stops", "triggers"),
                      ("tape", "node fills"), ("flow_map", "node fills")):
        blk = v[key]
        assert blk["available"] is False and blk["loading"] is True and blk["reason"].startswith(f"{name} loading: "), (key, blk)
    assert v["ladder"]["reason"] == "book loading: no snapshot yet" and v["stops"]["reason"] == "triggers loading: no snapshot yet"
    assert v["tape"]["reason"] == v["flow_map"]["reason"] == "node fills loading: no watermark yet"
    for res in (panels.deck_buckets(c, SP, start - 1_000, start, t, t * MS), panels.taker_flow(c, SP, "1m", [start], t, t * MS),
                panels.wallet_buckets(c, SP, [], start - 1_000, start, t, t * MS)):
        assert res["available"] is False and res["loading"] is True and res["reason"] == "node fills loading: no watermark yet", res
    for res in (panels.deck_buckets(c, "ZZZ", start - 1_000, start, t, t * MS), panels.wallet_buckets(c, "ZZZ", [], start - 1_000, start, t, t * MS)):
        assert res["available"] is False and res["loading"] is True and res["reason"] == "no node feed for this market", res
    assert panels.taker_flow(c, "ZZZ", "1m", [start], t, t * MS)["loading"] is True
    d = v["delay"]
    assert d["available"] is False and d["loading"] is True and d["reason"] == "waiting for the first watermark from this source" and "measuring" not in d
    # the swap: the book snapshot alone makes the book valid; the delay block measures, without the flag
    t0 = ms[0][0]
    for m in [m for _, m in ms if m["kind"] == "book_snapshot" and m["seq"] <= 2]:
        c.on_line(dict(m, pub_ms=m["block_time_ms"] + 300), t0, t0 * MS)
    d = panels.node_delay(c, SP, (t0 + 1_000) * MS)
    assert d["available"] is False and d["measuring"] is True and "loading" not in d
    st = c.family_status(SP, "book", t0 + 1_000, (t0 + 1_000) * MS)
    assert st["state"] == "STALE" and st["measuring"] is True and "loading" not in st
    v = panels.market_view(c, SP, OPTS, t0 + 1_000, (t0 + 1_000) * MS)
    assert v["ladder"]["bids"] and "loading" not in v["ladder"] and v["stops"]["reason"] == "triggers loading: no snapshot yet"
    # the ladder's stops column (one vocabulary, C8): the reason names the family with the word loading and every row's
    # cell carries the flag; a fault reads INVALID without it
    assert v["ladder"]["stops_available"] is False and v["ladder"]["stops_reason"] == "triggers loading: no snapshot yet"
    assert v["ladder"]["bids"][0]["stops_to_next_level"] == {"available": False, "reason": "triggers loading: no snapshot yet", "loading": True}
    fault = panels.ladder(c.markets[SP], c, {"state": "INVALID", "reason": "sequence gap: expected 10, got 12"})
    assert fault["stops_reason"] == "triggers INVALID: sequence gap: expected 10, got 12"
    assert fault["bids"][0]["stops_to_next_level"] == {"available": False, "reason": "triggers INVALID: sequence gap: expected 10, got 12"}
    # a gap: the depth line (seq 4 after seq 2) invalidates the market; nothing reads loading after it
    late = t0 + 2_001
    c.on_line(next(m for _, m in ms if m["kind"] == "depth"), late, late * MS)
    assert c.markets[SP].invalidations == 1
    st = c.family_status(SP, "book", late, late * MS)
    assert st["state"] == "INVALID" and "loading" not in st and "gap" in st["reason"]
    v = panels.market_view(c, SP, OPTS, late, late * MS)
    assert v["ladder"]["reason"].startswith("book INVALID: ") and "loading" not in v["ladder"] and "loading" not in v["stops"]
    assert v["stops"]["reason"].startswith("triggers INVALID: ")
    d = panels.node_delay(c, SP, (late + 3_000) * MS)
    assert d["available"] is False and d["reason"] == "no timed watermark from this source since the last gap" and "loading" not in d
    # a view switch to full data restarts from a snapshot: loading again, with the switch's reason
    c.on_line({"v": 2, "control": "view", "epoch": c.epoch, "session": c.session, "pub_ms": late, "market": SP, "view": "full",
               "next_seq": 100, "oldest_seq": 1, "start_seq": 100}, late, late * MS)
    for fam in ("book", "triggers", "depth", "bands"):
        st = c.family_status(SP, fam, late, late * MS)
        assert st["state"] == "INVALID" and st["loading"] is True and st["reason"] == "switched to full data: restarting from a snapshot", (fam, st)
    assert panels.market_view(c, SP, OPTS, late, late * MS)["ladder"]["reason"] == "book loading: switched to full data: restarting from a snapshot"
    # a reconnect without a resume: the same
    h = read_recording(XYZ)[0]
    hello = dict(hello_from(h), pub_ms=late + 300)
    hello["markets"] = {m: {"start_seq": 500, "snapshot": "in_stream"} for m in hello["markets"]}
    c.on_line(hello, late, late * MS)
    st = c.family_status(SP, "book", late, late * MS)
    assert st["state"] == "INVALID" and st["loading"] is True and st["reason"] == "reconnected without a resume (in_stream)"
    # a crossed book is a fault
    c2 = client(cfg=PROD)
    _, now = _feed_sp(c2, 400)
    mf2 = c2.markets[SP]
    assert c2.family_status(SP, "book", now, now * MS)["state"] == "LIVE"
    mf2.crossed = {"since_seq": 7, "best_bid": Decimal("101"), "best_ask": Decimal("100"), "since_block_time_ms": now}
    st = c2.family_status(SP, "book", now, now * MS)
    assert st["state"] == "INVALID" and "loading" not in st and st["reason"].startswith("book crossed since seq 7")
    lad = panels.market_view(c2, SP, OPTS, now, now * MS)["ladder"]
    assert lad["reason"].startswith("book INVALID: book crossed since seq 7") and "loading" not in lad
    # a snapshot that never completes in time is a fault; one interrupted by a disconnect keeps the flag it had
    c3, ms3, start3 = _fresh()
    first = next(m for _, m in ms3 if m["kind"] == "book_snapshot" and m["seq"] == 1)
    c3.on_line(dict(first, pub_ms=first["block_time_ms"] + 300), start3, start3 * MS)
    assert c3.markets[SP].assembly is not None
    c3.check_deadlines((start3 + c3.cfg["snapshot_timeout_ms"] + 1) * MS)
    st = c3.family_status(SP, "book", start3 + 11_000, (start3 + 11_000) * MS)
    assert st["state"] == "INVALID" and "loading" not in st and st["reason"].startswith("incomplete snapshot discarded: not complete within")
    assert panels.market_view(c3, SP, OPTS, start3 + 11_000, (start3 + 11_000) * MS)["ladder"]["reason"].startswith("book INVALID: incomplete snapshot")
    c4, ms4, start4 = _fresh()
    c4.on_line(dict(first, pub_ms=first["block_time_ms"] + 300), start4, start4 * MS)
    c4.on_disconnect("relay closed the socket", start4 + 1)
    st = c4.family_status(SP, "book", start4 + 2, (start4 + 2) * MS)
    assert st["state"] == "INVALID" and st["loading"] is True and st["connection"] == "disconnected"
    assert st["reason"] == "incomplete snapshot discarded: connection closed (relay closed the socket)"


def test_the_pending_view_switch_reads_loading_and_the_connection_rule_decides():
    """A market the relay sends as executions only: while the plugin wants it in full and the relay has yet to follow
    the families read loading with the pending sentence and the blocks "book loading: ..."; while another tab holds the
    view it is INVALID. The connection rule: nothing reads loading while the relay is stopped (or refused, full, not
    configured); a disconnected feed reads loading with the connection named; "never connected" loading without it;
    idle reads loading only while a node panel is on screen, when the market view's reason is the resuming sentence."""
    c, ms, start = _fresh()
    t = start + 1
    mf = c._market("ETH")
    c.views["ETH"] = "execs"
    c._full_data_lost(mf, EXECS_ONLY_REASON)
    pending = {"full_market": "ETH", "full_by_click": True, "tabs": {"count": 1, "markets": ["ETH"], "on_full": 0}}
    fams = panels.families(c, "ETH", t, t * MS, demand=pending)
    want = "executions only: switching the relay's full view to ETH (a few seconds)"
    for fam in ("book", "triggers", "depth", "bands"):
        assert fams[fam]["state"] == "INVALID" and fams[fam]["loading"] is True and fams[fam]["reason"] == want, fam
    v = panels.market_view(c, "ETH", OPTS, t, t * MS, demand=pending)
    assert v["ladder"]["reason"] == "book loading: " + want and v["ladder"]["loading"] is True
    assert v["stops"]["reason"] == "triggers loading: " + want and v["stops"]["loading"] is True
    held = {"full_market": "BTC", "tabs": {"count": 2, "markets": ["BTC", "ETH"], "on_full": 1}}
    fams = panels.families(c, "ETH", t, t * MS, demand=held)
    assert fams["book"]["state"] == "INVALID" and "loading" not in fams["book"] and "another dashboard tab" in fams["book"]["reason"]
    v = panels.market_view(c, "ETH", OPTS, t, t * MS, demand=held)
    assert v["ladder"]["reason"].startswith("book INVALID: ") and "loading" not in v["ladder"]
    # the connection rule, on the fresh SP500 families, the absent market, the view, the delay block and the pending switch
    def flags(demand=None):
        fs = c.family_status(SP, "book", t, t * MS, demand)
        absent = c.family_status("ZZZ", "book", t, t * MS, demand)
        view = panels.market_view(c, "ZZZ", OPTS, t, t * MS, demand)
        d = panels.node_delay(c, SP, t * MS, demand)
        pend = panels.families(c, "ETH", t, t * MS, demand=pending)["book"]
        return fs, absent, view, d, pend
    for state in ("stopped", "refused", "full", "not configured"):
        c.connection = {"state": state, "since_wall_ms": 0, "reason": "the relay says so"}
        fs, absent, view, d, pend = flags()
        assert all("loading" not in x for x in (fs, absent, view, d, pend)), (state, fs, absent, view, d, pend)
        assert fs["connection"] == absent["connection"] == state and view["reason"] == "the relay says so"
    c.connection = {"state": "disconnected", "since_wall_ms": 0, "reason": "relay closed the socket"}
    fs, absent, view, d, pend = flags()
    assert all(x.get("loading") is True for x in (fs, absent, view, d, pend))
    assert fs["connection"] == absent["connection"] == pend["connection"] == "disconnected" and view["reason"] == "relay closed the socket"
    assert not fs["reason"].startswith("disconnected:")
    c.connection = {"state": "never connected", "since_wall_ms": None, "reason": None}
    fs, absent, view, d, pend = flags()
    assert all(x.get("loading") is True for x in (fs, absent, view, d, pend)) and all("connection" not in x for x in (fs, absent, pend))
    c.connection = {"state": "idle", "since_wall_ms": 0, "reason": IDLE_REASON}
    for demand in (None, {"panel_on_screen": False}):
        fs, absent, view, d, pend = flags(demand)
        assert all("loading" not in x for x in (fs, absent, view, d, pend)), (demand, fs, absent, view, d, pend)
        assert view["reason"] == IDLE_REASON and view["connection"]["reason"] == IDLE_REASON and fs["connection"] == "idle"
    pending_on_screen = dict(pending, panel_on_screen=True)
    fs = c.family_status(SP, "book", t, t * MS, {"panel_on_screen": True})
    absent = c.family_status("ZZZ", "book", t, t * MS, {"panel_on_screen": True})
    view = panels.market_view(c, "ZZZ", OPTS, t, t * MS, {"panel_on_screen": True})
    d = panels.node_delay(c, SP, t * MS, {"panel_on_screen": True})
    pend = panels.families(c, "ETH", t, t * MS, demand=pending_on_screen)["book"]
    assert all(x.get("loading") is True for x in (fs, absent, view, d, pend))
    assert view["reason"] == RESUMING_REASON and view["connection"] == {"state": "idle", "since_wall_ms": 0, "reason": RESUMING_REASON,
                                                                        "last_line_age_ms": view["connection"]["last_line_age_ms"]}
    # the Flow Deck builders have no demand: under idle they read the market as having no node feed, without the flag
    res = panels.deck_buckets(c, "ZZZ", start - 1_000, start, t, t * MS)
    assert res["available"] is False and "loading" not in res and res["reason"] == "no node feed for this market"


# --- B.3: the start sequence (C10) ------------------------------------------------------------------------------------------------

def _word(st):
    if st.get("loading"):
        return "loading"
    if st.get("measuring"):
        return "measuring"
    if st.get("catching_up"):
        return "catching up"
    return "delayed" if st["state"] in ("BEHIND", "STALE") else st["state"]


def test_the_start_sequence_never_goes_backwards_past_one_refinement():
    """The book's words from the hello on, a status after every line (the tab's chip through contract H): "loading"
    first; "LIVE" only as the last word; neither "loading" nor "measuring" after a late word or LIVE; after the first
    "catching up" at most one further change within {catching up, delayed}; the 72.4 s plateau never ends LIVE; the
    healthy start ends LIVE. The delay block reads waiting with loading, then measuring without it, then a figure."""
    for offset, final in ((72_400, "delayed"), (400, "LIVE")):
        c, ms, start = _fresh()
        words = [_word(c.family_status(SP, "book", start + offset, (start + offset) * MS))]
        blocks = []
        for _, m in ms:
            now = m["block_time_ms"] + offset
            c.on_line(dict(m, pub_ms=m["block_time_ms"] + 300), now, now * MS)
            words.append(_word(c.family_status(SP, "book", now, now * MS)))
            d = panels.node_delay(c, SP, now * MS)
            kind = ("loading" if d.get("loading") else "measuring" if d.get("measuring") else "waiting" if d["available"] is False else "figure")
            assert ("loading" in d) is (kind == "loading") and ("measuring" in d) is (kind == "measuring"), d
            blocks.append(kind)
        folded = [w for i, w in enumerate(words) if i == 0 or words[i - 1] != w]
        assert folded[0] == "loading", folded
        assert "LIVE" not in folded[:-1], folded
        late_at = next((i for i, w in enumerate(folded) if w in ("catching up", "delayed", "LIVE")), len(folded))
        assert "loading" not in folded[late_at:] and "measuring" not in folded[late_at:], folded
        if "catching up" in folded:
            tail = folded[folded.index("catching up") + 1:]
            assert len([w for w in tail if w != "LIVE"]) <= 1 and set(tail) <= {"catching up", "delayed", "LIVE"}, folded
        assert folded[-1] == final, (offset, folded)
        kinds = [k for i, k in enumerate(blocks) if i == 0 or blocks[i - 1] != k]
        assert kinds == ["loading", "measuring", "figure"], kinds


# --- B.4: the resuming reason and the connection block ------------------------------------------------------------------------------

def test_the_paused_feed_says_resuming_while_a_node_panel_is_on_screen(surfaces):
    """connection_block: the idle reason becomes the resuming sentence when the demand says a node panel is on screen
    (the state word stays idle), the paused sentence otherwise, and it claims no duration; last_line_age_ms is null
    before any line and the time since the last one after; the manager's status serves the block."""
    c = client(cfg=PROD)
    c.connection = {"state": "idle", "since_wall_ms": 0, "reason": IDLE_REASON}
    on = panels.connection_block(c, {"panel_on_screen": True}, 5 * MS)
    assert on == {"state": "idle", "since_wall_ms": 0, "reason": RESUMING_REASON, "last_line_age_ms": None}
    for demand in (None, {"panel_on_screen": False}, {}):
        assert panels.connection_block(c, demand, 5 * MS)["reason"] == IDLE_REASON
    assert "60 s" not in IDLE_REASON and "for 60" not in IDLE_REASON and "node panel is on screen" in IDLE_REASON
    assert RESUMING_REASON.startswith("resuming node data: a node panel is on screen again")
    plugin = surfaces([SP])
    plugin.desk.collector = {"state": "connected", "note": "offline recorded feed"}
    c = plugin.attach(client(cfg=PROD))
    assert panels.connection_block(c, None, 5 * MS)["last_line_age_ms"] is None
    _, now = _feed_sp(c, 400)
    x = (now + 2_500) * MS
    assert panels.connection_block(c, None, x)["last_line_age_ms"] == round((x - c.last_line_mono_ns) / 1e6) == 2_500
    block = plugin.mgr.status()["live"]["connection"]
    assert set(block) >= {"state", "since_wall_ms", "reason", "last_line_age_ms"} and block["state"] == "never connected"
    assert block["last_line_age_ms"] == 0                              # the test's stamps run ahead of the process clock: clamped
    v = plugin.read(SP, now)
    assert v["connection"]["last_line_age_ms"] == 0 and v["connection"]["state"] == "never connected"


# --- B.5: every delay block carries its limits (review point v) ---------------------------------------------------------------------

def test_every_delay_block_but_the_replay_stub_carries_its_limits():
    c, ms, start = _fresh()
    blocks = [c.delay(SP, start * MS), panels.node_delay(c, SP, start * MS), panels.node_delay(c, "ZZZ", start * MS)]
    for _, m in ms[:12]:
        now = m["block_time_ms"] + 400
        c.on_line(dict(m, pub_ms=m["block_time_ms"] + 300), now, now * MS)
        blocks += [c.delay(SP, now * MS), panels.node_delay(c, SP, now * MS)]
    c.on_line(next(m for _, m in ms if m["kind"] == "depth"), now + 10_000, (now + 10_000) * MS)   # a gap
    blocks += [c.delay(SP, (now + 15_000) * MS), panels.node_delay(c, SP, (now + 15_000) * MS)]
    assert len(blocks) > 20 and {b.get("available") for b in blocks if "available" in b} == {True, False}
    for b in blocks:
        for k in ("window_ms", "delayed_after_ms", "stale_after_ms"):
            assert isinstance(b[k], int) and not isinstance(b[k], bool), (k, b)
    rep = client(cfg=PROD, mode="REPLAY")
    assert panels.node_delay(rep, SP, start * MS) == {"available": False, "reason": "a replay runs on its own clock: no live delay"}
