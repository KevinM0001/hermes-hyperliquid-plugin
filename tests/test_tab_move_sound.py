"""The tab's side of the move alert (schema alerts.move): the pure moveAlertPlayback block run under node on two clocks
that never meet (the snapshot's own built_at_ms decides what is news; the browser's Date.now() only times the title
flash), and structural checks on the tab source, its bundle and its stylesheet (as tests/test_review_20261111_cards.py
does for the fold toggle): the bell control once inside the header's top row, the storage key, the one authenticated GET of the
alert-sound route, the reducer effect outside the pinned blocks, the audio lifecycle inside AppInner, and deck[n].move
read by MoveRuleLine alone; and the pure playAlertSound block run under node with stand-in media elements: the bundled
clip plays for the chime mode, the custom file first for the custom mode, and the synthesized chime is the last fallback."""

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

A0 = 1_800_000_300_000   # the first snapshot's built_at_ms: the collector's clock
N0 = 1_700_000_000_000   # the browser's Date.now(), deliberately far from A0: the two clocks must never meet
MIN = 60_000


def _component(name: str) -> str:
    """The text of one top-level tab function: from its definition to the next blank line that a top-level
    definition or comment follows (the tab separates its functions that way)."""
    start = APP.index(f"  function {name}(")
    m = re.compile(r"\n\n  (?:function |const |//)").search(APP, start)
    return APP[start:m.start()] if m else APP[start:]


def _alert(n: int, received_ms, raised_ms=None, direction="up", **extra):
    """One move alert as the contract shapes it (the keys the block reads, plus a few the banner formats)."""
    raised = received_ms if raised_ms is None else raised_ms
    a = {"type": "move", "id": f"move:1a2b3c:BTC:5m:{direction}:{raised}:{n}", "market": "BTC", "window": "5m", "direction": direction,
         "move_pct": 2.31 if direction == "up" else -2.31, "threshold_pct": 2.0, "raised_ms": raised, "at_ms": raised,
         "text": "BTC up 2.31% in 5 min: 101,200 -> 103,538.5 (threshold 2%)",
         "basis": {"receipt_delay_ms": (received_ms - raised) if received_ms is not None else 0}}
    if received_ms is not None:
        a["received_ms"] = received_ms
    a.update(extra)
    return a


def _opts(as_of, **kw):
    o = {"mode": "chime", "customOk": False, "asOfMs": as_of, "reducedMotion": False}
    o.update(kw)
    return o


OLD = _alert(1, A0 - 500_000)           # in the first snapshot already: seeded, never news
NEW = _alert(2, A0 + 1000)              # appears in the second snapshot, 1 s old by that snapshot's clock
NEWER = _alert(3, A0 + 1500)            # the same, half a second later
SEED = {"alerts": [OLD], "now": N0, "opts": _opts(A0)}
T1 = A0 + 2000                           # the second snapshot's built_at_ms


def _run_block(cases: dict) -> dict:
    fn = re.search(r"// <pure:moveAlertPlayback>.*?\n(.*?)  // </pure:moveAlertPlayback>", APP, re.S).group(1)
    assert "moveAlertPlayback" in fn and "moveAlertDismiss" in fn
    script = (fn + "\nconst cases = " + json.dumps(cases) + ";\n"
              "function hasUndef(v) { if (v === undefined) return true; if (v && typeof v === 'object') return Object.keys(v).some(function (k) { return hasUndef(v[k]); }); return false; }\n"
              "const out = {};\n"
              "for (const name in cases) {\n"
              "  let state = null; const steps = [];\n"
              "  for (const st of cases[name]) {\n"
              "    if (st.dismiss) state = moveAlertDismiss(state, st.dismiss);\n"
              "    const r = moveAlertPlayback(state, st.alerts, st.now, st.opts);\n"
              "    const round = JSON.parse(JSON.stringify(r));\n"
              "    state = r.state;\n"
              "    steps.push({ fresh: r.fresh.map(function (a) { return a.id; }), sound: r.sound, banner: r.banner.map(function (a) { return a.id; }),\n"
              "      flash: r.flash_until_ms, seen: Object.keys(r.state.seen).sort(), recent: r.state.recent.map(function (a) { return a.id; }),\n"
              "      dismissed: Object.keys(r.state.dismissed).sort(), primed: r.state.primed, undef: hasUndef(r),\n"
              "      keys: Object.keys(r).sort(), state_keys: Object.keys(r.state).sort(), same_after_json: JSON.stringify(round) === JSON.stringify(r) });\n"
              "  }\n"
              "  out[name] = steps;\n"
              "}\n"
              "process.stdout.write(JSON.stringify(out));\n")
    r = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, timeout=30, check=True)
    return json.loads(r.stdout)


needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs node to run the tab's pure block")


@needs_node
def test_move_alert_playback_two_clocks_never_mixed():
    cases = {
        # (1) the first call seeds what the snapshot already holds: nothing sounds, nothing is shown
        "first_seed": [SEED],
        # (2) a new alert 1 s old by the snapshot's clock: one sound, the banner, the flash timed on the browser's clock
        "news": [SEED, {"alerts": [OLD, NEW], "now": N0, "opts": _opts(T1)}],
        # (3) the same snapshot again: nothing new, the banner unchanged, the flash kept
        "repeat": [SEED, {"alerts": [OLD, NEW], "now": N0, "opts": _opts(T1)}, {"alerts": [OLD, NEW], "now": N0, "opts": _opts(T1)}],
        # (4) mode off: no sound, but the banner and the flash still come
        "mode_off": [SEED, {"alerts": [OLD, NEW], "now": N0, "opts": _opts(T1, mode="off")}],
        # (5) custom without a valid file falls back to the chime; with one it is the custom sound
        "custom_no_file": [SEED, {"alerts": [OLD, NEW], "now": N0, "opts": _opts(T1, mode="custom", customOk=False)}],
        "custom_ok": [SEED, {"alerts": [OLD, NEW], "now": N0, "opts": _opts(T1, mode="custom", customOk=True)}],
        "mode_unknown": [SEED, {"alerts": [OLD, NEW], "now": N0, "opts": _opts(T1, mode="loud")}],
        # (6) an unseen alert exactly 5 min old by the snapshot's clock: the banner, no sound, no flash
        "five_min_old": [SEED, {"alerts": [OLD, _alert(4, T1 - 5 * MIN)], "now": N0, "opts": _opts(T1)}],
        # (7) an unseen alert 40 min old: nothing shown, remembered silently
        "forty_min_old": [SEED, {"alerts": [OLD, _alert(5, T1 - 40 * MIN)], "now": N0, "opts": _opts(T1)}],
        # (8) the browser's clock 10 s ahead of the collector's: the alert still sounds (news is judged on the snapshot's clock)
        "browser_ahead": [SEED, {"alerts": [OLD, NEW], "now": T1 + 10_000, "opts": _opts(T1)}],
        # (9) received_ms wins over raised_ms: raised 5 min ago at the venue, received 2 s ago by the collector -> news
        "received_wins": [SEED, {"alerts": [OLD, _alert(6, T1 - 2000, raised_ms=T1 - 5 * MIN)], "now": N0, "opts": _opts(T1)}],
        # (10) an alert from an older build without received_ms falls back to raised_ms
        "raised_fallback": [SEED, {"alerts": [OLD, _alert(7, None, raised_ms=A0 + 1000)], "now": N0, "opts": _opts(T1)}],
        # (11) two new alerts in one snapshot: one sound, both in the banner, newest first by received_ms
        "two_new": [SEED, {"alerts": [OLD, NEW, NEWER], "now": N0, "opts": _opts(T1)}],
        # (12) reduced motion: no flash, the sound and the banner unchanged
        "reduced_motion": [SEED, {"alerts": [OLD, NEW], "now": N0, "opts": _opts(T1, reducedMotion=True)}],
        # (13) dismiss: the banner is empty on the next call; a dismiss on no state gives a state the next call seeds from
        "dismiss": [SEED, {"alerts": [OLD, NEW], "now": N0, "opts": _opts(T1)},
                    {"dismiss": [NEW["id"]], "alerts": [OLD, NEW], "now": N0 + 1000, "opts": _opts(T1 + 1000)}],
        "dismiss_null": [{"dismiss": ["move:x:BTC:5m:up:1:1"], "alerts": [OLD], "now": N0, "opts": _opts(A0)}],
        # (14) banner expiry: 31 min later by the snapshot's clock the alert leaves the banner (and the kept list)
        "banner_expiry": [SEED, {"alerts": [OLD, NEW], "now": N0, "opts": _opts(T1)},
                          {"alerts": [OLD, NEW], "now": N0 + 31 * MIN, "opts": _opts(T1 + 31 * MIN)}],
        # (15) an alert that sounded, a snapshot that omits it, the alert back: never a second sound
        "absent_then_back": [SEED, {"alerts": [OLD, NEW], "now": N0, "opts": _opts(T1)},
                             {"alerts": [], "now": N0 + 1000, "opts": _opts(T1 + 1000)},
                             {"alerts": [OLD, NEW], "now": N0 + 2000, "opts": _opts(T1 + 2000)}],
        # (16) seen is pruned by age on the snapshot's clock only for ids the snapshot no longer carries
        "seen_pruning": [{"alerts": [_alert(8, A0 - 3 * 60 * MIN), _alert(9, A0 - 3 * 60 * MIN)], "now": N0, "opts": _opts(A0)},
                         {"alerts": [_alert(9, A0 - 3 * 60 * MIN)], "now": N0, "opts": _opts(A0 + 1000)}],
        # (17) malformed entries are ignored: no id, a raised_ms that isn't a number, a null
        "malformed": [SEED, {"alerts": [OLD, {"raised_ms": T1, "type": "move"}, {"id": "x", "raised_ms": "nope"}, None, NEW], "now": N0, "opts": _opts(T1)}],
        # a malformed call without asOfMs falls back to the browser's clock rather than failing
        "no_as_of": [{"alerts": [OLD], "now": N0, "opts": {"mode": "chime"}}, {"alerts": [OLD, _alert(10, N0 + 500)], "now": N0 + 1000, "opts": {"mode": "chime"}}],
    }
    out = _run_block(cases)

    s = out["first_seed"][0]
    assert (s["fresh"], s["sound"], s["banner"], s["flash"]) == ([], None, [], None) and s["seen"] == [OLD["id"]] and s["primed"] is True

    s = out["news"][1]
    assert s["fresh"] == [NEW["id"]] and s["sound"] == "chime" and s["banner"] == [NEW["id"]] and s["flash"] == N0 + 30_000
    assert sorted(s["seen"]) == sorted([OLD["id"], NEW["id"]])

    s = out["repeat"][2]
    assert (s["fresh"], s["sound"], s["banner"], s["flash"]) == ([], None, [NEW["id"]], N0 + 30_000)

    s = out["mode_off"][1]
    assert s["sound"] is None and s["banner"] == [NEW["id"]] and s["flash"] == N0 + 30_000 and s["fresh"] == [NEW["id"]]

    assert out["custom_no_file"][1]["sound"] == "chime"
    assert out["custom_ok"][1]["sound"] == "custom"
    assert out["mode_unknown"][1]["sound"] is None and out["mode_unknown"][1]["banner"] == [NEW["id"]]

    s = out["five_min_old"][1]
    assert (s["fresh"], s["sound"], s["flash"]) == ([], None, None) and len(s["banner"]) == 1 and s["banner"][0].endswith(":4")

    s = out["forty_min_old"][1]
    assert (s["fresh"], s["sound"], s["banner"], s["flash"]) == ([], None, [], None) and any(i.endswith(":5") for i in s["seen"])

    s = out["browser_ahead"][1]
    assert s["sound"] == "chime" and s["flash"] == T1 + 10_000 + 30_000

    s = out["received_wins"][1]
    assert s["sound"] == "chime" and len(s["fresh"]) == 1 and s["fresh"][0].endswith(":6")

    s = out["raised_fallback"][1]
    assert s["sound"] == "chime" and s["fresh"][0].endswith(":7")

    s = out["two_new"][1]
    assert s["sound"] == "chime" and s["fresh"] == [NEWER["id"], NEW["id"]] and s["banner"] == [NEWER["id"], NEW["id"]]

    s = out["reduced_motion"][1]
    assert s["flash"] is None and s["sound"] == "chime" and s["banner"] == [NEW["id"]]

    s = out["dismiss"][2]
    assert s["banner"] == [] and s["dismissed"] == [NEW["id"]] and s["recent"] == [NEW["id"]] and s["sound"] is None
    s = out["dismiss_null"][0]
    assert (s["fresh"], s["sound"], s["banner"]) == ([], None, []) and s["seen"] == [OLD["id"]] and s["primed"] is True

    s = out["banner_expiry"][2]
    assert s["banner"] == [] and s["recent"] == [] and s["sound"] is None and s["flash"] is None

    steps = out["absent_then_back"]
    assert steps[1]["sound"] == "chime"
    assert (steps[2]["fresh"], steps[2]["sound"]) == ([], None) and NEW["id"] in steps[2]["seen"]
    assert (steps[3]["fresh"], steps[3]["sound"]) == ([], None)

    s = out["seen_pruning"][1]
    assert s["seen"] == [f"move:1a2b3c:BTC:5m:up:{A0 - 3 * 60 * MIN}:9"]

    s = out["malformed"][1]
    assert s["fresh"] == [NEW["id"]] and "x" not in s["seen"] and sorted(s["seen"]) == sorted([OLD["id"], NEW["id"]])

    s = out["no_as_of"][1]
    assert s["sound"] == "chime"

    # (18) every return is JSON: no undefined anywhere, the same keys every time, equal after a round trip
    for name, steps in out.items():
        for s in steps:
            assert s["undef"] is False and s["same_after_json"] is True, name
            assert s["keys"] == ["banner", "flash_until_ms", "fresh", "sound", "state"], name
            assert s["state_keys"] == ["dismissed", "flash_until_ms", "primed", "recent", "seen"], name


def test_bell_control_once_in_the_header_top_row_and_its_wording():
    """The owner's shape of Dec 2: the three-button segment gives way to one bell at the top row's far right, after the
    market tabs, with a menu of the three choices and a preview beside each sound; the feed row keeps only the feed's
    line, its control and the Ask Hermes button. The sound modes, their key and the clip states keep their wording."""
    header = _component("Header")
    assert APP.count("h(BellControl, {") == 1 and "h(BellControl, {" in header
    top, feed = header.index('className: "hd-header-top"'), header.index('className: "hd-header-feed"')
    assert top < header.index('className: "hd-markets"') < header.index("h(BellControl, {") < feed          # the top row, after the market tabs
    assert feed < header.index("h(CollectorBox, {") < header.index("h(AskButton, {")                          # the feed row: the feed's line, the one green button
    assert "SoundControl" not in APP and "hd-head-right" not in APP and "hd-head-right" not in CSS
    bell = _component("BellControl")
    for lit in ('className: cx("hd-bell", mode === "off" && "hd-bell-off")', '"aria-haspopup": "menu"', '"aria-expanded": open ? "true" : "false"',
                'className: "hd-bell-menu", role: "menu"', 'role: "menuitemradio", "aria-checked": checked ? "true" : "false"', 'className: "hd-bell-item"',
                'className: "hd-bell-play", title: "preview"', '}, "play")', "props.onPick(x[0]); close(true);", "props.onPreview(x[0]);",
                '"Alerts: off"', '"Alerts: chime"', '"Alerts: custom file"', '"Alerts: custom (unavailable)"',
                '["off", "Off", "no sound; the banner and the title flash still show"]',
                '["chime", "Chime", "the built-in throwback two-note uh-oh clip"]',
                '["custom", "Custom file", "the file named in alert_sound_file"]',
                'const RULE = "Sound for new move alerts; the choice is kept in this browser.";',
                'const customDown = !props.customOk || props.clipState === "failed";',
                '"click the page to enable"', '"Escape"', '"ArrowDown"', '"ArrowUp"', "bellRef.current.focus()",
                'document.addEventListener("keydown", onKey);', 'document.removeEventListener("keydown", onKey);',
                'document.addEventListener("mousedown", onDown);', 'document.removeEventListener("mousedown", onDown);',
                'h("svg", { width: 14, height: 14,', '"aria-hidden": "true"'):
        assert lit in bell, lit
    for word in ("click", "background", "a visible but unfocused window counts",
                 "Only an alert the snapshot itself says is under a minute old sounds, once.", "stops as soon as this window is focused"):
        assert word in bell, word
    for state in ("custom sound: not loaded yet (loads on your first click)", "custom sound: loading",
                  "custom sound: ready; if the browser refuses to play it, the built-in clip plays instead",
                  "custom sound failed to load; the built-in clip plays instead", "; the built-in clip plays instead",
                  "built-in clip: not loaded yet (loads on your first click)", "built-in clip: loading",
                  "built-in clip: ready; if the browser refuses to play it, a synthesized chime plays instead",
                  "built-in clip failed to load; a synthesized chime plays instead", "built-in clip unavailable: "):
        assert state in bell, state
    assert "; the chime plays instead" not in bell and "uh-oh chime" not in bell
    # the listeners live only while the menu is open: one effect, each add with its remove
    assert bell.count("useEffect(") == 1 and bell.count("addEventListener(") == bell.count("removeEventListener(") == 2
    for gone in ('"SOUND OFF"', '"CHIME"', '"CUSTOM"', "hd-toggle hd-sound", "SOUND_TITLE"):
        assert gone not in APP, gone
    assert all(ord(c) < 128 for c in bell)      # the bell is a path, not a glyph
    assert 'const HD_SOUND_KEY = "hyperliquid-desk.sound";' in APP
    assert 'const SOUND_MODES = ["off", "chime", "custom"];' in APP
    assert "hyperliquid-desk.tab" not in APP
    assert "loadedMs" not in APP
    for sel in (".hd-header-feed {", ".hd-bellbox {", ".hd-bell {", ".hd-bell-menu {", ".hd-bell-item {", ".hd-bell-play {", ".hd-sound-hint {"):
        assert sel in CSS, sel
    assert "h(BellControl, {" in DIST and "hd-head-right" not in DIST


def test_the_one_authenticated_get_of_the_alert_sound_route_and_the_build_guard_hygiene():
    # one call site, the helper fetchClip: the bundled clip with builtin=1, else the file named in alert_sound_file
    assert APP.count('SDK.authedFetch(API + "/alert-sound" + (builtin ? "?builtin=1" : ""))') == 1
    assert APP.count("SDK.authedFetch(") == 1 and APP.count('"/alert-sound"') == 1 and APP.count('"?builtin=1"') == 1
    assert APP.count("function fetchClip(builtin) {") == 1
    inner = _component("AppInner")
    assert inner.count("fetchClip(builtin).then(") == 1 and inner.count("fetchClip(") == 2     # the definition and its one call (loadInto)
    assert "fetchClip(" not in APP[:APP.index("function AppInner() {")]
    assert re.search(r"(?<![\w.])fetch\s*\(", APP) is None
    assert "cdn." not in APP
    assert "SDK.authedFetch (one binary GET of this" in APP[:APP.index("(function () {")]
    assert all(ord(c) < 128 for c in APP) and "\r" not in APP


def test_the_alerts_card_names_move_alerts_in_src_and_dist():
    tip = ("move alert: the price moved at least the market's threshold within 5 min or 1 h, from the first to the last counted trade "
           "of the window, as it stood when the alert fired")
    assert tip in APP and tip in DIST
    assert 'move: ["MOVE", "move", ' in APP
    assert 'liquidation_burst: "LIQUIDATIONS", move: "MOVE" }' in APP
    notes = _component("FlowNotes")
    assert 'e.type === "move" ? (e.direction === "down" ? "bad" : "ok")' in notes
    row = _component("EventRow")
    assert 'if (e.type === "move") {' in row and 'className: "hd-ev hd-ev-move"' in row
    move_branch = row[row.index('if (e.type === "move") {'):row.index('return h("li", { className: "hd-ev" }')]
    assert "e.from" not in move_branch and "e.to" not in move_branch
    deck = _component("DeckPanel")
    assert "no regime, burst or move alert spans a gap" in deck and deck.count("and move alerts (price moves over the market's 5 min or 1 h threshold, as they stood when they fired)") == 2
    assert "h(MoveRuleLine, { names: names, deck: deck })" in deck
    inner = _component("AppInner")
    assert '"regime changes, bursts, liquidation and move alerts, newest first"' in inner
    assert '"regime changes, bursts and move alerts, newest first; then the public tape"' in inner


# The move rule row's gate (a review of Dec 1): the measurement is shown while the trades block's values are shown (fresh,
# delayed or clock-unverified, the owner's rule of Nov 24), an older block without the key read by its status as ageShown
# reads one; the status stands beside a shown measurement in the late tone when it isn't fresh, with the reason in the hover.
MOVE_GATE = 'const shown = !!tf && (tf.values === undefined ? tf.status === "fresh" : tf.values === "shown");'
MOVE_LATE = 'const late = shown && tf.status !== "fresh" ? h("span", { className: "hd-late", title: why }, " " + tf.status) : null;'


def test_move_rule_line_is_the_only_reader_of_the_move_block_and_checks_trades_first():
    rule = _component("MoveRuleLine")
    all_refs, rule_refs = re.findall(r"\.move\b", APP), re.findall(r"\.move\b", rule)
    assert len(all_refs) == len(rule_refs) > 0
    # the gate is decided before any value is read; the fresh-only gate of 1.0.0 is gone
    assert rule.index(MOVE_GATE) < rule.index("w.move_pct")
    assert 'g(tf, "status") === "fresh"' not in rule and "const fresh" not in rule
    assert 'tf.field + " " + tf.status + ": " + tf.reason' in rule
    assert 'if (!shown) figure = h(Unavailable, { reason: why, compact: true });' in rule
    assert MOVE_LATE in rule and rule.count("hd-late") == 1
    assert '"off"' in rule and '" of " + w.threshold_pct + "%", late)' in rule
    assert '" (cooldown up " + dur(cu * 1000) + ")"' in rule and '" (cooldown down " + dur(cd * 1000) + ")"' in rule
    assert "the alert reports the move when it fired; this line is the current move" in rule
    assert "if (!have.length) return null;" in rule
    assert MOVE_GATE in DIST and MOVE_LATE in DIST


def _run_rule(cases: dict) -> dict:
    """The MoveRuleLine component under node with stand-ins for the tab's element factory and helpers: h builds a plain
    tree, V and Unavailable are named markers, g/isNum/num/intf/dur have the helpers' shapes. Each case is a deck with one
    market; the result lists what the row rendered: each V node's measurement (v), each Unavailable node's reason (na),
    each late label's word and hover (late), and the flattened text; null when the row rendered nothing."""
    rule = _component("MoveRuleLine")
    script = ("function h(type, props) { const kids = Array.prototype.slice.call(arguments, 2); "
              "return { type: typeof type === 'function' ? type.name : type, props: props || {}, children: kids }; }\n"
              "const Fragment = 'Fragment';\nfunction V(p) {}\nfunction Unavailable(p) {}\n"
              "function g(obj) { let o = obj; for (let i = 1; i < arguments.length; i++) { if (o === null || o === undefined) return undefined; o = o[arguments[i]]; } return o; }\n"
              "function isNum(v) { return typeof v === 'number' && isFinite(v); }\n"
              "function num(v, a, b) { return Number(v).toFixed(a || 0); }\nfunction intf(v) { return String(v); }\nfunction dur(ms) { return (ms / 1000) + ' s'; }\n"
              + rule + "\n"
              "function walk(n, out) {\n"
              "  if (n === null || n === undefined || n === false) return;\n"
              "  if (Array.isArray(n)) { n.forEach(function (x) { walk(x, out); }); return; }\n"
              "  if (typeof n !== 'object') { out.text += String(n); return; }\n"
              "  if (n.type === 'V') { out.v.push(n.props.m); out.text += '<V>'; return; }\n"
              "  if (n.type === 'Unavailable') { out.na.push(n.props.reason); out.text += '<NA>'; return; }\n"
              "  if (n.props.className === 'hd-late') out.late.push({ word: n.children.join('').trim(), title: n.props.title });\n"
              "  n.children.forEach(function (x) { walk(x, out); });\n"
              "}\n"
              "const cases = " + json.dumps(cases) + ";\nconst out = {};\n"
              "for (const k in cases) {\n"
              "  const r = MoveRuleLine({ names: ['BTC'], deck: cases[k] });\n"
              "  if (r === null) { out[k] = null; continue; }\n"
              "  const o = { v: [], na: [], late: [], text: '' }; walk(r, o); out[k] = o;\n"
              "}\n"
              "process.stdout.write(JSON.stringify(out));\n")
    r = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, timeout=30, check=True)
    return json.loads(r.stdout)


def _move_deck(status, values="shown", reason="r", **win):
    """A deck with one market whose trades block has the given status and values key (None: an older block without it)
    and one 5 min window with a 2.5% measurement against a 2% threshold."""
    tf = {"field": "trades", "status": status, "reason": reason}
    if values is not None:
        tf["values"] = values
    w = {"move_pct": {"value": 2.5, "unit": "%"}, "threshold_pct": 2.0, "complete": True, "buckets_covered": 20, "buckets_wanted": 20,
         "enabled": True, "cooldown_remaining_s": {"up": 0, "down": 0}}
    w.update(win)
    return {"BTC": {"trades_freshness": tf, "move": {"rule": "x", "windows": {"5m": w}}}}


@needs_node
def test_move_rule_line_shows_the_measurement_under_a_label_and_withholds_without_progress():
    """The owner's rule of Nov 24 on the move rule row (a review of Dec 1): a measurement the plugin serves with values
    "shown" is rendered, with the trades status beside it in the late tone when it isn't fresh (delayed, or clock-unverified;
    the reason in the hover); one served with values "withheld" (stale, a quiet feed) is withheld with the reason, as
    before; an older block without the key is read by its status, fresh only, as ageShown reads one."""
    pct = {"value": 2.5, "unit": "%"}
    out = _run_rule({
        "fresh": _move_deck("fresh"),
        "delayed": _move_deck("delayed", reason="source time is 70.0 s old (limit 65 s, clock bound 0.050 s): the feed is advancing but behind"),
        "unverified": _move_deck("unverified", reason="source age 64.99 s is within the clock bound (0.050 s) of its 65 s limit"),
        "stale": _move_deck("stale", values="withheld", reason="no progress for 61.0 s (max age 60.0 s)"),
        "quiet": _move_deck("unverified", values="withheld", reason="quiet market: no trade for 31.0 s"),
        "off": _move_deck("delayed", enabled=False),
        "old_fresh": _move_deck("fresh", values=None),
        "old_delayed": _move_deck("delayed", values=None),
        "no_freshness": {"BTC": {"move": _move_deck("fresh")["BTC"]["move"]}},
        "no_move": {"BTC": {"trades_freshness": {"field": "trades", "status": "fresh", "values": "shown"}}},
    })
    f = out["fresh"]
    assert f["v"] == [pct] and f["na"] == [] and f["late"] == [] and f["text"].endswith("BTC 5 min <V> of 2%")
    for name, reason_head in (("delayed", "trades delayed: source time is 70.0 s old"), ("unverified", "trades unverified: source age 64.99 s")):
        o = out[name]
        assert o["v"] == [pct] and o["na"] == [], name
        assert [l["word"] for l in o["late"]] == [name] and o["late"][0]["title"].startswith(reason_head), (name, o["late"])
        assert o["text"].endswith("BTC 5 min <V> of 2% " + name), o["text"]
    for name, word in (("stale", "stale"), ("quiet", "unverified"), ("old_delayed", "delayed")):
        o = out[name]
        assert o["v"] == [] and o["late"] == [] and len(o["na"]) == 1 and o["na"][0].startswith("trades " + word + ": "), (name, o)
        assert o["text"].endswith("BTC 5 min <NA>"), o["text"]
    assert out["off"]["v"] == [] and out["off"]["na"] == [] and out["off"]["late"] == [] and out["off"]["text"].endswith("BTC 5 min off")
    assert out["old_fresh"]["v"] == [pct] and out["old_fresh"]["late"] == [] and out["old_fresh"]["na"] == []
    assert out["no_freshness"]["na"] == ["trades freshness not in snapshot"] and out["no_freshness"]["v"] == []
    assert out["no_move"] is None


def test_the_banner_row_formats_only():
    banners = _component("Banners")
    assert 'className: cx("hd-banner", "hd-banner-move", newest.direction === "down" ? "hd-banner-bad" : "hd-banner-ok")' in banners
    assert '" (received " + num(late / 1000, 0) + " s late)"' in banners and "late > 5000" in banners
    assert '"sound locked: click the page to enable"' in banners and 'onClick: props.onDismissMoves }, "dismiss")' in banners
    assert "askEventQuestion(a, props.resp)" in banners
    q = _component("askEventQuestion")
    assert '", explain this " + a.market + " event at " + hms(a.at_ms) + " UTC: "' in q and "Use the hyperliquid commentary skill." in q
    assert re.search(r"\.hd-banner-ok \{([^}]*)\}", CSS).group(1).strip() == "border-color: var(--hd-ok);"
    for sel in (".hd-banner-move {", ".hd-banner-move-item {", ".hd-banner-dismiss {", ".hd-bell {", ".hd-sound-hint {",
                ".hd-evtype-move {", ".hd-ev-rule-move {"):
        assert sel in CSS, sel


def test_the_reducer_runs_outside_the_pinned_blocks_and_the_audio_lifecycle_lives_in_app_inner():
    inner = _component("AppInner")
    assert APP.count("moveAlertPlayback(playback.current") == 1
    assert APP.index("moveAlertPlayback(playback.current") > APP.index("    }, [poll]);")
    tick_start = APP.index("    // The snapshot on screen keeps aging:")
    tick = APP[tick_start:APP.index("    }, []);", tick_start)]
    assert "moveAlertPlayback" not in tick and "setMoves" not in tick
    poll = APP[APP.index("    const poll = useCallback(function (force) {"):APP.index("    }, []);", APP.index("    const poll = useCallback"))]
    assert "moveAlertPlayback" not in poll and "setMoves" not in poll and "playSound" not in poll
    for lit in ("audio.current.ctx.close()", "URL.revokeObjectURL(", "asOfMs: resp.built_at_ms", '"(!) "', "document.title",
                "mode: soundRef.current", "if (r.sound) setSoundLocked(!playSound(r.sound));", "if (ids !== bannerIds.current)",
                'window.matchMedia("(prefers-reduced-motion: reduce)")', 'document.addEventListener("click", unlock);',
                'document.addEventListener("keydown", unlock);', "const [soundMode, setSoundMode] = useState(keptSound);",
                "keepSound(mode);", "primeClip(); loadBuiltin();", 'if (mode === "custom") loadClip();',
                'if (soundRef.current === "custom") loadClip();',
                # the bundled clip: asked for on a gesture or a pick, only while the snapshot says it is served
                "builtinOkRef.current = builtinOk;", "if (!builtinOkRef.current) return;", "if (!a.builtinUrl) loadBuiltin();",
                'if (builtinOk && soundRef.current !== "off" && audio.current.ctx && !audio.current.builtinUrl) loadBuiltin();',
                "loadInto(true);", "loadInto(false);", '["url", "builtinUrl"]', '["clip", "builtinClip"]',
                "builtinClip: null, builtinUrl: null, builtinLoading: false",
                # the title flash stops on focus or on coming back on screen, and never starts in a focused window
                'window.addEventListener("focus", seen);', 'document.addEventListener("visibilitychange", visible);',
                'window.removeEventListener("focus", seen);', 'document.removeEventListener("visibilitychange", visible);',
                "fixTitle(Date.now() < flashUntil.current && !focused());",
                # no request for the clip while the snapshot says the file isn't served; SOUND OFF clears the locked note;
                # dismiss covers every kept alert, not the three on screen
                "customOkRef.current = customOk;", "if (!customOkRef.current) return;", 'if (mode === "off") setSoundLocked(false);',
                'soundLocked: soundLocked && soundMode !== "off"', "((s && s.recent) || []).map("):
        assert lit in inner, lit
    # the play order is the pure block's (playAlertSound), with the synthesized chime handed in as the last fallback
    assert "return playAlertSound(a, kind, playChime);" in inner and inner.count("playChime(") == 0
    assert "the custom clip, the\n    // bundled clip, the synthesized chime" in inner
    assert APP.count("document.title") == inner.count("document.title")
    # the storage helpers sit with the market's, before the tab id, so the tab-id slice stays free of storage
    between = APP[APP.index("function tabId() {"):APP.index("function AppInner() {")]
    assert "localStorage" not in between and "sessionStorage" not in between
    assert APP.index('const HD_SOUND_KEY = "hyperliquid-desk.sound";') < APP.index("function tabId() {")
    chime = _component("playChime")
    for lit in ("660", "520", "0.16", "0.12", "0.008", '"sine"', "if (!ctx) return;"):
        assert lit in chime, lit
    # the comment above playChime says it is the fallback (the _component slice starts at the function itself)
    above = APP[APP.rindex("\n\n", 0, APP.index("  function playChime(ctx) {")):APP.index("  function playChime(ctx) {")]
    assert "The synthesized fallback for the alert sound" in above and "see playAlertSound" in above
    assert "no audio file is bundled" not in APP and "synthesized when it plays" not in APP


def _run_play(cases: dict) -> dict:
    """The pure playAlertSound block under node, with stand-in media elements: each clip is 'none' (no element, no url),
    'nourl' (an element whose clip hasn't loaded), 'ok' (plays), 'reject' (the browser refuses: play() rejects) or
    'throw' (play() throws). The log records every play and every chime, in order, once the promises have settled."""
    fn = re.search(r"// <pure:playAlertSound>.*?\n(.*?)  // </pure:playAlertSound>", APP, re.S).group(1)
    assert "function playAlertSound(a, kind, chime)" in fn and "function playClip(el, fallback)" in fn
    script = (fn + "\nconst cases = " + json.dumps(cases) + ";\n"
              "function el(name, log, how) {\n"
              "  if (how === 'none') return null;\n"
              "  return { currentTime: 7, play: function () {\n"
              "    log.push('play ' + name);\n"
              "    if (how === 'throw') throw new Error('x');\n"
              "    return how === 'reject' ? Promise.reject(new Error('refused')) : Promise.resolve();\n"
              "  } };\n"
              "}\n"
              "function url(name, how) { return how === 'ok' || how === 'reject' || how === 'throw' ? 'blob:' + name : null; }\n"
              "async function run(c) {\n"
              "  const log = [];\n"
              "  const a = { ctx: c.ctx ? { id: 'ctx' } : null, clip: el('custom', log, c.custom), url: url('custom', c.custom),\n"
              "    builtinClip: el('builtin', log, c.builtin), builtinUrl: url('builtin', c.builtin), loading: false, builtinLoading: false };\n"
              "  const r = playAlertSound(a, c.kind, function (ctx) { log.push('chime ' + (ctx && ctx.id)); });\n"
              "  await new Promise(function (res) { setTimeout(res, 0); });\n"
              "  return { r: r, log: log, times: [a.clip ? a.clip.currentTime : null, a.builtinClip ? a.builtinClip.currentTime : null] };\n"
              "}\n"
              "(async function () { const out = {}; for (const name in cases) out[name] = await run(cases[name]); process.stdout.write(JSON.stringify(out)); })();\n")
    r = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, timeout=30, check=True)
    return json.loads(r.stdout)


@needs_node
def test_play_alert_sound_prefers_the_loaded_clip_and_falls_back_to_the_chime():
    def c(kind, builtin, custom, ctx=True):
        return {"kind": kind, "builtin": builtin, "custom": custom, "ctx": ctx}
    out = _run_play({
        # mode chime: the bundled clip when loaded; the synthesized chime when it isn't, or when the browser refuses it
        "chime_loaded": c("chime", "ok", "ok"),
        "chime_refused": c("chime", "reject", "ok"),
        "chime_throws": c("chime", "throw", "ok"),
        "chime_not_loaded": c("chime", "nourl", "ok"),
        "chime_no_element": c("chime", "none", "none"),
        # mode custom: the custom file first, then the bundled clip, then the chime
        "custom_loaded": c("custom", "ok", "ok"),
        "custom_refused": c("custom", "ok", "reject"),
        "custom_throws": c("custom", "ok", "throw"),
        "custom_and_builtin_refused": c("custom", "reject", "reject"),
        "custom_not_loaded": c("custom", "ok", "nourl"),
        "custom_nothing_loaded": c("custom", "nourl", "nourl"),
        "custom_no_elements": c("custom", "none", "none"),
        # no audio context: no gesture yet, nothing plays, false (the locked note stays)
        "no_ctx": c("chime", "ok", "ok", ctx=False),
        "no_ctx_custom": c("custom", "ok", "ok", ctx=False),
    })
    assert out["chime_loaded"]["log"] == ["play builtin"] and out["chime_loaded"]["r"] is True
    assert out["chime_refused"]["log"] == ["play builtin", "chime ctx"]
    assert out["chime_throws"]["log"] == ["play builtin", "chime ctx"]
    assert out["chime_not_loaded"]["log"] == ["chime ctx"]
    assert out["chime_no_element"]["log"] == ["chime ctx"]
    assert out["custom_loaded"]["log"] == ["play custom"]
    assert out["custom_refused"]["log"] == ["play custom", "play builtin"]
    assert out["custom_throws"]["log"] == ["play custom", "play builtin"]
    assert out["custom_and_builtin_refused"]["log"] == ["play custom", "play builtin", "chime ctx"]
    assert out["custom_not_loaded"]["log"] == ["play builtin"]
    assert out["custom_nothing_loaded"]["log"] == ["chime ctx"]
    assert out["custom_no_elements"]["log"] == ["chime ctx"]
    assert out["no_ctx"] == {"r": False, "log": [], "times": [7, 7]} and out["no_ctx_custom"]["log"] == []
    # every play starts the clip over; a clip that didn't play keeps its position
    assert out["chime_loaded"]["times"] == [7, 0] and out["custom_loaded"]["times"] == [0, 7] and out["custom_refused"]["times"] == [0, 0]
    for name, res in out.items():
        assert res["r"] is (name not in ("no_ctx", "no_ctx_custom")), name


def _run_bell(cases: dict) -> dict:
    """The BellControl component under node with stand-ins for the tab's element factory, hooks and cx: h builds a plain
    tree, useState hands back the initial value (its one boolean state, open, is forced true for a case that wants the
    menu), useRef a holder, useEffect nothing. Each case is the component's props; the result lists the bell button's
    label text, aria-label, title and state, whether the locked hint shows, and the menu's items (name, description,
    role, checked, disabled, title) and play buttons (label, title, text, disabled)."""
    bell = _component("BellControl")
    script = ("function h(type, props) { const kids = Array.prototype.slice.call(arguments, 2); "
              "return { type: typeof type === 'function' ? type.name : type, props: props || {}, children: kids }; }\n"
              "let OPEN = false;\n"
              "function useState(v) { return [v === false ? OPEN : v, function () {}]; }\n"
              "function useRef(v) { return { current: v }; }\nfunction useEffect() {}\n"
              "function cx() { return Array.prototype.slice.call(arguments).filter(Boolean).join(' '); }\n"
              + bell + "\n"
              "function text(n) { if (n === null || n === undefined || n === false) return ''; if (Array.isArray(n)) return n.map(text).join(''); "
              "if (typeof n !== 'object') return String(n); return n.children.map(text).join(''); }\n"
              "function find(n, cls, out) { if (n === null || n === undefined || n === false) return out; "
              "if (Array.isArray(n)) { n.forEach(function (x) { find(x, cls, out); }); return out; } if (typeof n !== 'object') return out; "
              "if ((n.props.className || '').split(' ').indexOf(cls) >= 0) out.push(n); n.children.forEach(function (x) { find(x, cls, out); }); return out; }\n"
              "const cases = " + json.dumps(cases) + ";\nconst out = {};\n"
              "for (const k in cases) {\n"
              "  OPEN = !!cases[k].open;\n"
              "  const r = BellControl(cases[k].props);\n"
              "  const bell = find(r, 'hd-bell', [])[0];\n"
              "  const items = find(r, 'hd-bell-item', []).map(function (b) { return { name: text(find(b, 'hd-bell-name', [])[0]), desc: text(find(b, 'hd-bell-desc', [])[0]),\n"
              "    role: b.props.role, checked: b.props['aria-checked'], disabled: !!b.props.disabled, title: b.props.title }; });\n"
              "  const plays = find(r, 'hd-bell-play', []).map(function (b) { return { label: b.props['aria-label'], title: b.props.title, text: text(b), disabled: !!b.props.disabled }; });\n"
              "  const menu = find(r, 'hd-bell-menu', [])[0];\n"
              "  out[k] = { label: text(find(bell, 'hd-bell-label', [])[0]), aria: bell.props['aria-label'], title: bell.props.title, expanded: bell.props['aria-expanded'],\n"
              "    haspopup: bell.props['aria-haspopup'], off: (bell.props.className || '').indexOf('hd-bell-off') >= 0, hint: find(r, 'hd-sound-hint', []).map(text),\n"
              "    menu: menu ? menu.props.role : null, items: items, plays: plays };\n"
              "}\n"
              "process.stdout.write(JSON.stringify(out));\n")
    r = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, timeout=30, check=True)
    return json.loads(r.stdout)


def _bell_props(mode, **kw):
    p = {"mode": mode, "customOk": True, "customReason": None, "clipState": None, "builtinOk": True, "builtinReason": None, "builtinState": "ready",
         "unlocked": True, "onPick": None, "onPreview": None}
    p.update(kw)
    return p


@needs_node
def test_bell_label_reads_the_choice_and_the_menu_lists_the_three():
    """The bell's label for each mode, the custom-unavailable case (the file not served, or its load failed), the locked
    hint, the title's rule and state detail, and the menu: closed by default, three radio items with the clip states in
    their titles and a preview beside each sound when open, the custom item and its preview disabled while the file
    isn't served."""
    out = _run_bell({
        "off": {"props": _bell_props("off")},
        "off_locked": {"props": _bell_props("off", unlocked=False)},
        "chime": {"props": _bell_props("chime")},
        "chime_locked": {"props": _bell_props("chime", unlocked=False, builtinState=None)},
        "custom_ready": {"props": _bell_props("custom", clipState="ready")},
        "custom_loading": {"props": _bell_props("custom", clipState="loading")},
        "custom_not_served": {"props": _bell_props("custom", customOk=False, customReason="no alert_sound_file set")},
        "custom_failed": {"props": _bell_props("custom", clipState="failed")},
        "menu_chime": {"props": _bell_props("chime"), "open": True},
        "menu_custom_not_served": {"props": _bell_props("custom", customOk=False, customReason="no alert_sound_file set", builtinState="loading"), "open": True},
    })
    labels = {k: v["label"] for k, v in out.items()}
    assert labels["off"] == labels["off_locked"] == "Alerts: off" and out["off"]["off"] is True and out["off_locked"]["hint"] == []   # off waits for no click
    assert labels["chime"] == labels["chime_locked"] == "Alerts: chime" and out["chime"]["off"] is False
    assert out["chime"]["hint"] == [] and out["chime_locked"]["hint"] == ["click the page to enable"]
    assert labels["custom_ready"] == labels["custom_loading"] == "Alerts: custom file"
    assert labels["custom_not_served"] == labels["custom_failed"] == "Alerts: custom (unavailable)"
    for k, v in out.items():
        assert v["aria"] == v["label"] and v["haspopup"] == "menu", k
        assert v["title"].startswith("Sound for new move alerts; the choice is kept in this browser. "), k
        assert "Only an alert the snapshot itself says is under a minute old sounds, once." in v["title"], k
    assert "Off: no sound; the banner and the title flash still show." in out["off"]["title"]
    assert "Click the page to enable sound. built-in clip: not loaded yet (loads on your first click)." in out["chime_locked"]["title"]
    assert "built-in clip: ready; if the browser refuses to play it, a synthesized chime plays instead." in out["chime"]["title"]
    assert "Click the page" not in out["chime"]["title"]
    assert "custom sound: ready; if the browser refuses to play it, the built-in clip plays instead." in out["custom_ready"]["title"]
    assert "custom sound: loading." in out["custom_loading"]["title"]
    assert "no custom sound: no alert_sound_file set; the built-in clip plays instead." in out["custom_not_served"]["title"]
    assert "custom sound failed to load; the built-in clip plays instead." in out["custom_failed"]["title"]
    # the menu: closed by default (no items on the page), three radio items and two previews when open
    for k in ("off", "chime", "custom_ready", "custom_not_served"):
        assert out[k]["menu"] is None and out[k]["items"] == [] and out[k]["plays"] == [] and out[k]["expanded"] == "false", k
    m = out["menu_chime"]
    assert m["menu"] == "menu" and m["expanded"] == "true"
    assert [(i["name"], i["role"], i["checked"], i["disabled"]) for i in m["items"]] == [
        ("Off", "menuitemradio", "false", False), ("Chime", "menuitemradio", "true", False), ("Custom file", "menuitemradio", "false", False)]
    assert [i["desc"] for i in m["items"]] == ["no sound; the banner and the title flash still show", "the built-in throwback two-note uh-oh clip",
                                                "the file named in alert_sound_file: not loaded yet"]
    assert m["items"][0]["title"] == "no sound; the banner and the title flash still show"
    assert m["items"][1]["title"] == "the built-in throwback two-note uh-oh clip; built-in clip: ready; if the browser refuses to play it, a synthesized chime plays instead"
    assert m["items"][2]["title"] == "the file named in alert_sound_file; custom sound: not loaded yet (loads on your first click)"
    assert [(p["label"], p["title"], p["text"], p["disabled"]) for p in m["plays"]] == [("preview Chime", "preview", "play", False),
                                                                                         ("preview Custom file", "preview", "play", False)]
    n = out["menu_custom_not_served"]
    assert [(i["checked"], i["disabled"]) for i in n["items"]] == [("false", False), ("false", False), ("true", True)]
    assert n["items"][2]["desc"] == "the file named in alert_sound_file: no alert_sound_file set"
    assert n["items"][2]["title"] == "the file named in alert_sound_file; no custom sound: no alert_sound_file set; the built-in clip plays instead"
    assert n["items"][1]["title"].endswith("; built-in clip: loading")
    assert [p["disabled"] for p in n["plays"]] == [False, True]
