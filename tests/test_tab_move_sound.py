"""The tab's side of the move alert (schema alerts.move): the pure moveAlertPlayback block run under node on two clocks
that never meet (the snapshot's own built_at_ms decides what is news; the browser's Date.now() only times the title
flash), and structural checks on the tab source, its bundle and its stylesheet (as tests/test_review_20261111_cards.py
does for the fold toggle): the Sound control once inside the header, the storage key, the one authenticated GET of the
alert-sound route, the reducer effect outside the pinned blocks, the audio lifecycle inside AppInner, and deck[n].move
read by MoveRuleLine alone."""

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


def test_sound_control_once_in_the_header_and_its_wording():
    assert APP.count("h(SoundControl, {") == 1 and "h(SoundControl, {" in _component("Header")
    ctl = _component("SoundControl")
    for word in ("click", "background", '"SOUND OFF"', '"CHIME"', '"CUSTOM"', "a visible but unfocused window counts",
                 "Only an alert the snapshot itself says is under a minute old sounds, once.",
                 "stops as soon as this window is focused"):
        assert word in ctl, word
    assert "click the page to enable" in APP
    for state in ("custom sound: not loaded yet (loads on your first click)", "custom sound: loading",
                  "custom sound: ready; if the browser refuses to play it, the chime plays instead",
                  "custom sound failed to load; the chime plays instead", "; the chime plays instead"):
        assert state in ctl, state
    assert 'const HD_SOUND_KEY = "hyperliquid-desk.sound";' in APP
    assert 'const SOUND_MODES = ["off", "chime", "custom"];' in APP
    assert "hyperliquid-desk.tab" not in APP
    assert "loadedMs" not in APP


def test_the_one_authenticated_get_of_the_alert_sound_route_and_the_build_guard_hygiene():
    assert APP.count('SDK.authedFetch(API + "/alert-sound")') == 1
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


def test_move_rule_line_is_the_only_reader_of_the_move_block_and_checks_trades_first():
    rule = _component("MoveRuleLine")
    all_refs, rule_refs = re.findall(r"\.move\b", APP), re.findall(r"\.move\b", rule)
    assert len(all_refs) == len(rule_refs) > 0
    assert rule.index('g(tf, "status") === "fresh"') < rule.index("w.move_pct")
    assert 'tf.field + " " + tf.status + ": " + tf.reason' in rule
    assert '"off"' in rule and '" of " + w.threshold_pct + "%"' in rule
    assert '" (cooldown up " + dur(cu * 1000) + ")"' in rule and '" (cooldown down " + dur(cd * 1000) + ")"' in rule
    assert "the alert reports the move when it fired; this line is the current move" in rule
    assert "if (!have.length) return null;" in rule


def test_the_banner_row_formats_only():
    banners = _component("Banners")
    assert 'className: cx("hd-banner", "hd-banner-move", newest.direction === "down" ? "hd-banner-bad" : "hd-banner-ok")' in banners
    assert '" (received " + num(late / 1000, 0) + " s late)"' in banners and "late > 5000" in banners
    assert '"sound locked: click the page to enable"' in banners and 'onClick: props.onDismissMoves }, "dismiss")' in banners
    assert "askEventQuestion(a, props.resp)" in banners
    q = _component("askEventQuestion")
    assert '", explain this " + a.market + " event at " + hms(a.at_ms) + " UTC: "' in q and "Use the hyperliquid commentary skill." in q
    assert re.search(r"\.hd-banner-ok \{([^}]*)\}", CSS).group(1).strip() == "border-color: var(--hd-ok);"
    for sel in (".hd-banner-move {", ".hd-banner-move-item {", ".hd-banner-dismiss {", ".hd-sound .hd-btn-xs {", ".hd-sound-hint {",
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
                "keepSound(mode);", "primeClip(); loadClip();",
                # the title flash stops on focus or on coming back on screen, and never starts in a focused window
                'window.addEventListener("focus", seen);', 'document.addEventListener("visibilitychange", visible);',
                'window.removeEventListener("focus", seen);', 'document.removeEventListener("visibilitychange", visible);',
                "fixTitle(Date.now() < flashUntil.current && !focused());",
                # no request for the clip while the snapshot says the file isn't served; SOUND OFF clears the locked note;
                # dismiss covers every kept alert, not the three on screen
                "customOkRef.current = customOk;", "if (!customOkRef.current) return;", 'if (mode === "off") setSoundLocked(false);',
                'soundLocked: soundLocked && soundMode !== "off"', "((s && s.recent) || []).map("):
        assert lit in inner, lit
    # the custom clip counts as played only with an audio context (a page that has had its gesture)
    assert inner.index("if (!ctx) return false;") < inner.index('if (kind === "custom" && a.clip && a.url) {')
    assert APP.count("document.title") == inner.count("document.title")
    # the storage helpers sit with the market's, before the tab id, so the tab-id slice stays free of storage
    between = APP[APP.index("function tabId() {"):APP.index("function AppInner() {")]
    assert "localStorage" not in between and "sessionStorage" not in between
    assert APP.index('const HD_SOUND_KEY = "hyperliquid-desk.sound";') < APP.index("function tabId() {")
    chime = _component("playChime")
    for lit in ("660", "520", "0.16", "0.12", "0.008", '"sine"', "if (!ctx) return;"):
        assert lit in chime, lit
