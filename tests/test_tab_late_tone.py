"""The tab's side of the owner's rule of Nov 24 (release 1.1.0): delayed data is shown in the normal tone with a quiet
label, and the muted tone is for absent data. The pure lateLabel block is run under node on hand-built family statuses
shaped by the shared contract (the fields older snapshots lack are read defensively, a null status never throws), and
the rest is literal checks on the tab source, its bundle and its stylesheet, as tests/test_review6.py and
tests/test_tab_move_sound.py do: the two tone maps and the late stylesheet tone, the as-of line (never muted, never
without a figure), FamNotes skipping the families their chips already label, the one vocabulary (the tooltip's first
line, the mode shown only when it isn't LIVE, "loading" bodies in the info tone), the node strip's chips and its aging
note with what it means, the legend, and every pinned block byte-identical to the base commit (the two blocks the
delayed-data follow-up updates deliberately, snapshotValidity and ageShown, are pinned by tests/test_tab_screen_lag.py)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
APP = (ROOT / "dashboard" / "src" / "app.js").read_text()
DIST = (ROOT / "dashboard" / "dist" / "index.js").read_text()
CSS = (ROOT / "dashboard" / "dist" / "style.css").read_text()
BASE = "cf75305"                 # the commit the pinned blocks are compared with
MDOT = "\\" + "u00b7"            # the middle dot as the ASCII-only tab source spells it

FAMILY_TONE_LITERAL = ('const FAMILY_TONE = { LIVE: "ok", REPLAY: "replay", STALE: "late", BEHIND: "late", DELAYED: "late", '
                       'UNKNOWN: "info", INVALID: "bad" };')
PINNED_BLOCKS = ["liveAccountState", "splitWindowLabel", "hermesModelChip", "mdLite", "foldOpen", "moveAlertPlayback"]

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs node to run the tab's pure block")


def _block(src: str, name: str) -> str:
    m = re.search(r"  // <pure:" + name + r">.*?  // </pure:" + name + r">", src, re.S)
    assert m, f"<pure:{name}> block missing"
    return m.group(0)


def _component(name: str, src: str = APP) -> str:
    """The text of one top-level tab function: from its definition to the next blank line that a top-level
    definition or comment follows (the tab separates its functions that way)."""
    start = src.index(f"  function {name}(")
    m = re.compile(r"\n\n  (?:function |const |//)").search(src, start)
    return src[start:m.start()] if m else src[start:]


def _function(name: str, src: str = APP) -> str:
    """The text of one tab function alone, top-level or inside App: from its definition to its closing brace at the
    same indentation (an inner function of App is followed by more of App, which _component would run into)."""
    start = src.index("function " + name + "(")
    indent = start - src.rindex("\n", 0, start) - 1
    end = src.index("\n" + " " * indent + "}\n", start)
    return src[start:end + indent + 3]


def _block_spans(src: str) -> list:
    return [(m.start(), m.end()) for m in re.finditer(r"  // <pure:(\w+)>.*?  // </pure:\1>", src, re.S)]


def _outside_blocks(src: str, literal: str) -> bool:
    assert src.count(literal) == 1, literal[:60]
    i = src.index(literal)
    return not any(a <= i < b for a, b in _block_spans(src))


def _run_block(calls: list) -> list:
    """Run the extracted block under node, with the FAMILY_TONE line it reads prepended (the block reads nothing
    else). calls = [[fn, ...args], ...]; a call with no args exercises an undefined state and status."""
    tone = re.search(r"^  const FAMILY_TONE = \{.*?\};$", APP, re.M).group(0)
    fn = _block(APP, "lateLabel")
    for name in ["dur", "isNum", "pad2", "h", "g", "hms", "secs"]:
        assert not re.search(r"(?<![A-Za-z0-9_.])" + name + r"\(", fn), f"the block must not use {name}("
    script = (tone + "\n" + fn + "\nconst calls = " + json.dumps(calls) + ";\n"
              "const fns = { lateLabel, lateWord, lateTone, lateFigure, lateHead };\n"
              "process.stdout.write(JSON.stringify(calls.map(function (c) { return fns[c[0]].apply(null, c.slice(1)); })));\n")
    r = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, timeout=30, check=True)
    return json.loads(r.stdout)


def _check(cases: list) -> None:
    got = _run_block([c[0] for c in cases])
    wrong = [(c[0], want, g) for c, (_, want), g in zip(cases, cases, got) if g != want]
    assert not wrong, wrong


# --- the phrases ----------------------------------------------------------------------------------------

@needs_node
def test_late_label_phrases():
    """Contract H: the chip phrase per state, the figure inside the label, the loading case (the plugin's flag, not a
    reason prefix), the feed suffix on INVALID too, "feed silent" and "no new snapshot" with their precedence, and a
    status with none of the 1.1.0 fields (an older snapshot) reading the bare word; f == null never throws."""
    _check([
        (["lateLabel", "LIVE", {}], "LIVE"),
        (["lateLabel", "REPLAY", {}], "REPLAY"),
        (["lateLabel", "INVALID", {"reason": "book crossed since seq 5"}], "INVALID"),
        (["lateLabel", "INVALID", {"reason": "no snapshot yet"}], "INVALID"),                   # the prefix no longer loads
        (["lateLabel", "INVALID", {"reason": "no data for this market from this source yet"}], "INVALID"),
        (["lateLabel", "INVALID", {"loading": True}], "loading"),
        (["lateLabel", "INVALID", {"reason": "no snapshot yet", "loading": True}], "loading"),
        (["lateLabel", "INVALID", {"loading": "yes"}], "INVALID"),
        (["lateLabel", "INVALID", {"loading": True, "connection": "disconnected"}], "loading, feed disconnected"),
        (["lateLabel", "INVALID", {"reason": "gap", "connection": "disconnected"}], "INVALID, feed disconnected"),
        (["lateLabel", "INVALID", {"loading": True, "connection": "connected"}], "loading"),
        (["lateLabel", "INVALID", {}], "INVALID"),
        (["lateLabel", "INVALID", None], "INVALID"),
        (["lateLabel", "UNKNOWN", {}], "UNKNOWN"),
        (["lateLabel"], "?"),
        (["lateLabel", None, None], "?"),
        (["lateLabel", "BEHIND", {"delay_ms": 12000}], "delayed 12 s"),
        (["lateLabel", "STALE", {"delay_ms": 73500}], "delayed 1m 13s"),
        (["lateLabel", "STALE", {"delay_ms": 3723000}], "delayed 1h 02m"),
        (["lateLabel", "STALE", {"delay_ms": 40000, "catching_up": True}], "catching up, 40 s behind"),
        (["lateLabel", "BEHIND", {"delay_ms": 75000, "catching_up": True}], "catching up, 1m 15s behind"),
        (["lateLabel", "STALE", {"measuring": True}], "measuring delay"),
        (["lateLabel", "STALE", {"no_watermark_ms": 35200}], "stale: no watermark for 35 s"),
        (["lateLabel", "STALE", {}], "stale"),
        (["lateLabel", "BEHIND", {}], "delayed"),
        (["lateLabel", "STALE", None], "stale"),
        (["lateLabel", "BEHIND", None], "delayed"),
        (["lateLabel", "STALE", {"catching_up": True}], "stale"),
        (["lateLabel", "STALE", {"delay_ms": 35000, "connection": "disconnected"}], "delayed 35 s, feed disconnected"),
        (["lateLabel", "STALE", {"measuring": True, "connection": "idle"}], "measuring delay, feed idle"),
        (["lateLabel", "LIVE", {"connection": "idle"}], "LIVE, feed idle"),
        (["lateLabel", "LIVE", {"connection": "connected"}], "LIVE"),
        (["lateLabel", "STALE", {"delay_ms": 35000, "connection": "connected"}], "delayed 35 s"),
        (["lateLabel", "STALE", {"delay_ms": 37100, "silent_ms": 35200}], "feed silent 35 s"),
        (["lateLabel", "BEHIND", {"delay_ms": 12000, "silent_ms": 10400, "catching_up": True}], "feed silent 10 s"),
        (["lateLabel", "STALE", {"delay_ms": 37100, "silent_ms": 95200, "connection": "connected"}], "feed silent 1m 35s"),
        (["lateLabel", "STALE", {"delay_ms": 33400, "screen_lag_ms": 31000, "silent_ms": 35200}], "no new snapshot for 31 s"),
        (["lateLabel", "STALE", {"measuring": True, "screen_lag_ms": 31000}], "no new snapshot for 31 s"),
        (["lateLabel", "BEHIND", {"screen_lag_ms": 31000, "connection": "disconnected"}], "no new snapshot for 31 s, feed disconnected"),
        (["lateLabel", "STALE", {"screen_lag_ms": 71500}], "no new snapshot for 72 s"),
        (["lateTone", "INVALID", {"loading": True}], "info"),
        (["lateTone", "INVALID", {"reason": "no snapshot yet"}], "bad"),
        (["lateTone", "INVALID", {"reason": "gap"}], "bad"),
        (["lateTone", "INVALID", None], "bad"),
        (["lateTone", "STALE", {}], "late"),
        (["lateTone", "STALE", {"screen_lag_ms": 31000}], "late"),
        (["lateTone", "BEHIND", {"delay_ms": 12000}], "late"),
        (["lateTone", "LIVE", {}], "ok"),
        (["lateTone", "REPLAY", {}], "replay"),
        (["lateTone", "UNKNOWN", {}], "info"),
        (["lateTone", "NOPE", None], "dim"),
        (["lateTone"], "dim"),
    ])


@needs_node
def test_late_word_has_no_digits():
    """The strip's chip is a bare word: the figure beside it is the node feed delay, so the word never carries one;
    "feed silent", "no new snapshot" and "loading" are words too."""
    cases = [
        (["lateWord", "LIVE", {}], "LIVE"),
        (["lateWord", "REPLAY", {}], "REPLAY"),
        (["lateWord", "INVALID", {}], "INVALID"),
        (["lateWord", "INVALID", {"loading": True}], "loading"),
        (["lateWord", "INVALID", {"reason": "no snapshot yet"}], "INVALID"),
        (["lateWord", "UNKNOWN", {}], "UNKNOWN"),
        (["lateWord"], "?"),
        (["lateWord", "STALE", {"delay_ms": 73500}], "delayed"),
        (["lateWord", "BEHIND", {"delay_ms": 12000}], "delayed"),
        (["lateWord", "BEHIND", {"delay_ms": 40000, "catching_up": True}], "catching up"),
        (["lateWord", "STALE", {"catching_up": True}], "stale"),
        (["lateWord", "STALE", {"measuring": True}], "measuring"),
        (["lateWord", "STALE", {"no_watermark_ms": 35200}], "stale"),
        (["lateWord", "STALE", {}], "stale"),
        (["lateWord", "STALE", None], "stale"),
        (["lateWord", "BEHIND", {}], "delayed"),                                   # the bare fallback agrees with lateLabel
        (["lateWord", "BEHIND", None], "delayed"),
        (["lateWord", "STALE", {"delay_ms": 35000, "connection": "disconnected"}], "delayed"),
        (["lateWord", "STALE", {"silent_ms": 35200, "delay_ms": 37100}], "feed silent"),
        (["lateWord", "STALE", {"screen_lag_ms": 31000}], "no new snapshot"),
        (["lateWord", "STALE", {"screen_lag_ms": 31000, "silent_ms": 35200, "delay_ms": 37100, "catching_up": True}], "no new snapshot"),
    ]
    _check(cases)
    for word in _run_block([c[0] for c in cases]):
        assert re.fullmatch(r"[A-Za-z ?]+", word), word
    assert _run_block([["lateFigure", 73500], ["lateFigure", 12000], ["lateFigure", 59400], ["lateFigure", 3723000], ["lateFigure", 0]]) == \
        ["1m 13s", "12 s", "59 s", "1h 02m", "0 s"]


@needs_node
def test_late_head_is_the_word_with_the_state_in_brackets_when_they_differ():
    """Contract H: the tooltip's first line is the chip's word; the data's state follows in brackets only when the word
    upper-cased isn't the state token, so "book: stale", "book: LIVE" and "book: INVALID" stand alone."""
    _check([
        (["lateHead", "book", "STALE", {"delay_ms": 73500}], "book: delayed (STALE)"),
        (["lateHead", "book", "BEHIND", {"delay_ms": 12000}], "book: delayed (BEHIND)"),
        (["lateHead", "book", "STALE", {}], "book: stale"),
        (["lateHead", "book", "BEHIND", {}], "book: delayed (BEHIND)"),           # the bare fallback is the state's own word (unreachable: BEHIND carries a figure)
        (["lateHead", "book", "LIVE", {}], "book: LIVE"),
        (["lateHead", "book", "LIVE", {"connection": "idle"}], "book: LIVE"),
        (["lateHead", "book", "REPLAY", {}], "book: REPLAY"),
        (["lateHead", "book", "INVALID", {}], "book: INVALID"),
        (["lateHead", "book", "INVALID", {"loading": True}], "book: loading (INVALID)"),
        (["lateHead", "book", "BEHIND", {"delay_ms": 40000, "catching_up": True}], "book: catching up (BEHIND)"),
        (["lateHead", "book", "STALE", {"measuring": True}], "book: measuring (STALE)"),
        (["lateHead", "book", "STALE", {"delay_ms": 37100, "silent_ms": 35200}], "book: feed silent (STALE)"),
        (["lateHead", "book", "STALE", {"screen_lag_ms": 31000}], "book: no new snapshot (STALE)"),
        (["lateHead", "triggers", "BEHIND", {"screen_lag_ms": 31000}], "triggers: no new snapshot (BEHIND)"),
        (["lateHead", "book", None, None], "book: state not in snapshot"),
        (["lateHead", "book", "", {}], "book: state not in snapshot"),
        (["lateHead", "book", "UNKNOWN", {}], "book: UNKNOWN"),
    ])


# --- the tones ------------------------------------------------------------------------------------------

def test_the_tone_maps_and_the_stylesheet():
    assert _outside_blocks(APP, FAMILY_TONE_LITERAL)
    status = re.search(r"  const STATUS_TONE = \{.*?\};", APP, re.S).group(0)
    assert 'delayed: "late"' in status and 'stale: "warn"' in status and 'unverified: "info"' in status
    assert 'disconnected: "bad"' in status and 'stopped: "bad"' in status
    assert _outside_blocks(APP, status)
    assert 'function famTone(s) { return FAMILY_TONE[s] || "dim"; }' in APP      # absent data stays dim
    for rule in [".hd-tone-late { color: var(--hd-text-2); border-color: var(--hd-line); }",
                 ".hd-tone-late .hd-dot { background: var(--hd-text-2); }",
                 ".hd-sdot.hd-tone-late { background: var(--hd-text-2); }",
                 ".hd-tone-text-late { color: var(--hd-text-2); }",
                 ".hd-late { font-size: 11px; color: var(--hd-text-2); }",
                 ".hd-tone-dim { color: var(--hd-muted); border-color: var(--hd-line); }",
                 ".hd-dim { color: var(--hd-muted); }",
                 ".hd-tone-text-info { color: #C9D6FF; }",
                 ".hd-na-loading { color: #C9D6FF; }",                             # a loading body in the info text colour
                 ".hd-delaybar-sub.hd-late { color: var(--hd-text-2); }",          # the strip's reason keeps its tone
                 ".hd-delaybar-sub.hd-tone-text-info { color: #C9D6FF; }",
                 ".hd-nodestrip .hd-delaybar { flex-wrap: wrap; }",                # the strip's aging note wraps, readable without a hover
                 ".hd-nodestrip .hd-delaybar-note { flex: 1 1 100%; min-width: 0; text-align: left; white-space: normal; overflow: visible; text-overflow: clip; line-height: 1.35; }",
                 ".hd-nodestrip .hd-delaybar-note:empty { display: none; }"]:
        assert rule in CSS, rule
    assert CSS.index(".hd-na { color: #FBE3A6;") < CSS.index(".hd-na-loading { color: #C9D6FF; }")   # the later rule wins
    assert CSS.index(".hd-delaybar-sub {") < CSS.index(".hd-delaybar-sub.hd-late {") and CSS.index(".hd-late {") < CSS.index(".hd-delaybar-sub.hd-late {")
    assert CSS.index(".hd-tone-text-info {") < CSS.index(".hd-delaybar-sub.hd-tone-text-info {")
    # The colour tokens are declared on the tab's root element (.hd-root), the scope every var(--hd-*) resolves in.
    root = re.search(r"\.hd-root\s*\{(.*?)\}", CSS, re.S).group(1)
    assert "--hd-text-2: #E0E0E0;" in root and "--hd-muted:" in root and "--hd-line:" in root
    # Every class pattern the tab builds from a tone has a late rule: chips, the Desk tiles' dots and plain text.
    assert '"hd-chip hd-tone-" + toneOfStatus(f.status)' in APP
    assert '"hd-sdot hd-tone-" + toneOfStatus(f.status)' in APP
    assert '"hd-tone-text-" + toneOfStatus(f.status)' in APP


# --- the as-of line, the caption and the legend ----------------------------------------------------------

def test_the_as_of_line_is_not_dim_and_never_without_a_figure_and_never_says_refresh():
    note = _component("lateNote")
    assert "if (!isNum(f.delay_ms)) return null;" in note
    assert note.index('f.state !== "BEHIND" && f.state !== "STALE"') < note.index("if (!isNum(f.delay_ms)) return null;") < note.index('"as of the node\'s "')
    assert '" behind and falling"' in note and '" (feed " + conn + ")"' in note
    # a page that has stopped receiving snapshots dates the figures and says so; a silent feed is named in brackets
    assert 'if (isNum(f.screen_lag_ms)) return "as of the node\'s " + (what || "book") + " at " + at + "; no new snapshot for " + Math.round(f.screen_lag_ms / 1000) + " s";' in note
    assert note.index("f.screen_lag_ms") < note.index("if (f.catching_up)")
    assert '(isNum(f.silent_ms) ? " (feed silent " + lateFigure(f.silent_ms) + ")" : "")' in note
    # the feed's state is named on the catching-up line too (the plugin never claims both; an older copy might)
    assert 'const feed = conn && conn !== "connected" ? " (feed " + conn + ")" : "";' in note and '" behind and falling" + feed' in note
    line = _component("LateLine")
    assert ('className: "hd-late", title: lag ? SCREEN_LAG_NOTE : "the figures are the node\'s at this block time; the node feed can run behind the chain, '
            'especially in busy sessions"') in line
    assert 'const lag = isNum(g(props.v, "families", fam, "screen_lag_ms"));' in line
    assert "hd-dim hd-late" not in APP and "ran behind the chain" not in APP
    assert "refresh every" not in APP and "refresh every" not in DIST
    sub = [ln for ln in APP.splitlines() if '"updated in 10 s steps"' in ln]
    assert len(sub) == 1
    assert 'sub: h("span", { className: "hd-dim" }, [' in sub[0]                      # a muted caption, as before
    assert "mp.as_of.note" in sub[0] and '"block " + mp.as_of.block' in sub[0]
    assert '].filter(Boolean).join(" ' + MDOT + ' "))' in sub[0]
    assert "Block " not in sub[0] and "refresh" not in sub[0]
    # The brief's node-feed sentence (late tone; its "can run behind" clause only when the node is the one behind) and its folded form.
    brief = _component("NodeBrief")
    assert 'late + (!quiet ? "; the node information can run behind, especially in busy sessions" : "")' in brief
    assert "const quiet = !!(lf && (isNum(lf.screen_lag_ms) || isNum(lf.silent_ms)));" in brief
    assert 'h(Unavailable, { reason: why, loading: true })' in brief and '"nothing to show right now: " + why' in brief
    assert 'h("span", { className: "hd-late" }, " ' + MDOT + ' " + late)' in APP
    legend = [ln for ln in APP.splitlines() if '"NODE FEED DELAY"' in ln]
    assert len(legend) == 1
    assert "averaged over 5 s; labelled delayed above 10 s and stale above 30 s, counting up on screen as the snapshot ages; late data stays on screen with its label" in legend[0]
    assert ('with its label; \\"as built\\" while the screen\'s 30 s allowance still shows the state as judged at build; \\"feed silent\\" when the connection '
            'is up but no watermark has arrived for over 10 s; \\"no new snapshot\\" when this page has stopped receiving snapshots"') in legend[0]
    assert "shown as delayed above" not in APP


# --- the chips and the written reasons -------------------------------------------------------------------

def test_fam_notes_skip_labelled_late_families():
    notes = _component("FamNotes")
    assert "(isNum(f.delay_ms) || f.measuring || isNum(f.screen_lag_ms) || isNum(f.silent_ms))" in notes
    assert '(st === "BEHIND" || st === "STALE")' in notes
    assert 'className: "hd-tone-text-" + lateTone(gr.state, fams[gr.names[0]])' in notes
    assert 'gr.names.join(", ") + " " + famLabel(gr.state, fams[gr.names[0]]) + ": "' in notes
    assert "famDelay" not in APP and "famDelay" not in DIST
    chip = _component("FamChip")
    assert 'className: "hd-chip hd-tone-" + lateTone(f.state, f), title: famTitle(props.name, f)' in chip
    assert 'props.name + " ' + MDOT + ' " + famLabel(f.state, f));' in chip
    assert "function famLabel(s, f) { return lateLabel(s, f); }" in APP
    title = _component("famTitle")
    assert "const out = [lateHead(name, f.state, f)];" in title                   # the tooltip opens with the chip's word
    assert 'if (isNum(f.clock_skew_ms)) out.push("clock skew " + (f.clock_skew_ms / 1000).toFixed(1) + " s (counted in the delay)");' in title
    assert 'if (f.measuring) out.push("measuring the delay before the first timed watermark");' in title
    assert 'if (isNum(f.silent_ms)) out.push("no watermark received for " + secs(f.silent_ms / 1000) + " while connected");' in title
    assert 'if (isNum(f.screen_lag_ms)) out.push("the snapshot on screen is about " + secs(f.screen_lag_ms / 1000) + " old and nothing newer has arrived");' in title
    assert 'if (typeof f.connection === "string") out.push("feed connection: " + f.connection);' in title


def test_one_vocabulary_in_the_mode_the_bodies_and_the_gates():
    prov = _component("NodeProv")
    assert 'p.mode && p.mode !== "LIVE" ? h(ModeBadge, { mode: p.mode, title: streamLabel(p.stream) }) : null' in prov
    assert 'p.mode || "UNKNOWN"' not in prov
    status = _component("NodeStatus")
    assert 'p.mode !== "LIVE"' in status and '(p.mode || "mode not in snapshot")' not in status
    assert '(p.mode ? (p.mode !== "LIVE" ? " ' + MDOT + ' " + p.mode : "") : " ' + MDOT + ' mode not in snapshot")' in status
    inv = _component("bookInvalid")
    assert "bf.loading === true" in inv and "famLabel(" not in inv
    assert 'return h(Unavailable, { reason: b.reason || "the node book is loading", loading: true, block: true });' in inv
    assert 'h("span", { className: "hd-invalid-tag" }, "INVALID"), " ",' in inv
    una = _component("Unavailable")
    assert "const loading = props.loading === true;" in una
    assert "const own = loading && /^[a-z ]+ loading: /.test(reason);" in una
    assert 'const word = loading ? "loading" : reason.indexOf("window incomplete") === 0 ? "warming up" : "unavailable";' in una
    assert 'cx("hd-na", loading && "hd-na-loading", props.block && "hd-na-block")' in una
    assert "own ? reason : word," in una and 'own || props.compact ? null : h("span", { className: "hd-na-why" }, ": " + reason)' in una
    assert _component("nodeGate").count("loading:") == 2
    assert "loading: v.loading === true" in _component("nodeGate") and "loading: x.loading === true" in _component("nodeGate")
    assert "loading: hs.loading === true" in _component("heatGate")
    # every other body built on a node block passes the plugin's flag too (contract D: the Flow Deck's buckets, a burst's node
    # activity, the wallet split, the ladder's stops cells and the chart's layer titles), so no body reads "unavailable" or
    # "withheld" beside a chip that reads "loading"
    assert "loading: ab.loading === true, block: true" in _component("DeckBuckets")
    assert "loading: na.loading === true" in _component("BurstNode")
    assert "loading: s.loading === true, block: true" in _component("WalletSplit")
    assert "compact: true, loading: st.loading === true" in _component("stopsCell")
    assert '(st.loading === true ? "loading: " : "unavailable: ")' in _component("stopsTitle")
    chart = _component("PriceChart")
    assert '(part.loading === true ? "loading: " : "withheld: ")' in chart and '(flowSrc.loading === true ? "loading: " : "withheld: ")' in chart
    assert 'return "withheld: "' not in APP


def test_the_watch_rows_show_the_prices_status():
    """The watch price's freshness label (deck.watch.price_status, set when the price's field was delayed or unverified at
    build or lapsed to delayed on screen): a status dot in the field's tone beside the price and the status first in its
    hover, in the selected market's row and the one-line rows alike; nothing beside a withheld price (no status is sent)."""
    row, mini = _component("WatchRow"), _component("WatchMini")
    assert 'className: "hd-num hd-wpx", title: priceTitle(w) }' in row and "priceDot(w)," in row
    assert 'className: "hd-num hd-wpx", title: priceTitle(w) }' in mini and "priceDot(w)," in mini
    helper = _component("priceTitle")
    assert 'typeof w.price_status === "string"' in helper and '"hd-sdot hd-tone-" + (STATUS_TONE[w.price_status] || "info")' in helper
    assert "w.price_status_reason" in helper and '"aria-label": "price " + w.price_status' in helper
    assert 'if (!w || typeof w.price_status !== "string") return null;' in helper


# --- the node strip -------------------------------------------------------------------------------------

def test_the_strip_shows_clock_skew_measuring_and_disconnected():
    strip = _component("NodeStrip")
    assert "const skew = (live && live.skew) || null;" in strip
    skew_line = strip[strip.index("skew && skew.suspected"):strip.index(": null)", strip.index("skew && skew.suspected"))]
    assert 'className: "hd-chip hd-tone-late", title: skew.note || ""' in skew_line
    assert '"clock skew " + (skew.behind_ms / 1000).toFixed(1) + " s"' in skew_line
    assert "isNum(skew.behind_ms)" in skew_line
    assert ('isNum(skew.last_sample_age_ms) && isNum(skew.window_ms) && skew.last_sample_age_ms > skew.window_ms ? " ' + MDOT +
            ' judged on lines received " + Math.round(skew.last_sample_age_ms / 1000) + " s ago" : ""') in skew_line
    # the aging note and what it means reach the strip; the connection chip's hover dates itself
    assert "h(DelayBar, { delay: props.delay, nodeOn: true, conn: cstate, skew: skew, aged: props.aged, agedWhy: props.agedWhy, pollNote: props.pollNote })" in strip
    assert '(isNum(conn.last_line_age_ms) ? "\\nlast line received " + secs(conn.last_line_age_ms / 1000) + " ago" : "")' in strip
    assert ('(isNum(conn.screen_lag_ms) ? "\\nas of the snapshot on screen, built about " + secs(conn.screen_lag_ms / 1000) + " ago; no new snapshot since" : "")') in strip
    assert 'h(Unavailable, { reason: props.market + ": " + v.reason, loading: v.loading === true })' in strip
    bar = _component("DelayBar")
    assert 'const label = lag ? "no new snapshot" : live ? (down ? "feed " + props.conn : (asBuilt ? "as built" : lateWord(d.state, d))) : (measuring ? "measuring" : (loading ? "loading" : null));' in bar
    assert 'const tone = lag ? "late" : live ? (down ? (CONN_TONE[props.conn] || "bad") : famTone(d.state)) : (measuring ? "late" : (loading ? "info" : null));' in bar
    assert "const measuring = !!(!live && props.nodeOn && d && d.measuring);" in bar
    assert "const lag = !!(props.nodeOn && d && isNum(d.screen_lag_ms));" in bar
    assert "const loading = !!(!live && props.nodeOn && d && d.available === false && d.loading === true && !measuring);" in bar
    assert 'const asBuilt = !!(live && !down && d.state === "LIVE" && isNum(d.delay_ms) && isNum(d.delayed_after_ms) && d.delay_ms > d.delayed_after_ms && !lag);' in bar
    assert '[asBuilt ? "LIVE when the snapshot was built; the screen re-judges a held snapshot only after 30 s on it" : null, d.reason, delayNote(d, props.skew)].filter(Boolean).join("\\n")' in bar
    assert 'cx("hd-delaybar-sub", measuring ? "hd-late" : (loading ? "hd-tone-text-info" : "hd-dim"))' in bar
    assert 'props.pollNote ? "hd-tone-text-warn" : (props.aged ? (lagNote ? "hd-tone-text-late" : "hd-tone-text-warn") : null)' in bar
    assert 'const lagNote = typeof props.aged === "string" && props.aged.indexOf("no new snapshot for ") === 0;' in bar
    assert '(props.aged ? props.aged + (props.agedWhy ? "; " + props.agedWhy : "") : "")' in bar
    assert '"disconnected"' not in bar and '"Snapshot on screen: "' not in bar
    assert "last data " not in APP                 # the bundle's vendored chart library has the phrase in a comment
    note = _component("delayNote")
    assert "function delayNote(d, skew) {" in note and '"?"' not in note
    assert 'if (isNum(d.window_ms)) parts[0] += ", averaged over " + s(d.window_ms);' in note
    assert 'if (lim.length) parts.push("labelled " + lim.join(" and "));' in note
    assert 'parts.push("late data stays on screen with its label");' in note
    assert 'if (isNum(d.clock_skew_ms)) parts.push("clock skew " + (d.clock_skew_ms / 1000).toFixed(1) + " s counted in the delay");' in note
    assert 'return parts.join("; ") + (skew && typeof skew.ahead_note === "string" ? "\\n" + skew.ahead_note : "");' in note


def test_the_aging_note_reaches_the_strip_the_header_and_the_status_row():
    """The renderer's reading of "no new snapshot for N s": AGED_PAUSED after a hidden tab, AGED_BUSY otherwise, from
    state the pure blocks don't have; shown after the aging note in the strip, the provenance row and the header's
    data-feed line (its hover, a late dot, no mode badge)."""
    assert _outside_blocks(APP, 'const AGED_PAUSED = "polling was paused while this tab was in the background; a new snapshot is on its way";')
    assert _outside_blocks(APP, 'const AGED_BUSY = "the plugin is busy or this page\'s connection to it is interrupted; it recovers by itself; '
                                'if it persists, use the Start/Stop buttons at the top of the page";')
    assert _outside_blocks(APP, '\n  const SCREEN_LAG_NOTE = "the dashboard has not received a new snapshot since this one; its values stay shown with this label";')
    assert "const hiddenAtRef = useRef(0);" in APP and "let hiddenAt = 0;" not in APP
    assert "if (document.hidden) { hiddenAtRef.current = Date.now(); return; }" in APP
    assert "if (hiddenAtRef.current && Date.now() - hiddenAtRef.current > 30000) chosen.current = true;" in APP
    assert "const paused = !!(hidden || (hiddenAtRef.current && lastOkAt < hiddenAtRef.current && !pollErr && !gap && sinceShown < 2 * POLL_MS));" in APP
    assert 'const agedWhy = aged && aged.indexOf("no new snapshot for ") === 0 ? (paused ? AGED_PAUSED : AGED_BUSY) : null;' in APP
    assert "const shownAtRef = useRef(0);" in APP and "const [sinceShown, setSinceShown] = useState(0);" in APP
    assert "shownAtRef.current = Date.now();\n        setSinceShown(0);\n        poll(true);" in APP
    assert "setSinceShown(shownAtRef.current ? Date.now() - shownAtRef.current : 0);" in APP
    assert "h(NodeStrip, { ns: nstat, v: nlive, market: m.market, delay: nlive && nlive.delay, aged: aged, agedWhy: agedWhy, pollNote: pollNote," in APP
    assert "busy: busy, action: action, onControl: control, aged: aged, agedWhy: agedWhy, pollNote: pollNote," in APP
    assert "h(ProvRows, { resp: resp, aged: aged, agedWhy: agedWhy, pollNote: pollNote })" in APP
    header = _component("Header")
    assert "modeTitle: prov.source, aged: props.aged, agedWhy: props.agedWhy })" in header
    box = _component("CollectorBox")
    assert 'const lagged = typeof props.aged === "string" && props.aged.indexOf("no new snapshot for ") === 0;' in box
    assert 'title: lagged ? "as of the snapshot on screen; " + props.aged + (props.agedWhy ? "; " + props.agedWhy : "") : undefined' in box
    assert "props.mode && !lagged ? h(ModeBadge" in box and '"hd-sdot hd-tone-" + (lagged ? "late" : tone)' in box
    rows = _component("ProvRows")
    assert ('cx("hd-prov-item", props.pollNote ? "hd-tone-text-warn" : (props.aged && props.aged.indexOf("no new snapshot for ") === 0 ? '
            '"hd-tone-text-late" : "hd-tone-text-warn"))') in rows
    assert '(props.aged ? props.aged + (props.agedWhy ? "; " + props.agedWhy : "") : "")' in rows
    assert 'title: [props.pollNote, props.aged, props.agedWhy].filter(Boolean).join("\\n")' in rows
    assert '"Snapshot on screen: "' not in APP


@needs_node
def test_the_paused_reading_needs_a_pause_that_explains_the_lag():
    """The renderer's "polling was paused" reading, evaluated: a hidden tab; a tab just back on screen (under two polls)
    with no snapshot since it was hidden and the route neither failed nor answered without a snapshot. A gap or a failed
    poll (the plugin, not the pause, is the reason), a return longer ago than two polls (the plugin had its chance), a
    snapshot received since the tab was hidden, or a tab never hidden read AGED_BUSY instead (a review of Nov 25)."""
    expr = re.search(r"^    const paused = (.*);$", APP, re.M).group(1)
    cases = {
        "hidden": {"hidden": True, "hiddenAt": 0, "lastOkAt": 500, "pollErr": None, "gap": None, "sinceShown": 0},
        "just_back": {"hidden": False, "hiddenAt": 100, "lastOkAt": 50, "pollErr": None, "gap": None, "sinceShown": 500},
        "just_back_never_ok": {"hidden": False, "hiddenAt": 100, "lastOkAt": None, "pollErr": None, "gap": None, "sinceShown": 1999},
        "back_with_a_gap": {"hidden": False, "hiddenAt": 100, "lastOkAt": 50, "pollErr": None, "gap": {"error": "no current snapshot"}, "sinceShown": 500},
        "back_with_a_failed_poll": {"hidden": False, "hiddenAt": 100, "lastOkAt": 50, "pollErr": {"message": "x", "at": 1}, "gap": None, "sinceShown": 500},
        "back_for_two_polls": {"hidden": False, "hiddenAt": 100, "lastOkAt": 50, "pollErr": None, "gap": None, "sinceShown": 2000},
        "a_snapshot_since": {"hidden": False, "hiddenAt": 100, "lastOkAt": 200, "pollErr": None, "gap": None, "sinceShown": 500},
        "never_hidden": {"hidden": False, "hiddenAt": 0, "lastOkAt": None, "pollErr": None, "gap": None, "sinceShown": 0},
    }
    script = ("const POLL_MS = 1000;\nconst cases = " + json.dumps(cases) + ";\nconst out = {};\n"
              "for (const k in cases) { const c = cases[k]; const hidden = c.hidden, lastOkAt = c.lastOkAt, pollErr = c.pollErr, gap = c.gap, "
              "sinceShown = c.sinceShown; const hiddenAtRef = { current: c.hiddenAt }; out[k] = " + expr + "; }\n"
              "process.stdout.write(JSON.stringify(out));\n")
    r = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, timeout=30, check=True)
    assert json.loads(r.stdout) == {"hidden": True, "just_back": True, "just_back_never_ok": True, "back_with_a_gap": False,
                                    "back_with_a_failed_poll": False, "back_for_two_polls": False, "a_snapshot_since": False, "never_hidden": False}
    assert "const POLL_MS = 1000;" in APP


# --- what must not change ------------------------------------------------------------------------------------

def test_pinned_blocks_and_literals_are_unchanged():
    base = subprocess.run(["git", "show", f"{BASE}:dashboard/src/app.js"], cwd=ROOT, capture_output=True, text=True)
    if base.returncode != 0 or not base.stdout:
        pytest.skip(f"the base commit {BASE} isn't in this checkout")
    old = base.stdout
    for name in PINNED_BLOCKS:
        assert _block(APP, name) == _block(old, name), f"<pure:{name}> changed"
    for name in ["loadWallet", "openWallet", "WalletDrill"]:
        assert _function(name) == _function(name, old), f"{name} changed"
    def poll(src):
        i = src.index("    const poll = useCallback(function (force) {")
        return src[i:src.index("    }, []);", i)]
    assert poll(APP) == poll(old)
    assert "Checked against the venue only at restart" in APP and "whole-position)" in APP
    assert "REGISTRY.register(PLUGIN, App)" in APP and 'const PLUGIN = "hyperliquid-desk"' in APP
    assert not re.search(r"(?<![A-Za-z_.])fetch\(", APP) and not re.search(r"\.fetch\(", APP)
    assert "SDK.fetchJSON(" in APP
    assert "innerHTML" not in APP and not re.search(r"\beval\s*\(", APP)
    assert not re.search(r"^\s*import\s", APP, re.M) and not re.search(r"\bimport\s*\(", APP)
    assert set(re.findall(r"https?://[^\s\"'<>)]+", APP)) == {"https://www.tradingview.com/"}
    assert APP.count("new WebSocket(") == 1
    assert all(ord(ch) < 0x80 for ch in APP) and "\r" not in APP
    # No user-visible string says "refresh" (the figures are held 10 s at a time, which "updated in 10 s steps" says);
    # the word survives only in comments and in the wallet drill's own identifiers (refreshing, refresh_error).
    spans = _block_spans(APP)
    for m in re.finditer(r'"(?:[^"\\\n]|\\.)*"', APP):
        if "refresh" in m.group(0).lower() and not any(a <= m.start() < b for a, b in spans):
            raise AssertionError(m.group(0))


def test_dist_carries_the_source():
    for lit in [FAMILY_TONE_LITERAL, 'delayed: "late"', '"updated in 10 s steps"', '"measuring delay"', '"loading"', '", feed "',
                '"clock skew "', "<pure:lateLabel>", "</pure:lateLabel>", '"stale: no watermark for "', '"catching up, "',
                "late data stays on screen with its label", "labelled delayed above 10 s and stale above 30 s",
                '"no new snapshot for "', '"feed silent "', '"as built"', '"feed " + props.conn', "function lateHead(name, state, f) {"]:
        assert lit in DIST, lit
    assert _block(DIST, "lateLabel") == _block(APP, "lateLabel")
    assert "famDelay" not in DIST and "refresh every" not in DIST and "hd-dim hd-late" not in DIST
