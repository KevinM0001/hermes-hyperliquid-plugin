"""Public results aged to the moment they are served or shown (Codex h1 review 1, B1 and B2).

A snapshot is built once a second, but it may be read up to 5 s later as the latest one (and the tab keeps showing
it until the next one arrives). A public field whose values were shown at build time (fresh, or delayed or
clock-unverified with the feed advancing, 1.5.0) may have lapsed by the time it is served: its last progress older
than its max age, or (a field fresh at build) its source time past its source max age, judged with the clock bound by
the build's own rule (hl_desk.freshness), counting the snapshot's age. So when a latest snapshot is served, each shown
status is re-judged at that age. A lapse to delayed (source age past the limit by more than the bound) or to
unverified (source age within the bound of the limit) relabels: the values stay, the field moves to market.labelled
with its reason suffixed "by the time this was served". A lapse to stale withholds: a field shown delayed or unverified
at build is withheld once its progress age passes its max age, exactly as the build withholds it (null with the
reason), its freshness block marked values "withheld" and feed_advancing false, in the same shape:

- book_fast: the top of book (best bid and ask, mid, spread) and its price lines, and the watch block's price (when it
  came from the fast book) with the positions and verdict built on it;
- book_full: the ladder, its largest-level price lines, and the exact band depth and observed depth built on it;
- book_sf4, book_sf3: the approximate band depth and observed depth built on them, and their grouped ladders
  (book.ladders, withheld whole); book_sf2: its grouped ladder;
- trades: the flow values, the CVD buckets' values, the large-print count, the Flow Deck card's numbers and regime,
  the move block's measurement (hl_desk.move.withhold_move), the wallet panels, and the watch block's flow, wave, taker
  and top-wallet parts (hl_desk.watch.withhold, the build's own rule; its verdict is recomputed without the wave);
- ctx: the context values and their price lines. Since schema 1.3.0 these are served marked unverified (activeAssetCtx
  has no source time, so ctx is never fresh) with the receipt age of the last changed context: that age grows by the
  snapshot's age, and once it passes the max age the values and their mark and oracle price lines are withheld, as
  the build withholds them.

Records that the build doesn't gate (the tape, candles, large prints themselves, deck events) are kept. A snapshot read
by ID is historical and isn't aged: it is labelled as of its build time. The tab applies the same rules to the
snapshot it shows (app.js ageShown), counting the time since it asked for it.
"""

from __future__ import annotations

from .freshness import receipt_only_reason
from .move import withhold_move
from .util import mark_unverified, na
from .watch import withhold as withhold_watch

BOOK_LABEL = {"book_full": "full precision", "book_sf4": "nSigFigs=4", "book_sf3": "nSigFigs=3", "book_sf2": "nSigFigs=2"}
CARD_NUMBERS = ("move_bps", "net_flow_usd", "volume_usd", "impact", "pressure", "trades", "accounts", "top_wallet")


def _num(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def lapse(f: dict | None, age_s: float) -> tuple[str, str] | None:
    """(status, reason) when a status whose values were shown at build time has lapsed age_s later; None otherwise.
    Any shown field (values "shown"; on an older snapshot without the key, a fresh one) lapses to stale once its
    progress age passes its max age; a field fresh at build is re-judged on its source time by the build's own rule
    (freshness.FieldTracker._source_recency): a source age past its source max age by more than the clock bound reads
    delayed (the feed is advancing but behind), one within the bound of the limit reads unverified (the clock
    relationship can't tell), the values shown under either label. A field shown delayed or unverified at build is
    never re-judged on its source time: its label already says so."""
    if not isinstance(f, dict) or f.get("values", "shown" if f.get("status") == "fresh" else "withheld") != "shown":
        return None
    pa, mx = f.get("progress_age_s"), f.get("max_age_s")
    if _num(pa) and _num(mx) and pa + age_s > mx:
        return "stale", f"no progress for {pa + age_s:.1f} s (max {mx:g} s)"
    if f.get("status") != "fresh":
        return None
    sa, smx = f.get("source_age_s"), f.get("source_max_age_s")
    if not (_num(sa) and _num(smx)):
        return None
    bound = f.get("clock_bound_s") if _num(f.get("clock_bound_s")) else 0
    est = sa + age_s
    if est - bound > smx:
        return "delayed", f"source time {est:.1f} s old (max {smx:g} s with a {bound:g} s clock bound)"
    if est + bound > smx:
        return "unverified", f"source age {est:.1f} s is within the clock bound ({bound:.3f} s) of its {float(smx):.1f} s limit"
    return None


def _relabel(key: str, status: str) -> bool:
    """Whether a lapse keeps the values shown under the new label: delayed and unverified do (the owner's rule of
    Nov 24), stale withholds, and the context's own lapse (context_lapse, status unverified past its max age) withholds."""
    return key != "ctx" and status in ("delayed", "unverified")


def _shown_context(f) -> bool:
    """Whether the build served the context values marked unverified: ctx unverified within its max age."""
    return (isinstance(f, dict) and f.get("status") == "unverified" and _num(f.get("progress_age_s"))
            and _num(f.get("max_age_s")) and f["progress_age_s"] <= f["max_age_s"])


def context_lapse(f: dict | None, age_s: float) -> tuple[str, str] | None:
    """(status, reason) when context values shown marked unverified at build time have passed their max age age_s
    later (the last changed context's receipt age, grown by age_s, exceeds max_age_s); None otherwise."""
    if not _shown_context(f):
        return None
    aged = f["progress_age_s"] + age_s
    if aged > f["max_age_s"]:
        return "unverified", ("no changed context for longer than the max age (no source time; cadence undocumented) "
                              f"(no progress for {aged:.1f} s, max age {f['max_age_s']:g} s)")
    return None


def _age_context(block: dict, field: str, age_s: float) -> dict:
    """Context values shown marked unverified, their receipt age grown by age_s and the reason restated."""
    return {k: (mark_unverified(v, field, v["received_age_s"] + age_s)
                if isinstance(v, dict) and _num(v.get("received_age_s")) else v) for k, v in block.items()}


def _withhold_metrics(block: dict, reason: str) -> dict:
    return {k: (na(reason, v.get("unit")) if isinstance(v, dict) and "value" in v else v) for k, v in block.items()}


def _age_band(band: dict, lapsed: dict) -> dict:
    out = dict(band)
    for part, value_key in (("exact", "notional_usd"), ("approximate", "approx_usd")):
        sides = band.get(part)
        if not isinstance(sides, dict):
            continue
        new, why = dict(sides), None
        for side in ("bid", "ask"):
            s = sides.get(side) or {}
            if s.get("book") in lapsed and s.get("status") in ("covered", "approximate"):
                why = lapsed[s["book"]]
                new[side] = {value_key: na(why, "USD"), "status": "unavailable", "reason": why}
        if why:
            new["imbalance"] = na(why, "ratio")
            out[part] = new
    return out


def withheld_card(card: dict, reason: str) -> dict:
    """The Flow Deck card exactly as the build makes it when trades aren't fresh (deck.DeckEngine.card): the same
    keys, and the last confirmed regime as {regime: its state, since_ms, since, as_of_tick_ms, note}. A complete card's
    tick, window bounds, path and dominated_by aren't carried (the reason covers them), as the build doesn't carry them."""
    out = {k: card[k] for k in ("market", "window_s", "tick_s") if k in card}
    tick = card.get("last_complete_tick_ms", card.get("tick_ms"))   # a complete card names its tick tick_ms
    out.update({"regime": na(reason), "confirmed_regime": None, "live_classification": None, "pending": None,
                "last_complete_tick_ms": tick,
                "numbers": {k: na(reason) for k in CARD_NUMBERS}})
    if "activity_buckets" in card:
        out["activity_buckets"] = card["activity_buckets"]
    cr = card.get("confirmed_regime")
    if isinstance(cr, dict) and cr.get("state") is not None:
        out["last_confirmed"] = {"regime": cr["state"], "since_ms": cr.get("since_ms"), "since": cr.get("since"),
                                 "as_of_tick_ms": tick, "note": "historical: the last complete tick's confirmed regime"}
    elif card.get("last_confirmed"):
        out["last_confirmed"] = card["last_confirmed"]
    return out


def _age_ladders(ladders: dict, fr: dict, why: dict) -> dict:
    """book.ladders re-judged: a grouped ladder whose book has lapsed to stale is withheld whole with the reason (never
    a stale grouped ladder, exactly as the build withholds one); the others, a book lapsed to delayed or unverified among
    them, keep their rows and carry their book's status as of now."""
    out = dict(ladders)
    for key, label in BOOK_LABEL.items():
        entry = ladders.get(label)
        if not isinstance(entry, dict):
            continue
        if key in why:
            out[label] = {"reason": why[key]}
        elif "freshness" in entry and isinstance(fr.get(key), dict):
            out[label] = dict(entry, freshness=fr[key])
    return out


def _aged_ages(f: dict, age_s: float) -> dict:
    out = dict(f, aged_by_s=round(age_s, 3))
    for a in ("progress_age_s", "source_age_s", "last_message_age_s"):
        if _num(f.get(a)):
            out[a] = round(f[a] + age_s, 3)
    return out


def age_market(ms: dict, age_s: float, when: str) -> dict:
    """A public market block re-judged age_s after it was built: every status shows its ages as of now; a shown field
    that has lapsed to delayed or unverified is relabelled (its values stay, it joins labelled); one that has lapsed to
    stale, and a context past its max age, is withheld with every value built on it, its block marked values
    "withheld" and feed_advancing false (its progress signal hasn't advanced within max_age_s as of now). Unchanged at
    age 0."""
    fr0 = ms.get("freshness") or {}
    if not _num(age_s) or age_s <= 0:
        return ms
    lapses = {k: v for k in fr0 if k != "ctx" and (v := lapse(fr0[k], age_s))}   # ctx has its own rule below
    ctx_lapse = context_lapse(fr0.get("ctx"), age_s)
    if ctx_lapse:
        lapses["ctx"] = ctx_lapse
    out = dict(ms)
    fr, why = dict(fr0), {}
    for k, f in fr0.items():                     # every status shows its ages as of now
        if isinstance(f, dict) and k not in lapses:
            fr[k] = _aged_ages(f, age_s)
    if _shown_context(fr0.get("ctx")) and not ctx_lapse:
        # Context values shown marked unverified (schema 1.3.0): their receipt age is as of now too.
        field = fr0["ctx"]["field"]
        fr["ctx"] = dict(fr["ctx"], reason=receipt_only_reason(field, fr["ctx"]["progress_age_s"]))
        out["context"] = _age_context(ms.get("context") or {}, field, age_s)
        out["unavailable"] = [dict(u, reason=fr["ctx"]["reason"]) if isinstance(u, dict) and u.get("field") == field else u
                              for u in (ms.get("unavailable") or [])]
    if not lapses:
        out["freshness"] = fr
        if isinstance((ms.get("book") or {}).get("ladders"), dict):     # each grouped ladder's status as of now
            out["book"] = dict(ms["book"], ladders=_age_ladders(ms["book"]["ladders"], fr, {}))
        return out
    relabels = {k: v for k, v in lapses.items() if _relabel(k, v[0])}       # the values stay, labelled (1.5.0)
    withholds = {k: v for k, v in lapses.items() if not _relabel(k, v[0])}  # stale, and the context past its max age
    for k, (status, reason) in lapses.items():
        f = dict(_aged_ages(fr0[k], age_s), status=status, reason=f"{reason}, {when}",
                 values="shown" if k in relabels else "withheld")
        if k in withholds:
            f["feed_advancing"] = False          # no progress within max_age_s as of now: the block says so too
            why[k] = f"{f['field']} {status}: {f['reason']}"
        fr[k] = f
    out["freshness"] = fr
    lapsed = {fr[k]["field"] for k in lapses}          # ctx was already listed (never fresh): replaced, not repeated
    withheld = {fr[k]["field"] for k in withholds}
    out["unavailable"] = [u for u in (ms.get("unavailable") or []) if not (isinstance(u, dict) and u.get("field") in lapsed)] + [
        {"field": fr[k]["field"], "status": fr[k]["status"], "reason": fr[k]["reason"]} for k in withholds]
    out["labelled"] = [l for l in (ms.get("labelled") or []) if not (isinstance(l, dict) and l.get("field") in withheld)] + [
        {"field": fr[k]["field"], "status": fr[k]["status"], "reason": fr[k]["reason"]} for k in relabels]
    drop_lines: dict[str, str] = {}
    book = dict(ms.get("book") or {})
    if "book_fast" in why:
        top = {k: v for k, v in (book.get("top") or {}).items() if k != "book_time_ms"}
        book["top"] = _withhold_metrics(top, why["book_fast"])
        drop_lines |= {"best_bid": why["book_fast"], "best_ask": why["book_fast"]}
    if "book_full" in why:
        book["ladder"] = {"bids": [], "asks": [], "reason": why["book_full"],
                          "largest": {"bid": None, "ask": None, "reason": why["book_full"]},
                          "api_count_note": (book.get("ladder") or {}).get("api_count_note")}
        drop_lines |= {"largest_bid_level": why["book_full"], "largest_ask_level": why["book_full"]}
    if isinstance(book.get("ladders"), dict):
        book["ladders"] = _age_ladders(book["ladders"], fr, why)
    lapsed_books = {BOOK_LABEL[k]: why[k] for k in BOOK_LABEL if k in why}
    if lapsed_books and isinstance(book.get("depth"), dict):
        depth = dict(book["depth"])
        observed = dict(depth.get("observed") or {})
        for label, r in lapsed_books.items():
            if label in observed:
                observed[label] = {"reason": r}
        depth["observed"] = observed
        depth["bands"] = [_age_band(b, lapsed_books) for b in depth.get("bands") or []]
        book["depth"] = depth
    out["book"] = book
    if "ctx" in why:
        out["context"] = _withhold_metrics(ms.get("context") or {}, why["ctx"])
        drop_lines |= {"mark": why["ctx"], "oracle": why["ctx"]}
    if drop_lines and isinstance(ms.get("chart"), dict):
        chart = dict(ms["chart"])
        lines = chart.get("price_lines") or []
        chart["price_lines"] = [ln for ln in lines if ln.get("kind") not in drop_lines]
        gone = sorted({ln.get("kind") for ln in lines if ln.get("kind") in drop_lines})
        if gone:
            chart["price_lines_withheld"] = list(chart.get("price_lines_withheld") or []) + [
                {"kind": k, "reason": drop_lines[k]} for k in gone]
        out["chart"] = chart
    if "trades" in why:
        r = why["trades"]
        fl = dict(ms.get("flow") or {})
        fl["values"] = _withhold_metrics(fl.get("values") or {}, r)
        cvd = dict(fl.get("cvd") or {})
        cvd.update(reason=r, cumulative_from_ms=None, cumulative_from=None,
                   buckets=[dict(b, buy_usd=None, sell_usd=None, delta_usd=None, cumulative_usd=None, reason=r)
                            for b in cvd.get("buckets") or []])
        fl["cvd"] = cvd
        fl["large_prints"] = dict(fl.get("large_prints") or {}, count=None, reason=r)
        out["flow"] = fl
        deck = dict(ms.get("deck") or {})
        if isinstance(deck.get("card"), dict):
            deck["card"] = withheld_card(deck["card"], r)
        if isinstance(deck.get("move"), dict):
            deck["move"] = withhold_move(deck["move"], r)
        out["deck"] = deck
        out["wallets"] = {k: {"window_min": int(k.rstrip("m")) if k.rstrip("m").isdigit() else None, "reason": r,
                              "buyers": None, "sellers": None} for k in (ms.get("wallets") or {})}
    w = (ms.get("deck") or {}).get("watch")
    if isinstance(w, dict) and ("trades" in why or "book_fast" in why):
        deck = dict(out.get("deck") or ms.get("deck") or {})
        deck["watch"] = withhold_watch(w, why.get("trades"), why.get("book_fast"))
        out["deck"] = deck
    w = (out.get("deck") or ms.get("deck") or {}).get("watch")
    if isinstance(w, dict) and relabels and w.get("price") is not None:
        # the watch's price keeps its number under a relabelled field, and says which status it now carries
        src = "book_fast" if w.get("price_from") == "book_fast" else "trades" if w.get("price_from") == "last_trade" else None
        if src in relabels:
            deck = dict(out.get("deck") or ms.get("deck") or {})
            deck["watch"] = dict(w, price_status=fr[src]["status"], price_status_reason=fr[src]["reason"])
            out["deck"] = deck
    return out


def age_snapshot(snap: dict) -> dict:
    """Every market of a latest snapshot aged to its served age; a historical (by ID) one is returned as is."""
    served = snap.get("served") or {}
    if not served.get("latest") or not _num(served.get("age_s")):
        return snap
    age = served["age_s"]
    markets = {k: age_market(v, age, "by the time this was served") for k, v in (snap.get("markets") or {}).items()}
    if all(markets[k] is snap["markets"][k] for k in markets):
        return snap
    return dict(snap, markets=markets)
