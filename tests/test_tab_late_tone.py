"""The tab's side of the owner's rule of Nov 24 (release 1.1.0): delayed data is shown in the normal tone with a quiet
label, and the muted tone is for absent data. The pure lateLabel block is run under node on hand-built family statuses
shaped by the shared contract (the fields older snapshots lack are read defensively, a null status never throws), and
the rest is literal checks on the tab source, its bundle and its stylesheet, as tests/test_review6.py and
tests/test_tab_move_sound.py do: the two tone maps and the late stylesheet tone, the as-of line (never muted, never
without a figure), FamNotes skipping the families their chips already label, the node strip's clock-skew, measuring and
disconnected chips, the stop map's caption, the legend, and every pinned block byte-identical to the base commit."""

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
PINNED_BLOCKS = ["snapshotValidity", "ageShown", "liveAccountState", "splitWindowLabel", "hermesModelChip", "mdLite",
                 "foldOpen", "moveAlertPlayback"]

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
              "const fns = { lateLabel, lateWord, lateTone, lateFigure };\n"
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
    """Contract G: the chip phrase per state, the figure inside the label, the loading case, the feed suffix, and a
    status with none of the 1.1.0 fields (an older snapshot) reading the bare word; f == null never throws."""
    _check([
        (["lateLabel", "LIVE", {}], "LIVE"),
        (["lateLabel", "REPLAY", {}], "REPLAY"),
        (["lateLabel", "INVALID", {"reason": "book crossed since seq 5"}], "INVALID"),
        (["lateLabel", "INVALID", {"reason": "no snapshot yet"}], "loading"),
        (["lateLabel", "INVALID", {"reason": "no data for this market from this source yet"}], "loading"),
        (["lateLabel", "INVALID", {"reason": "partition replaced"}], "loading"),
        (["lateLabel", "INVALID", {"reason": "partition replaced by a new epoch"}], "loading"),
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
        (["lateLabel", "INVALID", {"reason": "no snapshot yet", "connection": "disconnected"}], "loading"),
        (["lateTone", "INVALID", {"reason": "no snapshot yet"}], "info"),
        (["lateTone", "INVALID", {"reason": "gap"}], "bad"),
        (["lateTone", "INVALID", None], "bad"),
        (["lateTone", "STALE", {}], "late"),
        (["lateTone", "BEHIND", {"delay_ms": 12000}], "late"),
        (["lateTone", "LIVE", {}], "ok"),
        (["lateTone", "REPLAY", {}], "replay"),
        (["lateTone", "UNKNOWN", {}], "info"),
        (["lateTone", "NOPE", None], "dim"),
        (["lateTone"], "dim"),
    ])


@needs_node
def test_late_word_has_no_digits():
    """The strip's chip is a bare word: the figure beside it is the node feed delay, so the word never carries one."""
    cases = [
        (["lateWord", "LIVE", {}], "LIVE"),
        (["lateWord", "REPLAY", {}], "REPLAY"),
        (["lateWord", "INVALID", {}], "INVALID"),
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
        (["lateWord", "STALE", {"delay_ms": 35000, "connection": "disconnected"}], "delayed"),
    ]
    _check(cases)
    for word in _run_block([c[0] for c in cases]):
        assert re.fullmatch(r"[A-Za-z ?]+", word), word
    assert _run_block([["lateFigure", 73500], ["lateFigure", 12000], ["lateFigure", 59400], ["lateFigure", 3723000], ["lateFigure", 0]]) == \
        ["1m 13s", "12 s", "59 s", "1h 02m", "0 s"]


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
                 ".hd-dim { color: var(--hd-muted); }"]:
        assert rule in CSS, rule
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
    line = _component("LateLine")
    assert ('className: "hd-late", title: "the figures are the node\'s at this block time; the node feed can run behind the chain, '
            'especially in busy sessions"') in line
    assert "hd-dim hd-late" not in APP and "ran behind the chain" not in APP
    assert "refresh every" not in APP and "refresh every" not in DIST
    sub = [ln for ln in APP.splitlines() if '"updated in 10 s steps"' in ln]
    assert len(sub) == 1
    assert 'sub: h("span", { className: "hd-dim" }, [' in sub[0]                      # a muted caption, as before
    assert "mp.as_of.note" in sub[0] and '"block " + mp.as_of.block' in sub[0]
    assert '].filter(Boolean).join(" ' + MDOT + ' "))' in sub[0]
    assert "Block " not in sub[0] and "refresh" not in sub[0]
    # The brief's node-feed sentence and its folded form take the late tone (the text is unchanged).
    assert ('h("span", { className: "hd-late" }, late + "; the node information can run behind, especially in busy sessions")') in APP
    assert 'h("span", { className: "hd-late" }, " ' + MDOT + ' " + late)' in APP
    legend = [ln for ln in APP.splitlines() if '"NODE FEED DELAY"' in ln]
    assert len(legend) == 1
    assert "averaged over 5 s; labelled delayed above 10 s and stale above 30 s, counting up on screen as the snapshot ages; late data stays on screen with its label" in legend[0]
    assert "shown as delayed above" not in APP


# --- the chips and the written reasons -------------------------------------------------------------------

def test_fam_notes_skip_labelled_late_families():
    notes = _component("FamNotes")
    assert "(isNum(fams[n].delay_ms) || fams[n].measuring)" in notes
    assert '(fams[n].state === "BEHIND" || fams[n].state === "STALE")' in notes
    assert 'className: "hd-tone-text-" + lateTone(gr.state, fams[gr.names[0]])' in notes
    assert 'gr.names.join(", ") + " " + famLabel(gr.state, fams[gr.names[0]]) + ": "' in notes
    assert "famDelay" not in APP and "famDelay" not in DIST
    chip = _component("FamChip")
    assert 'className: "hd-chip hd-tone-" + lateTone(f.state, f), title: famTitle(props.name, f)' in chip
    assert 'props.name + " ' + MDOT + ' " + famLabel(f.state, f));' in chip
    assert "function famLabel(s, f) { return lateLabel(s, f); }" in APP
    title = _component("famTitle")
    assert 'if (isNum(f.clock_skew_ms)) out.push("clock skew " + (f.clock_skew_ms / 1000).toFixed(1) + " s (counted in the delay)");' in title
    assert 'if (f.measuring) out.push("measuring the delay before the first timed watermark");' in title
    assert 'if (typeof f.connection === "string") out.push("feed connection: " + f.connection);' in title
    assert "function bookInvalid(v) {" in APP and 'const tag = b.crossed || !st || st === "LIVE" || st === "REPLAY" ? "INVALID" : famLabel(st, g(v, "families", "book"));' in APP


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
    assert "h(DelayBar, { delay: props.delay, nodeOn: true, conn: cstate, skew: skew })" in strip
    bar = _component("DelayBar")
    assert 'const label = live ? (down ? "disconnected" : lateWord(d.state, d)) : (measuring ? "measuring" : null);' in bar
    assert 'const tone = live ? (down ? (CONN_TONE[props.conn] || "bad") : famTone(d.state)) : (measuring ? "late" : null);' in bar
    assert "const measuring = !!(!live && props.nodeOn && d && d.measuring);" in bar
    assert 'title: [d.reason, delayNote(d, props.skew)].filter(Boolean).join("\\n")' in bar
    assert 'cx("hd-delaybar-sub", measuring ? "hd-late" : "hd-dim")' in bar
    assert "last data " not in APP                 # the bundle's vendored chart library has the phrase in a comment
    note = _component("delayNote")
    assert "function delayNote(d, skew) {" in note
    assert '"; labelled delayed above " + s(d.delayed_after_ms) + " and stale above " + s(d.stale_after_ms) + "; late data stays on screen with its label"' in note
    assert '(isNum(d.clock_skew_ms) ? "; clock skew " + (d.clock_skew_ms / 1000).toFixed(1) + " s counted in the delay" : "")' in note
    assert '(skew && typeof skew.ahead_note === "string" ? "\\n" + skew.ahead_note : "")' in note


# --- what must not change ------------------------------------------------------------------------------------

def test_pinned_blocks_and_literals_are_unchanged():
    base = subprocess.run(["git", "show", f"{BASE}:dashboard/src/app.js"], cwd=ROOT, capture_output=True, text=True)
    if base.returncode != 0 or not base.stdout:
        pytest.skip(f"the base commit {BASE} isn't in this checkout")
    old = base.stdout
    for name in PINNED_BLOCKS:
        assert _block(APP, name) == _block(old, name), f"<pure:{name}> changed"
    for name in ["loadWallet", "openWallet", "WalletDrill"]:
        assert _component(name) == _component(name, old), f"{name} changed"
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
                "late data stays on screen with its label", "labelled delayed above 10 s and stale above 30 s"]:
        assert lit in DIST, lit
    assert _block(DIST, "lateLabel") == _block(APP, "lateLabel")
    assert "famDelay" not in DIST and "refresh every" not in DIST and "hd-dim hd-late" not in DIST
