"""A feed replaying what it buffered after a connection is loading, not lagging (decision of Nov 11): the family carries
catching_up while the node's block time advances at more than twice the clock's pace over the delay's own window, its
reason and note quote the same averaged delay as its state ("catching up ... behind and falling"), the flag and the
state end together (never on a LIVE family, never plainly "delayed" with a falling figure between the replay and
LIVE). Since the decision of Nov 25 the claim is held on the history's owner for 10 s past the last pass of the rate
test (CATCHUP_HOLD_MS; the quiet period is 5 s), so a bursty drain reads one word and the word changes once; the hold
ends with LIVE, with silence (feed silent follows directly) and with every invalidation that clears the history; a
served status or delay block carries the hold's remainder (catching_up_hold_ms) and a reader older than it drops the
claim for the plain reason of its own state (the fixed 3 s drop is gone)."""
from hl_desk.node import panels
from hl_desk.node.client import CATCHUP_HOLD_MS, CATCHUP_QUIET_MS, catching_up, delay_state
from hl_desk.node.serving import aged_status, aged_view
from pathlib import Path

from node_helpers import client, hello_from, read_recording
from test_h1_review2 import _age_shown
import pytest
import shutil

LIVE = Path(__file__).parent / "fixtures" / "node" / "owner-pos-HYPE-live-120s.jsonl.gz"
LIMITS = {"stale_after_ms": 10 ** 12, "delayed_after_ms": 10_000}   # a real delayed limit, no staleness
PROD = {"delay_window_ms": 5_000, "delayed_after_ms": 10_000, "stale_after_ms": 30_000}   # the client's defaults


def test_the_rule_on_synthetic_histories():
    ms = 1_000_000
    # a replay: in 2 s of clock the offset fell by 100 s (block time outran the clock); the averaged delay is 120 s
    hist = [(0, 177_000), (1_000 * ms, 120_000), (2_000 * ms, 72_000)]
    assert catching_up(hist, 2_100 * ms, 120_000, PROD) is True
    # a feed merely behind: the offset holds, block time advances at the clock's pace
    hist = [(0, 72_000), (1_000 * ms, 72_100), (2_000 * ms, 71_900)]
    assert catching_up(hist, 2_100 * ms, 72_000, PROD) is False
    # the flag follows the averaged delay the state is judged by: a replay whose latest line is already under the limit
    # is still catching up while the average is above it (the family reads BEHIND), and never once the average is under
    hist = [(0, 60_000), (1_000 * ms, 20_000), (2_000 * ms, 3_000)]
    assert catching_up(hist, 2_100 * ms, 38_000, PROD) is True
    assert catching_up(hist, 2_100 * ms, 9_000, PROD) is False
    assert catching_up(hist, 2_100 * ms, None, PROD) is False
    # quiet for over 5 s (a bursty drain pauses more than 2 s between bursts, Nov 25): whatever happened before, the
    # rate test fails; within the quiet period it still passes
    assert CATCHUP_QUIET_MS == 5_000 and CATCHUP_HOLD_MS == 10_000
    hist = [(0, 177_000), (1_000 * ms, 72_000)]
    assert catching_up(hist, 3_500 * ms, 100_000, PROD) is True
    assert catching_up(hist, 5_900 * ms, 100_000, PROD) is True          # 4.9 s after the last sample
    assert catching_up(hist, 6_100 * ms, 100_000, PROD) is False         # 5.1 s after it
    assert catching_up([(0, 177_000)], 100 * ms, 177_000, PROD) is False
    # a feed's ordinary receipt jitter (the live fixture's steady part swings under 1 s between watermarks) never reads
    # as a replay, from the first samples of a history on
    hist = [(0, 72_300), (165 * ms, 72_000), (435 * ms, 71_353), (705 * ms, 71_900), (975 * ms, 72_100)]
    for n in range(2, len(hist) + 1):
        assert catching_up(hist[:n], hist[n - 1][0] + 50 * ms, 72_000, PROD) is False, n


def _word(d):
    return "catching up" if d.get("catching_up") else ("silent" if d.get("silent_ms") is not None else "delayed")


def _fold(words):
    out = []
    for w in words:
        if not out or out[-1][1] != w[1]:
            out.append(w)
    return out


def test_the_claim_is_held_through_a_bursty_drain_and_the_word_changes_once():
    """Two bursts of a drain (samples at 0-2 s, nothing for 4 s, again at 6-8 s), then watermarks at the clock's pace:
    the claim holds from the first pass without a gap, catching_up_hold_ms counts down between passes of the rate test
    and resets at a pass, and the word changes exactly once, between 10 and 15 s after the last burst's watermark (the
    matrix saw three swaps in 10 s and 28 s of alternation at the tip)."""
    ms = 1_000_000
    c = client(cfg=PROD)
    mf = c._market("X")
    mf.wm_hist.extend([(0, 177_000), (1_000 * ms, 150_000), (2_000 * ms, 123_000)])          # 54 s gained in 2 s
    mf.wm_hist.extend([(6_000 * ms, 120_000), (7_000 * ms, 95_000), (8_000 * ms, 70_000)])    # 50 s gained in 2 s
    mf.wm_hist.extend([(t * 1_000 * ms, 70_000) for t in range(9, 31)])                        # at the clock's pace
    seen = []
    for tenth in range(21, 301, 10):                                   # every 1 s from 2.1 s to 29.1 s
        now = tenth * 100 * ms
        hist = [h for h in mf.wm_hist if h[0] <= now]
        d = c.delay("X", now)
        raw = catching_up(hist, now, d["delay_ms"], c.cfg)
        seen.append((tenth / 10, _word(d), d.get("catching_up_hold_ms"), raw, d["delay_ms"]))
        assert d["delay_ms"] > PROD["delayed_after_ms"]                 # never LIVE: the hold is about the word, not the state
        assert ("catching_up_hold_ms" in d) is d["catching_up"], d
    words = _fold(seen)
    assert [w[1] for w in words] == ["catching up", "delayed"], words
    change_at = words[1][0]
    assert 8 + 10 <= change_at <= 8 + 15, (change_at, seen)
    last_pass = max(t for t, _, _, raw, _ in seen if raw)
    assert 8 < last_pass < 13 and abs(change_at - (last_pass + 10)) <= 1, (last_pass, change_at)
    holds = [(t, h) for t, w, h, raw, _ in seen if w == "catching up"]
    assert all(0 <= h <= CATCHUP_HOLD_MS for _, h in holds)
    passes = [(t, h) for t, w, h, raw, _ in seen if raw]
    # at a pass the hold is renewed and the remainder is the lesser of the hold and the silence remainder (10 s minus the
    # time since the last watermark): 9.9 s a tenth after a sample, 6.9 s when the drain pauses for 3.1 s, 9.9 s again
    # at the next burst's sample
    quiet_at = {t: t - max(h[0] for h in mf.wm_hist if h[0] <= t * 1_000 * ms) / (1_000 * ms) for t, _ in passes}
    assert all(h == CATCHUP_HOLD_MS - round(quiet_at[t] * 1_000) for t, h in passes), (passes, quiet_at)
    by_t = dict(passes)
    assert by_t[5.1] == 6_900 and by_t[6.1] == 9_900, by_t
    held = [(t, h) for t, w, h, raw, _ in seen if w == "catching up" and not raw and t > last_pass]
    assert held and all(b < a for (_, a), (_, b) in zip(held, held[1:])), held   # counting down between passes
    # once the hold has run out the delay block reads the plain reason of its own state
    block = panels.node_delay(c, "X", 29_100 * ms)
    assert block["catching_up"] is False and block["reason"] == delay_state(block["delay_ms"], PROD)[1]
    assert "catching_up_hold_ms" not in block and block["state"] == "STALE"


def test_the_hold_ends_exactly_when_the_family_turns_live():
    """A replay that ends LIVE on the market's own history (the hold's owner): the claim stays while the state is BEHIND
    even after the rate test fails, ends exactly when the state turns LIVE, and the owner's hold is cleared then."""
    ms = 1_000_000
    c = client(cfg=PROD)
    mf = c._market("X")
    mf.wm_hist.extend([(0, 60_000), (1_000 * ms, 40_000), (2_000 * ms, 20_000), (3_000 * ms, 8_000)])
    mf.wm_hist.extend([(t * 1_000 * ms, 5_000) for t in range(4, 12)])
    seen = []
    for tenth in range(10, 115):
        now = tenth * 100 * ms
        d = c.delay("X", now)
        state, _ = delay_state(d["delay_ms"], c.cfg)
        seen.append((tenth / 10, state, d["catching_up"]))
        assert d["catching_up"] is (state != "LIVE"), seen[-1]
        if state == "LIVE":
            assert mf.catchup_hold_until_mono_ns is None and "catching_up_hold_ms" not in d
        else:
            assert mf.catchup_hold_until_mono_ns is not None and 0 <= d["catching_up_hold_ms"] <= CATCHUP_HOLD_MS
    states = [s for _, s, _ in seen]
    assert states[0] == "STALE" and "BEHIND" in states and states[-1] == "LIVE"
    assert all(s == "LIVE" for s in states[states.index("LIVE"):])


def test_a_burst_that_dies_reads_catching_up_then_feed_silent_never_delayed_between():
    """A replay whose lines stop (samples at 0-2 s, nothing after) on a connected feed: catching up for 10 s after the
    last watermark, catching_up_hold_ms shrinking to the silence remainder, then feed silent (silent_ms) the moment the
    silence threshold passes; "delayed" never shows between the two, and the owner's hold is cleared."""
    ms = 1_000_000
    c = client(cfg=PROD)
    c.on_connect(0)
    mf = c._market("X")
    mf.wm_hist.extend([(0, 177_000), (1_000 * ms, 120_000), (2_000 * ms, 72_000)])
    thr = c._silence_threshold_ms()
    assert thr == 10_000
    seen = []
    for tenth in range(21, 131):                                     # every 100 ms from 2.1 s to 13.0 s
        now = tenth * 100 * ms
        d = panels.node_delay(c, "X", now)
        seen.append((tenth / 10, _word(d), d.get("catching_up_hold_ms"), d.get("silent_ms")))
    words = _fold(seen)
    assert [w[1] for w in words] == ["catching up", "silent"], words
    assert abs(words[1][0] - (2 + thr / 1000)) < 0.15, words        # silence takes over at the threshold after the last watermark
    at = {t: (w, h, s) for t, w, h, s in seen}
    assert at[7.0][0] == "catching up" and at[7.0][1] <= thr - 5_000           # the remainder of the silence, not of the hold
    assert at[9.9][0] == "catching up" and at[9.9][1] <= thr - 7_900
    assert at[12.5] == ("silent", None, 10_500)
    block = panels.node_delay(c, "X", 12_500 * ms)
    assert block["catching_up"] is False and block["reason"].startswith("feed silent: no watermark from the node feed for 10.5 s")
    assert mf.catchup_hold_until_mono_ns is None


def test_the_hold_is_cleared_with_the_history_and_left_by_a_disconnect():
    """A held claim, then a gap (the history is cleared in place) and one watermark 72 s behind: no claim, no hold
    field, the owner's hold None; the same through the position stream's own invalidation. A foreign history gets the
    bare rate test with the full hold as its remainder and leaves the owner alone. A disconnect leaves both."""
    ms = 1_000_000
    c = client(cfg=PROD)
    mf = c._market("X")
    burst = [(0, 177_000), (1_000 * ms, 120_000), (2_000 * ms, 72_000)]
    mf.wm_hist.extend(burst)
    assert c.delay("X", 7_000 * ms)["catching_up"] is True and mf.catchup_hold_until_mono_ns is not None
    held_until = mf.catchup_hold_until_mono_ns
    c.on_disconnect("relay closed the socket", 7_000)
    assert list(mf.wm_hist) == burst and mf.catchup_hold_until_mono_ns == held_until
    # the served block makes no claim while the connection is down (nothing replays on it); the owner's hold is untouched
    # and the claim is back on the resume, inside the hold
    down = panels.node_delay(c, "X", 7_500 * ms)
    assert down["catching_up"] is False and "catching_up_hold_ms" not in down and down["state"] == "STALE"
    assert mf.catchup_hold_until_mono_ns == held_until
    c.on_connect(7_600)
    assert panels.node_delay(c, "X", 7_700 * ms)["catching_up"] is True
    c.on_disconnect("relay closed the socket", 7_800)
    c._invalidate_market(mf, "sequence gap: expected 10, got 12")
    assert not mf.wm_hist and mf.catchup_hold_until_mono_ns is None
    mf.wm_hist.append((8_000 * ms, 72_000))
    d = c.delay("X", 8_100 * ms)
    assert d["catching_up"] is False and "catching_up_hold_ms" not in d and mf.catchup_hold_until_mono_ns is None
    # the position stream's own history and hold
    mf.opos.wm_hist.extend(burst)
    d = c.delay("X", 2_100 * ms, hist=mf.opos.wm_hist, hold=mf.opos)
    assert d["catching_up"] is True and mf.opos.catchup_hold_until_mono_ns is not None and mf.catchup_hold_until_mono_ns is None
    mf.opos.invalidate("owner position stream gap: expected 3, got 5")
    assert not mf.opos.wm_hist and mf.opos.catchup_hold_until_mono_ns is None
    # a foreign history: the bare rate test, the whole hold as the remainder, no side effect on the market's owner
    mf.catchup_hold_until_mono_ns = None
    d = c.delay("X", 2_100 * ms, hist=burst)
    assert d["catching_up"] is True and d["catching_up_hold_ms"] == CATCHUP_HOLD_MS and mf.catchup_hold_until_mono_ns is None
    d = c.delay("X", 7_500 * ms, hist=burst)
    assert d["catching_up"] is False and "catching_up_hold_ms" not in d       # no hold for a history nobody owns


def test_a_dropped_connection_ends_the_claim_on_the_status_and_names_the_drop():
    """The live recording's replay (catching up at 1.5 s in), then the connection drops: the family's status makes no
    catching-up claim (nothing replays on a dropped connection), reads "disconnected: ..." with the plain delay and no hold
    field, and its note says the feed is disconnected without "catching up"; the delay block agrees; the owner's hold is
    left for the resume, and the claim is back once the connection is. A served copy that says both (an older build)
    names the drop in its note too."""
    h, msgs = read_recording(LIVE)
    c = client(cfg=LIMITS)
    c.on_connect(msgs[0][0] - 1)
    c.on_line(hello_from(h), msgs[0][0] - 1, 0)
    t0 = msgs[0][0]
    rx_c = None
    for rx, m in msgs:
        c.on_line(m, rx, rx * 10 ** 6)
        if m.get("market") == "HYPE" and m.get("kind") == "watermark" and rx - t0 >= 1_500:
            rx_c = rx
            break
    st = c.family_status("HYPE", "book", rx_c, rx_c * 10 ** 6)
    assert st["catching_up"] is True and "connection" not in st
    mf = c.markets["HYPE"]
    held = mf.catchup_hold_until_mono_ns
    assert held is not None
    c.on_disconnect("relay closed the socket", rx_c + 100)
    t = rx_c + 500
    down = c.family_status("HYPE", "book", t, t * 10 ** 6)
    assert down["catching_up"] is False and "catching_up_hold_ms" not in down and down["connection"] == "disconnected"
    assert down["reason"].startswith("disconnected: the feed connection is disconnected (relay closed the socket); the node feed's delay is")
    assert "catching up" not in down["reason"] and down["state"] == "BEHIND"
    note = panels.as_of_note("book", down)
    assert note.startswith("as of the node's book at ") and note.endswith(" s behind; the feed is disconnected") and "catching up" not in note
    block = panels.node_delay(c, "HYPE", t * 10 ** 6)
    assert block["catching_up"] is False and "catching_up_hold_ms" not in block and block["state"] == "BEHIND"
    assert mf.catchup_hold_until_mono_ns is not None and mf.catchup_hold_until_mono_ns >= held       # kept for the resume
    both = dict(st, connection="disconnected", reason="disconnected: the feed connection is disconnected; " + st["reason"])
    both_note = panels.as_of_note("book", both)
    assert both_note.startswith("catching up: the node's book at ") and both_note.endswith(" s behind and falling; the feed is disconnected")
    c.on_connect(t + 100)
    back = c.family_status("HYPE", "book", t + 200, (t + 200) * 10 ** 6)
    assert back["catching_up"] is True and "connection" not in back and back["reason"].startswith("catching up:")


def test_a_replay_that_ends_live_stays_catching_up_until_the_family_is_live():
    """A connection at the chain head replays its backlog to live within 3 s. The 5 s average trails the replay, so the
    family stays STALE then BEHIND for a few seconds after the last buffered line: those seconds read 'catching up'
    too, never plainly 'delayed' with a large falling figure (review of Nov 11); the flag ends exactly when LIVE does."""
    ms = 1_000_000
    dense = [(0, 60_000), (1_000 * ms, 40_000), (2_000 * ms, 20_000), (3_000 * ms, 8_000)]
    dense += [(t * 1_000 * ms, 5_000) for t in range(4, 12)]       # then at the clock's pace, 5 s behind
    # the same replay delivered as three sparse lines (a rate-limited pipe): the rate test spans the same interval as
    # the average, so no plain "delayed" tail opens between the replay's last line and LIVE either
    sparse = [(0, 100_000), (2_500 * ms, 50_000), (4_500 * ms, 5_000)] + [(t * 1_000 * ms + 500 * ms, 5_000) for t in range(5, 12)]
    c = client(cfg=PROD)
    for hist, from_tenth in ((dense, 10), (sparse, 26)):           # from the second sample on
        seen = []
        for tenth in range(from_tenth, 115):
            now = tenth * 100 * ms
            d = c.delay("X", now, hist=hist)
            state, _ = delay_state(d["delay_ms"], c.cfg)
            seen.append((tenth / 10, state, d["catching_up"], d["delay_ms"]))
            assert d["catching_up"] is (state != "LIVE"), seen[-1]
        states = [s for _, s, _, _ in seen]
        assert states[0] == "STALE" and "BEHIND" in states and states[-1] == "LIVE", states
        assert states.index("LIVE") > states.index("BEHIND") > states.index("STALE")
        assert all(s == "LIVE" for s in states[states.index("LIVE"):]), states


def test_the_live_recording_starts_by_catching_up_then_reads_behind():
    """The live recording opens with a snapshot 177 s old and replays to 72 s behind within 3 s (the runner it was
    taken from lagged the chain by 72 s then): one "delayed" at the first, single sample at most, then catching up for
    the replay and the hold (the rate test last passes about 6.7 s in; the recording's 15.5 s of HYPE watermarks end
    inside the hold), then plainly behind once the hold has run out, and no other change of word."""
    h, msgs = read_recording(LIVE)
    c = client(cfg=LIMITS)
    c.on_line(hello_from(h), msgs[0][0] - 1, 0)
    t0 = msgs[0][0]
    seen_catching, words, last_rx = None, [], None
    for rx, m in msgs:
        c.on_line(m, rx, rx * 10 ** 6)
        el = rx - t0
        if m.get("market") != "HYPE" or m.get("kind") != "watermark":
            continue
        st = c.family_status("HYPE", "book", rx, rx * 10 ** 6)
        block = panels.node_delay(c, "HYPE", rx * 10 ** 6)
        words.append((el, _word(st)))
        last_rx = rx
        assert ("catching_up_hold_ms" in st) is st["catching_up"] and block["catching_up"] is st["catching_up"], (el, st, block)
        if st["catching_up"]:
            assert 0 <= st["catching_up_hold_ms"] <= 10_000 and block["catching_up_hold_ms"] == st["catching_up_hold_ms"]
        if 800 <= el <= 2_500 and seen_catching is None:
            seen_catching = (el, st, panels.as_of_note("book", st), block)
    folded = [w for _, w in _fold(words)]
    assert folded in (["catching up"], ["delayed", "catching up"]), folded          # one single-sample refinement at most
    assert words[-1][1] == "catching up" and words[-1][0] > 12_000, words[-1]      # held past the old 3 s and 12 s marks
    later = last_rx + 2_500                                                          # past the hold, inside the silence threshold
    st = c.family_status("HYPE", "book", later, later * 10 ** 6)
    seen_behind = (later - t0, st, panels.as_of_note("book", st))
    el, st, note, block = seen_catching
    assert st["catching_up"] is True and st["state"] in ("BEHIND", "STALE"), (el, st)
    assert note.startswith("catching up: the node's book at ") and note.endswith(" s behind and falling"), note
    assert "replaying what it buffered" in st["reason"]
    # one figure per judgement: the reason quotes the averaged delay the note, the chip and delay_ms show
    assert f"the delay is {st['delay_ms'] / 1000:.1f} s, 5 s average, and falling" in st["reason"], st["reason"]
    assert note.endswith(f"{st['delay_ms'] / 1000:.1f} s behind and falling"), (note, st["delay_ms"])
    el, st, note = seen_behind
    assert st["catching_up"] is False and st["state"] in ("BEHIND", "STALE") and "silent_ms" not in st, (el, st)
    assert "catching_up_hold_ms" not in st and c.markets["HYPE"].catchup_hold_until_mono_ns is None
    assert note.startswith("as of the node's book at ") and " s behind" in note, note
    # a served copy of the catching-up status (BEHIND) keeps the claim for the hold it carries, then reads plainly behind
    _, st_c, _, block_c = seen_catching
    hold = st_c["catching_up_hold_ms"]
    assert 0 < hold <= 10_000 and block_c["catching_up_hold_ms"] == hold
    young = aged_status(st_c, hold - 1)
    assert young["catching_up"] is True and "replaying what it buffered" in young["reason"] and young["catching_up_hold_ms"] == hold
    assert panels.as_of_note("book", young).startswith("catching up: ")
    assert aged_status(st_c, 3_500)["catching_up"] is True                         # the fixed 3 s drop is gone
    for age in (hold + 1, None):
        old = aged_status(st_c, age)
        assert old["catching_up"] is False and old["state"] == st_c["state"] and "catching_up_hold_ms" not in old, old
        assert "catching up" not in old["reason"] and "delayed above" in old["reason"], old["reason"]
        note = panels.as_of_note("book", old)
        assert note.startswith("as of the node's book at ") and note.endswith(" s behind"), note
    # the market's delay block drops it on the same number
    view = {"families": {"book": st_c}, "delay": block_c}
    assert aged_view(view, hold - 1)["delay"]["catching_up"] is True
    for age in (hold + 1, None):
        aged = aged_view(view, age)
        assert aged["delay"]["catching_up"] is False and "catching_up_hold_ms" not in aged["delay"]
        assert aged["families"]["book"]["catching_up"] is False


def test_the_delay_block_carries_the_claim_only_while_behind_or_stale():
    """The market's delay block (node_status markets[m].delay, the tab's counter) is built from client.delay, which
    judges the flag on the averaged delay alone, corrected for clock skew (1.1.0): under a skew the block reads BEHIND
    with the claim and the correction (clock_skew_ms), never UNKNOWN; a block with no watermark has no flag at all."""
    ms = 1_000_000
    c = client(cfg=PROD)
    # a replay: the offset fell 16 s in 2 s of clock; the 5 s average is about 23.9 s, above the delayed limit
    c._market("X").wm_hist.extend([(0, 28_000), (1_000 * ms, 20_000), (2_000 * ms, 12_000)])
    behind = panels.node_delay(c, "X", 2_100 * ms)
    assert behind["available"] is True and behind["state"] == "BEHIND" and behind["catching_up"] is True, behind
    assert 10_000 < behind["delay_ms"] < 30_000 and behind["clock_skew_ms"] is None
    c.skew = dict(c.skew, suspected=True, bad=True, behind_ms=2_500, worst_offset_ms=-2_500)
    skewed = panels.node_delay(c, "X", 2_100 * ms)
    assert skewed["state"] == "BEHIND" and skewed["catching_up"] is True, skewed
    assert skewed["delay_ms"] == behind["delay_ms"] + 2_500 and skewed["clock_skew_ms"] == 2_500
    assert skewed["reason"].startswith("the node feed's delay is") and "UNKNOWN" not in str(skewed)
    # the same block without the skew reads BEHIND with the claim again; a block with no watermark has no flag at all
    c.skew = dict(c.skew, suspected=False, bad=False, behind_ms=0, worst_offset_ms=0)
    assert panels.node_delay(c, "X", 2_100 * ms) == behind
    assert "catching_up" not in panels.node_delay(c, "Y", 2_100 * ms)


STALE_ST = {"family": "book", "state": "STALE", "catching_up": True, "catching_up_hold_ms": 4_000, "delay_ms": 41_200,
            "watermark_block_time_ms": 1_762_000_000_000,
            "delay_window_ms": 5_000, "delayed_after_ms": 10_000, "stale_after_ms": 30_000,
            "reason": "catching up: the feed is replaying what it buffered, so the node's time advances faster than the clock "
                      "(the delay is 41.2 s, 5 s average, and falling)"}
DELAY_BLOCK = {"available": True, "state": "STALE", "catching_up": True, "catching_up_hold_ms": 4_000, "delay_ms": 41_200,
               "current_ms": 20_900, "window_ms": 5_000,
               "delayed_after_ms": 10_000, "stale_after_ms": 30_000, "reason": STALE_ST["reason"]}


def _without_hold(d):
    return {k: v for k, v in d.items() if k != "catching_up_hold_ms"}


def test_a_served_stale_status_and_the_delay_block_drop_the_claim_on_the_same_rule():
    """Past the hold it was served with (catching_up_hold_ms, 4 s here; the plugin's 10 s when the field is missing) the
    family gets the plain reason of its own state (stale, not delayed) and loses the hold field, and the market's delay
    block, which the tab's counter reads, drops the flag with the families on the same number (review of Nov 11; the
    hold since Nov 25)."""
    for age in (4_001, None):
        old = aged_status(STALE_ST, age)
        assert old["catching_up"] is False and old["state"] == "STALE" and "catching_up_hold_ms" not in old
        assert old["reason"] == delay_state(41_200, STALE_ST)[1]
        assert "stale above 30 s" in old["reason"] and "heartbeats don't count" in old["reason"], old["reason"]
    for age in (1_000, 3_500, 3_999):
        assert aged_status(STALE_ST, age) == STALE_ST, age
    plain = _without_hold(STALE_ST)
    assert aged_status(plain, 9_999) == plain and aged_status(plain, 10_001)["catching_up"] is False
    assert aged_status(plain, None)["catching_up"] is False
    # a disconnected feed's dropped claim keeps the "disconnected:" prefix the build gave the status
    down = dict(STALE_ST, connection="disconnected", reason="disconnected: the feed connection is disconnected; " + STALE_ST["reason"])
    old = aged_status(down, 4_001)
    assert old["reason"] == "disconnected: the feed connection is disconnected; " + delay_state(41_200, STALE_ST)[1]
    assert panels.as_of_note("book", old).endswith("; the feed is disconnected")
    view = {"families": {"book": STALE_ST}, "delay": DELAY_BLOCK}
    assert aged_view(view, 3_999)["delay"]["catching_up"] is True
    for age in (4_001, None):
        aged = aged_view(view, age)
        assert aged["delay"]["catching_up"] is False and aged["families"]["book"]["catching_up"] is False, (age, aged["delay"])
        assert "catching_up_hold_ms" not in aged["delay"] and "catching_up_hold_ms" not in aged["families"]["book"]
    bare = {"families": {"book": plain}, "delay": _without_hold(DELAY_BLOCK)}
    assert aged_view(bare, 9_999)["delay"]["catching_up"] is True and aged_view(bare, 10_001)["delay"]["catching_up"] is False


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to run the tab's pure function")
def test_the_tab_drops_the_claim_on_the_served_hold_for_a_stale_family_and_the_delay_block():
    """The tab's ageShown, the same rule as serving.py: a catching-up family held on screen past the hold the plugin
    served beside it (catching_up_hold_ms; 10 s when a status lacks the field) reads its own plain reason (the stale
    wording for STALE, as serving.py words it) and the delay block loses the flag at the same moment."""
    held = {"market": {"node": {"live": {"families": {"book": dict(STALE_ST, catching_up_hold_ms=4_000)},
                                         "delay": dict(DELAY_BLOCK, catching_up_hold_ms=4_000)}}}}
    young = _age_shown(held, 3.5)["market"]["node"]["live"]
    assert young["families"]["book"]["catching_up"] is True and young["delay"]["catching_up"] is True
    assert young["families"]["book"]["reason"] == STALE_ST["reason"]
    old = _age_shown(held, 4.5)["market"]["node"]["live"]
    assert old["families"]["book"]["catching_up"] is False and old["delay"]["catching_up"] is False
    assert old["families"]["book"]["reason"] == delay_state(41_200, STALE_ST)[1], old["families"]["book"]["reason"]
    assert old["families"]["book"]["state"] == "STALE" and old["families"]["book"]["delay_ms"] == 41_200
    # a status without the field is held for 10 s
    bare = {"market": {"node": {"live": {"families": {"book": _without_hold(STALE_ST)}, "delay": _without_hold(DELAY_BLOCK)}}}}
    kept = _age_shown(bare, 9.5)["market"]["node"]["live"]
    assert kept["families"]["book"]["catching_up"] is True and kept["delay"]["catching_up"] is True
    dropped = _age_shown(bare, 10.5)["market"]["node"]["live"]
    assert dropped["families"]["book"]["catching_up"] is False and dropped["delay"]["catching_up"] is False
    assert dropped["families"]["book"]["reason"] == delay_state(41_200, STALE_ST)[1]
    behind = {"market": {"node": {"live": {"families": {"book": _without_hold(dict(STALE_ST, state="BEHIND", delay_ms=15_000))},
                                           "delay": _without_hold(dict(DELAY_BLOCK, state="BEHIND", delay_ms=15_000))}}}}
    assert _age_shown(behind, 9.5)["market"]["node"]["live"]["families"]["book"]["catching_up"] is True
    old = _age_shown(behind, 10.5)["market"]["node"]["live"]
    assert old["families"]["book"]["reason"] == delay_state(15_000, STALE_ST)[1], old["families"]["book"]["reason"]
    assert old["delay"]["catching_up"] is False and old["delay"]["state"] == "BEHIND"
