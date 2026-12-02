"""The tab's side of the delayed-data follow-up (release 1.1.0, the owner's rule of Nov 24): a page that has stopped
receiving snapshots says "no new snapshot for N s" and keeps its values. The two pure blocks this change updates
deliberately, <pure:ageShown> and <pure:snapshotValidity>, are run under node on hand-built payloads shaped by the
shared contract: past the 30 s allowance every node family that isn't REPLAY or INVALID, the delay block (available
or not) and the node connection carry screen_lag_ms with their ages advanced and the state re-judged by the limits,
nothing withheld and no diagnosis in the block; a public field that lapses to delayed is relabelled with its values
kept (market.labelled, the watch's price_status) while a lapse to stale still withholds, the rule
hl_desk.serving_public.age_market applies at serving time; a catching-up claim ends on the served hold; the gate's
limit wording is neutral. Then the two blocks' literals, the name hygiene of the rewritten comments and the bundle."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from helpers import NS, T0, build, make_desk
from test_tab_late_tone import APP, CSS, DIST, _block, _block_spans, _component, _run_block, needs_node

ROOT = Path(__file__).resolve().parent.parent
LIM = {"delay_window_ms": 5_000, "delayed_after_ms": 10_000, "stale_after_ms": 30_000}
SCREEN_LAG_NOTE = "the dashboard has not received a new snapshot since this one; its values stay shown with this label"


def _age_shown(payload: dict, age_s: float) -> dict:
    fn = re.search(r"// <pure:ageShown>.*?\n(.*?)  // </pure:ageShown>", APP, re.S).group(1)
    script = fn + "\nprocess.stdout.write(JSON.stringify(ageShown(" + json.dumps(payload) + ", " + json.dumps(age_s) + ")));\n"
    r = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, timeout=30, check=True)
    return json.loads(r.stdout)


def _validity(cases: dict) -> dict:
    fn = re.search(r"// <pure:snapshotValidity>.*?\n(.*?)  // </pure:snapshotValidity>", APP, re.S).group(1)
    script = fn + "\nconst cases = " + json.dumps(cases) + ";\nconst out = {};\n" + \
        "for (const k in cases) { out[k] = snapshotValidity(...cases[k]); }\nprocess.stdout.write(JSON.stringify(out));\n"
    r = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, timeout=30, check=True)
    return json.loads(r.stdout)


# --- T.1: the node side past the allowance --------------------------------------------------------------

def _node_payload(delay: dict) -> dict:
    fams = {
        "book": dict(LIM, family="book", state="LIVE", delay_ms=2_400, watermark_age_ms=400, source_age_ms=2_400,
                     watermark_block_time_ms=1_764_068_827_000, watermark_block=1_234_175_628),
        "triggers": {"family": "triggers", "state": "LIVE"},
        "flow": dict(LIM, family="flow", state="BEHIND", delay_ms=15_000, catching_up=True, catching_up_hold_ms=6_000,
                     reason="catching up: the feed is replaying what it buffered, so the node's time advances faster than the clock "
                            "(the delay is 15.0 s, 5 s average, and falling)"),
        "bands": {"family": "bands", "state": "STALE", "measuring": True, "reason": "measuring the delay: no timed watermark yet"},
        "depth": {"family": "depth", "state": "INVALID", "reason": "no snapshot yet", "loading": True},
    }
    live = {"provenance": {"mode": "LIVE", "source": "relay"}, "families": fams, "delay": delay, "connection": {"state": "connected"},
            "ladder": {"available": True, "bids": [[1, 2]], "freshness": "LIVE"}, "stops": {"available": False, "reason": "triggers INVALID: x"}}
    return {"served": {"latest": True, "age_s": 0.0}, "market": {"market": "BTC", "node": {"live": live}},
            "node_status": {"live": {"connection": {"state": "connected", "reason": None, "since_wall_ms": 1}, "source": "relay"}}}


@needs_node
def test_t1_node_families_read_no_new_snapshot_past_the_allowance():
    delay = {"available": True, "state": "LIVE", "delay_ms": 2_400, "current_ms": 2_400, "window_ms": 5_000,
             "delayed_after_ms": 10_000, "stale_after_ms": 30_000, "reason": None}
    payload = _node_payload(delay)

    def avail(view):
        return {k: v.get("available") for k, v in view.items() if isinstance(v, dict) and "available" in v}

    at5 = _age_shown(payload, 5.0)["market"]["node"]["live"]
    assert at5["families"]["book"]["state"] == "LIVE" and at5["families"]["book"]["delay_ms"] == 7_400 and at5["families"]["book"]["aged_by_ms"] == 5_000
    assert at5["families"]["flow"]["catching_up"] is True                     # within the served hold (6 s)
    assert at5["delay"]["state"] == "LIVE" and at5["delay"]["delay_ms"] == 7_400
    assert "screen_lag_ms" not in json.dumps(_age_shown(payload, 5.0))
    at65 = _age_shown(payload, 6.5)["market"]["node"]["live"]
    assert at65["families"]["flow"]["catching_up"] is False and at65["families"]["flow"]["state"] == "BEHIND"
    assert at65["families"]["flow"]["reason"] == "the node feed's delay is 15.0 s (5 s average; delayed above 10 s)"
    assert at65["families"]["flow"]["delay_ms"] == 15_000                     # a BEHIND figure is as served within the allowance
    at299 = _age_shown(payload, 29.9)["market"]["node"]["live"]
    assert at299["families"]["book"]["state"] == "LIVE" and at299["delay"]["state"] == "LIVE" and at299["delay"]["delay_ms"] == 32_300
    assert "screen_lag_ms" not in json.dumps(at299)
    out = _age_shown(payload, 31.0)
    v = out["market"]["node"]["live"]
    book = v["families"]["book"]
    assert book["state"] == "STALE" and book["delay_ms"] == 33_400 and book["screen_lag_ms"] == 31_000 and book["aged_by_ms"] == 31_000
    assert book["watermark_age_ms"] == 31_400 and book["source_age_ms"] == 33_400 and book["catching_up"] is False
    assert book["reason"].startswith("no new snapshot for 31 s: " + SCREEN_LAG_NOTE + "; the figures are as built")
    assert "up to 33.4 s (5 s average; stale above 30 s)" in book["reason"]
    for word in ("busy", "Start/Stop", "background", "while on screen", "shown as current"):
        assert word not in json.dumps(out), word                               # no diagnosis in the pure block
    flow = v["families"]["flow"]
    assert flow["state"] == "STALE" and flow["screen_lag_ms"] == 31_000 and flow["catching_up"] is False and flow["delay_ms"] == 46_000
    assert "up to 46.0 s (5 s average; stale above 30 s)" in flow["reason"]
    bands = v["families"]["bands"]
    assert bands["state"] == "STALE" and bands["screen_lag_ms"] == 31_000 and "delay_ms" not in bands and bands["measuring"] is True
    assert bands["reason"] == "no new snapshot for 31 s: " + SCREEN_LAG_NOTE + "; the figures are as built"
    trig = v["families"]["triggers"]
    assert trig["state"] == "BEHIND" and trig["screen_lag_ms"] == 31_000 and trig["reason"] == bands["reason"]
    assert v["families"]["depth"] == payload["market"]["node"]["live"]["families"]["depth"]     # INVALID: untouched
    d = v["delay"]
    assert d["state"] == "STALE" and d["screen_lag_ms"] == 31_000 and d["delay_ms"] == 33_400 and d["current_ms"] == 33_400
    assert d["available"] is True and d["reason"] == book["reason"] and d["catching_up"] is False
    conn = out["node_status"]["live"]["connection"]
    assert conn["screen_lag_ms"] == 31_000 and conn["state"] == "connected" and conn["since_wall_ms"] == 1
    assert out["node_status"]["live"]["source"] == "relay" and v["connection"] == {"state": "connected"}
    assert avail(v) == avail(payload["market"]["node"]["live"])               # nothing becomes unavailable
    assert v["ladder"] == payload["market"]["node"]["live"]["ladder"]
    # the label functions on the aged statuses: the chip, the strip word and the tooltip's first line
    assert _run_block([["lateLabel", book["state"], book], ["lateWord", book["state"], book], ["lateHead", "book", book["state"], book],
                       ["lateLabel", bands["state"], bands], ["lateLabel", trig["state"], trig], ["lateHead", "triggers", trig["state"], trig],
                       ["lateLabel", d["state"], d], ["lateWord", d["state"], d]]) == \
        ["no new snapshot for 31 s", "no new snapshot", "book: no new snapshot (STALE)", "no new snapshot for 31 s",
         "no new snapshot for 31 s", "triggers: no new snapshot (BEHIND)", "no new snapshot for 31 s", "no new snapshot"]


@needs_node
def test_t1_an_unavailable_delay_block_carries_the_lag_too():
    delay = {"available": False, "measuring": True, "reason": "measuring the delay: no timed watermark from this source yet",
             "window_ms": 5_000, "delayed_after_ms": 10_000, "stale_after_ms": 30_000}
    payload = _node_payload(delay)
    assert _age_shown(payload, 5.0)["market"]["node"]["live"]["delay"] == delay
    d = _age_shown(payload, 31.0)["market"]["node"]["live"]["delay"]
    assert d["screen_lag_ms"] == 31_000 and d["available"] is False and d["measuring"] is True and d["reason"] == delay["reason"]
    assert "delay_ms" not in d and "state" not in d
    assert _run_block([["lateLabel", "STALE", {"measuring": True, "screen_lag_ms": 31_000}]]) == ["no new snapshot for 31 s"]
    # a payload without a node connection block keeps its shape
    bare = {"served": {"latest": True, "age_s": 0.0}, "market": {"market": "BTC", "node": {"live": {"families": {"book": dict(LIM, state="LIVE", delay_ms=100)}}}}}
    out = _age_shown(bare, 31.0)
    assert "node_status" not in out and out["market"]["node"]["live"]["families"]["book"]["screen_lag_ms"] == 31_000
    assert "delay" not in out["market"]["node"]["live"]


@needs_node
def test_the_stall_reproduction_reads_no_new_snapshot():
    """The owner's stall (a snapshot route held 56 s): at 32.0 s on screen the old capture read the triggers chip as "delayed,
    33 s" with a STALE tooltip, as if the node were behind. With the same figures (book and triggers LIVE at build, the
    5 s average 1.4 s) the chips read "no new snapshot for 32 s", the strip word is "no new snapshot" and nothing
    becomes unavailable."""
    fam = dict(LIM, state="LIVE", delay_ms=1_400, watermark_age_ms=400, source_age_ms=1_900, watermark_block=1_234_175_628,
               watermark_block_time_ms=1_764_068_827_938)
    live = {"provenance": {"mode": "LIVE"}, "families": {"book": dict(fam, family="book"), "triggers": dict(fam, family="triggers")},
            "delay": {"available": True, "state": "LIVE", "delay_ms": 1_400, "current_ms": 1_400, "window_ms": 5_000, "delayed_after_ms": 10_000,
                      "stale_after_ms": 30_000, "reason": None},
            "stops": {"available": True, "clusters": []}, "ladder": {"available": True, "bids": []}}
    out = _age_shown({"market": {"market": "BTC", "node": {"live": live}}, "node_status": {"live": {"connection": {"state": "connected"}}}}, 32.0)
    v = out["market"]["node"]["live"]
    for name in ("book", "triggers"):
        st = v["families"][name]
        assert st["state"] == "STALE" and st["delay_ms"] == 33_400 and st["screen_lag_ms"] == 32_000
        assert _run_block([["lateLabel", st["state"], st], ["lateHead", name, st["state"], st]]) == \
            ["no new snapshot for 32 s", name + ": no new snapshot (STALE)"]
    assert _run_block([["lateWord", v["delay"]["state"], v["delay"]]]) == ["no new snapshot"]
    assert v["delay"]["delay_ms"] == 33_400 and v["stops"]["available"] is True and v["ladder"]["available"] is True
    assert out["node_status"]["live"]["connection"] == {"state": "connected", "screen_lag_ms": 32_000}


# --- T.2: the public side, relabel against withhold -----------------------------------------------------

TRADES = {"field": "trades", "status": "fresh", "progress_age_s": 0.5, "max_age_s": 60.0, "source_age_s": 40.0, "source_max_age_s": 65.0,
          "clock_bound_s": 0.05}
BOOK_FAST = {"field": "book_fast", "status": "fresh", "progress_age_s": 0.2, "max_age_s": 3.0, "source_age_s": 0.3, "source_max_age_s": 5.0,
             "clock_bound_s": 0.05}
CARD = {"market": "BTC", "window_s": 900, "tick_s": 15, "tick_ms": 1_000, "regime": {"value": "ABSORBING"},
        "numbers": {"move_bps": {"value": 1.5}, "volume_usd": {"value": 100.0}}}
WATCH = {"price": 100.0, "price_from": "last_trade", "flow": {"value": 1}, "verdict": {"label": "MIDDLE", "tone": "warning", "text": "mid-range"},
         "range_24h": {"state": "ready", "position_pct": 50.0}}


def _public_market() -> dict:
    return {"market": "BTC", "freshness": {"trades": dict(TRADES), "book_fast": dict(BOOK_FAST)},
            "book": {"top": {"best_bid": {"value": 100.0, "unit": "USD"}, "best_ask": {"value": 100.1, "unit": "USD"}, "book_time_ms": 1}},
            "flow": {"values": {"volume": {"value": 1, "unit": "USD"}}, "cvd": {"buckets": [{"buy_usd": 1}]}, "large_prints": {"count": 2}},
            "deck": {"card": dict(CARD), "watch": dict(WATCH)},
            "wallets": {"5m": {"window_min": 5, "buyers": [{"address": "0x1"}], "sellers": []}},
            "chart": {"price_lines": [{"kind": "best_bid", "px": 100.0}, {"kind": "last_trade", "px": 100.0}]}}


@needs_node
def test_t2_a_lapse_to_delayed_relabels_and_a_lapse_to_stale_withholds():
    from hl_desk.serving_public import age_market
    m0 = _public_market()
    payload = {"served": {"latest": True, "age_s": 0.0}, "market": m0,
               "deck": {"HYPE": {"trades_freshness": dict(TRADES), "card": dict(CARD, market="HYPE"), "watch": dict(WATCH)}}}
    same = _age_shown(payload, 5.0)                                            # within the allowance: nothing re-judged
    assert "labelled" not in same["market"] and "unavailable" not in same["market"]
    assert {k: f["status"] for k, f in same["market"]["freshness"].items()} == {"trades": "fresh", "book_fast": "fresh"}
    assert same["market"]["freshness"]["trades"]["source_age_s"] == 45.0 and same["deck"]["HYPE"]["card"] == dict(CARD, market="HYPE")
    out = _age_shown(payload, 31.0)
    late = out["market"]
    fr = late["freshness"]
    # trades: source time 71.0 s > 65 s, progress 31.5 s < 60 s: relabelled delayed, the values kept
    assert fr["trades"]["status"] == "delayed" and fr["trades"]["aged_by_s"] == 31.0
    assert fr["trades"]["reason"] == "source time 71.0 s old (max 65 s with a 0.05 s clock bound); no new snapshot for 31 s"
    assert late["labelled"] == [{"field": "trades", "status": "delayed", "reason": fr["trades"]["reason"]}]
    assert late["flow"] == m0["flow"] and late["deck"]["card"] == CARD and late["wallets"] == m0["wallets"]
    assert late["deck"]["watch"]["price"] == 100.0 and late["deck"]["watch"]["price_status"] == "delayed"
    assert late["deck"]["watch"]["price_status_reason"] == fr["trades"]["reason"] and late["deck"]["watch"]["verdict"] == WATCH["verdict"]
    # book_fast: no progress for 31.2 s (max 3 s): withheld with the reason, exactly as before
    assert fr["book_fast"]["status"] == "stale" and fr["book_fast"]["reason"] == "no progress for 31.2 s (max 3 s); no new snapshot for 31 s"
    assert late["book"]["top"]["best_bid"]["value"] is None and late["book"]["top"]["best_bid"]["reason"].startswith("book_fast stale: no progress for 31.2 s")
    assert [u["field"] for u in late["unavailable"]] == ["book_fast"]
    assert [ln["kind"] for ln in late["chart"]["price_lines"]] == ["last_trade"] and late["chart"]["price_lines_withheld"][0]["kind"] == "best_bid"
    # the Flow Deck summary of another market: the card whole, its trades status delayed, its watch's price labelled
    hype = out["deck"]["HYPE"]
    assert hype["card"] == dict(CARD, market="HYPE") and hype["trades_freshness"]["status"] == "delayed"
    assert hype["trades_freshness"]["reason"].endswith("; no new snapshot for 31 s")
    assert hype["watch"]["price"] == 100.0 and hype["watch"]["price_status"] == "delayed" and hype["watch"]["price_status_reason"] == hype["trades_freshness"]["reason"]
    # a watch whose price comes from the fast book loses it (stale), and a book_fast relabel would label it instead
    bf_watch = dict(WATCH, price_from="book_fast")
    p2 = {"served": payload["served"], "market": dict(m0, deck={"card": dict(CARD), "watch": bf_watch}),
          "deck": {"HYPE": {"trades_freshness": dict(TRADES), "book_fast_freshness": dict(BOOK_FAST), "card": dict(CARD, market="HYPE"), "watch": dict(bf_watch)}}}
    o2 = _age_shown(p2, 31.0)
    assert o2["market"]["deck"]["watch"]["price"] is None and "book_fast stale" in o2["market"]["deck"]["watch"]["price_reason"]
    assert "price_status" not in o2["market"]["deck"]["watch"] and o2["deck"]["HYPE"]["watch"]["price"] is None
    p3 = {"served": payload["served"], "market": dict(m0, freshness={"trades": dict(TRADES), "book_fast": dict(BOOK_FAST, max_age_s=60.0, source_age_s=40.0)},
                                                       deck={"card": dict(CARD), "watch": bf_watch})}
    w3 = _age_shown(p3, 31.0)["market"]["deck"]["watch"]
    assert w3["price"] == 100.0 and w3["price_status"] == "delayed" and w3["price_status_reason"].startswith("source time 71.0 s old (max 5 s")
    # the served tools' rule gives the same statuses, the same labelled fields and the same price label
    py = age_market(m0, 31.0, "no new snapshot for 31 s")
    assert {k: v["status"] for k, v in py["freshness"].items()} == {k: v["status"] for k, v in fr.items()}
    assert {l["field"] for l in py["labelled"]} == {l["field"] for l in late["labelled"]} == {"trades"}
    assert [u["field"] for u in py["unavailable"]] == ["book_fast"]
    assert py["deck"]["watch"]["price"] == 100.0 and py["deck"]["watch"]["price_status"] == "delayed"
    assert py["book"]["top"]["best_bid"]["value"] is None and py["flow"]["values"]["volume"]["value"] == 1


@needs_node
def test_t2_a_field_shown_delayed_or_unverified_at_build_is_withheld_once_its_progress_stops():
    """A field delayed (or clock-unverified) at build keeps its values on screen, so once its progress age passes its max
    age on a held snapshot it is withheld as the tools withhold it (its entry moves from labelled to unavailable); its
    source time is never re-judged (the label already says so); a watch price from that field is withheld with no
    price_status. Compared with serving_public.age_market field by field (a review of Nov 25)."""
    from hl_desk.serving_public import age_market
    bf = dict(BOOK_FAST, status="delayed", values="shown", reason="source time is 31.0 s old (limit 5 s, clock bound 0.050 s): the feed is advancing but behind")
    tr = dict(TRADES, status="delayed", values="shown", reason="source time is 70.0 s old (limit 65 s, clock bound 0.050 s): the feed is advancing but behind")
    sf4 = {"field": "nSigFigs=4", "status": "unverified", "values": "shown", "progress_age_s": 1.0, "max_age_s": 15.0, "source_age_s": 19.99,
           "source_max_age_s": 20.0, "clock_bound_s": 0.05, "reason": "source age 19.99 s is within the clock bound (0.050 s) of its 20.0 s limit"}
    labelled = [{"field": f["field"], "status": f["status"], "reason": f["reason"]} for f in (bf, tr, sf4)]
    bf_watch = dict(WATCH, price_from="book_fast", price_status="delayed", price_status_reason=bf["reason"])
    m0 = dict(_public_market(), freshness={"trades": tr, "book_fast": bf, "book_sf4": sf4}, labelled=labelled, unavailable=[],
              deck={"card": dict(CARD), "watch": dict(bf_watch)})
    m0["book"] = dict(m0["book"], ladders={"nSigFigs=4": {"bids": [[1, 2]], "asks": [[3, 4]], "freshness": sf4}})
    payload = {"served": {"latest": True, "age_s": 0.0}, "market": m0,
               "deck": {"HYPE": {"trades_freshness": dict(tr), "book_fast_freshness": dict(bf), "card": dict(CARD, market="HYPE"), "watch": dict(bf_watch)}}}
    same = _age_shown(payload, 5.0)["market"]                                  # within the allowance: as built, ages advanced
    assert {k: f["status"] for k, f in same["freshness"].items()} == {"trades": "delayed", "book_fast": "delayed", "book_sf4": "unverified"}
    assert same["deck"]["watch"]["price"] == 100.0 and same["deck"]["watch"]["price_status"] == "delayed" and same["labelled"] == labelled
    out = _age_shown(payload, 31.0)
    late = out["market"]
    fr = late["freshness"]
    # book_fast: no progress for 31.2 s (max 3 s) and nSigFigs=4: 32.0 s (max 15 s) read stale, withheld, out of labelled;
    # trades: 31.5 s < 60 s, still delayed with its build-time reason (never re-judged on its source time)
    assert fr["book_fast"]["status"] == "stale" and fr["book_fast"]["values"] == "withheld"
    assert fr["book_fast"]["reason"] == "no progress for 31.2 s (max 3 s); no new snapshot for 31 s"
    assert fr["book_sf4"]["status"] == "stale" and fr["book_sf4"]["values"] == "withheld"
    assert fr["trades"] == dict(tr, aged_by_s=31.0, progress_age_s=31.5, source_age_s=71.0)
    assert late["book"]["top"]["best_bid"]["value"] is None and late["book"]["top"]["best_bid"]["reason"].startswith("book_fast stale: no progress for 31.2 s")
    assert late["book"]["ladders"]["nSigFigs=4"] == {"reason": "nSigFigs=4 stale: no progress for 32.0 s (max 15 s); no new snapshot for 31 s"}
    assert [l["field"] for l in late["labelled"]] == ["trades"] and sorted(u["field"] for u in late["unavailable"]) == ["book_fast", "nSigFigs=4"]
    w = late["deck"]["watch"]
    assert w["price"] is None and w["price_reason"].startswith("book_fast stale:") and "price_status" not in w and "price_status_reason" not in w
    hype = out["deck"]["HYPE"]
    assert hype["watch"]["price"] is None and "price_status" not in hype["watch"] and hype["trades_freshness"]["status"] == "delayed"
    assert hype["book_fast_freshness"]["status"] == "stale" and hype["card"] == dict(CARD, market="HYPE")
    # the served tools' rule, field by field
    py = age_market(m0, 31.0, "no new snapshot for 31 s")
    assert {k: v["status"] for k, v in py["freshness"].items()} == {k: v["status"] for k, v in fr.items()}
    assert {k: v["values"] for k, v in py["freshness"].items()} == {k: v["values"] for k, v in fr.items()}
    assert [l["field"] for l in py["labelled"]] == [l["field"] for l in late["labelled"]]
    assert sorted(u["field"] for u in py["unavailable"]) == sorted(u["field"] for u in late["unavailable"])
    assert py["deck"]["watch"]["price"] is None and "price_status" not in py["deck"]["watch"]
    # the one wording apart from the separator before the suffix (", " served, "; " on screen)
    assert py["book"]["ladders"]["nSigFigs=4"]["reason"].replace(", no new snapshot", "; no new snapshot") == late["book"]["ladders"]["nSigFigs=4"]["reason"]
    assert py["book"]["top"]["best_bid"]["value"] is None


@needs_node
def test_t2_the_context_lapse_uses_the_same_suffix():
    ctx = {"field": "activeAssetCtx", "status": "unverified", "progress_age_s": 1.0, "max_age_s": 20.0}
    m = {"market": "BTC", "freshness": {"ctx": ctx}, "context": {"mark": {"value": 1.0, "unit": "USD", "status": "unverified", "received_age_s": 1.0}}}
    out = _age_shown({"served": {"latest": True, "age_s": 0.0}, "market": m}, 31.0)["market"]
    assert out["context"]["mark"]["value"] is None and out["context"]["mark"]["reason"].endswith("(no progress for 32.0 s, max age 20 s); no new snapshot for 31 s")
    # the context's own rule stands when its block carries values "shown" (1.5.0): ageMarket leaves ctx to ageContext
    m2 = dict(m, freshness={"ctx": dict(ctx, values="shown")}, unavailable=[{"field": "activeAssetCtx", "status": "unverified", "reason": "x"}])
    out2 = _age_shown({"served": {"latest": True, "age_s": 0.0}, "market": m2}, 31.0)["market"]
    assert out2["context"]["mark"]["reason"] == out["context"]["mark"]["reason"] and out2["freshness"]["ctx"]["status"] == "unverified"
    assert out2["unavailable"] == [{"field": "activeAssetCtx", "status": "unverified", "reason": out2["freshness"]["ctx"]["reason"]}]


@needs_node
def test_t2_a_withhold_on_screen_marks_the_block_withheld_and_not_advancing():
    """The 31 s case of a review of Dec 1: a field shown delayed at build whose progress age passes its max age on screen
    reads stale with values "withheld" AND feed_advancing false, so the block agrees with the values it comes with; the
    context block says the same once its receipt age passes the max age (its values null); a relabel (trades, fresh to
    delayed) keeps feed_advancing true with values "shown"; and serving_public.age_market says the same, block by block."""
    from hl_desk.serving_public import age_market
    bf = dict(BOOK_FAST, status="delayed", values="shown", feed_advancing=True, progress_age_s=0.5, max_age_s=30.0, reason="d")
    tr = dict(TRADES, values="shown", feed_advancing=True)      # fresh at build: relabelled delayed at 31 s (71.0 s > 65 s)
    ctx = {"field": "activeAssetCtx", "status": "unverified", "values": "shown", "feed_advancing": True, "progress_age_s": 1.0, "max_age_s": 20.0}
    m0 = dict(_public_market(), freshness={"trades": tr, "book_fast": bf, "ctx": ctx},
              labelled=[{"field": "book_fast", "status": "delayed", "reason": "d"}],
              unavailable=[{"field": "activeAssetCtx", "status": "unverified", "reason": "x"}],
              context={"mark": {"value": 1.0, "unit": "USD", "status": "unverified", "received_age_s": 1.0}})
    payload = {"served": {"latest": True, "age_s": 0.0}, "market": m0}

    def flags(fr):
        return {k: (v["status"], v["values"], v["feed_advancing"]) for k, v in fr.items()}

    same = _age_shown(payload, 5.0)["market"]                                  # within the allowance: as built, ages advanced
    assert flags(same["freshness"]) == {"trades": ("fresh", "shown", True), "book_fast": ("delayed", "shown", True), "ctx": ("unverified", "shown", True)}
    assert same["context"]["mark"]["value"] == 1.0 and same["freshness"]["book_fast"]["progress_age_s"] == 5.5
    late = _age_shown(payload, 31.0)["market"]
    fr = late["freshness"]
    assert flags(fr) == {"trades": ("delayed", "shown", True), "book_fast": ("stale", "withheld", False), "ctx": ("unverified", "withheld", False)}
    assert fr["book_fast"]["progress_age_s"] == 31.5 and fr["book_fast"]["max_age_s"] == 30.0 and fr["ctx"]["progress_age_s"] == 32.0
    assert late["book"]["top"]["best_bid"]["value"] is None and late["context"]["mark"]["value"] is None
    py = age_market(m0, 31.0, "no new snapshot for 31 s")
    assert flags(py["freshness"]) == flags(fr)
    assert {k: v["progress_age_s"] for k, v in py["freshness"].items()} == {k: v["progress_age_s"] for k, v in fr.items()}
    assert [l["field"] for l in py["labelled"]] == [l["field"] for l in late["labelled"]] == ["trades"]
    assert sorted(u["field"] for u in py["unavailable"]) == sorted(u["field"] for u in late["unavailable"]) == ["activeAssetCtx", "book_fast"]
    assert py["book"]["top"]["best_bid"]["value"] is None and py["context"]["mark"]["value"] is None
    # A context of nulls (the build after on_ctx({"ctx": {}}), a re-check of Dec 2): the build's block says values "shown"
    # beside null values with their own reasons, and the tab judged the block on the measurements, so it kept saying
    # values "shown", feed_advancing true past the max age while the tools withheld. The ctx block, its unavailable entry
    # and the nulls' reasons now follow the values' rule whether or not a measurement is non-null: block by block with
    # age_market at 5 s (the receipt-only reason restated) and at 31 s (withheld), the suffix separator the one wording apart.
    desk = make_desk(markets=("BTC",))
    desk.markets["BTC"].on_connect(1)
    desk.markets["BTC"].on_ctx({"coin": "BTC", "ctx": {}}, 0, T0)
    m1 = build(desk, int(0.4 * NS))["markets"]["BTC"]
    f1 = m1["freshness"]["ctx"]
    assert (f1["status"], f1["values"], f1["feed_advancing"], f1["progress_age_s"], f1["max_age_s"]) == ("unverified", "shown", True, 0.4, 20.0)
    assert m1["context"]["mark"] == {"value": None, "unit": "USD", "reason": "unavailable"}
    p1 = {"served": {"latest": True, "age_s": 0.0}, "market": m1}

    def ctx_view(mk):
        sep = lambda s: s.replace(", no new snapshot", "; no new snapshot")        # noqa: E731
        f = mk["freshness"]["ctx"]
        return {"flags": (f["status"], f["values"], f["feed_advancing"]), "progress_age_s": f["progress_age_s"], "reason": sep(f["reason"]),
                "unavailable": [dict(u, reason=sep(u["reason"])) for u in mk["unavailable"] if u["field"] == "activeAssetCtx"],
                "labelled": [l for l in mk["labelled"] if l["field"] == "activeAssetCtx"],
                "context": {k: (dict(v, reason=sep(v["reason"])) if isinstance(v, dict) and "reason" in v else v) for k, v in mk["context"].items()}}

    for age in (5.0, 31.0):
        tab, served = ctx_view(_age_shown(p1, age)["market"]), ctx_view(age_market(m1, age, "no new snapshot for %d s" % age))
        assert tab == served, (age, tab, served)
    five = ctx_view(_age_shown(p1, 5.0)["market"])
    assert five["flags"] == ("unverified", "shown", True) and five["progress_age_s"] == 5.4
    assert five["reason"] == "activeAssetCtx carries no source timestamp, so its source age is unknown (a changed value was received 5.4 s ago)"
    assert five["unavailable"] == [{"field": "activeAssetCtx", "status": "unverified", "reason": five["reason"]}]
    assert five["context"]["mark"] == {"value": None, "unit": "USD", "reason": "unavailable"}         # a null keeps its own reason
    assert five["context"]["mid"]["reason"] == "midPx absent"
    late = ctx_view(_age_shown(p1, 31.0)["market"])
    assert late["flags"] == ("unverified", "withheld", False) and late["progress_age_s"] == 31.4
    assert late["reason"] == ("no changed context for longer than the max age (no source time; cadence undocumented) "
                              "(no progress for 31.4 s, max age 20 s); no new snapshot for 31 s")
    assert late["unavailable"] == [{"field": "activeAssetCtx", "status": "unverified", "reason": late["reason"]}] and late["labelled"] == []
    assert late["context"]["mark"] == {"value": None, "unit": "USD", "reason": "activeAssetCtx unverified: " + late["reason"]}
    assert all(v["value"] is None and v["reason"] == late["context"]["mark"]["reason"] for k, v in late["context"].items() if k != "units_note")
    # within the allowance the tab keeps the snapshot as built past the max age (the owner, Nov 10); the tools withhold
    held = _age_shown(p1, 25.0)["market"]["freshness"]["ctx"]
    assert (held["values"], held["feed_advancing"], held["progress_age_s"]) == ("shown", True, 25.4)
    assert age_market(m1, 25.0, "no new snapshot for 25 s")["freshness"]["ctx"]["values"] == "withheld"


@needs_node
def test_t2_a_source_age_within_the_clock_bound_of_its_limit_reads_unverified_on_screen():
    """A fresh field re-judged on screen takes the build's label (a review of Dec 1): with the trades' source age 3.5 s at
    build, limit 35 s and bound 0.5 s, 31.5 s on screen puts it at 35.0 s, within the bound of the limit: "unverified" with
    the clock reason, values kept, listed in labelled, the watch price labelled; 32.1 s (35.6 s) is past the limit by more
    than the bound: "delayed". serving_public.age_market gives the same label and reason at the same age."""
    from hl_desk.serving_public import age_market
    tr = {"field": "trades", "status": "fresh", "values": "shown", "feed_advancing": True, "progress_age_s": 0.5, "max_age_s": 60.0,
          "source_age_s": 3.5, "source_max_age_s": 35.0, "clock_bound_s": 0.5}
    m0 = dict(_public_market(), freshness={"trades": tr})
    payload = {"served": {"latest": True, "age_s": 0.0}, "market": m0,
               "deck": {"HYPE": {"trades_freshness": dict(tr), "card": dict(CARD, market="HYPE"), "watch": dict(WATCH)}}}
    assert _age_shown(payload, 31.0)["market"]["freshness"]["trades"]["status"] == "fresh"       # 34.5 + 0.5 = 35.0: at the limit, not past it
    for age, status, head in ((31.5, "unverified", "source age 35.0 s is within the clock bound (0.500 s) of its 35.0 s limit"),
                              (32.1, "delayed", "source time 35.6 s old (max 35 s with a 0.5 s clock bound)")):
        when = "no new snapshot for 32 s"
        out = _age_shown(payload, age)
        f = out["market"]["freshness"]["trades"]
        assert f["status"] == status and f["values"] == "shown" and f["feed_advancing"] is True, (age, f)
        assert f["reason"] == head + "; " + when, f["reason"]
        assert out["market"]["labelled"] == [{"field": "trades", "status": status, "reason": f["reason"]}] and "unavailable" not in out["market"]
        assert out["market"]["flow"] == m0["flow"] and out["market"]["deck"]["card"] == CARD
        w = out["market"]["deck"]["watch"]
        assert w["price"] == 100.0 and w["price_status"] == status and w["price_status_reason"] == f["reason"]
        hype = out["deck"]["HYPE"]
        assert hype["trades_freshness"]["status"] == status and hype["watch"]["price_status"] == status and hype["card"] == dict(CARD, market="HYPE")
        py = age_market(m0, age, when)["freshness"]["trades"]
        assert py["status"] == status and py["values"] == "shown" and py["feed_advancing"] is True
        assert py["reason"].replace(", no new snapshot", "; no new snapshot") == f["reason"]


# --- T.4: the gate's limit wording ------------------------------------------------------------------------

@needs_node
def test_t4_the_gate_says_no_new_snapshot_without_a_diagnosis():
    p = {"served": {"latest": True, "age_s": 0.3}, "market": {"market": "BTC", "freshness": {}}, "deck": {}}
    out = _validity({
        "within": [p, 1000.0, 1050.0, 5],
        "held_32s": [p, 1000.0, 33000.0, 5],
        "held_1050s": [p, 1000.0, 1_051_000.0, 5],
        "historical": [dict(p, served={"latest": False, "age_s": 0.3}), 1000.0, 1050.0, 5],
        "no_request_time": [p, None, 1050.0, 5],
        "production_31s": [p, 1000.0, 31_800.0, 30],
    })
    assert out["within"] == {"ok": True, "age": 0.35}
    for key, n in (("held_32s", "32"), ("held_1050s", "1050")):
        r = out[key]
        assert r["ok"] is False and r["reason"].startswith("no new snapshot for " + n + " s: the one on screen was built about " + n + ".3 s ago")
        assert "(limit 5 s)" in r["reason"] and r["reason"].endswith("; its values stay shown with this label")
        for word in ("busy", "Start/Stop", "shown as current", "background"):
            assert word not in r["reason"], word
    assert out["production_31s"]["ok"] is False and out["production_31s"]["reason"].startswith("no new snapshot for 31 s") and "(limit 30 s)" in out["production_31s"]["reason"]
    assert out["historical"] == {"ok": False, "reason": "this answer isn't the latest snapshot, so it isn't shown as current"}
    assert out["no_request_time"] == {"ok": False, "reason": "the snapshot's age when served or the time it was requested is unknown, so it isn't shown as current"}


# --- T.6: the two updated blocks' literals and the name hygiene --------------------------------------------

def _comment_lines(text: str) -> list:
    return [ln.strip() for ln in text.splitlines() if ln.strip().startswith("//")]


# A rewritten comment names "the owner" or "a review": no capitalised given name in the forms the old lines used
# ("(Name, Nov 10)", "(Name)", "Name's review", "Name h1 review", "30 s, Name:").
NAMED = re.compile(r"\(([A-Z][a-z]+), Nov|\(([A-Z][a-z]+)\)|\b([A-Z][a-z]+)'s review|\b([A-Z][a-z]+) h1 review|30 s, ([A-Z][a-z]+):")


def test_t6_the_updated_blocks_pin_their_constants_and_words():
    age = _block(APP, "ageShown")
    val = _block(APP, "snapshotValidity")
    assert "    const SCREEN_LAG_S = 30;" in age and "    const HOLD_DEFAULT_MS = 10000;" in age
    assert "    const SCREEN_ALLOWANCE_S = 30;" in val
    assert "  const LATEST_MAX_S = 30;" in APP
    i = APP.index("  const LATEST_MAX_S = 30;")
    assert not any(a <= i < b for a, b in _block_spans(APP))
    # the one sentence, twice: the block's own copy and the renderer's constant (LateLine's tooltip), identical
    assert APP.count(SCREEN_LAG_NOTE) == 2
    lines = [ln.strip() for ln in APP.splitlines() if ln.strip().startswith("const SCREEN_LAG_NOTE = ")]
    assert len(lines) == 2 and lines[0] == lines[1] == 'const SCREEN_LAG_NOTE = "' + SCREEN_LAG_NOTE + '";'
    assert sum(1 for a, b in _block_spans(APP) if any(a <= m.start() < b for m in re.finditer(re.escape(lines[0]), APP))) == 1
    assert '"no new snapshot for "' in age and '"no new snapshot for "' in val and '"; no new snapshot for "' in _component("lateNote")
    assert "catching_up_hold_ms" in age and "screen_lag_ms" in age and "labelled" in age and "price_status" in age
    assert 'reason: l[1] + "; " + when' in age and '" s, max age " + f0.max_age_s + " s); " + when' in age
    # the lapse gate (a review of Nov 25): every shown field on its progress, a fresh one on its source time, ctx apart
    assert 'const shown = f.values === undefined ? f.status === "fresh" : f.values === "shown";' in age
    assert 'if (f.status !== "fresh") return null;' in age and 'if (k === "ctx") return;' in age
    # the source-time rule is the build's (a review of Dec 1): past the limit by more than the bound delayed, within the
    # bound of it unverified; only stale withholds, and a withheld block says values withheld, feed_advancing false
    assert 'if (est - b > f.source_max_age_s) {' in age and 'if (est + b > f.source_max_age_s) {' in age
    assert '" s) of its " + f.source_max_age_s.toFixed(1) + " s limit"' in age
    assert 'values: l[0] === "stale" ? "withheld" : "shown"' in age and 'if (l[0] === "stale") o.feed_advancing = false;' in age
    assert '(l[0] === "stale" ? withholds : relabels)[k]' in age and '=== "delayed" ? relabels' not in age
    assert 'if (lapsed) { fr2.ctx.values = "withheld"; fr2.ctx.feed_advancing = false; }' in age
    # the context block is judged on the build's block, never on the measurements (a re-check of Dec 2): a context of
    # nulls is withheld, listed and restated as a context with numbers is, and the block's reasons are the tools' words
    assert "function ageContext(ms, f0) {" in age and "out.market = ageContext(ageMarket(m), (m.freshness || {}).ctx);" in age
    assert ('const shownCtx = f0.status === "unverified" && NUM(f0.progress_age_s) && NUM(f0.max_age_s) && '
            "f0.progress_age_s <= f0.max_age_s;") in age
    assert "if (!shown.length) return ms;" not in age and "function ageContext(ms) {" not in age
    assert 'const gone = lapsed ? field + " unverified: " + reason : null;' in age and "if (lapsed) out2.context = withhold(ctx0, gone);" in age
    assert '" carries no source timestamp, so its source age is unknown (a changed value was received " + prog.toFixed(1) + " s ago)"' in age
    assert '" carries no source timestamp; a changed value was received " + age.toFixed(1) + " s ago"' in age
    assert ".concat([{ field: field, status: \"unverified\", reason: reason }])" in age
    assert 'values: l[0] === "delayed" ? "shown" : "withheld"' not in age
    assert "delete o.price_status; delete o.price_status_reason;" in age
    assert 'f.status !== "fresh" || !screenLag' not in age
    for gone in ("ageS > 3", "after 3 s", "Snapshot on screen: ", "while on screen", "check the plugin's Start/Stop"):
        assert gone not in APP, gone
    assert "the fast book's 3 s" in age                                        # the true sentence stays
    for blk in (age, val):
        for word in ("busy", "Start/Stop", "background"):
            assert word not in blk, word                                       # the diagnosis lives in the renderer
        assert not re.search(r"(?<![A-Za-z0-9_.])(isNum|h|g)\(", blk)        # the blocks define NUM and render nothing
    for text in (age, val, _component("DelayBar"), _component("NodeStrip"), _component("CollectorBox"), _component("NodeBrief"),
                 _component("delayNote"), _component("Unavailable"), _component("bookInvalid")):
        for ln in _comment_lines(text):
            assert not NAMED.search(ln), ln
    assert "(the owner, Nov 10" in age and "Since Nov 8 (the owner)" in val and "(a review, B2)" in age


# --- T.7: the bundle ---------------------------------------------------------------------------------------

def test_t7_the_dist_carries_the_updated_blocks_and_words():
    for name in ("snapshotValidity", "ageShown", "lateLabel"):
        assert _block(DIST, name) == _block(APP, name), name
    for lit in ['"no new snapshot for "', '"feed silent "', '"loading"', '"feed " + props.conn', '"as built"', '"no new snapshot"',
                'const AGED_PAUSED = "polling was paused while this tab was in the background; a new snapshot is on its way";',
                'const AGED_BUSY = "the plugin is busy or this page\'s connection to it is interrupted; it recovers by itself; if it persists, '
                'use the Start/Stop buttons at the top of the page";',
                "lateHead(name, f.state, f)", "hd-na-loading", "hiddenAtRef"]:
        assert lit in DIST, lit
    assert ".hd-na-loading { color: #C9D6FF; }" in CSS
    check = subprocess.run([sys.executable, str(ROOT / "scripts" / "build_dashboard.py"), str(ROOT), "--check"], capture_output=True, text=True, timeout=120)
    assert check.returncode == 0, check.stdout + check.stderr
    if shutil.which("node"):
        syntax = subprocess.run(["node", "--check", str(ROOT / "dashboard" / "src" / "app.js")], capture_output=True, text=True, timeout=60)
        assert syntax.returncode == 0, syntax.stderr
