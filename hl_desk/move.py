"""Move alerts (schema alerts.move): a price move of at least the market's threshold within 5 min or 1 h, from the
counted public trades of the current coverage segment in 15 s buckets. A sibling of the Flow Deck's burst rule
(hl_desk/deck.py check_burst), evaluated at every trades message that adds counted trades, in public and node mode
alike; the detector follows the store's segment by number, so no alert and no measurement spans a gap."""

from __future__ import annotations

import copy

from . import schema
from .util import iso_ms, na, rnd, val

BUCKET_MS = 15_000
WINDOWS = (("5m", 300_000), ("1h", 3_600_000))
RETAIN_MS = 3_600_000 + BUCKET_MS
STREAM = "public trades"
SETTINGS = {"5m": "move_alert_5m_pct", "1h": "move_alert_1h_pct", "cooldown": "move_alert_cooldown_s"}
NO_SEGMENT = "no coverage segment yet"
SIDES = ("up", "down")
RULE = ("from the first counted trade of the window's oldest 15 s bucket with trades to the newest counted trade at the "
        "trades watermark; the window is whole 15 s buckets inside the current coverage segment, so no alert spans a gap")


def _fmt_px(p) -> str:
    return f"{p:,.6f}".rstrip("0").rstrip(".")


class PriceBuckets:
    """Counted trades of one coverage segment in 15 s buckets by venue source time: per bucket the first and last trade
    by (time, arrival order) as (time, seq, px), the high, the low and the count; `last` is the newest trade of all."""

    def __init__(self) -> None:
        self.buckets: dict[int, dict] = {}
        self.last: tuple | None = None

    def add(self, trades) -> None:
        for t in trades:
            key = (t.time, t.seq, t.px)
            b = t.time // BUCKET_MS * BUCKET_MS
            cur = self.buckets.get(b)
            if cur is None:
                self.buckets[b] = {"first": key, "last": key, "high": t.px, "low": t.px, "n": 1}
            else:
                if key[:2] < cur["first"][:2]:
                    cur["first"] = key
                if key[:2] > cur["last"][:2]:
                    cur["last"] = key
                cur["high"] = max(cur["high"], t.px)
                cur["low"] = min(cur["low"], t.px)
                cur["n"] += 1
            if self.last is None or key[:2] > self.last[:2]:
                self.last = key
        if self.buckets:
            cut = max(self.buckets) - RETAIN_MS
            for start in [s for s in self.buckets if s < cut]:
                del self.buckets[start]

    def reset(self) -> None:
        self.buckets.clear()
        self.last = None


class MoveDetector:
    """One market's move rule over both windows, with a latch and a cooldown per window and direction."""

    def __init__(self, market: str, thresholds: dict[str, float], cooldown_s: int, run_id: str = "0") -> None:
        self.market = market
        self.thresholds = {w: thresholds.get(w) for w, _ in WINDOWS}    # a value <= 0 or None means that rule is off
        self.cooldown_s = int(cooldown_s)
        self.run_id = run_id
        self.prices = PriceBuckets()
        self.segment_no = 0
        self.segment_start_ms: int | None = None
        self.n = 0
        self.state = {w: {side: {"armed": True, "fired_at_ms": None} for side in SIDES} for w, _ in WINDOWS}

    def enabled(self, window: str) -> bool:
        thr = self.thresholds.get(window)
        return isinstance(thr, (int, float)) and not isinstance(thr, bool) and thr > 0

    # --- the segment ---------------------------------------------------------
    def sync(self, store) -> None:
        """Follow the store's coverage segment by number (hl_desk.trades.TradeStore.segment_no): a new segment (a
        subscription snapshot or a boundary inside a connection) empties the buckets and re-arms every side, keeping
        the cooldown clocks; no segment (after a disconnect) leaves the buckets empty until the next one opens."""
        if store.segment_no != self.segment_no:
            self.prices.reset()
            for sides in self.state.values():
                for s in sides.values():
                    s["armed"] = True
            self.segment_no = store.segment_no
        self.segment_start_ms = store.segment_start_ms
        if store.segment_start_ms is None:
            self.prices.reset()

    # --- evaluation ----------------------------------------------------------
    def on_trades(self, store, new_trades, events, wall_ms: int, late_in_message: int = 0) -> list[dict]:
        """Add this message's counted trades and evaluate both windows at the trades watermark W. Alerts raised are
        appended (newest first) to `events`, the Flow Deck's events deque, and returned. A late-only message (the
        watermark unchanged) is evaluated too: a late trade that lowers price_from can raise an alert at the current W."""
        self.sync(store)
        if not new_trades:
            return []
        self.prices.add(new_trades)
        wm, seg = store.watermark_ms, store.segment_start_ms
        if wm is None or seg is None:
            return []
        raised = []
        for w, window_ms in WINDOWS:
            if not self.enabled(w):
                continue
            m = self.measure(window_ms, wm, seg)
            if not m["complete"] or m["move_pct"] is None:
                continue
            thr = float(self.thresholds[w])
            for side in SIDES:
                s = self.state[w][side]
                side_move = m["move_pct"] if side == "up" else -m["move_pct"]
                if side_move < thr:
                    s["armed"] = True
                elif s["armed"] and (s["fired_at_ms"] is None or wm - s["fired_at_ms"] >= self.cooldown_s * 1000):
                    alert = self._alert(w, window_ms, side, thr, m, wm, wall_ms, late_in_message)
                    events.appendleft(alert)
                    raised.append(alert)
                    s["armed"] = False
                    s["fired_at_ms"] = wm
        return raised

    def measure(self, window_ms: int, wm: int, seg: int) -> dict:
        """The window of N whole 15 s buckets ending at the bucket that contains W, measured over the buckets that start
        after the segment start only (so cross-gap data never counts): complete when every bucket does."""
        n = window_ms // BUCKET_MS
        b = wm // BUCKET_MS * BUCKET_MS
        s = b - (n - 1) * BUCKET_MS
        starts = range(s, b + BUCKET_MS, BUCKET_MS)
        covered = sum(1 for x in starts if x > seg)
        complete = covered == n
        with_trades = [self.prices.buckets[x] for x in starts if x > seg and x in self.prices.buckets]
        samples = sum(bk["n"] for bk in with_trades)
        move_pct = direction = p0 = p1 = None
        if complete and with_trades and self.prices.last is not None:
            p0, p1 = with_trades[0]["first"], self.prices.last
            move_pct = (p1[2] - p0[2]) / p0[2] * 100
            direction = "up" if move_pct > 0 else "down" if move_pct < 0 else "flat"
        return {"N": n, "S": s, "B": b, "complete": complete, "covered": covered, "with_trades": len(with_trades),
                "samples": samples, "move_pct": move_pct, "direction": direction, "p0": p0, "p1": p1}

    def _alert(self, w: str, window_ms: int, side: str, thr: float, m: dict, wm: int, wall_ms: int, late: int) -> dict:
        self.n += 1
        p0, p1 = m["p0"], m["p1"]
        move_pct = rnd(m["move_pct"], 4)
        seg = self.segment_start_ms
        return {
            "type": "move",
            "id": f"move:{self.run_id}:{self.market}:{w}:{side}:{wm}:{self.n}",
            "market": self.market, "window": w, "window_s": window_ms // 1000, "direction": side,
            "move_pct": move_pct, "threshold_pct": thr,
            "price_from": p0[2], "from_ms": p0[0], "from_time": iso_ms(p0[0]),
            "price_to": p1[2], "to_ms": p1[0], "to_time": iso_ms(p1[0]),
            "window_start_ms": m["S"], "window_end_ms": wm,
            "raised_ms": wm, "raised": iso_ms(wm),                  # venue source time: the trades watermark
            "received_ms": wall_ms, "received": iso_ms(wall_ms),    # the collector's clock at the message's receipt
            "at_ms": wm, "at": iso_ms(wm),
            "cooldown_s": self.cooldown_s, "setting": SETTINGS[w], "stream": STREAM,
            "basis": {"stream": STREAM, "samples": m["samples"], "buckets_with_trades": m["with_trades"],
                      "buckets_wanted": m["N"], "bucket_s": BUCKET_MS // 1000, "complete": True,
                      "segment_start_ms": seg, "segment_start": iso_ms(seg),
                      "receipt_delay_ms": wall_ms - wm, "late_trades_in_message": late, "rule": RULE},
            "text": (f"{self.market} {side} {abs(move_pct):.2f}% in {'5 min' if w == '5m' else '1 h'}: "
                     f"{_fmt_px(p0[2])} -> {_fmt_px(p1[2])} (threshold {thr:g}%)"),
        }

    # --- the state block -----------------------------------------------------
    def block(self, store, trades_reason: str | None = None) -> dict:
        """deck.<market>.move: what each window measures now against its threshold, as of the trades watermark, with the
        latch and the cooldown per side; the measured fields withheld with the trades reason when trades aren't fresh."""
        self.sync(store)
        wm, seg = store.watermark_ms, store.segment_start_ms
        no_segment = seg is None or wm is None
        out = {"market": self.market, "stream": STREAM, "rule": schema.load()["alerts"]["move"]["formula"],
               "settings": dict(SETTINGS), "cooldown_s": self.cooldown_s, "bucket_s": BUCKET_MS // 1000,
               "as_of_ms": None if no_segment else wm, "as_of": None if no_segment else iso_ms(wm),
               "segment_start_ms": None if no_segment else seg, "segment_start": None if no_segment else iso_ms(seg),
               "windows": {}}
        for w, window_ms in WINDOWS:
            enabled = self.enabled(w)
            st = self.state[w]
            win = {"window_s": window_ms // 1000, "buckets_wanted": window_ms // BUCKET_MS, "enabled": enabled,
                   "threshold_pct": float(self.thresholds[w]) if enabled else None}
            if not enabled:
                win["disabled_reason"] = f"{SETTINGS[w]} is 0 for this market"
            if no_segment:
                win.update({"complete": False, "buckets_covered": 0, "buckets_with_trades": 0, "samples": 0,
                            "window_start_ms": None, "window_end_ms": None,
                            "move_pct": na(NO_SEGMENT, "%"), "direction": None,
                            "price_from": na(NO_SEGMENT, "USD"), "from_ms": None, "from_time": None,
                            "price_to": na(NO_SEGMENT, "USD"), "to_ms": None, "to_time": None})
                cooldown = {side: None for side in SIDES}
            else:
                m = self.measure(window_ms, wm, seg)
                win.update({"complete": m["complete"], "buckets_covered": m["covered"],
                            "buckets_with_trades": m["with_trades"], "samples": m["samples"],
                            "window_start_ms": m["S"], "window_end_ms": wm})
                if m["move_pct"] is None:
                    reason = (f"window incomplete: {m['covered']} of {m['N']} 15 s buckets lie inside the segment that "
                              f"started {iso_ms(seg)}; no alert spans a gap" if not m["complete"]
                              else "no counted trade in the window yet")
                    win.update({"move_pct": na(reason, "%"), "direction": None,
                                "price_from": na(reason, "USD"), "from_ms": None, "from_time": None,
                                "price_to": na(reason, "USD"), "to_ms": None, "to_time": None})
                else:
                    p0, p1 = m["p0"], m["p1"]
                    win.update({"move_pct": val(rnd(m["move_pct"], 4), "%"), "direction": m["direction"],
                                "price_from": val(p0[2], "USD"), "from_ms": p0[0], "from_time": iso_ms(p0[0]),
                                "price_to": val(p1[2], "USD"), "to_ms": p1[0], "to_time": iso_ms(p1[0])})
                cooldown = {}
                for side in SIDES:
                    fired = st[side]["fired_at_ms"]
                    cooldown[side] = (round(max(0.0, self.cooldown_s - (wm - fired) / 1000), 1)
                                      if fired is not None else 0)
            win["armed"] = {side: st[side]["armed"] for side in SIDES}
            win["last_fired_ms"] = {side: st[side]["fired_at_ms"] for side in SIDES}
            win["cooldown_remaining_s"] = cooldown
            out["windows"][w] = win
        return withhold_move(out, trades_reason) if trades_reason else out


def withhold_move(block: dict, reason: str) -> dict:
    """The move block with its measured fields withheld (move_pct, price_from and price_to null with the reason, direction
    null) and every other key kept: the build's rule when trades aren't fresh, applied again when a latest snapshot is
    served (serving_public.age_market)."""
    out = dict(block)
    windows = {}
    for w, win in (block.get("windows") or {}).items():
        nw = copy.deepcopy(win)
        for key, unit in (("move_pct", "%"), ("price_from", "USD"), ("price_to", "USD")):
            v = nw.get(key)
            nw[key] = na(reason, v.get("unit", unit) if isinstance(v, dict) else unit)
        nw["direction"] = None
        windows[w] = nw
    out["windows"] = windows
    return out
