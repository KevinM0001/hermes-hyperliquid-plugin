"""The protocol v2 client state machine (PROTOCOL.md section 6 client rules, 8 freshness, 9 replay).

Section 8 freshness: a late family labels, it doesn't withhold; clock skew is a label and a correction of the delay
(release 1.1.0), never a reason to withhold; UNKNOWN is reserved and no longer produced. The catching-up claim is held
on the history's owner for CATCHUP_HOLD_MS past the last pass of its rate test, so a bursty drain reads one word, and is
served with its remainder (catching_up_hold_ms). A connected feed that stops sending watermarks past the silence
threshold is labelled silent (silent_ms, a reason beginning "feed silent:"), apart from a node that is behind. An
INVALID family whose snapshot is expected on this connection carries loading (nothing arrived yet, a restart from a
snapshot), never after a fault.

State is partitioned by (source, mode, epoch, session, replay_session, market) and, within a market, by
family. One FeedClient serves one input stream: one source in one mode (LIVE from a socket or relay,
or REPLAY from a recording). A new producer session, or a new replay session, replaces every market's
state at once; nothing is carried forward, and a session the client has left is retired for good.

Transport-agnostic: the transport calls on_line() with each decoded line and its receipt times (wall
clock and monotonic), and on_disconnect()/on_connect(). check_deadlines() enforces the snapshot
assembly time bound when no line arrives at all.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field

from .book import BookError, NodeBook
from .flow import NodeFlow
from .proto import (CLIENT_DEFAULTS, FAMILIES, KIND_FAMILY, OWNER_POS_SUFFIX, SNAPSHOT_KINDS, STATE_FAMILIES, VERSION,
                    VIEW_FAMILIES, dec)
from .triggers import NodeTriggers, TriggerError


def delay_state(delay_ms, limits: dict) -> tuple[str, str | None]:
    """A family's state from the market's averaged node-feed delay (client.delay), with its reason."""
    win = limits.get("delay_window_ms", 5_000) / 1000
    if not isinstance(delay_ms, (int, float)):
        return "STALE", "the node feed's delay isn't known"
    if delay_ms > limits["stale_after_ms"]:
        return "STALE", (f"the node feed's delay is {delay_ms / 1000:.1f} s ({win:g} s average; stale above "
                         f"{limits['stale_after_ms'] / 1000:g} s); heartbeats don't count")
    if delay_ms > limits["delayed_after_ms"]:
        return "BEHIND", (f"the node feed's delay is {delay_ms / 1000:.1f} s ({win:g} s average; delayed above "
                          f"{limits['delayed_after_ms'] / 1000:g} s)")
    return "LIVE", None

CATCHUP_QUIET_MS = 5_000       # the rate test fails once no timed watermark has arrived for 5 s (a bursty drain pauses
                               # more than 2 s between bursts)
# Once the rate test passes the claim is held this long past the last pass while the average stays above the delayed
# limit and the market's last watermark is within the silence threshold; one-sided (catching up never waits, "delayed"
# can't return inside the hold); kept on the history's owner (MarketFeed, PosStream) and cleared with the history; served
# as the remainder (catching_up_hold_ms) so a reader drops the claim on the status's own age.
CATCHUP_HOLD_MS = 10_000
CATCHUP_MARGIN_MS = 1_000      # block time must outrun the clock by more than the feed's receipt jitter
# A family that just became valid is measuring its delay until its first timed watermark: for at least this long (or
# four watermark intervals of the producer's hello) it reads STALE with measuring true, then STALE with no_watermark_ms.
MEASURING_MIN_MS = 2_000
# Every line of the window received at least this long after its publication stamp is noted as transit, buffering or
# a clock ahead (the public clock_skew warn_abs_ms); the delay counts it, nothing is withheld.
AHEAD_NOTE_MS = 2_000


def catching_up(hist, now_mono_ns: int, delay_ms, cfg: dict) -> bool:
    """Whether the feed is catching up rather than lagging (Kevin, Nov 11): over the delay's own window (delay_window_ms,
    5 s) the node's block time advanced at more than twice the clock's pace, which only a replay of buffered lines does
    (a feed that is merely behind advances at the clock's pace), the latest watermark arrived within CATCHUP_QUIET_MS,
    and delay_ms, the averaged delay the family's state is judged by (rounded, as served), is still above the delayed
    limit (under it the family reads LIVE). The rate is judged over the same span the average integrates: from the
    sample that governs the delay at the window's start (the last one at or before it) to the latest, so the claim
    lasts exactly as long as the average remembers the replay and the flag and the state end together; the block time
    must gain more than CATCHUP_MARGIN_MS on the clock so a feed's ordinary receipt jitter never reads as a replay.
    hist holds (receipt mono ns, receipt wall ms minus block time ms); a falling offset is block time outrunning the
    clock."""
    if not isinstance(delay_ms, (int, float)) or delay_ms <= cfg["delayed_after_ms"]:
        return False
    if len(hist) < 2 or now_mono_ns - hist[-1][0] > CATCHUP_QUIET_MS * 1_000_000:
        return False
    lo = now_mono_ns - cfg.get("delay_window_ms", 5_000) * 1_000_000
    before = [h for h in hist if h[0] <= lo]
    first, last = (before[-1] if before else hist[0]), hist[-1]
    if last is first:
        first = hist[-2]
    wall_ms = (last[0] - first[0]) / 1e6
    gained_ms = first[1] - last[1]           # how much the offset fell: block time gained on the clock
    return wall_ms > 0 and gained_ms > wall_ms + CATCHUP_MARGIN_MS


# Clock skew is judged on the worst offset (receipt wall time minus publication time) among the LIVE lines accepted in
# the last SKEW_WINDOW_MS: a delayed line, whose offset is large, never clears a skew seen moments before it. Skew is a
# label and a correction (behind_ms is added to the delay as a lower bound of the true age), never a withholding state.
# Silence doesn't clear it: the two clocks don't change because the feed is quiet; a window of well-clocked lines does,
# and only a window: after a quiet spell the first line judges alone (the earlier samples are past the horizon), so a
# skew judged on more than one line stands on its evidence until the window has refilled (_skew_window_full), never
# cleared by one line; a skew judged on a single line is provisional and the next lines re-judge it.
# `bad` is a deprecated alias of `suspected`, kept for readers of node_status.
SKEW_WINDOW_MS = 10_000


def _skew_reset() -> dict:
    return {"suspected": False, "bad": False, "behind_ms": 0, "last_offset_ms": None, "worst_offset_ms": None,
            "ahead_ms": None, "window_ms": SKEW_WINDOW_MS, "samples": 0, "last_sample_mono_ns": None}

NS = 1_000_000_000
# Families delivered only with a market's full data. A relay's executions view (profile hl-relay-2) carries the flow
# family alone (execs and watermark lines), with `filtered` ranges for everything else.
FULL_ONLY = ("book", "triggers", "depth", "bands")
# The reason kept on the full-data families of a market the relay sends as executions only. The panels serve it with
# the market held in full named and what to do (panels.execs_only_reason); the prefix "executions only:" is the pin.
EXECS_ONLY_REASON = "executions only: the relay sends another market in full"
WAITING_REASON = "connected, but the relay has no feed from the node right now (it is waiting for its publisher)"
BOOK_FIELDS = ["oid", "side", "px", "sz", "user", "time_ms"]
TRIG_FIELDS = ["oid", "side", "kind", "trigger_px", "sz", "position_tpsl", "user", "time_ms"]


@dataclass
class Family:
    name: str
    valid: bool = False
    reason: str = "no snapshot yet"
    applied_through: int | None = None     # market seq through which this family's state is current
    last_change_seq: int | None = None     # seq of the last message that changed this family
    since_seq: int | None = None           # seq at which the family became valid
    wm_block: int | None = None
    wm_block_time_ms: int | None = None
    wm_recv_wall_ms: int | None = None
    wm_recv_mono_ns: int | None = None
    valid_since_mono_ns: int | None = None  # when the family became valid (the measuring window starts here)
    # The family's snapshot is expected (nothing has arrived for it yet, or it restarts from a snapshot after a view
    # switch or a reconnect): INVALID reads "loading", not a fault. Cleared by every invalidation that names a fault.
    loading: bool = True

    def invalidate(self, reason: str, loading: bool | None = False) -> None:
        self.valid = False
        self.reason = reason
        if loading is not None:
            self.loading = loading
        self.applied_through = None
        self.since_seq = None
        self.wm_block = self.wm_block_time_ms = self.wm_recv_wall_ms = self.wm_recv_mono_ns = None
        self.valid_since_mono_ns = None


@dataclass
class Assembly:
    family: str
    kind: str
    snapshot_id: str
    parts: int
    through_seq: int
    next_part: int
    started_mono_ns: int
    coverage: dict | None
    rows: list = field(default_factory=list)
    bytes: int = 0
    excluded: dict | None = None
    total: int | None = None
    block: int | None = None
    block_time_ms: int | None = None


class MarketFeed:
    def __init__(self, market: str, stream: str) -> None:
        self.market = market
        self.fam = {f: Family(f) for f in FAMILIES}
        self.fam["flow"].reason = "no watermark yet"
        self.last_seq: int | None = None        # last market seq processed
        self.run_start: int | None = None       # first seq of the current contiguous run (the gap boundary)
        # The triggers' data version: the block of the last applied trigger snapshot or delta (complete through it: one
        # trig_delta per block), apart from the freshness watermark, which may not have reached it yet.
        self.trig_data_block: int | None = None
        self.trig_data_block_time_ms: int | None = None
        self.expected_start: int | None = None  # from hello.markets[m].start_seq
        self.book: NodeBook | None = None
        self.wm_hist: deque = deque()                # (receipt mono ns, receipt wall ms - block time ms) per timed watermark
        self.catchup_hold_until_mono_ns: int | None = None   # the catching-up claim's hold (CATCHUP_HOLD_MS), with wm_hist
        self.triggers: NodeTriggers | None = None
        self.depth: dict | None = None
        self.bands: dict | None = None
        self.flow = NodeFlow(stream)
        self.assembly: Assembly | None = None
        self.held: list[dict] = []              # complete snapshots offered ahead of the stream
        self.buffer: deque[tuple] = deque()     # book/trigger deltas (seq, kind, body, block, block_time_ms) since run_start
        self.block: int | None = None
        self.block_time_ms: int | None = None
        self.crossed: dict | None = None        # set when the book is seen crossed, cleared by a snapshot
        self.first_valid_mono_ns: int | None = None   # when the market's first family became valid (the delay block's measuring)
        self.invalidations = 0                         # gaps and other whole-market invalidations seen on this partition
        # After a relay switch to full data that kept the flow window: the copy from the relay's snapshot repeats
        # lines the client already received, with their original sequence numbers. The flow consumed every executions
        # and watermark line up to the position it had at the switch (the switch was checked continuous, and a
        # filtered range never covers one), so copy lines up to that sequence are applied to sequence and state, never
        # to the flow, its bursts or its panels again (a block time running backwards would be a rejection). Anything
        # after it, even in the same block, is new (Codex review 4 of 2104851, B1: a block-based horizon dropped an
        # execution whose block had only been seen in a book delta).
        self.flow_seen_through_seq: int | None = None
        self.counters = {"duplicates": 0, "gaps": 0, "snapshots_swapped": 0, "snapshots_rejected": 0,
                         "snapshots_discarded": 0, "snapshot_mismatches": 0, "orphan_parts": 0,
                         "deltas_unapplied": 0, "delta_errors": 0, "held_snapshots": 0, "watermarks_without_time": 0,
                         "watermarks_inconsistent": 0}
        self.events: deque[dict] = deque(maxlen=50)   # invalidations, swaps, rejections (for status)
        self.opos = PosStream()                       # the owner position stream (4.8), joined by name and block

    def note(self, what: str, **kw) -> None:
        self.events.appendleft({"what": what, "seq": self.last_seq, **kw})


class PosStream:
    """The market's owner position stream ("<market>.owner_pos", PROTOCOL.md 4.8, revision 2.3): its own sequence,
    assembly and watermarks under the v2 rules, joined to the market by name and by block. It holds the signed
    position of every owner of a waiting whole-position TP/SL in the market, as the node's state has it; nothing here
    is an estimate, and nothing here ever leaves the plugin per account."""

    def __init__(self) -> None:
        self.fam = Family("owner_pos")
        self.fam.reason = "no owner position stream yet"
        self.offered = False                    # the hello listed the stream
        self.unavailable: str | None = None     # the feed has no positions for this market (hello or the producer said)
        self.last_seq: int | None = None
        self.run_start: int | None = None
        self.expected_start: int | None = None
        self.assembly: Assembly | None = None
        self.positions: dict | None = None      # address -> signed Decimal position
        self.basis: str | None = None
        self.block: int | None = None
        self.block_time_ms: int | None = None
        # The positions' data version: the block of the last applied snapshot or delta (the state is complete through
        # it: one delta per block). Separate from the freshness watermark, which may not have reached it yet.
        self.data_block: int | None = None
        self.data_block_time_ms: int | None = None
        self.wm_hist: deque = deque()             # the stream's own timed watermarks: (receipt mono ns, receipt wall - block time)
        self.catchup_hold_until_mono_ns: int | None = None   # the stream's catching-up hold, cleared with its history
        self.counters = {"duplicates": 0, "gaps": 0, "snapshots_applied": 0, "snapshots_rejected": 0,
                         "snapshots_discarded": 0, "snapshot_mismatches": 0, "orphan_parts": 0, "deltas_unapplied": 0,
                         "unknown_kinds": 0, "sets": 0, "drops": 0, "watermarks_inconsistent": 0}

    def invalidate(self, reason: str, loading: bool | None = False) -> None:
        self.fam.invalidate(reason, loading)
        self.positions = None
        self.assembly = None
        self.data_block = self.data_block_time_ms = None
        self.wm_hist.clear()                      # the stream's delay restarts at its next timed watermark
        self.catchup_hold_until_mono_ns = None    # and so does its catching-up claim


class FeedClient:
    def __init__(self, source: str, mode: str = "LIVE", cfg: dict | None = None) -> None:
        self.source = source
        self.mode = mode
        self.cfg = dict(CLIENT_DEFAULTS) | (cfg or {})
        self.epoch: int | None = None
        self.session: str | None = None
        self.retired: set[tuple] = set()
        self.replay_session: str | None = None
        self.retired_replay: set[str] = set()
        self.markets: dict[str, MarketFeed] = {}
        self.hello: dict | None = None
        self.limits: dict = {}
        self.labels: dict = {}
        self.replay: dict | None = None         # the replay status from REPLAY heartbeats
        self.connection = {"state": "never connected", "since_wall_ms": None, "reason": None}
        self.skew = _skew_reset()
        self.skew_samples: deque[tuple[int, int]] = deque()     # (monotonic ns, offset ms) of accepted LIVE lines
        self._accepted = False
        self.last_line_mono_ns: int | None = None
        self.last_heartbeat_mono_ns: int | None = None
        self.counters = {"lines": 0, "retired_ignored": 0, "retired_replay_ignored": 0, "unsupported": 0,
                         "malformed": 0, "sessions": 0, "replay_sessions": 0, "unknown_market": 0,
                         "dropped": 0, "replay_unavailable": 0, "errors": 0}
        # Relay views (profile hl-relay-2): the view each market has on this connection ("full" / "execs"), as the
        # relay announced it in its hello or a view line, and the relay's own heartbeat (never a freshness source).
        self.views: dict[str, str] = {}
        self.relay: dict | None = None
        self.listeners: list = []               # callables(event: dict) for panels (bursts, alerts)
        self.burst_rule_factory = None          # (market, client) -> bursts.NodeBurstRule, for node-mode bursts

    # --- partition -------------------------------------------------------------
    def stream_label(self) -> str:
        from .transport import source_label                      # the label, never a local path
        parts = [source_label(self.source), self.mode, f"epoch {self.epoch}", f"session {self.session}"]
        if self.mode == "REPLAY":
            parts.append(f"replay {self.replay_session}")
        return " · ".join(str(p) for p in parts)

    def _new_partition(self, why: str) -> None:
        self.skew_samples.clear()                    # a new session or replay learns its clock relationship anew
        self.skew = _skew_reset()
        old = self.markets
        self.markets = {}
        for m, mf in old.items():
            mf.note("partition replaced", reason=why)
        self.counters["sessions"] += 1
        # The relay's views (self.views) outlive the partition: a position stream the connection's hello announced is
        # offered again when its market's fresh feed is built (_market), since no new hello will name it.

    def _market(self, name: str) -> MarketFeed:
        mf = self.markets.get(name)
        if mf is None:
            mf = self.markets[name] = MarketFeed(name, self.stream_label())
            if self.burst_rule_factory is not None:
                mf.flow.bursts = self.burst_rule_factory(name, self)
            if self.views.get(name + OWNER_POS_SUFFIX) == "full":
                # A relay's hello comes only at connect. When the producer starts a new session on the same connection,
                # the next line's epoch replaces the partition with no hello to announce the position stream again,
                # while the view the hello gave it stands. The announcement is kept, and only that: the stream is
                # offered as a fresh one (no sequence to resume, nothing unavailable), started by the new session's own
                # first line and snapshot.
                mf.opos.offered = True
        return mf

    def unreadable_line(self, why: str) -> None:
        """A line that can't be read or assigned to a market: counted, and, as in the burst calibration's rule, an
        unreadable record in every market's burst windows (it could have been any market's)."""
        self.counters["malformed"] += 1
        for mf in self.markets.values():
            if mf.flow.bursts is not None:
                mf.flow.bursts.unreadable(why)

    def reset(self, reason: str) -> None:
        """Forget the source's state, so the next connection starts every market from a fresh snapshot with nothing
        resumed (node data paused while nothing used it, then wanted again: handoff 1d step 7)."""
        self.retired, self.epoch, self.session = set(), None, None
        self.views = {}
        self._new_partition(reason)

    # --- connection --------------------------------------------------------------
    def on_connect(self, wall_ms: int) -> None:
        self.connection = {"state": "connected", "since_wall_ms": wall_ms, "reason": None}

    def on_disconnect(self, reason: str, wall_ms: int) -> None:
        self.connection = {"state": "disconnected", "since_wall_ms": wall_ms, "reason": reason}
        for mf in self.markets.values():
            self._discard_assembly(mf, f"connection closed ({reason})")
            self._discard_stream_assembly(mf.opos, f"connection closed ({reason})", loading=None)

    # --- lines ---------------------------------------------------------------------
    def on_line(self, obj: dict, wall_ms: int, mono_ns: int) -> None:
        self.counters["lines"] += 1
        self.last_line_mono_ns = mono_ns
        if not isinstance(obj, dict):
            self.unreadable_line("a feed line that isn't a JSON object")
            return
        if obj.get("v") != VERSION:
            self.counters["unsupported"] += 1
            return
        self.check_deadlines(mono_ns, wall_ms)
        if obj.get("mode") == "REPLAY" and self.mode != "REPLAY":
            # The source turned out to be a replay (a replayer behind a configured feed): from now on it is REPLAY,
            # never live data, in a fresh partition.
            self.mode = "REPLAY"
            self.retired, self.epoch, self.session = set(), None, None
            self._new_partition("the source serves a REPLAY")
        if self.mode == "REPLAY" and not self._replay_session_ok(obj):
            return
        self._accepted = False
        if "control" in obj:
            self._control(obj, wall_ms, mono_ns)
        elif "kind" in obj:
            self._market_line(obj, wall_ms, mono_ns)
        else:
            self.unreadable_line("a feed line that is neither a control nor a market line")
            return
        # The clock relationship is learned only from LIVE lines the current session accepted: a market line that
        # advanced its sequence, or the session's own hello or heartbeat. A duplicate, retired, foreign or malformed
        # line never changes it, and a delayed one can't clear a skew seen within the window. A recording's stamps say
        # nothing about this machine's clock, so REPLAY lines never touch it.
        if self._accepted and self.mode != "REPLAY" and isinstance(obj.get("pub_ms"), int):
            self._note_clock(wall_ms - obj["pub_ms"], mono_ns)

    def _note_clock(self, off: int, mono_ns: int) -> None:
        self.skew_samples.append((mono_ns, off))
        horizon = mono_ns - SKEW_WINDOW_MS * 1_000_000
        while self.skew_samples and self.skew_samples[0][0] < horizon:
            self.skew_samples.popleft()
        worst = min(o for _, o in self.skew_samples)
        tol = self.cfg["skew_tolerance_ms"]
        if self.skew.get("suspected") and (self.skew.get("samples") or 0) >= 2 and worst >= -tol and not self._skew_window_full(mono_ns):
            # The window hasn't refilled since a quiet spell: one buffered or delayed line (a large offset) would clear a
            # skew seen moments before it, so a judgement that rested on a window of lines stands on its evidence (the
            # note says how old it is) and only the latest offset is noted; one that rested on a single line is
            # provisional and the next lines re-judge it. A line that shows the skew again is judged at once, below.
            self.skew = dict(self.skew, last_offset_ms=off)
            return
        # A negative receipt offset can only be this clock behind the producer's: the worst one over the window is the
        # least the clock is behind, and the delay counts it. Transit and buffering can't be told apart from a clock
        # ahead, so a window whose every line arrived long after its stamp is noted (ahead_ms), never corrected away.
        behind = -worst if worst < -tol else 0
        self.skew = {"suspected": behind > 0, "bad": behind > 0, "behind_ms": behind, "last_offset_ms": off,
                     "worst_offset_ms": worst, "ahead_ms": worst if worst > AHEAD_NOTE_MS else None,
                     "window_ms": SKEW_WINDOW_MS, "samples": len(self.skew_samples), "last_sample_mono_ns": mono_ns}

    def _skew_window_full(self, mono_ns: int) -> bool:
        """Whether the skew samples span the window less one line interval (the producer's heartbeat interval, 1 s when
        the hello gave none): the judgement then rests on a window of lines, not on the first few after a silence."""
        if len(self.skew_samples) < 2:
            return False
        hb = self.limits.get("heartbeat_interval_ms")
        hb = hb if isinstance(hb, int) and not isinstance(hb, bool) and hb > 0 else 1000
        return mono_ns - self.skew_samples[0][0] >= (SKEW_WINDOW_MS - hb) * 1_000_000

    def _measuring_max_ms(self) -> int:
        """How long a family that just became valid reads 'measuring' before its missing watermark is said plainly:
        four of the producer's watermark intervals (hello.limits), at least MEASURING_MIN_MS."""
        wi = self.limits.get("watermark_interval_ms")
        if isinstance(wi, int) and not isinstance(wi, bool) and wi > 0:
            return max(MEASURING_MIN_MS, 4 * wi)
        return MEASURING_MIN_MS

    @staticmethod
    def _became_valid(mf: MarketFeed, f: Family, mono_ns: int, market: bool = True) -> None:
        """The moment a family became valid, recorded wherever f.valid flips to True (the swap for book and triggers,
        the first depth or bands line, the flow's first watermark, the owner position snapshot): the measuring window
        of its status runs from here. The market's own first validity (the delay block's measuring) is set by the
        market families only: the position stream's watermarks judge the stream, not the market."""
        if f.valid_since_mono_ns is None:
            f.valid_since_mono_ns = mono_ns
        if market and mf.first_valid_mono_ns is None:
            mf.first_valid_mono_ns = mono_ns

    def _replay_session_ok(self, obj: dict) -> bool:
        rs = obj.get("replay_session")
        if not isinstance(rs, str):
            self.counters["malformed"] += 1
            return False
        if rs in self.retired_replay:
            self.counters["retired_replay_ignored"] += 1
            return False
        if rs != self.replay_session:
            if self.replay_session is not None:
                self.retired_replay.add(self.replay_session)
            self.replay_session = rs
            self.counters["replay_sessions"] += 1
            # A new replay session: every market's state is replaced and the producer session is re-learned;
            # producer-session retirement starts over inside it (the recording's sessions are replayed again).
            self.retired = set()
            self.epoch = self.session = None
            self._new_partition("new replay session")
        return True

    def _session_ok(self, epoch, session) -> bool:
        """Apply rule 6.1; True when the line belongs to the current session (switching to it if newer)."""
        if not isinstance(epoch, int) or not isinstance(session, str):
            self.counters["malformed"] += 1
            return False
        key = (epoch, session)
        if key in self.retired or (self.epoch is not None and epoch < self.epoch):
            self.counters["retired_ignored"] += 1
            return False
        if self.epoch is None or epoch > self.epoch or session != self.session:
            if self.epoch is not None:
                self.retired.add((self.epoch, self.session))
                self._new_partition(f"new producer session (epoch {epoch})")
            self.epoch, self.session = epoch, session
        return True

    def _control(self, obj: dict, wall_ms: int, mono_ns: int) -> None:
        c = obj.get("control")
        if c == "hello":
            if not self._session_ok(obj.get("epoch"), obj.get("session")):
                return
            self._accepted = True
            self.hello = obj
            self.limits = obj.get("limits") or {}
            self.labels = obj.get("labels") or {}
            announced = obj.get("markets") or {}
            relay_views = any(isinstance(i, dict) and "view" in i for i in announced.values())
            if relay_views:
                # A relay's hello names each market's view on this connection. A market it no longer announces is
                # dropped; full-data state kept from an earlier connection is invalid at once where the new view
                # doesn't deliver it, before any watermark could refresh it (Codex review 2 of the relay, B2). The
                # same for a position stream (it rides only with its market's full data): one not announced here
                # stops, and its positions are dropped.
                for m in list(self.markets):
                    if m not in announced:
                        self.views.pop(m, None)
                        self._invalidate_market(self.markets[m], "view: not subscribed on this connection")
                        self.markets[m].last_seq = None
                        self.markets[m].expected_start = None
                    if m + OWNER_POS_SUFFIX not in announced:
                        self._stream_view(m, "none", {})
                # The views are the connection's, by name: a hello that follows a new producer session finds the
                # partition already replaced (no markets to walk above), so a market or stream it no longer announces
                # is dropped from the views here, or a stale entry would offer a stream this connection doesn't carry.
                for k in [k for k in self.views if k not in announced]:
                    self.views.pop(k)
            for m, info in announced.items():
                if isinstance(m, str) and m.endswith(OWNER_POS_SUFFIX):
                    if relay_views:
                        self.views[m] = "full"
                    self._hello_stream(m[:-len(OWNER_POS_SUFFIX)], info)
                    continue
                mf = self._market(m)
                if not isinstance(info, dict):
                    continue
                start = info.get("start_seq")
                view = None
                if relay_views:
                    view = info.get("view") if info.get("view") in ("full", "execs") else "full"
                    self.views[m] = view
                resumed = info.get("snapshot") == "resumed" and mf.last_seq is not None and start == mf.last_seq + 1
                if not resumed:     # an honoured resume continues with nothing lost
                    if mf.last_seq is not None:
                        # a restart from a snapshot the plugin expects: INVALID, said as loading
                        self._invalidate_market(mf, f"reconnected without a resume ({info.get('snapshot')})", loading=True)
                    mf.expected_start = start
                    mf.last_seq = (start - 1) if isinstance(start, int) else None
                    mf.run_start = start
                if view == "execs":
                    # After the reconnect's own invalidation, so the full-data families of a market this connection
                    # sends as executions only keep the "executions only:" reason the panels reword (release 1.0.1:
                    # marked before it, a market that had data before the drop read "reconnected without a resume"
                    # on its cards after every reconnect while the strip named the market held in full). The flow
                    # family keeps the reconnect's reason: its window did lose the gap.
                    self._full_data_lost(mf, EXECS_ONLY_REASON)
            for m in (obj.get("unknown_markets") or []):
                # A producer without position streams lists the name as unknown: this feed carries no positions.
                if isinstance(m, str) and m.endswith(OWNER_POS_SUFFIX) and m[:-len(OWNER_POS_SUFFIX)] in self.markets:
                    ps = self.markets[m[:-len(OWNER_POS_SUFFIX)]].opos
                    ps.unavailable = (f"this feed carries no owner positions (allowlist "
                                      f"{obj.get('allowlist_version') or 'unknown'}; {m!r} is unknown to the producer)")
                    ps.offered = False
                    ps.invalidate(ps.unavailable)
        elif c == "replay_unavailable":
            m = obj.get("market")
            start = obj.get("start_seq")
            self.counters["replay_unavailable"] += 1
            if isinstance(m, str) and m.endswith(OWNER_POS_SUFFIX):
                mf = self.markets.get(m[:-len(OWNER_POS_SUFFIX)])
                if mf is not None:
                    mf.opos.invalidate("replay unavailable: the stream's resume could not be honoured")
                    mf.opos.last_seq = (start - 1) if isinstance(start, int) else None
                    mf.opos.run_start = start
                return
            mf = self.markets.get(m) if isinstance(m, str) else None
            if mf is not None:
                self._invalidate_market(mf, "replay unavailable: the resume could not be honoured")
                mf.last_seq = (start - 1) if isinstance(start, int) else None
                mf.run_start = start
        elif c == "heartbeat":
            if not self._session_ok(obj.get("epoch"), obj.get("session")):
                return
            self._accepted = True
            self.last_heartbeat_mono_ns = mono_ns
            if isinstance(obj.get("replay"), dict):
                self.replay = dict(obj["replay"])
                if self.replay.get("state") == "ended":
                    for mf in self.markets.values():
                        self._discard_assembly(mf, "the replay ended inside a snapshot")
                        self._discard_stream_assembly(mf.opos, "the replay ended inside a snapshot", loading=None)
        elif c == "dropped":
            self.counters["dropped"] += 1
            self.connection = {"state": "dropped", "since_wall_ms": wall_ms,
                               "reason": f"dropped by the producer ({obj.get('reason')})"}
            for mf in self.markets.values():
                self._discard_assembly(mf, "dropped as a slow subscriber")
                self._discard_stream_assembly(mf.opos, "dropped as a slow subscriber", loading=None)
        elif c == "error":
            self.counters["errors"] += 1
            self.connection = {"state": "refused", "since_wall_ms": wall_ms, "reason": str(obj.get("reason"))}
        elif c == "filtered":
            self._filtered(obj)
        elif c == "view":
            self._view(obj)
        elif c == "relay":
            # The relay's heartbeat: proves only that the relay and the connection are alive. It carries no epoch,
            # block or sequence and never advances a market's freshness.
            self.relay = {k: obj.get(k) for k in ("relay", "state", "publisher", "message") if k in obj}
            self.relay["recv_wall_ms"] = wall_ms
            self.relay["recv_mono_ns"] = mono_ns
            if self.connection.get("state") == "connected":
                # Connected, but the relay has no feed from the node: said beside the connection, so the node panels
                # don't read as a live source while every family ages to STALE.
                waiting = obj.get("state") == "waiting_for_publisher" or obj.get("publisher") == "absent"
                if waiting:
                    self.connection["reason"] = WAITING_REASON
                elif self.connection.get("reason") == WAITING_REASON:
                    self.connection["reason"] = None

    # --- relay views (profile hl-relay-2) ------------------------------------------
    def _relay_market(self, obj: dict):
        if not self._session_ok(obj.get("epoch"), obj.get("session")):
            return None
        m = obj.get("market")
        if not isinstance(m, str):
            self.unreadable_line("a relay control without a market")
            return None
        return self._market(m)

    def _filtered(self, obj: dict) -> None:
        """from..through were received by the relay and not sent to this view. A number the relay never received is
        never inside a range, so a range starting after last + 1 is a gap (filtered and lost stay apart)."""
        mf = self._relay_market(obj)
        if mf is None:
            return
        a, b = obj.get("from"), obj.get("through")
        if not isinstance(a, int) or not isinstance(b, int) or isinstance(a, bool) or isinstance(b, bool) or b < a:
            self.unreadable_line("a malformed filtered range")
            return
        self.counters["filtered"] = self.counters.get("filtered", 0) + 1
        if mf.last_seq is None:
            mf.last_seq, mf.run_start = b, a
            return
        if a > mf.last_seq + 1:
            mf.counters["gaps"] += 1
            self._invalidate_market(mf, f"sequence gap before a filtered range: expected {mf.last_seq + 1}, got {a}")
            mf.run_start = a
            mf.last_seq = b
            return
        if b > mf.last_seq:
            mf.last_seq = b
            # The filtered lines belong to families this view doesn't carry: the families it does carry (flow) are
            # still contiguous through them, so a following watermark applies to them.
            for f in mf.fam.values():
                if f.valid:
                    f.applied_through = b

    def _view(self, obj: dict) -> None:
        name = obj.get("market")
        if isinstance(name, str) and name.endswith(OWNER_POS_SUFFIX):
            # A position stream's view (it moves with its market's full data): full restarts it at start_seq from
            # its latest snapshot, none stops it. Never a MarketFeed of its own.
            if self._session_ok(obj.get("epoch"), obj.get("session")):
                self.counters["view_changes"] = self.counters.get("view_changes", 0) + 1
                self._stream_view(name[:-len(OWNER_POS_SUFFIX)], obj.get("view"), obj)
            return
        mf = self._relay_market(obj)
        if mf is None:
            return
        view = obj.get("view")
        old = self.views.get(mf.market)
        self.counters["view_changes"] = self.counters.get("view_changes", 0) + 1
        mf.note("view", old=old, new=view, start_seq=obj.get("start_seq"))
        if view == "full":
            self.views[mf.market] = "full"
            nxt = obj.get("next_seq")
            if old == "execs" and mf.last_seq is not None and isinstance(nxt, int) and mf.last_seq != nxt - 1:
                # The relay delivers the pending boundary first, so a sequence short of next_seq - 1 is a real loss:
                # the flow window can't carry across the switch.
                mf.counters["gaps"] += 1
                self._invalidate_market(mf, f"sequence gap at a switch to full data: expected {nxt}, had {mf.last_seq}")
            self._restart_full(mf, obj.get("start_seq"), "switched to full data: restarting from a snapshot")
        elif view == "execs":
            self.views[mf.market] = "execs"
            self._full_data_lost(mf, EXECS_ONLY_REASON)
        else:
            self.views.pop(mf.market, None)
            self._invalidate_market(mf, "view: not subscribed")
            mf.last_seq = mf.expected_start = mf.run_start = None

    def _stream_view(self, market: str, view, info: dict) -> None:
        """A relay's view of a market's position stream on this connection (hello or view line)."""
        name = market + OWNER_POS_SUFFIX
        mf = self.markets.get(market)
        if view == "full":
            mf = self._market(market)
            ps = mf.opos
            self.views[name] = "full"
            ps.offered, ps.unavailable = True, None
            if ps.last_seq is not None:
                ps.invalidate("switched to its market's full data: restarting from a snapshot", loading=True)
            start = info.get("start_seq")
            if isinstance(start, int) and not isinstance(start, bool) and start >= 1:
                ps.expected_start, ps.last_seq, ps.run_start = start, start - 1, start
            else:
                ps.expected_start = ps.last_seq = ps.run_start = None
            return
        self.views.pop(name, None)
        if mf is None:
            return
        ps = mf.opos
        if ps.last_seq is not None or ps.fam.valid or ps.positions is not None:
            ps.invalidate("not subscribed: positions ride only with the open market's full data")
        ps.last_seq = ps.expected_start = ps.run_start = None

    def _full_data_lost(self, mf: MarketFeed, reason: str, loading: bool = False) -> None:
        """The full-data families stop being delivered: each becomes invalid with the reason (flow stays); loading when
        they restart from a snapshot the plugin expects (a switch to full data), not when the view is taken away."""
        self._discard_assembly(mf, reason)
        for fam in FULL_ONLY:
            if mf.fam[fam].valid or mf.fam[fam].reason != reason:
                self._family_lost(mf, fam, reason, loading)
        mf.depth = mf.bands = None
        mf.buffer.clear()
        mf.crossed = None

    @staticmethod
    def _flow_repeat(mf: MarketFeed, seq) -> bool:
        """A copy line the kept flow window already consumed (see MarketFeed.flow_seen_through_seq)."""
        through = mf.flow_seen_through_seq
        if through is None or not isinstance(seq, int):
            return False
        if seq <= through:
            return True
        mf.flow_seen_through_seq = None           # the copy has caught up: the flow continues from here
        return False

    def _restart_full(self, mf: MarketFeed, start_seq, reason: str) -> None:
        """The market's full stream restarts at start_seq (the relay's latest snapshot, or live when pending). Its
        full-data families restart from that snapshot; the flow window carries on only if it is still valid (the copy
        may repeat executions, counted once by tid). The position becomes start_seq - 1, never unknown, so the next
        line is checked: a number missing after the restart is a gap."""
        self._full_data_lost(mf, reason, loading=True)
        mf.flow_seen_through_seq = mf.last_seq if mf.fam["flow"].valid else None
        if isinstance(start_seq, int) and not isinstance(start_seq, bool) and start_seq >= 1:
            mf.expected_start = start_seq
            mf.last_seq = start_seq - 1
            mf.run_start = start_seq
        else:
            self._invalidate_market(mf, reason + " (no start sequence)")
            mf.last_seq = mf.expected_start = mf.run_start = None

    # --- market messages -------------------------------------------------------
    def _market_line(self, obj: dict, wall_ms: int, mono_ns: int) -> None:
        if not self._session_ok(obj.get("epoch"), obj.get("session")):
            return
        m, seq, kind = obj.get("market"), obj.get("seq"), obj.get("kind")
        if isinstance(m, str) and m.endswith(OWNER_POS_SUFFIX) and isinstance(seq, int):
            self._stream_line(m[:-len(OWNER_POS_SUFFIX)], obj, seq, kind, wall_ms, mono_ns)
            return
        if not isinstance(m, str) or not isinstance(seq, int) or kind not in KIND_FAMILY:
            self.unreadable_line("a feed line that can't be assigned to a market")
            return
        mf = self._market(m)
        if mf.last_seq is not None and seq <= mf.last_seq:
            mf.counters["duplicates"] += 1
            return
        if mf.last_seq is not None and seq > mf.last_seq + 1:
            mf.counters["gaps"] += 1
            self._invalidate_market(mf, f"sequence gap: expected {mf.last_seq + 1}, got {seq}")
            mf.run_start = seq
        elif mf.last_seq is None:
            if mf.expected_start is not None and seq != mf.expected_start:
                self._invalidate_market(mf, f"stream started at {seq}, not {mf.expected_start}")
            mf.run_start = seq
        mf.last_seq = seq
        self._accepted = True                        # this line advanced the current session's sequence
        body = obj.get("body") if isinstance(obj.get("body"), dict) else {}
        block, bt = obj.get("block"), obj.get("block_time_ms")
        if isinstance(block, int):
            mf.block, mf.block_time_ms = block, bt
        self._buffer(mf, seq, kind, body, block, bt)
        # Any other line of this market before a snapshot's last part discards the partial snapshot.
        if mf.assembly is not None and kind not in SNAPSHOT_KINDS:
            self._discard_assembly(mf, f"interrupted by {kind} at seq {seq}")
        if kind in SNAPSHOT_KINDS:
            self._snapshot_part(mf, kind, seq, body, block, bt, mono_ns)
        elif kind == "book_delta":
            self._state_delta(mf, "book", seq, body, bt)
        elif kind == "trig_delta":
            self._state_delta(mf, "triggers", seq, body, bt)
        elif kind in ("depth", "bands"):
            view = dict(body) | {"_block": block, "_block_time_ms": bt, "_seq": seq}
            if kind == "depth":
                mf.depth = view
            else:
                mf.bands = view
            f = mf.fam[kind]
            if not f.valid:
                f.valid, f.reason, f.since_seq = True, None, seq
                self._became_valid(mf, f, mono_ns)
            f.last_change_seq = seq
        elif kind == "execs" and self._flow_repeat(mf, seq):
            self.counters["copy_repeats"] = self.counters.get("copy_repeats", 0) + 1
        elif kind == "execs":
            new = mf.flow.on_execs(body, block, bt)
            for listener in self.listeners:
                listener({"type": "execs", "market": m, "execs": new, "block": block, "block_time_ms": bt,
                          "client": self})
            if mf.flow.restart_pending:
                mf.fam["flow"].invalidate(f"flow window restarting ({mf.flow.restart_reason})")
        # Every valid family's applied-through advances with the contiguous stream.
        for f in mf.fam.values():
            if f.valid:
                f.applied_through = seq
        if kind == "watermark":
            self._watermark(mf, seq, body, block, bt, wall_ms, mono_ns)
        self._release_held(mf, mono_ns)

    # --- the owner position stream (4.8) ---------------------------------------------
    def _hello_stream(self, market: str, info) -> None:
        ps = self._market(market).opos
        ps.offered, ps.unavailable = True, None
        if not isinstance(info, dict):
            return
        start = info.get("start_seq")
        if info.get("snapshot") == "resumed" and ps.last_seq is not None and start == ps.last_seq + 1:
            return
        if ps.last_seq is not None:
            ps.invalidate(f"reconnected without a resume ({info.get('snapshot')})", loading=True)
        ps.expected_start = start
        ps.last_seq = (start - 1) if isinstance(start, int) else None
        ps.run_start = start

    def _stream_line(self, market: str, obj: dict, seq: int, kind, wall_ms: int, mono_ns: int) -> None:
        """A line of "<market>.owner_pos": the market's sequencing rules on the stream's own sequence; a gap or a bad
        start invalidates the owner_pos family alone, never the market's families."""
        mf = self._market(market)
        ps = mf.opos
        if ps.last_seq is not None and seq <= ps.last_seq:
            ps.counters["duplicates"] += 1
            return
        if ps.last_seq is not None and seq > ps.last_seq + 1:
            ps.counters["gaps"] += 1
            ps.invalidate(f"owner position stream gap: expected {ps.last_seq + 1}, got {seq}")
            ps.run_start = seq
        elif ps.last_seq is None:
            if ps.expected_start is not None and seq != ps.expected_start:
                ps.invalidate(f"owner position stream started at {seq}, not {ps.expected_start}")
            ps.run_start = seq
        ps.last_seq = seq
        self._accepted = True
        body = obj.get("body") if isinstance(obj.get("body"), dict) else {}
        block, bt = obj.get("block"), obj.get("block_time_ms")
        if isinstance(block, int):
            ps.block, ps.block_time_ms = block, bt
        if ps.assembly is not None and kind != "opos_snapshot":
            self._discard_stream_assembly(ps, f"interrupted by {kind} at seq {seq}")
        if kind == "opos_snapshot":
            self._stream_snapshot_part(mf, ps, seq, body, block, bt, mono_ns)
        elif kind == "opos_delta":
            self._stream_delta(mf, ps, seq, body)
        elif kind != "watermark":
            ps.counters["unknown_kinds"] += 1      # a kind this client doesn't know: the sequence still advances
        f = ps.fam
        if f.valid:
            f.applied_through = seq
        if kind == "watermark" and body.get("through_seq") != seq - 1:
            # The market's rule (review B1) on the stream's own sequence: an inconsistent watermark is counted and
            # ignored, advancing neither the stream's delay history nor its family's freshness.
            ps.counters["watermarks_inconsistent"] += 1
            mf.note("owner position stream watermark through_seq inconsistent: ignored", through=body.get("through_seq"), seq=seq)
        elif kind == "watermark" and isinstance(bt, int) and not isinstance(bt, bool):
            # The stream's own delay history: its freshness is judged by its watermarks, not the market's.
            ps.wm_hist.append((mono_ns, wall_ms - bt))
            keep_ns = (self.cfg["delay_window_ms"] + 60_000) * 1_000_000
            while len(ps.wm_hist) > 2 and ps.wm_hist[1][0] < mono_ns - keep_ns:
                ps.wm_hist.popleft()
            if f.valid:
                f.wm_block, f.wm_block_time_ms = block, bt
                f.wm_recv_wall_ms, f.wm_recv_mono_ns = wall_ms, mono_ns

    def _stream_snapshot_part(self, mf: MarketFeed, ps: PosStream, seq, body, block, bt, mono_ns) -> None:
        if isinstance(body.get("unavailable"), str):
            # The producer can't keep positions exact in this session (or couldn't from its start): unavailable with
            # its reason, never approximate; said in every snapshot of the session, with or without parts.
            self._discard_stream_assembly(ps, "the producer declared positions unavailable")
            ps.unavailable = f"owner positions unavailable from the producer: {body['unavailable']}"
            ps.invalidate(ps.unavailable)
            return
        part, parts, through = body.get("part"), body.get("parts"), body.get("through_seq")
        sid = body.get("snapshot_id")
        if not all(isinstance(x, int) for x in (part, parts, through)) or not isinstance(sid, str):
            self._discard_stream_assembly(ps, "malformed snapshot part")
            ps.invalidate("malformed owner position snapshot part")
            return
        rows = body.get("positions") or []
        a = ps.assembly
        if part == 1:
            if a is not None:
                self._discard_stream_assembly(ps, f"a new snapshot started at seq {seq}")
            if seq != through + 1:
                ps.invalidate("owner position snapshot part 1 out of place")
                return
            ps.assembly = a = Assembly("owner_pos", "opos_snapshot", sid, parts, through, 1, mono_ns, body.get("coverage"),
                                       block=block, block_time_ms=bt)
        else:
            if a is None:
                ps.counters["orphan_parts"] += 1
                return
            if a.snapshot_id != sid or a.parts != parts or part != a.next_part or seq != a.through_seq + part:
                self._discard_stream_assembly(ps, "snapshot parts out of order")
                return
        if not isinstance(rows, list):
            self._discard_stream_assembly(ps, "a snapshot part without a positions list")
            return
        a.rows.extend(rows)
        a.bytes += len(str(rows))
        a.next_part = part + 1
        if isinstance(body.get("total_owners"), int):
            a.total = body["total_owners"]
        a.block, a.block_time_ms = block, bt
        limit_chunks = self.limits.get("snapshot_max_chunks", 4096)
        if a.bytes > self.cfg["max_snapshot_bytes"] or parts > limit_chunks:
            self._discard_stream_assembly(ps, "snapshot exceeds the client's byte or chunk bound")
            return
        if part == parts:
            ps.assembly = None
            self._complete_stream_snapshot(mf, ps, a, seq, mono_ns)

    def _complete_stream_snapshot(self, mf: MarketFeed, ps: PosStream, a: Assembly, seq: int, mono_ns: int) -> None:
        names = (a.coverage or {}).get("fields")
        iu, ip = (names.index("user"), names.index("pos")) if (isinstance(names, list) and "user" in names and "pos" in names) else (0, 1)
        positions = {}
        for r in a.rows:
            u = r[iu] if isinstance(r, (list, tuple)) and len(r) > max(iu, ip) else None
            p = dec(r[ip]) if u is not None else None
            if not isinstance(u, str) or p is None:
                ps.counters["snapshots_rejected"] += 1
                ps.invalidate("owner position snapshot unusable (an unreadable row)")
                return
            positions[u] = p
        if a.total is not None and len(positions) != a.total:
            ps.counters["snapshots_rejected"] += 1
            ps.invalidate(f"owner position snapshot holds {len(positions)} owners, total says {a.total}")
            return
        if ps.positions is not None and ps.fam.valid and positions != ps.positions:
            # A periodic snapshot replacing a tracked set that differs from it: counted, the snapshot taken (6.4).
            ps.counters["snapshot_mismatches"] += 1
            mf.note("owner positions snapshot differs from the tracked set", owners=len(positions))
        ps.positions = positions
        ps.data_block, ps.data_block_time_ms = a.block, a.block_time_ms
        ps.basis = (a.coverage or {}).get("basis")
        ps.unavailable = None
        ps.counters["snapshots_applied"] += 1
        f = ps.fam
        f.valid, f.reason, f.since_seq, f.applied_through, f.last_change_seq = True, None, seq, seq, seq
        self._became_valid(mf, f, mono_ns, market=False)
        mf.note("owner positions snapshot applied", owners=len(positions), block=a.block)

    def _stream_delta(self, mf: MarketFeed, ps: PosStream, seq: int, body: dict) -> None:
        if isinstance(body.get("unavailable"), str):
            ps.unavailable = f"owner positions unavailable from the producer: {body['unavailable']}"
            ps.invalidate(ps.unavailable)
            mf.note("owner positions unavailable", reason=body["unavailable"])
            return
        f = ps.fam
        if not f.valid or f.applied_through != seq - 1 or ps.positions is None:
            ps.counters["deltas_unapplied"] += 1
            return
        try:
            for r in body.get("set") or []:
                u, p = r[0], dec(r[1])
                if not isinstance(u, str) or p is None:
                    raise ValueError("unreadable set row")
                ps.positions[u] = p
                ps.counters["sets"] += 1
            for u in body.get("drop") or []:
                if not isinstance(u, str):
                    raise ValueError("unreadable drop")
                ps.positions.pop(u, None)
                ps.counters["drops"] += 1
        except (ValueError, TypeError, IndexError, KeyError) as exc:
            ps.invalidate(f"an owner position delta didn't fit ({exc}); waiting for a snapshot")
            mf.note("owner position delta error", error=str(exc))
            return
        f.last_change_seq = seq
        ps.data_block, ps.data_block_time_ms = ps.block, ps.block_time_ms     # this delta's block (its envelope)

    def _discard_stream_assembly(self, ps: PosStream, reason: str, loading: bool | None = False) -> None:
        if ps.assembly is None:
            return
        ps.assembly = None
        ps.counters["snapshots_discarded"] += 1
        ps.invalidate(f"incomplete owner position snapshot discarded: {reason}", loading)

    def _buffer(self, mf: MarketFeed, seq, kind, body, block, bt) -> None:
        """Keep the book and trigger deltas since the gap boundary, for catching a later snapshot up (6.4).
        Within a contiguous run every other message was seen too; trimming moves the boundary forward."""
        if kind not in ("book_delta", "trig_delta"):
            return
        mf.buffer.append((seq, kind, body, block, bt))
        while len(mf.buffer) > self.cfg["buffer_messages"]:
            dropped = mf.buffer.popleft()
            mf.run_start = dropped[0] + 1

    def _watermark(self, mf: MarketFeed, seq, body, block, bt, wall_ms, mono_ns) -> None:
        through = body.get("through_seq")
        if through != seq - 1:
            # An inconsistent watermark (through_seq ahead of, behind or absent from its own sequence) vouches for
            # nothing this client applied: counted and ignored, it advances neither freshness nor the flow window; the
            # next consistent one does (review of Nov 10, B1: the producer never sends one, so this is fault handling).
            mf.counters["watermarks_inconsistent"] += 1
            mf.note("watermark through_seq inconsistent: ignored", through=through, seq=seq)
            return
        if not isinstance(bt, int) or isinstance(bt, bool):
            # A watermark without a source time (the node record had no parseable time, PROTOCOL.md 2.1) can't bound
            # the source's age: it advances neither freshness nor the flow window. The next timed one does.
            mf.counters["watermarks_without_time"] += 1
            mf.note("watermark without a block time: freshness not advanced", seq=seq)
            return
        mf.wm_hist.append((mono_ns, wall_ms - bt))
        keep_ns = (self.cfg["delay_window_ms"] + 60_000) * 1_000_000
        while len(mf.wm_hist) > 2 and mf.wm_hist[1][0] < mono_ns - keep_ns:
            mf.wm_hist.popleft()
        repeat = self._flow_repeat(mf, seq)
        if isinstance(block, int) and not repeat:
            mf.flow.on_watermark(block, bt)
            fl = mf.fam["flow"]
            if not mf.flow.restart_pending and not fl.valid:
                fl.valid, fl.reason, fl.since_seq, fl.applied_through = True, None, seq, seq
                self._became_valid(mf, fl, mono_ns)       # its watermark lands in the same pass: never 'measuring'
        for f in mf.fam.values():
            if f.valid and f.applied_through is not None and f.applied_through >= seq - 1:
                f.wm_block, f.wm_block_time_ms = block, bt
                f.wm_recv_wall_ms, f.wm_recv_mono_ns = wall_ms, mono_ns
        if repeat:
            return
        for listener in self.listeners:
            listener({"type": "watermark", "market": mf.market, "block": block, "block_time_ms": bt,
                      "client": self})

    # --- state families --------------------------------------------------------
    def _state_delta(self, mf: MarketFeed, fam: str, seq: int, body: dict, bt) -> None:
        f = mf.fam[fam]
        if not f.valid or f.applied_through != seq - 1:
            mf.counters["deltas_unapplied"] += 1
            return
        try:
            if fam == "book":
                mf.book.apply_delta(body.get("changes") or [], bt)
                self._check_crossed(mf, seq, from_snapshot=False)
            else:
                mf.triggers.apply_delta(body.get("changes") or [], body.get("excluded"))
        except (BookError, TriggerError, KeyError, TypeError, ValueError) as exc:
            mf.counters["delta_errors"] += 1
            self._family_lost(mf, fam, f"a {fam} delta didn't fit the state ({exc}); waiting for a snapshot")
            mf.note("delta error", family=fam, error=str(exc))
            return
        f.last_change_seq = seq
        if fam == "triggers":
            mf.trig_data_block, mf.trig_data_block_time_ms = mf.block, mf.block_time_ms     # this delta's block

    def _check_crossed(self, mf: MarketFeed, seq: int, from_snapshot: bool) -> None:
        if mf.book is None:
            return
        if mf.book.is_crossed():
            if mf.crossed is None:
                mf.crossed = {"since_seq": seq, "since_block_time_ms": mf.block_time_ms,
                              "best_bid": mf.book.best("B"), "best_ask": mf.book.best("A")}
                mf.note("book crossed", best_bid=str(mf.book.best("B")), best_ask=str(mf.book.best("A")))
                # The book is invalid from here until a fresh snapshot: nothing built on it spans that interval.
                self._reset_book_panels(mf)
        elif from_snapshot and mf.crossed is not None:
            mf.note("crossed book cleared by a snapshot")
            mf.crossed = None

    # --- snapshots -------------------------------------------------------------
    def _snapshot_part(self, mf: MarketFeed, kind, seq, body, block, bt, mono_ns) -> None:
        fam = SNAPSHOT_KINDS[kind]
        part, parts, through = body.get("part"), body.get("parts"), body.get("through_seq")
        sid = body.get("snapshot_id")
        if not all(isinstance(x, int) for x in (part, parts, through)) or not isinstance(sid, str):
            self._discard_assembly(mf, "malformed snapshot part")
            self._family_lost(mf, fam, "malformed snapshot part")
            return
        rows_key = "orders" if fam == "book" else "triggers"
        rows = body.get(rows_key) or []
        size = len(str(rows))
        a = mf.assembly
        if part == 1:
            if a is not None:
                self._discard_assembly(mf, f"a new snapshot started at seq {seq}")
            if seq != through + 1:
                self._family_lost(mf, fam, "snapshot part 1 out of place")
                return
            mf.assembly = a = Assembly(fam, kind, sid, parts, through, 1, mono_ns, body.get("coverage"),
                                       block=block, block_time_ms=bt)
        else:
            if a is None:
                mf.counters["orphan_parts"] += 1     # a part whose part 1 this client never saw: ignored
                return
            if a.snapshot_id != sid or a.parts != parts or part != a.next_part or seq != a.through_seq + part:
                self._discard_assembly(mf, "snapshot parts out of order")
                return
        a.rows.extend(rows)
        a.bytes += size
        a.next_part = part + 1
        if body.get("excluded") is not None:
            a.excluded = body.get("excluded")
        total = body.get("total_orders" if fam == "book" else "total_triggers")
        if isinstance(total, int):
            a.total = total
        limit_chunks = self.limits.get("snapshot_max_chunks", 4096)
        if a.bytes > self.cfg["max_snapshot_bytes"] or parts > limit_chunks:
            self._discard_assembly(mf, "snapshot exceeds the client's byte or chunk bound", loading=False)
            return
        if part == parts:
            mf.assembly = None
            self._complete_snapshot(mf, a, mono_ns)

    def _discard_assembly(self, mf: MarketFeed, reason: str, loading: bool | None = None) -> None:
        """A snapshot assembly dropped before it completed. By default the family keeps the loading flag it had (a
        discard the connection's close, a drop or the replay's end caused is followed by a fresh snapshot); the two
        faults, a snapshot that never completed in time or one beyond the client's bounds, pass False."""
        a = mf.assembly
        if a is None:
            return
        mf.assembly = None
        mf.counters["snapshots_discarded"] += 1
        self._family_lost(mf, a.family, f"incomplete snapshot discarded: {reason}", loading)
        mf.note("snapshot discarded", family=a.family, reason=reason)

    def _family_lost(self, mf: MarketFeed, fam: str, reason: str, loading: bool | None = False) -> None:
        """One state family invalidated (not the whole market): its state, any snapshot held aside for it, and the
        panel state built on it (book: heatmap history and walls) are dropped, so nothing bridges the gap."""
        mf.fam[fam].invalidate(reason, loading)
        mf.held = [h for h in mf.held if h["family"] != fam]
        if fam == "book":
            mf.book = None
            self._reset_book_panels(mf)
        else:
            mf.triggers = None
            mf.trig_data_block = mf.trig_data_block_time_ms = None

    @staticmethod
    def _reset_book_panels(mf: MarketFeed) -> None:
        """Panel state built on the book (heatmap history, walls) starts again after the book was unusable."""
        ps = getattr(mf, "panels", None)
        if ps is not None:
            ps.history.clear()
            ps.history_since_ms = ps.last_sample_ms = None
            ps.walls.clear()
            ps.walls_gone.clear()

    def check_deadlines(self, mono_ns: int, wall_ms: int | None = None) -> None:
        limit = self.cfg["snapshot_timeout_ms"] * 1_000_000
        for mf in self.markets.values():
            a = mf.assembly
            if a is not None and mono_ns - a.started_mono_ns > limit:
                self._discard_assembly(mf, f"not complete within {self.cfg['snapshot_timeout_ms']} ms", loading=False)
            sa = mf.opos.assembly
            if sa is not None and mono_ns - sa.started_mono_ns > limit:
                self._discard_stream_assembly(mf.opos, f"not complete within {self.cfg['snapshot_timeout_ms']} ms")

    def _build(self, a_family: str, rows: list, coverage: dict | None, excluded: dict | None):
        names = (coverage or {}).get("fields")
        want = BOOK_FIELDS if a_family == "book" else TRIG_FIELDS
        if isinstance(names, list) and names != want:
            idx = [names.index(n) for n in want]          # map by the coverage's own field names
            rows = [[r[i] for i in idx] for r in rows]
        if a_family == "book":
            return NodeBook.from_snapshot(rows)
        return NodeTriggers.from_snapshot(rows, excluded)

    def _complete_snapshot(self, mf: MarketFeed, a: Assembly, mono_ns: int) -> None:
        try:
            state = self._build(a.family, a.rows, a.coverage, a.excluded)
        except (BookError, TriggerError, ValueError, IndexError, TypeError) as exc:
            self._family_lost(mf, a.family, f"snapshot unusable ({exc})")
            mf.counters["snapshots_rejected"] += 1
            return
        if a.total is not None and len(state.orders) != a.total:
            self._family_lost(mf, a.family, f"snapshot holds {len(state.orders)} rows, total says {a.total}")
            mf.counters["snapshots_rejected"] += 1
            return
        state.snapshot_total, state.snapshot_block, state.snapshot_block_time_ms = a.total, a.block, a.block_time_ms
        self._offer(mf, a.family, a.through_seq, state, mf.last_seq, mono_ns)

    def offer_snapshot(self, market: str, family: str, through_seq: int, rows: list, coverage: dict | None = None,
                       excluded: dict | None = None, mono_ns: int | None = None) -> str:
        """A complete snapshot that reached the client outside its sequenced stream (a relay cache, a second
        connection of the same session). Rule 6.4 applies; returns what happened. mono_ns is the moment it arrived
        (the family's measuring window starts there if it becomes valid), now when not given."""
        mf = self.markets.get(market)
        if mf is None:
            return "no such market"
        mono_ns = time.monotonic_ns() if mono_ns is None else mono_ns
        state = self._build(family, rows, coverage, excluded)
        if mf.last_seq is None or through_seq > mf.last_seq:
            # Ahead of the stream: held aside, unapplied, until the stream reaches its boundary.
            mf.held.append({"family": family, "through": through_seq, "state": state})
            mf.counters["held_snapshots"] += 1
            mf.note("snapshot held aside (ahead of the stream)", family=family, through=through_seq)
            return "held"
        return self._offer(mf, family, through_seq, state, None, mono_ns)

    def _offer(self, mf: MarketFeed, fam: str, through: int, state, in_stream_last_seq, mono_ns: int) -> str:
        f = mf.fam[fam]
        if f.valid:
            if f.last_change_seq is not None and f.last_change_seq > through:
                mf.counters["snapshots_rejected"] += 1
                mf.note("snapshot rejected (would roll state back)", family=fam, through=through)
                return "rejected"
            current = mf.book if fam == "book" else mf.triggers
            if current is not None and current.snapshot_rows() != state.snapshot_rows():
                mf.counters["snapshot_mismatches"] += 1
                mf.note("snapshot differed from the applied state", family=fam, through=through)
            self._swap(mf, fam, state, through, mono_ns)
            if fam == "triggers":   # nothing changed after its boundary: the state stands at the snapshot's block
                mf.trig_data_block, mf.trig_data_block_time_ms = state.snapshot_block, state.snapshot_block_time_ms
            return "swapped"
        # Invalid family: every message of the market from through+1 on must be held.
        if mf.run_start is None or mf.run_start > through + 1:
            mf.counters["snapshots_rejected"] += 1
            mf.note("snapshot rejected (messages after it were lost)", family=fam, through=through,
                    run_start=mf.run_start)
            return "rejected"
        later = [b for b in mf.buffer if b[0] > through]
        # Catch up off to the side through every later message of the family, then swap. The state then stands
        # at the last of those messages, not at the snapshot's boundary: an older snapshot can never replace it.
        applied = through
        data_block, data_bt = getattr(state, "snapshot_block", None), getattr(state, "snapshot_block_time_ms", None)
        try:
            for seq, kind, body, block, bt in later:
                if KIND_FAMILY.get(kind) != fam or kind in SNAPSHOT_KINDS:
                    continue
                if fam == "book":
                    state.apply_delta(body.get("changes") or [], bt)
                else:
                    state.apply_delta(body.get("changes") or [], body.get("excluded"))
                applied = seq
                data_block, data_bt = block, bt
        except (BookError, TriggerError, KeyError, TypeError, ValueError) as exc:
            mf.counters["snapshots_rejected"] += 1
            mf.note("snapshot catch-up failed", family=fam, error=str(exc))
            return "rejected"
        self._swap(mf, fam, state, through, mono_ns, last_change=applied)
        if fam == "triggers":       # the state stands at the last caught-up delta's block, else the snapshot's
            mf.trig_data_block, mf.trig_data_block_time_ms = data_block, data_bt
        return "swapped"

    def _swap(self, mf: MarketFeed, fam: str, state, through: int, mono_ns: int, last_change: int | None = None) -> None:
        if fam == "book":
            if mf.book is not None:
                state.changes = mf.book.changes          # keep the labelled change history across a swap
            mf.book = state                              # one reference assignment: readers see old or new
        else:
            mf.triggers = state
        state.through_seq = through
        f = mf.fam[fam]
        was_valid = f.valid
        f.valid, f.reason = True, None
        if not was_valid:
            f.since_seq = mf.last_seq
            self._became_valid(mf, f, mono_ns)
        f.applied_through = mf.last_seq
        lc = through if last_change is None else max(through, last_change)
        f.last_change_seq = max(lc, f.last_change_seq or 0) if was_valid else lc
        mf.counters["snapshots_swapped"] += 1
        if fam == "book":
            self._check_crossed(mf, mf.last_seq, from_snapshot=True)

    def _release_held(self, mf: MarketFeed, mono_ns: int) -> None:
        if not mf.held:
            return
        keep = []
        for h in mf.held:
            # Swapped in only once the stream reaches its boundary, so nothing at or before it lands on top.
            if mf.last_seq is not None and mf.last_seq >= h["through"]:
                self._offer(mf, h["family"], h["through"], h["state"], None, mono_ns)
            else:
                keep.append(h)
        mf.held = keep

    # --- invalidation ----------------------------------------------------------
    def _invalidate_market(self, mf: MarketFeed, reason: str, loading: bool = False) -> None:
        self._discard_assembly(mf, reason)
        for f in mf.fam.values():
            f.invalidate(reason, loading)
        mf.book = None
        mf.triggers = None
        mf.depth = None
        mf.bands = None
        mf.held = []
        mf.buffer.clear()
        mf.crossed = None
        mf.panels = None          # history, walls and burst state never bridge a gap
        mf.wm_hist.clear()        # nor does the node feed's averaged delay: it restarts at the next timed watermark
        mf.catchup_hold_until_mono_ns = None     # nor the catching-up claim held on that history
        mf.first_valid_mono_ns = None
        mf.invalidations += 1
        mf.flow_seen_through_seq = None
        mf.flow.boundary(reason)
        mf.note("invalidated", reason=reason)

    # --- freshness (section 8) -----------------------------------------------------
    # --- the connection's bearing on a status ------------------------------------------------------------------------
    def _expecting_data(self, demand: dict | None = None) -> bool:
        """Whether the connection is expected to deliver a snapshot, so an INVALID family awaiting one reads loading:
        not while the relay refused, stopped, is full or isn't configured, and not while the feed is paused (idle)
        unless the demand says a node panel is on screen again (the resuming case)."""
        state = self.connection.get("state")
        if state in ("refused", "stopped", "full", "not configured"):
            return False
        if state == "idle":
            return bool(isinstance(demand, dict) and demand.get("panel_on_screen"))
        return True

    def _silence_threshold_ms(self) -> int:
        """How long without a timed watermark a connected feed counts as silent: the delayed limit, or four of the
        producer's watermark intervals (hello.limits) when those are longer, so a slow relay never flips."""
        wi = self.limits.get("watermark_interval_ms")
        if isinstance(wi, int) and not isinstance(wi, bool) and wi > 0:
            return max(self.cfg["delayed_after_ms"], 4 * wi)
        return self.cfg["delayed_after_ms"]

    def _silence(self, hist, now_mono_ns: int) -> int | None:
        """The time since the history's last timed watermark when the connection is up and it exceeds the silence
        threshold; None otherwise (a dropped connection is said by its own words)."""
        if not hist or self.connection.get("state") not in ("connected", "never connected"):
            return None
        s = round((now_mono_ns - hist[-1][0]) / 1e6)
        return s if s > self._silence_threshold_ms() else None

    def _silent_reason(self, silent_ms: int, delay_ms, state: str, now_mono_ns: int) -> str:
        """The reason of a BEHIND or STALE family whose feed went quiet: what else is known of the connection, the
        delay with its limit, and that it recovers by itself."""
        if self.connection.get("reason") == WAITING_REASON:
            lines = "the relay reports it is waiting for its publisher"
        elif self.last_line_mono_ns is None:
            lines = "no line of any kind has arrived either"
        else:
            age = (now_mono_ns - self.last_line_mono_ns) / 1e6
            if age > self._silence_threshold_ms():
                lines = f"no line of any kind has arrived either, the last one {age / 1000:.1f} s ago"
            else:
                lines = f"lines still arrive, the last {age / 1000:.1f} s ago, so the connection is up and the node's data isn't flowing"
        win = self.cfg["delay_window_ms"] / 1000
        if state == "STALE":
            limit = f"stale above {self.cfg['stale_after_ms'] / 1000:g} s"
        else:
            limit = f"delayed above {self.cfg['delayed_after_ms'] / 1000:g} s"
        return (f"feed silent: no watermark from the node feed for {silent_ms / 1000:.1f} s while the connection is up ({lines}); "
                f"the node feed's delay is {delay_ms / 1000:.1f} s ({win:g} s average; {limit}); the feed's producer or its relay "
                f"may have stopped sending; it recovers by itself when lines resume")

    def family_status(self, market: str, fam: str, now_wall_ms: int | None = None,
                      now_mono_ns: int | None = None, demand: dict | None = None) -> dict:
        """One family's status. `demand` (the relay demand's status) only decides whether an INVALID family awaiting
        its snapshot reads loading while the feed is paused (a node panel on screen again: _expecting_data)."""
        now_wall_ms = int(time.time() * 1000) if now_wall_ms is None else now_wall_ms
        now_mono_ns = time.monotonic_ns() if now_mono_ns is None else now_mono_ns
        mf = self.markets.get(market)
        if mf is None:
            return self._with_connection({"state": "INVALID", "reason": "no data for this market from this source yet",
                                          **({"loading": True} if self._expecting_data(demand) else {})})
        f = mf.opos.fam if fam == "owner_pos" else mf.fam[fam]
        out = {"family": fam, "watermark_block": f.wm_block, "watermark_block_time_ms": f.wm_block_time_ms,
               "applied_through": f.applied_through,
               # the limits the state was judged by, so a reader holding this status can keep aging it
               "delay_window_ms": self.cfg["delay_window_ms"], "delayed_after_ms": self.cfg["delayed_after_ms"],
               "stale_after_ms": self.cfg["stale_after_ms"]}
        if not f.valid:
            # loading: the snapshot is expected (nothing arrived yet, or a restart from one) on a connection expected to
            # deliver it; a fault (a gap, malformed data, a snapshot that never completed) reads INVALID plainly
            return self._with_connection(out | {"state": "INVALID", "reason": f.reason,
                                                **({"loading": True} if f.loading and self._expecting_data(demand) else {})})
        if fam == "book" and mf.crossed is not None:
            c = mf.crossed
            return self._with_connection(out | {"state": "INVALID", "reason": (
                f"book crossed since seq {c['since_seq']} (best bid {c['best_bid']} at or above best ask {c['best_ask']}); "
                "invalid until a fresh snapshot clears it")})
        if self.mode == "REPLAY":
            return out | {"state": "REPLAY", "reason": None, "replay": self.replay}
        if f.wm_recv_mono_ns is None:
            # Valid, but no timed watermark has covered it yet: the delay isn't measured. Said as measuring for a
            # short while after the family became valid, then as a missing watermark; nothing is withheld either way.
            if f.valid_since_mono_ns is None:
                return self._with_connection(out | {"state": "STALE", "reason": "no freshness-advancing watermark since this family became valid"})
            since = max(0.0, (now_mono_ns - f.valid_since_mono_ns) / 1e6)
            if since <= self._measuring_max_ms():
                return self._with_connection(out | {"state": "STALE", "measuring": True,
                                                    "reason": f"measuring the delay: no timed watermark since this family became valid {since / 1000:.1f} s ago"})
            return self._with_connection(out | {"state": "STALE", "no_watermark_ms": round(since),
                                                "reason": f"no timed watermark for {since / 1000:.1f} s since this family became valid"})
        if f.wm_block_time_ms is None:
            return self._with_connection(out | {"state": "STALE", "reason": "the last watermark carried no source time, so its age can't be bounded"})
        since_ms = (now_mono_ns - f.wm_recv_mono_ns) / 1e6
        corr = int(self.skew.get("behind_ms") or 0)
        out["watermark_age_ms"] = round(since_ms)
        out["source_age_ms"] = round((f.wm_recv_wall_ms - f.wm_block_time_ms) + since_ms) + corr
        own = fam == "owner_pos"          # the position stream has a history and a hold of its own
        d = self.delay(market, now_mono_ns, hist=mf.opos.wm_hist if own else None, corr_ms=corr, hold=mf.opos if own else None)
        out["delay_ms"] = d["delay_ms"]
        out["clock_skew_ms"] = d["clock_skew_ms"]
        state, reason = delay_state(d["delay_ms"], self.cfg)
        # The flag is judged on the same averaged delay as the state, so it never sits on a LIVE family; the figure it
        # quotes is that average (corrected for clock skew, as served), the one the note, the chip and delay_ms show.
        # Never while the connection isn't up: nothing can be replaying on a dropped connection, so the plain delay reason
        # applies and _with_connection prefixes it with the drop (the owner's hold is left alone for the resume).
        out["catching_up"] = (bool(d.get("catching_up")) and state != "LIVE"
                              and self.connection.get("state") in ("connected", "never connected"))
        if out["catching_up"]:
            out["catching_up_hold_ms"] = d["catching_up_hold_ms"]
            reason = (f"catching up: the feed is replaying what it buffered, so the node's time advances faster than the "
                      f"clock (the delay is {d['delay_ms'] / 1000:.1f} s, {self.cfg['delay_window_ms'] / 1000:g} s average, "
                      f"and falling)")
        # A connected feed that stopped sending watermarks is said as silent, not as a node that is behind. Never on a
        # LIVE family; never beside the catching-up claim (its hold ends at the threshold, so the guard is belt and braces).
        s = self._silence(mf.opos.wm_hist if own else mf.wm_hist, now_mono_ns)
        if state != "LIVE" and s is not None and not out["catching_up"]:
            out["silent_ms"] = s
            reason = self._silent_reason(s, d["delay_ms"], state, now_mono_ns)
        return self._with_connection(out | {"state": state, "reason": reason})

    def _with_connection(self, out: dict) -> dict:
        """A status while the feed connection isn't up: it names the connection's state (every state, INVALID included,
        so a reader never takes a frozen family for a live one), and a late reason begins "disconnected:" so every
        reader says the feed is down beside the data it still serves. "never connected" is the state of a client whose
        transport hasn't reported yet (lines fed directly, as the tests do): every transport reports connected before a
        line can flow, so it is never a drop and isn't labelled. Not applied to REPLAY."""
        state = self.connection.get("state")
        if state in ("connected", "never connected"):
            return out
        out["connection"] = state
        if out.get("state") in ("BEHIND", "STALE"):
            why = self.connection.get("reason")
            prefix = f"disconnected: the feed connection is {state}" + (f" ({why})" if why else "")
            out["reason"] = f"{prefix}; {out['reason']}" if out.get("reason") else prefix
        return out

    def delay(self, market: str, now_mono_ns: int | None = None, hist=None, corr_ms: int = 0, gaps: int | None = None,
              hold=None) -> dict:
        """The node feed's delay for a market: the age of its latest watermark (receipt wall time minus block time,
        plus the time since receipt), averaged exactly over the last delay_window_ms (or since the first watermark,
        if that is shorter), and its current value, each plus the clock-skew correction the caller passes (corr_ms,
        skew.behind_ms: a lower bound of the true age when this clock reads behind the producer's; clock_skew_ms
        carries it, None when none). The catching-up claim is gated on the corrected average and judged on the raw
        offsets, then held: `hold` is the object that owns the history (MarketFeed or PosStream; the market's feed when
        the market's own history is read, none for a foreign `hist`), whose catchup_hold_until_mono_ns keeps the claim
        for CATCHUP_HOLD_MS past the last pass of the rate test while the average is above the delayed limit and the
        last watermark is within the silence threshold; catching_up_hold_ms is what is left of it. Heartbeats don't
        count: a silent feed's delay keeps growing (last_watermark_age_ms says since when). gaps: how many
        invalidations the history belongs to (the market's when not given), for the wording while no watermark has
        arrived."""
        now_mono_ns = time.monotonic_ns() if now_mono_ns is None else now_mono_ns
        mf = self.markets.get(market)
        owner = hold if hold is not None else (mf if hist is None else None)
        win = self.cfg["delay_window_ms"]
        corr = int(corr_ms or 0)
        base = {"window_ms": win, "delayed_after_ms": self.cfg["delayed_after_ms"],
                "stale_after_ms": self.cfg["stale_after_ms"], "clock_skew_ms": corr or None}
        allh = list(hist) if hist is not None else (list(mf.wm_hist) if mf is not None else [])
        if not allh:
            n_gaps = (mf.invalidations if mf is not None else 0) if gaps is None else gaps
            reason = ("waiting for the first watermark from this source" if mf is None or n_gaps == 0
                      else "no timed watermark from this source since the last gap")
            return base | {"delay_ms": None, "current_ms": None, "reason": reason}
        hist = [h for h in allh if h[0] <= now_mono_ns]
        if not hist:
            # Judged at a moment before the first watermark's receipt (another clock): its age is its receipt delay.
            return base | {"delay_ms": round(allh[0][1]) + corr, "current_ms": round(allh[0][1]) + corr, "covered_ms": 0}
        lo = now_mono_ns - win * 1_000_000
        total, covered = 0.0, 0.0
        for i, (r, off) in enumerate(hist):
            end = hist[i + 1][0] if i + 1 < len(hist) else now_mono_ns
            a, b = max(r, lo), end
            if b <= a:
                continue
            # delay(t) = off + (t - r) on [a, b]; integrate it (ms x ms)
            span = (b - a) / 1e6
            total += span * (off + ((a - r) + (b - r)) / 2e6)
            covered += span
        cur = hist[-1][1] + (now_mono_ns - hist[-1][0]) / 1e6
        avg = total / covered if covered > 0 else cur
        avg_c = round(avg) + corr
        claim = catching_up(hist, now_mono_ns, avg_c, self.cfg)
        quiet_ms = (now_mono_ns - hist[-1][0]) / 1e6
        thr = self._silence_threshold_ms()
        remain = CATCHUP_HOLD_MS
        if owner is not None:
            if claim:
                owner.catchup_hold_until_mono_ns = now_mono_ns + CATCHUP_HOLD_MS * 1_000_000
            elif (avg_c > self.cfg["delayed_after_ms"] and owner.catchup_hold_until_mono_ns is not None
                  and now_mono_ns < owner.catchup_hold_until_mono_ns and quiet_ms <= thr):
                claim = True                     # inside the hold: the word doesn't change back
            else:
                owner.catchup_hold_until_mono_ns = None   # LIVE, or the silence threshold passed: the replay is over
            if claim:
                remain = max(0, round(min((owner.catchup_hold_until_mono_ns - now_mono_ns) / 1e6, thr - quiet_ms)))
        out = base | {"delay_ms": avg_c, "current_ms": round(cur) + corr, "covered_ms": round(covered),
                      "catching_up": claim, "last_watermark_age_ms": round(quiet_ms)}
        if claim:
            out["catching_up_hold_ms"] = remain
        return out
