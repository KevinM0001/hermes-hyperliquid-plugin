"""What node data the plugin needs from a hosted relay right now (handoff 1d step 7; Kevin, Nov 8).

Node data flows only while it is being used:

- while a node panel is on screen (the dashboard tab is visible: it polls the snapshot once a second with
  `node=visible`, the market it has open and its own tab id), the relay subscription is one market in full plus the
  executions of every market, so the alerts cover all of them;
- 60 seconds after the last poll from a visible tab (the tab hidden or closed), the subscription ends; the connection
  closes unless the background alerts setting keeps the executions of every market (no full market);
- coming back starts again from a fresh snapshot (the relay client forgets the old state when it goes idle);
- a tool call that needs a market the panel subscription doesn't carry in full opens its own short subscription
  for that market and releases it once it has answered (manager.lease / release).

The tab polls once a second, only while it is visible, so a poll is the signal: the 60 s count from the last one
(so 59 to 60 s after the tab is hidden). For the status, a panel counts as on screen for VISIBLE_GRACE_S after it.

The relay sends one market in full per connection, and two dashboard tabs may show different markets (release
1.0.1: with one shared "open market" the last tab to poll won, the view switched every few seconds, and each switch
made the relay replay a snapshot pair, so the client fell behind and was dropped as slow). Each tab is kept by its
id with the market it shows and when it was last seen; a tab expires LINGER_S after its last poll. The id is made
in the tab per page load and never stored (a browser copies session storage to a duplicated tab, which would then
share one record with its original and alternate the full view with it): a duplicated tab is a tab of its own. The
market a tab shows is what the tab keeps in its session storage, so a reloaded page reports the same market from
its first poll (its old record, with the same market, counts as a tab until it expires), and a duplicated tab
starts on the same market. The full market is chosen so that tabs of this release never alternate it by
themselves; a click moves it, and a change the tabs make on their own is at least MIN_SWITCH_INTERVAL_S apart:

1. the market the user most recently chose on any tab that is still on screen (the tab's poll says `changed` after
   a click, and once when the tab comes back on screen; the tab last touched wins);
2. otherwise the current full market stays as long as any tab on screen still shows it;
3. otherwise the market of the tab seen most recently.

When no tab seen within the linger names a market, there is no full market (the status says None; with the
background alerts the connection stays, executions only, and the cards say no tab is open). A tab showing another
market reads "executions only" with the full market named and what to do (the panels' wording, from this demand's
status). The transport spaces the switches: a market the user chose by a click (rule 1) is followed
USER_SWITCH_INTERVAL_S after the last switch, since it is deliberate; a change the tabs made by themselves (rules 2
and 3: the tab holding the full market closed or expired, an older tab without an id flipping its market, a tab
back after the linger without the claim of an older bundle) waits MIN_SWITCH_INTERVAL_S, so the tabs can never make
the relay replay snapshots more than once per 15 s. The transport tells this demand its reference for the spacing
(`switched`: the start of a connect, or the last switch sent, with the market sent in full), and `by_click` is the
one rule both go by: the full market was chosen by a click at or after that reference, or the switch sent last was
for it. The status says which wait applies (`full_by_click`), and the wording served meanwhile says the same; a
click older than the reference (a reconnect landed after it, and the view fell back to it when a later holder
expired) is followed after the long spacing, and the status says so. The transport reads the wanted view and that
rule together, under one lock (`decide`), so a click landing between two reads can't pair a change the tabs made
with a click's short spacing.

At most MAX_TABS tab records are kept (a tab id is made per page load, so a run of reloads within the linger would
otherwise add a record each, and every poll walks them): when a new id arrives at the cap, the record seen least
recently is forgotten, never the one holding the full market, so the full view stays where it was.
"""

from __future__ import annotations

import threading
import time

LINGER_S = 60.0
VISIBLE_GRACE_S = 5.0
MAX_TABS = 32               # tab records kept: a new id at the cap replaces the record seen least recently
ANON_TAB = "tab"            # a visible poll without a tab id (an older tab) counts as one tab


class Demand:
    def __init__(self, markets: list[str], alerts_in_background: bool = False, linger_s: float = LINGER_S,
                 grace_s: float = VISIBLE_GRACE_S) -> None:
        self.markets = list(markets)
        self.alerts = bool(alerts_in_background)
        self.linger_s = float(linger_s)
        self.grace_s = float(grace_s)
        self.full_market: str | None = None       # the market the panel subscription carries in full
        self.full_chosen_at: float | None = None  # when a click chose it (monotonic seconds); None: the tabs' polls did
        self.switch_ref: float | None = None       # the transport's reference for the spacing (monotonic seconds)
        self.switched_to: str | None = None        # the market the transport sent in full at that reference
        self.tabs: dict[str, dict] = {}            # tab id -> {"market", "seen", "chosen_at"} (monotonic seconds)
        self.last_panel: float | None = None       # monotonic seconds of the last poll from a visible tab
        self._lock = threading.Lock()

    @property
    def open_market(self) -> str | None:
        """The market held in full (the name the status used before release 1.0.1)."""
        return self.full_market

    def panel(self, market: str | None, now: float | None = None, tab: str | None = None,
              changed: bool = False) -> None:
        """A node panel is on screen with this market open (any thread): a visible tab's poll, with the tab's id and
        whether the user chose the market on that tab since its last poll."""
        now = time.monotonic() if now is None else now
        tid = tab if isinstance(tab, str) and tab else ANON_TAB
        with self._lock:
            rec = self.tabs.get(tid)
            if rec is None:
                rec = {"market": None, "seen": now, "chosen_at": None}
                self.tabs[tid] = rec
                self._make_room(now, keep=tid)
            if market in self.markets:
                if changed:
                    rec["chosen_at"] = now
                rec["market"] = market
            rec["seen"] = now
            self.tabs[tid] = rec
            self.last_panel = now
            self._refresh(now)

    def _refresh(self, now: float) -> None:
        """Forget the tabs not seen within the linger and choose the full market by the rule above (under the lock)."""
        for tid in [t for t, r in self.tabs.items() if now - r["seen"] > self.linger_s]:
            self.tabs.pop(tid)
        live = [r for r in self.tabs.values() if r["market"] is not None]
        if not live:
            self.full_market, self.full_chosen_at = None, None     # nothing on screen names a market: none in full
            return
        chosen = [r for r in live if r["chosen_at"] is not None]
        if chosen:
            best = max(chosen, key=lambda r: r["chosen_at"])
            self.full_market, self.full_chosen_at = best["market"], best["chosen_at"]
            return
        if self.full_market is not None and any(r["market"] == self.full_market for r in live):
            return
        self.full_market, self.full_chosen_at = max(live, key=lambda r: r["seen"])["market"], None

    def _holder(self) -> str | None:
        """The id of the record the full market was chosen by (under the lock): the record of the click that chose
        it, else the record showing it seen most recently; None without a full market."""
        if self.full_market is None:
            return None
        on_full = [(t, r) for t, r in self.tabs.items() if r["market"] == self.full_market]
        if self.full_chosen_at is not None:
            clicked = [t for t, r in on_full if r["chosen_at"] == self.full_chosen_at]
            if clicked:
                return clicked[0]
        return max(on_full, key=lambda tr: tr[1]["seen"])[0] if on_full else None

    def _make_room(self, now: float, keep: str) -> None:
        """After a new tab id is recorded (under the lock): past the cap, forget the record seen least recently among
        those that are neither the full market's holder nor the record just added (records past the linger go first,
        as _refresh drops them anyway), so the arriving tab always takes part in the choice. A tab whose record was
        forgotten and that polls again is recorded afresh, without the click it may have made."""
        if len(self.tabs) <= MAX_TABS:
            return
        self._refresh(now)
        if len(self.tabs) <= MAX_TABS:
            return
        holder = self._holder()
        oldest = min((t for t in self.tabs if t != holder and t != keep), key=lambda t: self.tabs[t]["seen"], default=None)
        if oldest is not None:
            self.tabs.pop(oldest)

    def switched(self, at: float, full: str | None) -> None:
        """The transport's reference for the switch spacing (any thread): the start of a connect, or the switch it has
        just sent, with the market it asked for in full then."""
        with self._lock:
            self.switch_ref, self.switched_to = at, full

    def _by_click(self) -> bool:
        """The transport's rule (under the lock): the full market is followed after the short spacing when a click
        chose it at or after the transport's reference, or when the switch sent last was for it (nothing pending)."""
        if self.full_chosen_at is None:
            return False
        if self.switch_ref is None or self.full_chosen_at >= self.switch_ref:
            return True
        return self.full_market is not None and self.full_market == self.switched_to

    def by_click(self, now: float) -> bool:
        """Whether the transport follows the full market after the short spacing (a click chose it since the
        transport's reference), the rule the status reports as `full_by_click`."""
        with self._lock:
            self._refresh(now)
            return self._by_click()

    def _want(self, now: float):
        """want() under the lock, after _refresh."""
        seen = self.last_panel is not None and now - self.last_panel <= self.linger_s
        full = self.full_market if seen else None
        execs = list(self.markets) if (seen or self.alerts) else []
        if full is None and not execs:
            return None
        return (full, execs)

    def want(self, now: float):
        """(full market or None, [markets whose executions are wanted]) or None when nothing wants node data."""
        with self._lock:
            self._refresh(now)
            return self._want(now)

    def decide(self, now: float) -> tuple:
        """(want(now), by_click(now)) read under one lock: the transport goes by both at once, so a click landing
        between two reads can't pair a change the tabs made with the click's short spacing, or a click with the long
        one."""
        with self._lock:
            self._refresh(now)
            return self._want(now), self._by_click()

    def status(self, now: float) -> dict:
        with self._lock:
            self._refresh(now)
            last, full, by_click = self.last_panel, self.full_market, self._by_click()
            shown = sorted({r["market"] for r in self.tabs.values() if r["market"] is not None})
            tabs = len(self.tabs)
            on_full = sum(1 for r in self.tabs.values() if r["market"] is not None and r["market"] == full)
            want = self._want(now)
        on_screen = last is not None and now - last <= self.grace_s
        lingering = last is not None and not on_screen and now - last <= self.linger_s
        return {"panel_on_screen": on_screen, "full_market": full,
                # The transport follows the full market within a few seconds (a click chose it since the transport's
                # reference: by_click) or within 15 s of the last switch: the panels and the tab word the pending
                # switch by it.
                "full_by_click": by_click,
                # The dashboard tabs seen within the linger (60 s), the markets they show, and how many of them show
                # the full market (one or more: another tab holds it, in the words of a tab showing something else).
                "tabs": {"count": tabs, "markets": shown, "on_full": on_full},
                "seconds_since_panel": None if last is None else round(now - last, 1),
                "unsubscribes_in_s": (round(self.linger_s - (now - last), 1) if lingering else None),
                "linger_s": self.linger_s, "alerts_in_background": self.alerts,
                "subscription": None if want is None else {"full": want[0], "execs": want[1]}}
