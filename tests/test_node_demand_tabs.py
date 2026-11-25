"""Two dashboard tabs and the relay's one full market (release 1.0.1; hl_desk/node/demand.py).

Found live: with one shared "open market" written by every visible tab's poll, two tabs on different markets took the
full view from each other every few seconds, each switch made the relay replay a snapshot pair, the client fell behind
and was dropped as slow, and the user saw "executions only" on the book, triggers and bands cards with a growing delay.
Now each tab is kept by its id (made in the tab per page load and never stored: a duplicated tab is a tab of its own)
with the market it shows (kept in the tab's session storage, so a reloaded page reports the same market from its first
poll); the full market is the one last chosen by a click on a tab still on screen (a tab back on screen claims it like
a click), else it stays while a tab shows it, else the tab seen last, and none when no live tab names a market; the
transport follows a click 2.5 s after the last switch (counted from the start of the connect) and a change the tabs
made by themselves (the holding tab closed or expired, or a click older than the connection) 15 s after it; the
wording, from the demand's own status, says a switch is pending with the wait that applies, names the tab holding the
full market and what to do, or says no tab is open; a tool call's own subscription leaves it alone.
"""

from __future__ import annotations

import asyncio
import json
import time

from hl_desk.config import DeskConfig
from hl_desk.node import client as client_mod, panels, transport
from hl_desk.node.demand import Demand
from hl_desk.node.manager import NodeManager
from hl_desk.node.transport import run_relay
from node_helpers import OPTS, ROOT, client
from test_node_hosted_relay import MARKETS, RelayStandIn, _until


def full_at(d: Demand, now: float):
    want = d.want(now)
    return None if want is None else want[0]


# --- the rule, on a clock of our own -----------------------------------------------------------------------------------
def test_two_tabs_on_different_markets_keep_one_full_market():
    """Two records with ids of their own (two tabs, or a tab and its duplicate: each page load makes its own id) on
    different markets never alternate the full market: it stays while a tab shows it."""
    d = Demand(MARKETS, linger_s=60, grace_s=5)
    d.panel("BTC", now=0.0, tab="a")
    assert full_at(d, 0.1) == "BTC"
    # Tab b opens on HYPE without a click (its first snapshot named it): BTC stays in full while tab a shows it, and
    # the two tabs polling by turns once a second for a minute never move it.
    t = 0.5
    while t < 60.0:
        d.panel("HYPE" if int(t * 2) % 2 else "BTC", now=t, tab="b" if int(t * 2) % 2 else "a")
        assert full_at(d, t) == "BTC", t
        t += 0.5
    st = d.status(60.2)
    assert st["full_market"] == "BTC" and st["tabs"] == {"count": 2, "markets": ["BTC", "HYPE"], "on_full": 1}
    assert st["subscription"] == {"full": "BTC", "execs": MARKETS}
    assert "open_market" not in st                      # renamed: the market held in full, not "the open one"


def test_a_hidden_tab_stops_polling_and_expires_after_the_linger():
    d = Demand(MARKETS, linger_s=60, grace_s=5)
    d.panel("BTC", now=0.0, tab="a")
    d.panel("HYPE", now=1.0, tab="b", changed=True)     # the user chose HYPE on tab b: it holds the full market
    assert full_at(d, 1.0) == "HYPE"
    # Tab b is hidden at t=1 (its heartbeat stops); tab a keeps polling. HYPE stays in full for the linger, counted
    # from b's last poll, then b expires and the full market goes to the tab still on screen.
    t = 2.0
    while t <= 61.0:
        d.panel("BTC", now=t, tab="a")
        assert full_at(d, t) == "HYPE", t
        t += 1.0
    d.panel("BTC", now=61.5, tab="a")
    assert full_at(d, 61.5) == "BTC"
    assert d.status(61.5)["tabs"] == {"count": 1, "markets": ["BTC"], "on_full": 1}
    # Nothing on screen at all: the subscription ends 60 s after the last poll, as before.
    assert d.want(121.4) == ("BTC", MARKETS) and d.want(121.6) is None


def test_the_market_the_user_chose_wins_at_once_and_the_tab_last_clicked_holds_it():
    d = Demand(MARKETS, linger_s=60, grace_s=5)
    d.panel("BTC", now=0.0, tab="a")
    d.panel("HYPE", now=1.0, tab="b")                   # no click: BTC stays
    assert d.decide(1.0) == (("BTC", MARKETS), False)              # chosen by the tabs' polls, not a click
    d.panel("HYPE", now=2.0, tab="b", changed=True)     # the user clicks HYPE on tab b: HYPE at once
    assert d.decide(2.0) == (("HYPE", MARKETS), True)              # chosen by a click: the short wait
    d.panel("BTC", now=3.0, tab="a")                    # tab a's plain polls don't take it back
    assert full_at(d, 3.0) == "HYPE"
    d.panel("BTC", now=4.0, tab="a", changed=True)      # the user clicks BTC on tab a (the market already shown there)
    assert full_at(d, 4.0) == "BTC"
    d.panel("HYPE", now=5.0, tab="b")
    assert full_at(d, 5.0) == "BTC"
    # The tab last clicked changes its market: the full market follows its click.
    d.panel("xyz:SP500", now=6.0, tab="a", changed=True)
    assert full_at(d, 6.0) == "xyz:SP500"
    # A poll before the tab has a market (its first, with no market yet) keeps what the tab showed.
    d.panel(None, now=7.0, tab="a")
    assert full_at(d, 7.0) == "xyz:SP500" and d.status(7.0)["tabs"]["markets"] == ["HYPE", "xyz:SP500"]
    # A market that isn't followed is never chosen.
    d.panel("DOGE", now=8.0, tab="b", changed=True)
    assert full_at(d, 8.0) == "xyz:SP500"
    # An older tab that sends no id counts as one tab of its own.
    d.panel("BTC", now=9.0, changed=True)
    assert full_at(d, 9.0) == "BTC" and d.status(9.0)["tabs"]["count"] == 3


# --- the transport: a click is followed after 2.5 s, a change the tabs made by themselves after 15 s -----------------
def fake_clock(start=1000.0):
    t = [start]

    def clock():
        return t[0]

    def advance(s):
        t[0] += s
    return clock, advance


def reason_of(c, market, d, clock):
    return panels.market_view(c, market, OPTS, 1, 1_000_000, demand=d.status(clock()))


def test_a_single_tab_changing_market_is_followed_within_the_short_interval_and_reads_switching_meanwhile():
    """One tab shows BTC (the relay's full view), the user clicks HYPE. The choice is HYPE at once, the view switches
    2.5 s after the handshake (the click is deliberate), and until then the served reason says the switch is under way
    and names HYPE: there is no other tab, so no card ever says "another dashboard tab"."""
    assert transport.MIN_SWITCH_INTERVAL_S == 15.0 and transport.USER_SWITCH_INTERVAL_S == 2.5
    clock, advance = fake_clock()

    async def run():
        async with RelayStandIn() as relay:
            d = Demand(MARKETS, linger_s=600, grace_s=5)
            d.panel("BTC", now=clock(), tab="a")
            c = client(relay.url)
            stop = asyncio.Event()
            task = asyncio.create_task(run_relay(c, relay.url, d, stop, clock=clock))
            assert await _until(lambda: c.views.get("BTC") == "full")
            assert relay.handshakes[0]["markets"] == ["BTC", "BTC.owner_pos"]
            advance(1.0)
            d.panel("HYPE", now=clock(), tab="a", changed=True)
            assert d.decide(clock()) == (("HYPE", MARKETS), True)     # the click, after the connect's reference
            await asyncio.sleep(0.6)
            assert relay.switches == []                               # 1 s since the handshake: not yet
            pending = "executions only: switching the relay's full view to HYPE (a few seconds)"
            view = reason_of(c, "HYPE", d, clock)
            for fam in ("book", "triggers", "depth", "bands"):
                assert view["families"][fam]["state"] == "INVALID" and view["families"][fam]["reason"] == pending, fam
            # the plugin wants HYPE in full and the relay has yet to follow: a snapshot is expected, so the pending
            # switch reads loading, not a fault (1.1.0)
            assert view["ladder"]["reason"] == "book loading: " + pending and view["ladder"]["loading"] is True
            assert view["stops"]["reason"] == "triggers loading: " + pending and view["stops"]["loading"] is True
            assert all(view["families"][fam]["loading"] is True for fam in ("book", "triggers", "depth", "bands"))
            assert "another dashboard tab" not in json.dumps(view) and "close the other tab" not in json.dumps(view)
            assert d.status(clock())["tabs"] == {"count": 1, "markets": ["HYPE"], "on_full": 1}
            assert d.status(clock())["full_by_click"] is True
            advance(1.4)                                              # 2.4 s since the handshake
            await asyncio.sleep(0.6)
            assert relay.switches == []
            advance(0.2)                                              # 2.6 s: the switch
            assert await _until(lambda: len(relay.switches) == 1)
            assert relay.switches[0] == {"markets": ["HYPE", "HYPE.owner_pos"], "execs": MARKETS}
            assert await _until(lambda: c.views.get("HYPE") == "full" and c.views.get("BTC") == "execs")
            assert not str(reason_of(c, "HYPE", d, clock)["families"]["book"]["reason"] or "").startswith("executions only")
            # A click back right after the switch: again 2.5 s after the last switch, no sooner.
            advance(0.5)
            d.panel("BTC", now=clock(), tab="a", changed=True)
            await asyncio.sleep(0.6)
            assert len(relay.switches) == 1
            assert reason_of(c, "BTC", d, clock)["families"]["book"]["reason"] == \
                "executions only: switching the relay's full view to BTC (a few seconds)"
            advance(2.1)                                              # 2.6 s since the last switch
            assert await _until(lambda: len(relay.switches) == 2)
            assert relay.switches[1]["markets"] == ["BTC", "BTC.owner_pos"]
            stop.set()
            await task
    asyncio.run(run())


def test_two_tabs_on_different_markets_name_the_holder_and_a_click_on_the_other_tab_takes_the_view():
    """Tab a shows BTC (the full market), tab b opens on HYPE without a click: both poll for 16 s and nothing switches;
    tab b's cards name BTC and the other tab. Then the user clicks HYPE on tab b: the switch follows at once (long
    past 2.5 s since the handshake), and tab a's click back waits 2.5 s after that switch."""
    clock, advance = fake_clock()

    async def run():
        async with RelayStandIn() as relay:
            d = Demand(MARKETS, linger_s=60, grace_s=5)
            d.panel("BTC", now=clock(), tab="a")
            c = client(relay.url)
            stop = asyncio.Event()
            task = asyncio.create_task(run_relay(c, relay.url, d, stop, clock=clock))
            assert await _until(lambda: c.views.get("BTC") == "full")
            advance(0.5)
            d.panel("HYPE", now=clock(), tab="b")
            for _ in range(16):
                advance(1.0)
                d.panel("BTC", now=clock(), tab="a")
                d.panel("HYPE", now=clock(), tab="b")
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.4)
            assert relay.switches == [] and c.views == {"BTC": "full", "BTC.owner_pos": "full", "HYPE": "execs",
                                                        "xyz:SP500": "execs", "xyz:XYZ100": "execs"}
            st = d.status(clock())
            assert st["full_market"] == "BTC" and st["tabs"] == {"count": 2, "markets": ["BTC", "HYPE"], "on_full": 1}
            held = ("executions only: the relay sends one market in full and BTC holds it (another dashboard tab, which "
                    "keeps it for up to a minute after it closes); open HYPE in full here (its market button, or the node "
                    "feed card's button)")
            view = reason_of(c, "HYPE", d, clock)
            for fam in ("book", "triggers", "depth", "bands"):
                assert view["families"][fam]["reason"] == held, fam
            assert view["ladder"]["reason"] == "book INVALID: " + held
            assert "switching" not in json.dumps(view)
            # The user clicks HYPE on tab b (the tab not holding the view): the switch follows at once.
            d.panel("HYPE", now=clock(), tab="b", changed=True)
            assert await _until(lambda: len(relay.switches) == 1)
            assert relay.switches[0]["markets"] == ["HYPE", "HYPE.owner_pos"]
            assert await _until(lambda: c.views.get("HYPE") == "full" and c.views.get("BTC") == "execs")
            # Tab a now reads that HYPE holds it (another tab); tab a's click back waits 2.5 s after the switch.
            assert reason_of(c, "BTC", d, clock)["families"]["book"]["reason"].startswith(
                "executions only: the relay sends one market in full and HYPE holds it (another dashboard tab, which keeps it "
                "for up to a minute after it closes); open BTC in full here")
            advance(1.0)
            d.panel("BTC", now=clock(), tab="a", changed=True)
            await asyncio.sleep(0.6)
            assert len(relay.switches) == 1
            assert reason_of(c, "BTC", d, clock)["families"]["book"]["reason"] == \
                "executions only: switching the relay's full view to BTC (a few seconds)"
            advance(1.6)
            assert await _until(lambda: len(relay.switches) == 2)
            assert relay.switches[1]["markets"] == ["BTC", "BTC.owner_pos"]
            stop.set()
            await task
    asyncio.run(run())


def test_a_hidden_tab_expiring_hands_the_view_over_no_sooner_than_15_s_after_the_last_switch():
    """Tab b clicked HYPE (the switch followed the click), then was hidden: its polls stop and it expires after the
    linger (5 s here). The full market goes to tab a's BTC, a change the tabs made by themselves, so the transport
    waits until 15 s have passed since the last switch; the storm of release 1.0.0 (tabs alternating every few
    seconds) can never come back. Meanwhile tab a reads that the switch to BTC is under way."""
    clock, advance = fake_clock()

    async def run():
        async with RelayStandIn() as relay:
            d = Demand(MARKETS, linger_s=5, grace_s=1)
            d.panel("BTC", now=clock(), tab="a")
            c = client(relay.url)
            stop = asyncio.Event()
            task = asyncio.create_task(run_relay(c, relay.url, d, stop, clock=clock))
            assert await _until(lambda: c.views.get("BTC") == "full")
            advance(0.5)
            d.panel("HYPE", now=clock(), tab="b", changed=True)       # the click on tab b
            advance(2.5)                                              # 3.0 s since the handshake
            assert await _until(lambda: len(relay.switches) == 1)     # the switch, at t=1003.0
            assert await _until(lambda: c.views.get("HYPE") == "full")
            # Tab b is hidden now; tab a keeps polling BTC once a second.
            for _ in range(2):
                advance(1.0)
                d.panel("BTC", now=clock(), tab="a")
                await asyncio.sleep(0.05)
            assert d.want(clock())[0] == "HYPE"                       # t=1005.0: tab b, seen at 1000.5, still within 5 s
            advance(1.0)
            d.panel("BTC", now=clock(), tab="a")                      # t=1006.0: tab b expired, BTC is wanted again
            assert d.decide(clock()) == (("BTC", MARKETS), False)     # chosen by the tabs' polls
            assert d.status(clock())["tabs"] == {"count": 1, "markets": ["BTC"], "on_full": 1}
            await asyncio.sleep(0.6)
            assert len(relay.switches) == 1                           # 3 s since the last switch: the long spacing holds
            assert d.status(clock())["full_by_click"] is False        # the tabs chose it: the wording says the long wait
            assert reason_of(c, "BTC", d, clock)["families"]["book"]["reason"] == \
                "executions only: switching the relay's full view to BTC (within 15 s)"
            for _ in range(11):                                       # t=1007 .. 1017: still no switch
                advance(1.0)
                d.panel("BTC", now=clock(), tab="a")
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.4)
            assert len(relay.switches) == 1
            advance(1.1)                                              # t=1018.1: 15.1 s since the last switch
            d.panel("BTC", now=clock(), tab="a")
            assert await _until(lambda: len(relay.switches) == 2)
            assert relay.switches[1]["markets"] == ["BTC", "BTC.owner_pos"]
            assert await _until(lambda: c.views.get("BTC") == "full" and c.views.get("HYPE") == "execs")
            stop.set()
            await task
    asyncio.run(run())


def test_a_click_while_the_relay_socket_is_connecting_is_followed_after_the_short_spacing(monkeypatch):
    """The spacing counts from the start of the connect, not from the handshake: a click that lands while the socket
    is connecting (the user chose a market as the panel came on screen) is followed 2.5 s after the connect started,
    never 15 s after the handshake (which it would be if the handshake were the reference and the click before it)."""
    clock, advance = fake_clock()
    d = Demand(MARKETS, linger_s=600, grace_s=5)
    real_connect = transport._connect_relay

    async def slow_connect(url, key):
        advance(0.5)
        d.panel("HYPE", now=clock(), tab="a", changed=True)       # the click, 0.5 s into the connect
        advance(0.5)                                              # the handshake goes out 1 s after the connect started
        return await real_connect(url, key)
    monkeypatch.setattr(transport, "_connect_relay", slow_connect)

    async def run():
        async with RelayStandIn() as relay:
            d.panel("BTC", now=clock(), tab="a")
            c = client(relay.url)
            stop = asyncio.Event()
            task = asyncio.create_task(run_relay(c, relay.url, d, stop, clock=clock))
            assert await _until(lambda: c.views.get("BTC") == "full")
            assert relay.handshakes[0]["markets"] == ["BTC", "BTC.owner_pos"]   # the demand as the connect started
            assert clock() == 1001.0 and d.decide(clock()) == (("HYPE", MARKETS), True)   # the click, after the start
            await asyncio.sleep(0.6)
            assert relay.switches == []                               # 1 s since the connect started: not yet
            assert reason_of(c, "HYPE", d, clock)["families"]["book"]["reason"] == \
                "executions only: switching the relay's full view to HYPE (a few seconds)"
            advance(1.4)                                              # 2.4 s since the connect started
            await asyncio.sleep(0.6)
            assert relay.switches == []
            advance(0.2)                                              # 2.6 s: the switch
            assert await _until(lambda: len(relay.switches) == 1)
            assert relay.switches[0]["markets"] == ["HYPE", "HYPE.owner_pos"]
            assert await _until(lambda: c.views.get("HYPE") == "full" and c.views.get("BTC") == "execs")
            stop.set()
            await task
    asyncio.run(run())


def test_a_tab_back_on_screen_after_the_linger_claims_the_full_market_and_is_followed_within_the_short_spacing():
    """node_alerts on, the linger 5 s here. The one tab clicked BTC, was hidden and expired: nothing wants a market in
    full, so the transport drops the full view (executions only; a change the tabs made, 15 s after the connect at the
    earliest) and the cards say no tab is open. The tab comes back 4 s after the drop: its poll says changed=1 (a tab
    back on screen is a user action, like a click), so the switch back to BTC follows at once, the short spacing having
    passed since the drop, not up to 15 s after it; the status says the short wait meanwhile."""
    clock, advance = fake_clock()

    async def run():
        async with RelayStandIn() as relay:
            d = Demand(MARKETS, alerts_in_background=True, linger_s=5, grace_s=1)
            d.panel("BTC", now=clock(), tab="a", changed=True)
            c = client(relay.url)
            stop = asyncio.Event()
            task = asyncio.create_task(run_relay(c, relay.url, d, stop, clock=clock))
            assert await _until(lambda: c.views.get("BTC") == "full")
            for _ in range(3):                                        # polls to t=1003, then the tab is hidden
                advance(1.0)
                d.panel("BTC", now=clock(), tab="a")
                await asyncio.sleep(0.05)
            advance(6.0)                                              # t=1009: the tab expired
            assert d.want(clock()) == (None, MARKETS) and d.status(clock())["tabs"]["count"] == 0
            await asyncio.sleep(0.6)
            assert relay.switches == []                               # 9 s since the connect: the long spacing holds
            advance(6.5)                                              # t=1015.5: the drop
            assert await _until(lambda: len(relay.switches) == 1)
            assert relay.switches[0] == {"markets": [], "execs": MARKETS}
            assert await _until(lambda: c.views.get("BTC") == "execs")
            assert reason_of(c, "BTC", d, clock)["families"]["book"]["reason"] == \
                "executions only: no dashboard tab is open, so the relay sends executions only for alerts; open a node panel to get this market in full"
            advance(4.0)                                              # t=1019.5: the tab is back, its poll claims BTC
            d.panel("BTC", now=clock(), tab="a", changed=True)
            st = d.status(clock())
            assert st["full_market"] == "BTC" and st["full_by_click"] is True and st["tabs"]["count"] == 1
            assert reason_of(c, "BTC", d, clock)["families"]["book"]["reason"] == \
                "executions only: switching the relay's full view to BTC (a few seconds)"
            assert await _until(lambda: len(relay.switches) == 2)     # at once: 4 s since the drop, more than 2.5
            assert relay.switches[1]["markets"] == ["BTC", "BTC.owner_pos"]
            assert await _until(lambda: c.views.get("BTC") == "full")
            stop.set()
            await task
    asyncio.run(run())


class DroppingRelay(RelayStandIn):
    """A relay stand-in whose current connection the test can close."""

    def __init__(self):
        super().__init__()
        self.ws = None

    async def handler(self, ws):
        self.ws = ws
        await super().handler(ws)


def test_a_click_older_than_the_connection_is_followed_after_the_long_spacing_and_the_status_says_so():
    """Tab a clicked HYPE, then tab b clicked BTC (the switch followed). The connection drops and comes back while tab
    b is hidden, within the 15 s before b expires: the new connection's handshake carries BTC (b still counts), and
    when b expires the full market falls back to HYPE by a's click, which is older than the connection. The transport
    follows that after the long spacing, 15 s after the connect started, and the status says so (full_by_click false,
    "(within 15 s)" on the cards): the click is not what the transport goes by now, so the cards never promise a few
    seconds for a wait of up to 15. The reconnect's hello names HYPE as executions only without a resume, and its cards
    keep the reworded reason throughout."""
    clock, advance = fake_clock()

    async def run():
        async with DroppingRelay() as relay:
            d = Demand(MARKETS, linger_s=20, grace_s=5)
            d.panel("HYPE", now=clock(), tab="a", changed=True)
            c = client(relay.url)
            stop = asyncio.Event()
            task = asyncio.create_task(run_relay(c, relay.url, d, stop, clock=clock))
            assert await _until(lambda: c.views.get("HYPE") == "full")
            assert d.switch_ref == 1000.0 and d.switched_to == "HYPE" and d.by_click(clock()) is True
            advance(5.0)
            d.panel("BTC", now=clock(), tab="b", changed=True)       # t=1005: b's click, followed at once
            assert await _until(lambda: len(relay.switches) == 1)
            assert await _until(lambda: c.views.get("BTC") == "full")
            assert d.switch_ref == 1005.0 and d.switched_to == "BTC"
            for _ in range(12):                                       # both poll to t=1017; b is hidden after that
                advance(1.0)
                d.panel("HYPE", now=clock(), tab="a")
                d.panel("BTC", now=clock(), tab="b")
                await asyncio.sleep(0.01)
            for _ in range(13):                                       # a polls alone to t=1030
                advance(1.0)
                d.panel("HYPE", now=clock(), tab="a")
                await asyncio.sleep(0.01)
            assert d.want(clock())[0] == "BTC" and len(relay.switches) == 1
            await relay.ws.close()                                    # the relay drops the connection at t=1030
            for _ in range(400):                                      # the backoff runs on this clock: advance it
                advance(0.1)
                await asyncio.sleep(0.03)
                if len(relay.handshakes) == 2:
                    break
            assert len(relay.handshakes) == 2 and relay.handshakes[1]["markets"] == ["BTC", "BTC.owner_pos"]
            ref = d.switch_ref                                        # the new connection's start
            assert 1030.0 < ref < 1035.0 and d.switched_to == "BTC"
            assert await _until(lambda: c.views.get("BTC") == "full" and c.views.get("HYPE") == "execs")
            while clock() < 1037.5:                                   # a polls on; b expires at t=1037
                advance(1.0)
                d.panel("HYPE", now=clock(), tab="a")
                await asyncio.sleep(0.01)
            st = d.status(clock())
            assert st["full_market"] == "HYPE" and st["full_by_click"] is False and st["tabs"]["count"] == 1
            assert d.decide(clock()) == (("HYPE", MARKETS), False)    # the click is older than the connect's reference
            view = reason_of(c, "HYPE", d, clock)
            for fam in ("book", "triggers", "depth", "bands"):
                assert view["families"][fam]["reason"] == \
                    "executions only: switching the relay's full view to HYPE (within 15 s)", fam
            while clock() + 1.0 <= ref + 14.5:
                advance(1.0)
                d.panel("HYPE", now=clock(), tab="a")
                await asyncio.sleep(0.01)
            advance(ref + 14.5 - clock())                             # 14.5 s since the connect started
            d.panel("HYPE", now=clock(), tab="a")
            await asyncio.sleep(0.6)
            assert len(relay.switches) == 1                           # the long spacing from the connect holds
            advance(ref + 15.1 - clock())
            d.panel("HYPE", now=clock(), tab="a")
            assert await _until(lambda: len(relay.switches) == 2)
            assert relay.switches[1]["markets"] == ["HYPE", "HYPE.owner_pos"]
            assert await _until(lambda: c.views.get("HYPE") == "full")
            stop.set()
            await task
    asyncio.run(run())


def test_no_live_tab_means_no_full_market_even_while_the_background_alerts_keep_the_connection():
    """With node_alerts the connection stays after the last tab is gone, executions only. The status then reports no
    full market (it never keeps naming the market the last tab had), so the tab's full-market line and the cards claim
    no switch; a tab back on screen gets its market in full again, chosen by the tabs' polls (the long wait)."""
    d = Demand(MARKETS, alerts_in_background=True, linger_s=60, grace_s=5)
    d.panel("HYPE", now=0.0, tab="a", changed=True)
    assert d.want(0.5) == ("HYPE", MARKETS)
    st = d.status(0.5)
    assert st["full_market"] == "HYPE" and st["full_by_click"] is True and st["subscription"]["full"] == "HYPE"
    assert d.want(60.0) == ("HYPE", MARKETS) and d.status(60.0)["full_market"] == "HYPE"     # the linger, to the second
    assert d.want(60.5) == (None, MARKETS)
    st = d.status(60.5)
    assert st["full_market"] is None and st["full_by_click"] is False
    assert st["subscription"] == {"full": None, "execs": MARKETS}
    assert st["tabs"] == {"count": 0, "markets": [], "on_full": 0} and d.decide(60.5) == ((None, MARKETS), False)
    # Without the alerts nothing wants node data, and the status says the same: no full market.
    d2 = Demand(MARKETS, linger_s=60, grace_s=5)
    d2.panel("BTC", now=0.0, tab="a")
    assert d2.want(61.0) is None and d2.status(61.0)["full_market"] is None and d2.status(61.0)["subscription"] is None
    # A tab back on screen (a new page load, a new id): its market is wanted in full, chosen by the tabs' polls.
    d.panel("BTC", now=61.0, tab="b")
    assert d.decide(61.0) == (("BTC", MARKETS), False) and d.status(61.0)["full_by_click"] is False
    # The cards meanwhile: the relay sends nothing in full, the plugin wants BTC, the wording says the long wait.
    c = client("relay")
    c.on_line(relay_hello({"BTC": "execs", "HYPE": "execs", "xyz:SP500": "execs"}), 1, 1_000_000)
    assert panels.market_view(c, "BTC", OPTS, 1, 1_000_000, demand=d.status(61.0))["families"]["book"]["reason"] == \
        "executions only: switching the relay's full view to BTC (within 15 s)"
    # And with no tab open at all (as at t=60.5 above: the executions flow for the alerts alone), no card claims a
    # switch is under way: the wording says no dashboard tab is open and what to do.
    none = "executions only: no dashboard tab is open, so the relay sends executions only for alerts; open a node panel to get this market in full"
    d3 = Demand(MARKETS, alerts_in_background=True, linger_s=60, grace_s=5)
    d3.panel("HYPE", now=0.0, tab="a", changed=True)
    assert d3.status(60.5)["tabs"]["count"] == 0 and d3.status(60.5)["full_market"] is None
    assert panels.market_view(c, "BTC", OPTS, 1, 1_000_000, demand=d3.status(60.5))["families"]["book"]["reason"] == none
    assert panels.market_view(c, "BTC", OPTS, 1, 1_000_000, demand=d2.status(61.0))["families"]["book"]["reason"] == none


def test_the_tab_makes_one_id_per_page_load_and_words_the_wait_like_the_cards():
    """The tab's id is made in memory per page load (crypto.randomUUID when the browser has it), never kept in session
    storage (a browser copies that to a duplicated tab, and the two would share one record); the full-market line
    says the wait that applies from the same status the cards are worded from, and counts the tabs by what is true."""
    src = (ROOT / "dashboard" / "src" / "app.js").read_text()
    fn = src[src.index("function tabId() {"):src.index("function AppInner() {")]
    assert "window.crypto.randomUUID()" in fn and "sessionStorage" not in fn and "localStorage" not in fn
    assert "hyperliquid-desk.tab" not in src
    # The market a tab shows is kept in the tab's session storage, per profile, read on load and reported from the
    # first poll, so a reload comes back on the same market; a click and an adopted answer keep it.
    assert 'const HD_MARKET_KEY = "hyperliquid-desk.market:" + HD_PROFILE;' in src
    assert "useState(keptMarket)" in src and "const marketRef = useRef(market);" in src
    assert src.count("keepMarket(name);") == 2
    # A tab back on screen claims the full market once, like a click: its next poll says changed=1.
    vis = src[src.index("function onVis() {"):src.index('document.addEventListener("visibilitychange", onVis);')]
    assert "chosen.current = true;" in vis and "poll(true);" in vis
    line = src[src.index("function FullMarketLine(props) {"):src.index("function NodeStrip(props) {")]
    assert ('"switching the relay\'s full view to " + here + (d.full_by_click ? " (a few seconds)" : " (within 15 s)")'
            in line)
    assert 'n + " dashboard tabs seen in the last minute (" + (tabs.markets || []).join(", ") + ")"' in line
    assert 'if (connected && full === here && mine !== "full")' in line      # no full market: no switch claimed


# --- the wording: which market holds the full view and what to do ---------------------------------------------------------
def relay_hello(views: dict) -> dict:
    return {"v": 2, "control": "hello", "epoch": 1794106250035, "session": "56cbe07228c59971c078c1ae284f078f",
            "pub_ms": 1, "mode": "LIVE", "started_ms": 1, "limits": {},
            "markets": {m: {"view": v, "start_seq": 10, "next_seq": 10, "oldest_seq": 1,
                            "snapshot": "pending" if v == "full" else "none"} for m, v in views.items()}}


def test_executions_only_names_the_market_held_in_full_and_says_what_to_do():
    c = client("relay")
    c.on_line(relay_hello({"BTC": "full", "HYPE": "execs", "xyz:SP500": "execs"}), 1, 1_000_000)
    assert c.views == {"BTC": "full", "HYPE": "execs", "xyz:SP500": "execs"}
    # The client keeps the short reason under the pinned prefix; the served view is worded from the demand's status:
    # tab a shows BTC (the full market), tab b shows HYPE, so HYPE's cards name BTC and the other tab.
    assert c.family_status("HYPE", "book")["reason"] == client_mod.EXECS_ONLY_REASON
    assert client_mod.EXECS_ONLY_REASON.startswith("executions only:")
    d = Demand(MARKETS, linger_s=60, grace_s=5)
    d.panel("BTC", now=0.0, tab="a")
    # One tab only (its own poll after a click on HYPE has yet to arrive): no other tab is spoken of.
    alone = panels.market_view(c, "HYPE", OPTS, 1, 1_000_000, demand=d.status(0.2))["families"]["book"]["reason"]
    assert alone == "executions only: the relay sends one market in full and BTC holds it; open HYPE here to take the full view"
    d.panel("HYPE", now=0.5, tab="b")
    st = d.status(1.0)
    assert st["full_market"] == "BTC" and st["tabs"] == {"count": 2, "markets": ["BTC", "HYPE"], "on_full": 1}
    view = panels.market_view(c, "HYPE", OPTS, 1, 1_000_000, demand=st)
    told = ("executions only: the relay sends one market in full and BTC holds it (another dashboard tab, which keeps it "
            "for up to a minute after it closes); open HYPE in full here (its market button, or the node feed card's "
            "button)")
    for fam in ("book", "triggers", "depth", "bands"):
        assert view["families"][fam]["state"] == "INVALID" and view["families"][fam]["reason"] == told, fam
    assert view["stops"]["reason"] == "triggers INVALID: " + told
    assert view["ladder"]["reason"] == "book INVALID: " + told
    assert view["families"]["flow"]["reason"] != told              # the executions themselves still flow
    # No "open one" is spoken of anywhere the user reads.
    assert "open one" not in json.dumps(view)
    # The market held in full reads as before.
    full = panels.market_view(c, "BTC", OPTS, 1, 1_000_000, demand=st)
    assert not str(full["families"]["book"]["reason"] or "").startswith("executions only")
    # The user clicks HYPE on tab b: the plugin wants HYPE while the relay still sends BTC. HYPE's cards say the switch
    # is under way (never "another dashboard tab"); BTC's, read by tab a, say HYPE holds it now.
    d.panel("HYPE", now=2.0, tab="b", changed=True)
    pending = "executions only: switching the relay's full view to HYPE (a few seconds)"
    view = panels.market_view(c, "HYPE", OPTS, 1, 1_000_000, demand=d.status(2.0))
    for fam in ("book", "triggers", "depth", "bands"):
        assert view["families"][fam]["reason"] == pending, fam
    assert view["ladder"]["reason"] == "book loading: " + pending and "another dashboard tab" not in json.dumps(view)
    assert view["families"]["book"]["loading"] is True and view["ladder"]["loading"] is True
    # Without a demand to go by (a view built outside the manager), the wording names the market the relay sends in
    # full and offers the view, and speaks of no other tab.
    plain = panels.market_view(c, "HYPE", OPTS, 1, 1_000_000)["families"]["book"]["reason"]
    assert plain == "executions only: the relay sends one market in full and BTC holds it; open HYPE here to take the full view"
    # Between a switch's view lines (no market in full for a moment) the wording says a switch is under way.
    c.on_line({"v": 2, "control": "view", "epoch": 1794106250035, "session": "56cbe07228c59971c078c1ae284f078f",
               "pub_ms": 2, "market": "BTC", "view": "execs", "next_seq": 10, "oldest_seq": 1, "start_seq": 10,
               "snapshot": "none"}, 2, 2_000_000)
    mid = panels.market_view(c, "BTC", OPTS, 2, 2_000_000)["families"]["book"]["reason"]
    assert mid == "executions only: the relay sends one market in full and a switch is under way; open BTC here to take the full view"
    # The same moment with the demand to go by: HYPE's cards say the switch is under way, and BTC's (read by tab a)
    # say HYPE holds it, the other tab's market.
    assert panels.market_view(c, "HYPE", OPTS, 2, 2_000_000, demand=d.status(2.0))["families"]["book"]["reason"] == pending
    assert panels.market_view(c, "BTC", OPTS, 2, 2_000_000, demand=d.status(2.0))["families"]["book"]["reason"] == (
        "executions only: the relay sends one market in full and HYPE holds it (another dashboard tab, which keeps it for "
        "up to a minute after it closes); open BTC in full here (its market button, or the node feed card's button)")
    # Tab b (the holder, by its click) is hidden and expires; tab a still shows BTC, so BTC is wanted again, chosen by
    # the tabs' polls: the pending wording says the wait that applies now, up to 15 s after the last switch.
    d.panel("BTC", now=62.5, tab="a")
    st = d.status(62.5)
    assert st["full_market"] == "BTC" and st["full_by_click"] is False and st["tabs"]["count"] == 1
    assert panels.market_view(c, "BTC", OPTS, 2, 2_000_000, demand=st)["families"]["book"]["reason"] == \
        "executions only: switching the relay's full view to BTC (within 15 s)"


def test_after_a_reconnect_without_a_resume_an_executions_only_market_keeps_the_reworded_reason():
    """A market the relay sends as executions only has a sequence position from before the connection dropped. The
    reconnect's hello names the same views without a resume: the market's full-data families keep the "executions
    only:" reason the panels reword (the market held in full named, what to do), never the reconnect's own reason, so
    the cards and the strip agree after a relay restart or a network blip; the flow family keeps the reconnect's
    reason, since its window did lose the gap."""
    c = client("relay")
    c.on_line(relay_hello({"BTC": "full", "HYPE": "execs"}), 1, 1_000_000)
    assert c.markets["HYPE"].last_seq == 9 and c.family_status("HYPE", "book")["reason"] == client_mod.EXECS_ONLY_REASON
    c.on_disconnect("the relay closed the connection (code 1000)", 3)
    c.on_connect(4)
    c.on_line(relay_hello({"BTC": "full", "HYPE": "execs"}), 5, 5_000_000)
    assert c.views == {"BTC": "full", "HYPE": "execs"}
    for fam in ("book", "triggers", "depth", "bands"):
        assert c.family_status("HYPE", fam)["reason"] == client_mod.EXECS_ONLY_REASON, fam
    assert c.family_status("HYPE", "flow")["reason"] == "reconnected without a resume (none)"
    assert c.family_status("BTC", "book")["reason"] == "reconnected without a resume (pending)"
    d = Demand(MARKETS, linger_s=60, grace_s=5)
    d.panel("BTC", now=0.0, tab="a")
    d.panel("HYPE", now=0.5, tab="b")
    view = panels.market_view(c, "HYPE", OPTS, 5, 5_000_000, demand=d.status(1.0))
    told = ("executions only: the relay sends one market in full and BTC holds it (another dashboard tab, which keeps it "
            "for up to a minute after it closes); open HYPE in full here (its market button, or the node feed card's "
            "button)")
    for fam in ("book", "triggers", "depth", "bands"):
        assert view["families"][fam]["reason"] == told, fam
    assert view["ladder"]["reason"] == "book INVALID: " + told and "reconnected" not in view["ladder"]["reason"]
    assert view["families"]["flow"]["reason"] == "reconnected without a resume (none)"


def test_a_reloaded_page_reports_the_market_it_kept_and_the_full_view_stays():
    """The only tab clicked HYPE (the relay's full view) and is reloaded: the new page load has an id of its own and
    reports HYPE from its first poll (the market kept in the tab's session storage). The old record holds HYPE until
    it expires, so the full market stays HYPE throughout, both records count as tabs on it, and no card speaks of
    another tab holding the view. A reload of a tab beside the holder takes nothing: the holder keeps the view, and
    the reloaded page reads that another tab, a real one, holds it."""
    d = Demand(MARKETS, linger_s=60, grace_s=5)
    d.panel("HYPE", now=0.0, tab="a1", changed=True)
    for t in range(1, 31):
        d.panel("HYPE", now=float(t), tab="a1")
    d.panel("HYPE", now=31.0, tab="a2")                 # the reloaded page's first poll: the kept market, no click
    st = d.status(31.0)
    assert st["full_market"] == "HYPE" and st["tabs"] == {"count": 2, "markets": ["HYPE"], "on_full": 2}
    c = client("relay")
    c.on_line(relay_hello({"HYPE": "full", "BTC": "execs", "xyz:SP500": "execs"}), 1, 1_000_000)
    assert panels.market_view(c, "BTC", OPTS, 1, 1_000_000, demand=st)["families"]["book"]["reason"] == \
        "executions only: the relay sends one market in full and HYPE holds it; open BTC here to take the full view"
    assert not str(panels.market_view(c, "HYPE", OPTS, 1, 1_000_000, demand=st)["families"]["book"]["reason"] or "") \
        .startswith("executions only")
    d.panel("HYPE", now=90.5, tab="a2")                 # the old record expired, 60 s after its last poll
    assert d.status(90.5)["full_market"] == "HYPE" and d.status(90.5)["tabs"] == {"count": 1, "markets": ["HYPE"], "on_full": 1}
    d.panel("BTC", now=91.0, tab="b1")                  # a second tab on BTC, no click: HYPE stays
    d.panel("BTC", now=92.0, tab="b2")                  # that tab reloaded: still no click
    st = d.status(92.0)
    assert st["full_market"] == "HYPE" and st["tabs"] == {"count": 3, "markets": ["BTC", "HYPE"], "on_full": 1}
    assert panels.market_view(c, "BTC", OPTS, 1, 1_000_000, demand=st)["families"]["book"]["reason"].startswith(
        "executions only: the relay sends one market in full and HYPE holds it (another dashboard tab, which keeps it for "
        "up to a minute after it closes); open BTC in full here")


# --- a node tool's own subscription for a third market leaves the panels' full market alone --------------------------
def test_a_node_tool_asking_for_a_third_market_does_not_disturb_the_panels_full_market():
    async def run():
        async with RelayStandIn() as relay:
            m = NodeManager(DeskConfig(markets=MARKETS, node_feed=relay.url))
            stop = asyncio.Event()
            tasks = m.tasks(stop)
            m.panel_seen("BTC", tab="a")
            m.panel_seen("HYPE", tab="b")                  # a second tab, no click: BTC stays in full
            assert await _until(lambda: m.live.views.get("BTC") == "full")
            assert relay.handshakes[0]["markets"] == ["BTC", "BTC.owner_pos"]
            assert m.demand.status(time.monotonic())["full_market"] == "BTC"
            # A tool call needs xyz:SP500 in full: a short subscription of its own, never a switch of the panels' view.
            lease = m.lease("xyz:SP500")
            assert lease["via"] == "a subscription of its own"
            assert await _until(lambda: len(relay.handshakes) == 2)
            assert relay.handshakes[1] == {"v": 2, "markets": ["xyz:SP500", "xyz:SP500.owner_pos"], "execs": [],
                                           "start": "snapshot"}
            assert await _until(lambda: m.tool_clients["xyz:SP500"]["client"].views.get("xyz:SP500") == "full")
            await asyncio.sleep(0.6)
            assert relay.switches == [] and m.live.views.get("BTC") == "full"
            st = m.demand.status(time.monotonic())
            assert st["full_market"] == "BTC" and st["tabs"]["markets"] == ["BTC", "HYPE"]
            assert m.demand.want(time.monotonic()) == ("BTC", MARKETS)
            # The tab showing HYPE reads the full market's name in its reason, from the panels' own client.
            hype = m.views(int(time.time() * 1000), time.monotonic_ns())["HYPE"]["live"]
            assert ("BTC holds it (another dashboard tab, which keeps it for up to a minute after it closes)"
                    in hype["families"]["book"]["reason"])
            m.release(lease["id"])
            assert await _until(lambda: relay.closed == 1, timeout=4)
            assert m.tool_clients == {} and relay.switches == [] and m.live.views.get("BTC") == "full"
            assert m.demand.status(time.monotonic())["full_market"] == "BTC"
            stop.set()
            await asyncio.gather(*tasks)
    asyncio.run(run())


def test_the_status_served_to_the_tab_carries_the_full_market_and_the_tabs():
    async def run():
        async with RelayStandIn() as relay:
            m = NodeManager(DeskConfig(markets=MARKETS, node_feed=relay.url))
            stop = asyncio.Event()
            tasks = m.tasks(stop)
            m.panel_seen("HYPE", tab="a", changed=True)
            assert await _until(lambda: m.live.views.get("HYPE") == "full")
            st = m.status()["live"]["relay"]
            assert st["views"]["HYPE"] == "full" and st["demand"]["full_market"] == "HYPE"
            assert st["demand"]["tabs"] == {"count": 1, "markets": ["HYPE"], "on_full": 1}
            assert json.dumps(st)                           # served as it is: nothing in it that JSON can't carry
            stop.set()
            await asyncio.gather(*tasks)
    asyncio.run(run())


# --- the wanted view and its rule are read under one lock; the tab records are capped --------------------------------
def test_decide_reads_the_wanted_view_and_the_rule_under_one_lock():
    """The transport goes by the wanted view and by_click together (demand.decide), read under one lock, so a click
    landing between two reads can't pair a change the tabs made with the click's short spacing, or a click with the
    long one. want() and by_click() stay for the status and the tests; a tool's fixed demand decides (its view, False)."""
    d = Demand(MARKETS, linger_s=60, grace_s=5)
    d.panel("BTC", now=0.0, tab="a")
    d.panel("HYPE", now=1.0, tab="b", changed=True)
    real, entries = d._lock, []

    class Counting:
        def __enter__(self):
            entries.append(1)
            return real.__enter__()

        def __exit__(self, *exc):
            return real.__exit__(*exc)
    d._lock = Counting()
    assert d.decide(1.5) == (("HYPE", MARKETS), True) and len(entries) == 1
    assert (d.want(1.5), d.by_click(1.5)) == d.decide(1.5) and len(entries) == 4
    d.switched(2.0, "HYPE")
    d.panel("BTC", now=62.0, tab="a")                   # tab b expired: BTC by the tabs' polls, the long wait
    entries.clear()
    assert d.decide(62.0) == (("BTC", MARKETS), False) and len(entries) == 1
    assert d.status(62.0)["full_by_click"] is False
    assert transport.FixedDemand("xyz:SP500", []).decide(62.0) == (("xyz:SP500", []), False)
    # The transport reads both through decide (at the connect and in the switch loop), never one after the other.
    src = (ROOT / "hl_desk" / "node" / "transport.py").read_text()
    assert "demand.decide(" in src and "demand.by_click(" not in src and "chosen_at" not in src


def test_the_tab_records_are_capped_and_the_holder_is_never_dropped():
    """At most MAX_TABS (32) tab records are kept: a 33rd id within the linger replaces the record seen least recently,
    never the one holding the full market (by its click, or as the record on it seen last), so the full view stays
    where it was and a poll's work stays bounded. A poll from a known id never drops anyone."""
    from hl_desk.node.demand import MAX_TABS
    assert MAX_TABS == 32
    d = Demand(MARKETS, linger_s=60, grace_s=5)
    d.panel("BTC", now=0.0, tab="holder", changed=True)             # the click that chose BTC: seen least recently
    for i in range(31):
        d.panel("HYPE", now=1.0 + i, tab=f"t{i}")                   # 31 tabs on HYPE: 32 records in all
    st = d.status(32.0)
    assert st["tabs"] == {"count": 32, "markets": ["BTC", "HYPE"], "on_full": 1} and st["full_market"] == "BTC"
    d.panel("HYPE", now=33.0, tab="t31")                            # a 33rd id at the cap
    st = d.status(33.0)
    assert st["tabs"] == {"count": 32, "markets": ["BTC", "HYPE"], "on_full": 1} and st["full_market"] == "BTC"
    assert "holder" in d.tabs and "t0" not in d.tabs and "t31" in d.tabs     # t0: seen least recently after the holder
    d.panel("HYPE", now=34.0, tab="t1")                             # a known id: nothing dropped
    assert len(d.tabs) == 32 and "holder" in d.tabs
    for i in range(32, 60):
        d.panel("HYPE", now=35.0 + (i - 32) * 0.5, tab=f"t{i}")      # 28 more new ids: the holder stays through all
    assert len(d.tabs) == 32 and "holder" in d.tabs and d.status(49.0)["full_market"] == "BTC"
    assert d.status(49.0)["tabs"]["on_full"] == 1
    # Without a click the holder is the record on the full market seen last: with every tab on it, another one goes,
    # and the full market stays.
    d2 = Demand(MARKETS, linger_s=600, grace_s=5)
    for i in range(32):
        d2.panel("BTC", now=float(i), tab=f"b{i}")                  # all on BTC, chosen by the tabs' polls
    assert d2.status(32.0)["full_market"] == "BTC" and d2.status(32.0)["tabs"]["on_full"] == 32
    d2.panel("HYPE", now=40.0, tab="h0")
    assert len(d2.tabs) == 32 and "b0" not in d2.tabs and "b31" in d2.tabs
    assert d2.status(40.0)["full_market"] == "BTC"
    assert d2.status(40.0)["tabs"] == {"count": 32, "markets": ["BTC", "HYPE"], "on_full": 31}
    # A record past the linger goes by expiry, so a new id then needs no eviction.
    d3 = Demand(MARKETS, linger_s=60, grace_s=5)
    for i in range(32):
        d3.panel("BTC", now=float(i), tab=f"c{i}")
    d3.panel("HYPE", now=61.0, tab="late")                          # c0 expired a moment ago: nothing else dropped
    assert len(d3.tabs) == 32 and "c0" not in d3.tabs and "c1" in d3.tabs and "late" in d3.tabs
