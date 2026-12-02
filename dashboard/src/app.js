/*
 * hyperliquid-desk: the Hermes dashboard tab (readable source, ES2019, no JSX, no build step
 * beyond concatenation; see scripts/build_dashboard.py).
 *
 * The tab computes nothing. Once a second it reads GET /api/plugins/hyperliquid-desk/snapshot
 * and formats what that snapshot says: thousands separators, $ with K/M/B, bps, %, UTC times.
 * Every metric is defined once in schema/metrics.v1.json; the data contract is docs/SNAPSHOT.md.
 *
 * Rules this file keeps:
 * - a null value shows as "unavailable" with the snapshot's reason, never as 0;
 * - every panel shows where its numbers come from (provenance) and how fresh they are;
 * - public book levels are aggregated: a level is never shown as an individual order and its
 *   count is labelled "API count";
 * - without a node feed, one banner at the top says what node mode adds and how to turn it on; the
 *   node panels carry a data-node-hook attribute (Handoff 1c);
 * - no order code: the only actions are the collector's start, stop and restart (POST), and the
 *   tab never starts the collector by itself;
 * - only the documented plugin SDK: SDK.React, SDK.hooks, SDK.fetchJSON, SDK.buildWsUrl (the Ask Hermes
 *   card's JSON-RPC socket, /api/ws: session.create and prompt.submit), SDK.authedFetch (one binary GET of this
 *   plugin's own alert-sound route: its bundled alert clip with builtin=1, or the file named in the alert_sound_file
 *   setting), SDK.api.getModelOptions and SDK.api.getModelInfo (its model pick), and
 *   window.__HERMES_PLUGINS__.register / registerSlot (the Chat
 *   page's chat:top strip); the profile name the host writes on this bundle's script element is read once at
 *   load, to keep that pick per profile. Nothing is loaded from the network except this plugin's own API routes
 *   and the dashboard's own socket.
 */
(function () {
  "use strict";

  const SDK = window.__HERMES_PLUGIN_SDK__;
  const REGISTRY = window.__HERMES_PLUGINS__;
  if (!SDK || !REGISTRY) {
    console.warn("[hyperliquid-desk] window.__HERMES_PLUGIN_SDK__ is missing; the tab was not registered");
    return;
  }

  const React = SDK.React;
  const h = React.createElement;
  const Fragment = React.Fragment;
  const useState = SDK.hooks.useState;
  const useEffect = SDK.hooks.useEffect;
  const useRef = SDK.hooks.useRef;
  const useCallback = SDK.hooks.useCallback;

  // Defined by the TradingView Lightweight Charts standalone build that dist/index.js carries
  // above this file. Captured once so a later script can't swap it under the tab.
  const LWC = window.LightweightCharts;

  const PLUGIN = "hyperliquid-desk";
  const API = "/api/plugins/" + PLUGIN;
  // The management profile this bundle was loaded for: the host names it on the bundle's script element (the
  // attribute its own registry reads), so what this browser keeps for one profile's page never reaches another's.
  // Empty when the host named none.
  const HD_PROFILE = (function () {
    try { const s = document.currentScript; return (s && s.getAttribute("data-hermes-profile")) || ""; } catch (e) { return ""; }
  })();
  const POLL_MS = 1000;
  const LATEST_MAX_S = 30;  // the screen's allowance (Kevin, Nov 10): a snapshot older than this on screen is no longer current
  const WALLET_WINDOWS = ["1m", "5m", "15m"];
  const MINUS = "\u2212";
  const ELLIPSIS = "\u2026";
  const ATTRIBUTION = "Charts by TradingView Lightweight Charts\u2122 \u00b7 Copyright (\u0441) 2025 TradingView, Inc. \u00b7 ";
  const TV_URL = "https://www.tradingview.com/";

  // Colours used inside the chart canvas (CSS can't reach it). They match dist/style.css.
  const C = {
    bid: "#18E589", ask: "#FF454D", text: "#A6A6A6", grid: "#2A2A2A", border: "#2A2A2A",
    pane: "#121212", mark: "#FFFFFF", oracle: "#B39DFF", gap: "#F2C14E", dim: "#6B6B6B"
  };
  const MONO = "'JetBrains Mono', ui-monospace, 'SF Mono', 'Cascadia Mono', Menlo, Consolas, 'DejaVu Sans Mono', monospace";

  // Regime badge colours (Flow Deck). Anything not listed (QUIET, THIN, SPARSE, BALANCED,
  // or a state added later) is dim.
  const REGIME_TONE = {
    "ABSORBING": "cyan",
    "VACUUM-UP": "yellow", "VACUUM-DOWN": "yellow",
    "PULLED-OFFERS": "green", "TRENDING-UP": "green",
    "PULLED-BIDS": "red", "TRENDING-DOWN": "red"
  };
  // meaning.key_number names one of the card's numbers; this maps the name to its field.
  const KEY_NUMBER_FIELD = {
    "IMPACT": "impact", "PRESSURE": "pressure", "NET FLOW": "net_flow_usd",
    "MOVE": "move_bps", "VOLUME": "volume_usd"
  };
  // delayed: shown in the normal tone with a label, like late node data (release 1.1.0); stale stays amber.
  const STATUS_TONE = {
    fresh: "ok", stale: "warn", delayed: "late", unverified: "info", warming_up: "info",
    disconnected: "bad", stopped: "bad", missing: "dim", expired: "warn"
  };

  // ------------------------------------------------------------------ small helpers

  function g(obj) {
    let o = obj;
    for (let i = 1; i < arguments.length; i++) {
      if (o === null || o === undefined) return undefined;
      o = o[arguments[i]];
    }
    return o;
  }
  function isNum(v) { return typeof v === "number" && isFinite(v); }
  function cx() {
    const out = [];
    for (let i = 0; i < arguments.length; i++) if (arguments[i]) out.push(arguments[i]);
    return out.join(" ");
  }
  function errText(e) {
    if (!e) return "unknown error";
    return e.message || String(e);
  }
  function noop() { /* a settled promise that needs no handling */ }

  // ------------------------------------------------------------------ formatting only

  function num(v, maxFrac, minFrac) {
    if (!isNum(v)) return "?";                       // a missing field prints as "?", never breaks the tab
    return v.toLocaleString("en-US", { maximumFractionDigits: maxFrac, minimumFractionDigits: minFrac || 0 });
  }
  function signOf(v, plus) { return v < 0 ? MINUS : (plus && v > 0 ? "+" : ""); }
  function usd(v, plus) {
    const a = Math.abs(v);
    let body;
    if (a >= 1e9) body = num(a / 1e9, 2, 2) + "B";
    else if (a >= 1e6) body = num(a / 1e6, 2, 2) + "M";
    else if (a >= 1e3) body = num(a / 1e3, 1, 1) + "K";
    else body = num(a, 2, 2);
    return signOf(v, plus) + "$" + body;
  }
  function usdSigned(v) { return usd(v, true); }
  function usdFull(v) { return signOf(v) + "$" + num(Math.abs(v), 2, 2); }
  function px(v) { return signOf(v) + num(Math.abs(v), 8); }
  function sz(v) { return num(v, 8); }
  // Prices in one list share the decimals the list's own prices use (formatting only).
  function decimalsOf(values) {
    let d = 0;
    values.forEach(function (v) {
      if (!isNum(v)) return;
      const t = String(v);
      const i = t.indexOf(".");
      if (i >= 0 && t.indexOf("e") < 0) d = Math.max(d, t.length - i - 1);
    });
    return Math.min(d, 8);
  }
  function pxWith(d) { return function (v) { return signOf(v) + num(Math.abs(v), d, d); }; }
  function bps(v) { return signOf(v) + num(Math.abs(v), 2, 2) + " bps"; }
  function bpsSigned(v) { return signOf(v, true) + num(Math.abs(v), 2, 2) + " bps"; }
  function pct(v, digits) {
    const d = digits === undefined ? 1 : digits;
    return num(v, d, d) + "%";
  }
  function pctSigned6(v) { return signOf(v, true) + num(Math.abs(v), 6) + "%"; }
  function intf(v) { return num(v, 0); }
  function ratioSigned(v) { return signOf(v, true) + num(Math.abs(v), 3, 3); }
  function secs(v) { return Math.abs(v) < 10 ? num(v, 1, 1) + " s" : num(v, 0) + " s"; }
  function heldS(v) { return num(v, 0) + "s"; }

  function toMs(t) {
    if (isNum(t)) return t;
    if (typeof t === "string" && t) {
      const ms = Date.parse(t);
      return isNaN(ms) ? null : ms;
    }
    return null;
  }
  function isoOf(t) {
    const ms = toMs(t);
    return ms === null ? null : new Date(ms).toISOString();
  }
  // UTC clock times. Callers pass a time the snapshot gave; a missing time says so.
  function hms(t) { const s = isoOf(t); return s ? s.slice(11, 19) : "(no time)"; }
  function hmsms(t) { const s = isoOf(t); return s ? s.slice(11, 23) : "(no time)"; }
  function dateTime(t) { const s = isoOf(t); return s ? s.slice(0, 10) + " " + s.slice(11, 23) + " UTC" : "(no time)"; }
  function localClock(ms) { return new Date(ms).toLocaleTimeString("en-GB", { hour12: false }); }
  function shortAddr(a) {
    return typeof a === "string" && a.length > 12 ? a.slice(0, 6) + ELLIPSIS + a.slice(-4) : String(a);
  }
  // Hyperliquid info answers carry numbers as strings; format them when they parse.
  function infoNum(x, fmt) {
    if (x === null || x === undefined || x === "") return "not in the answer";
    const n = typeof x === "number" ? x : Number(x);
    return isFinite(n) ? fmt(n) : String(x);
  }

  // "N of M" (Kevin, batch 5, option a): what a capped list shows and, where the snapshot carries it, the total.
  // total may be a metric ({value, reason}) or a number; without one the label says only what is shown.
  function listCount(word, shown, noun, total, where) {
    const m = total !== null && typeof total === "object" ? valueOf(total) : total;
    return isNum(m) ? word + " " + intf(shown) + " of " + intf(m) + " " + noun + (where ? " " + where : "")
      : word + " " + intf(shown) + " " + noun;
  }

  // ------------------------------------------------------------------ value + status primitives

  function valueOf(m) { return m && m.value !== null && m.value !== undefined ? m.value : null; }
  function reasonOf(m) {
    if (m === null || m === undefined) return "not in this snapshot";
    return m.reason || "no value in this snapshot and no reason given";
  }

  // "unavailable" plus the reason. compact puts the reason in the tooltip only, for places where
  // the same reason is already written once nearby. A block whose snapshot is expected says "loading" (the plugin's
  // flag, release 1.1.0) in the info tone, not "unavailable"; when the plugin's reason already names the family with
  // that word ("book loading: no snapshot yet") the reason stands alone.
  function Unavailable(props) {
    const reason = String(props.reason);
    if (reason.indexOf("needs node mode") === 0) {
      const rest = reason.slice("needs node mode".length).replace(/^[:\s]+/, "");
      return h("span", { className: cx("hd-node-inline", props.block && "hd-na-block"), title: reason },
        "needs node mode",
        props.compact || !rest ? null : h("span", { className: "hd-na-why" }, ": " + rest));
    }
    // A value that only needs time ("window incomplete: needs 90 s after the segment start ...") is warming up,
    // not unavailable: the first 90 s after a start say so in one word (the owner, Nov 10), the reason in the tooltip.
    const loading = props.loading === true;
    const own = loading && /^[a-z ]+ loading: /.test(reason);
    const word = loading ? "loading" : reason.indexOf("window incomplete") === 0 ? "warming up" : "unavailable";
    return h("span", { className: cx("hd-na", loading && "hd-na-loading", props.block && "hd-na-block"), title: reason },
      own ? reason : word,
      own || props.compact ? null : h("span", { className: "hd-na-why" }, ": " + reason));
  }

  // A field missing from a row the snapshot did send (should not happen; said, not blanked).
  function missing() { return h(Unavailable, { reason: "not in this snapshot", compact: true }); }

  function V(props) {
    const v = valueOf(props.m);
    if (v === null) {
      return h(Unavailable, { reason: reasonOf(props.m), compact: props.compact, block: props.block });
    }
    return h("span", { className: cx("hd-num", props.className), title: props.title },
      props.fmt ? props.fmt(v) : String(v));
  }

  function toneOfStatus(s) { return STATUS_TONE[s] || "dim"; }

  function freshTitle(f) {
    return [f.field, "status: " + f.status,
      f.progress_signal ? "progress signal: " + f.progress_signal : null,
      f.source_time ? "source time: " + f.source_time : null,
      isNum(f.progress_age_s) ? "progress age: " + f.progress_age_s + " s" : null,
      isNum(f.max_age_s) ? "max age: " + f.max_age_s + " s" : null,
      // the clock bound that widened the source-age test and where it came from (the kernel, the setting, or the
      // macOS assumption), so an assumed bound is never silent
      f.clock_bound_basis ? "clock bound: " + (isNum(f.clock_bound_s) ? f.clock_bound_s + " s" : "unknown") + " \u00b7 " + f.clock_bound_basis : null,
      f.reason ? "reason: " + f.reason : null].filter(Boolean).join("\n");
  }

  function Fresh(props) {
    const f = props.f;
    if (!f) {
      return h("span", { className: "hd-chip hd-tone-dim" }, (props.label || "field") + ": freshness not in snapshot");
    }
    // Within the screen's 30 s allowance a fresh status keeps its judgement from the build; once its advanced age has
    // passed its own limit the chip says "as built" rather than fresh, so the screen never contradicts its limit.
    const asBuilt = f.status === "fresh" && isNum(f.progress_age_s) && isNum(f.max_age_s) && f.progress_age_s > f.max_age_s;
    const parts = [asBuilt ? "as built" : String(f.status).replace("_", " ")];
    if (isNum(f.progress_age_s)) {
      parts.push(secs(f.progress_age_s) + (isNum(f.max_age_s) ? " / max " + secs(f.max_age_s) : ""));
    }
    return h("span", { className: "hd-chip hd-tone-" + toneOfStatus(f.status), title: (asBuilt ? "fresh when the snapshot was built; the screen re-judges a held snapshot only after 30 s on it. " : "") + freshTitle(f) },
      h("span", { className: "hd-dot", "aria-hidden": "true" }),
      (props.label || f.field) + " \u00b7 " + parts.join(" \u00b7 "));
  }

  function StatusDot(props) {
    const f = props.f;
    if (!f) return null;
    return h("span", {
      className: "hd-sdot hd-tone-" + toneOfStatus(f.status),
      title: freshTitle(f), role: "img", "aria-label": f.field + " " + f.status
    });
  }

  // The reasons of non-fresh fields, written out (not only on hover).
  function FreshNotes(props) {
    const list = (props.fields || []).filter(function (f) { return f && f.status !== "fresh"; });
    if (!list.length) return null;
    return h("div", { className: "hd-fresh-notes" }, list.map(function (f) {
      return h("div", { key: f.field, className: "hd-tone-text-" + toneOfStatus(f.status) },
        h("b", null, f.field + " " + String(f.status).replace("_", " ") + ": "), f.reason || "no reason given");
    }));
  }

  function Badge(props) {
    return h("span", { className: "hd-badge hd-badge-" + props.kind, title: props.title }, props.children);
  }

  function ModeBadge(props) {
    const mode = props.mode || "UNKNOWN";
    return h(Badge, { kind: "mode-" + String(mode).toLowerCase(), title: props.title || ("mode: " + mode) }, mode);
  }

  // Panel provenance: the snapshot mode (unless LIVE) and the public source the panel reads.
  function Prov(props) {
    return h(Fragment, null,
      props.mode && props.mode !== "LIVE" ? h(ModeBadge, { mode: props.mode, title: props.source }) : null,
      h(Badge, { kind: "api", title: (props.what ? props.what + " \u00b7 " : "") + (props.source || "") }, "PUBLIC API"));
  }

  // The explanation behind a "why" toggle: the tab's own prose about a panel, closed by default. Values, reasons,
  // ages, freshness badges and provenance labels are never behind it.
  function Why(props) {
    if (!props.children) return null;
    return h("details", { className: cx("hd-why", props.className) },
      h("summary", null, props.label || "why"),
      h("div", { className: "hd-why-body" }, props.children));
  }

  // A bug in one panel's code shows as a line in that panel; the rest of the tab, and the plugin's data, are unaffected.
  class PanelBoundary extends React.Component {
    constructor(props) { super(props); this.state = { err: null }; }
    static getDerivedStateFromError(err) { return { err: err }; }
    componentDidCatch(err) { try { (window.__hdErrs = window.__hdErrs || []).push(String((err && err.message) || err)); } catch (e) { /* nothing to do */ } }
    render() {
      if (this.state.err) {
        const msg = String((this.state.err && this.state.err.message) || this.state.err);
        if (this.props.root) {
          // The whole tab (Nov 10): a render error outside any panel shows this card instead of a blank page.
          return h("div", { className: "hd-root" }, h("div", { className: "hd-card hd-pad hd-panel-error", role: "alert" },
            "The tab hit an error in its code (" + msg + "). Reload the page; the plugin keeps collecting and its data is unaffected."));
        }
        return h("div", { className: "hd-pad hd-panel-error", role: "alert" },
          "This panel hit an error in the tab's code (" + msg + "). It stays hidden until the page is reloaded; the other panels and the plugin's data are unaffected.");
      }
      return this.props.children || null;
    }
  }

  // A card's fold (Kevin, Nov 11): one toggle for every card that folds, a bordered chip reading COLLAPSE or EXPAND
  // at the right of the card head beside the provenance badges, rendered by the card frame so every card places it
  // the same way. The card decides what its folded state shows; the choice is kept per card in this browser's local
  // storage (useFold).
  function FoldButton(props) {
    const open = props.open === true;
    return h("button", {
      type: "button", className: "hd-fold-btn", onClick: props.onToggle, "aria-expanded": open,
      title: open ? "fold this card to its first line" : "show the whole card"
    }, open ? "COLLAPSE" : "EXPAND");
  }

  function Panel(props) {
    const folds = typeof props.onToggle === "function";
    return h("section", {
      className: cx("hd-card", props.className, folds && (props.open === true ? "hd-open" : "hd-folded")),
      "aria-label": props.label || props.title,
      "data-panel": props.id,
      "data-node-hook": props.nodeHook
    },
    h("div", { className: "hd-card-head" },
      h("div", { className: "hd-card-titles" },
        h("h2", null, props.title),
        props.why ? h(Why, null, props.why) : null,
        props.sub ? h("p", null, props.sub) : null),
      props.badges || folds ? h("div", { className: "hd-badges" },
        folds ? h(FoldButton, { open: props.open, onToggle: props.onToggle }) : null,
        props.badges || null) : null),
    props.status ? h("div", { className: "hd-card-status" }, props.status) : null,
    h("div", { className: cx("hd-card-body", props.flush && "hd-flush") }, h(PanelBoundary, { id: props.id }, props.children)));
  }

  // A reading-order label between groups of panels (book, flow, wallets).
  function SectionHead(props) {
    return h("div", { className: "hd-section", role: "heading", "aria-level": 2 }, props.title,
      props.note ? h("span", { className: "hd-section-note" }, props.note) : null);
  }

  // "Ask Hermes": copies a ready question that names the snapshot on screen, then opens the dashboard's Chat page,
  // so the user only pastes and presses Enter. The tab sends nothing to the agent itself.
  function askQuestion(kind, market, snapshotId, regime) {
    const base = "Using snapshot " + snapshotId + ", ";
    if (kind === "card") {
      return base + "explain the Flow Deck card for " + market + (regime ? " (regime " + regime + ")" : "") +
        " with hl_alerts: what its window numbers show, and what is unavailable and why. Use the hyperliquid commentary skill.";
    }
    // Question B (Kevin, Nov 9): the current read and what the data says for and against a long and a short, as
    // conditions on the numbers; the skill answers in a fixed order and never with a direction.
    return base + "what is " + market + " doing, and what does the data say for and against a long and a short right now, " +
      "with the risks and what is unavailable? Use the hyperliquid commentary skill.";
  }
  // The ready question for one event of the Alerts list (the shape the Flow notes' ask buttons use). Formatting only.
  function askEventQuestion(a, resp) {
    return "Using snapshot " + (resp ? resp.snapshot_id : "?") + ", explain this " + a.market + " event at " + hms(a.at_ms) + " UTC: " +
      a.text + ". Use the hyperliquid commentary skill.";
  }
  function chatPath() {
    const p = window.location.pathname || "/";
    const i = p.indexOf("/" + PLUGIN);
    return (i > 0 ? p.slice(0, i) : "") + "/chat";
  }
  function openChat() {
    const target = chatPath();
    try {
      // The dashboard is a single page routed on the URL: push the Chat path and tell the router. If that didn't
      // move the page, load the Chat page.
      window.history.pushState({}, "", target);
      window.dispatchEvent(new PopStateEvent("popstate", { state: {} }));
      setTimeout(function () { if (window.location.pathname !== target) window.location.assign(target); }, 500);
    } catch (e) {
      window.location.assign(target);
    }
  }
  function AskButton(props) {
    const [msg, setMsg] = useState(null);
    const [shown, setShown] = useState(false);
    const q = props.question;
    function go() {
      if (props.inPage !== false && askInPage(q)) {
        setMsg("asked in the page");
        setTimeout(function () { setMsg(null); }, 2500);
        return;
      }
      const nav = props.open !== false;
      function after(ok) {
        setMsg(ok ? (nav ? "copied \u00b7 opening chat" : "copied") : "copy failed: select the question below");
        setShown(!ok);
        setTimeout(function () { setMsg(null); }, 3000);
        if (ok && nav) setTimeout(openChat, 350);
      }
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(q).then(function () { after(true); }, function () { after(false); });
      } else {
        after(false);
      }
    }
    return h("span", { className: "hd-askbox" },
      h("button", {
        type: "button", className: cx("hd-btn", props.small ? "hd-btn-xs" : "hd-btn-primary"), onClick: go, disabled: !q,
        title: q ? "Copies this question and opens the Chat page:\n" + q : "no snapshot to ask about"
      }, props.label || "Ask Hermes"),
      msg ? h("span", { className: "hd-ask-msg" }, msg) : null,
      shown ? h("span", { className: "hd-ask-q" }, q) : null);
  }

  function CopyButton(props) {
    const [msg, setMsg] = useState(null);
    function done(ok) {
      setMsg(ok ? "copied" : "copy failed: select the text");
      setTimeout(function () { setMsg(null); }, 1600);
    }
    function copy() {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(props.text).then(function () { done(true); }, function () { done(false); });
      } else {
        done(false);
      }
    }
    return h("button", { type: "button", className: "hd-btn hd-btn-xs", onClick: copy, title: "Copy " + props.what },
      msg || "copy");
  }

  function Addr(props) {
    const a = props.address;
    if (typeof a !== "string" || !a) return h("span", { className: "hd-na" }, "address not in snapshot");
    const label = props.full ? a : shortAddr(a);
    if (props.onOpen) {
      return h("button", {
        type: "button", className: "hd-addr hd-addr-btn", title: a + " (open this wallet)",
        onClick: function () { props.onOpen(a); }
      }, label);
    }
    return h("span", { className: "hd-addr", title: a }, label);
  }

  // The public data feed's state, in the words of a connection (Kevin, Nov 10): the plugin's collector states
  // connected, connecting, starting, disconnected, stopped and replay shown as CONNECTED, CONNECTING,
  // DISCONNECTED, STOPPED and REPLAY; no state at all (the engine unreachable) reads DISCONNECTED.
  const FEED_WORDS = { connected: "CONNECTED", connecting: "CONNECTING", starting: "CONNECTING",
    disconnected: "DISCONNECTED", stopped: "STOPPED", replay: "REPLAY" };
  function feedWord(state) { return FEED_WORDS[state] || "DISCONNECTED"; }

  // ------------------------------------------------------------------ banners

  function Banners(props) {
    const out = [];
    const resp = props.resp;
    const noSnap = props.noSnap;
    const col = noSnap ? g(noSnap, "runtime", "collector") : (g(props.gap, "runtime", "collector") || g(resp, "collector"));
    const state = col && col.state;
    if (noSnap) {
      out.push(h("div", { key: "nosnap", className: "hd-banner hd-banner-bad", role: "alert" },
        h("b", null, "No snapshot. "),
        noSnap.error || "the snapshot route answered without data",
        resp ? " Showing the last snapshot received (" + resp.snapshot_id + ", built " + dateTime(resp.built_at) + "); its values are frozen." : ""));
    }
    if (state && state !== "connected") {
      const bad = state === "stopped" || state === "disconnected";
      const bits = [];
      if (col.since) bits.push("since " + hms(col.since) + " UTC");
      if (isNum(col.reconnects)) bits.push("reconnects " + intf(col.reconnects));
      if (col.last_error) bits.push("last error: " + col.last_error);
      if (isNum(col.next_retry_s) && state === "disconnected") bits.push("next retry " + col.next_retry_s + " s after that");
      out.push(h("div", { key: "col", className: cx("hd-banner", bad ? "hd-banner-bad" : "hd-banner-warn"), role: "status" },
        h("b", null, "Data feed " + feedWord(state) + ". "),
        state === "stopped"
          ? "Nothing is being collected. Use Start (or /hl start in chat); the tab never starts it by itself. "
          : (state === "disconnected" ? "No connection to Hyperliquid; values turn unavailable as their freshness runs out. " : "Not connected yet. "),
        bits.join(" \u00b7 ")));
    }
    // A failed poll while a snapshot is on screen is said in the delay bar's fixed note (nothing moves); only with
    // no snapshot at all does it get a banner.
    if (props.pollErr && !resp) {
      out.push(h("div", { key: "poll", className: "hd-banner hd-banner-warn", role: "status" },
        h("b", null, "Last poll failed"), " at " + localClock(props.pollErr.at) + " (local): " + props.pollErr.message + ". ",
        "No snapshot received yet."));
    }
    // New move alerts (schema alerts/move), newest first, at most three, each with the move when it fired and an ask
    // button; dismiss hides them until the next new one. Which alerts are shown is moveAlertPlayback's decision
    // (AppInner's reducer effect); this is formatting only.
    if (props.moves && props.moves.length) {
      const newest = props.moves[0];
      out.push(h("div", { key: "move:" + newest.id, className: cx("hd-banner", "hd-banner-move", newest.direction === "down" ? "hd-banner-bad" : "hd-banner-ok"), role: "alert" },
        h("b", null, "Move alert. "),
        props.moves.map(function (a) {
          const late = g(a, "basis", "receipt_delay_ms");
          return h("span", { key: a.id, className: "hd-banner-move-item", title: (a.text || "") + " (the move when it fired; the Alerts card shows the current move)" },
            a.market + " " + a.direction + " " + (isNum(a.move_pct) ? pct(Math.abs(a.move_pct), 2) : "?") + " in " + (a.window === "1h" ? "1 h" : "5 min") +
            " (threshold " + (isNum(a.threshold_pct) ? a.threshold_pct + "%" : "?") + ") " + hms(a.at_ms) + " UTC" +
            (isNum(late) && late > 5000 ? " (received " + num(late / 1000, 0) + " s late)" : ""),
            h(AskButton, { small: true, label: "ask", open: true, question: askEventQuestion(a, props.resp) }));
        }),
        props.soundLocked ? h("span", { className: "hd-dim" }, "sound locked: click the page to enable") : null,
        h("button", { type: "button", className: "hd-btn hd-btn-xs hd-btn-quiet hd-banner-dismiss", onClick: props.onDismissMoves }, "dismiss")));
    }
    if (props.hidden) {
      out.push(h("div", { key: "hidden", className: "hd-banner hd-banner-info" }, "Polling paused while this tab is hidden."));
    }
    return out.length ? h("div", { className: "hd-banners" }, out) : null;
  }

  // ------------------------------------------------------------------ header

  function firstReason(list) {
    for (let i = 0; i < list.length; i++) if (valueOf(list[i]) === null) return reasonOf(list[i]);
    return null;
  }

  function Stat(props) {
    // One line (Kevin, Nov 10, the chart card's head): label and value side by side, the sub text in the tooltip.
    if (props.inline) {
      const subText = typeof props.sub === "string" ? props.sub : "";
      return h("div", { className: cx("hd-stat hd-stat-inline", props.slot && "hd-slot-" + props.slot), title: subText || undefined },
        h("span", { className: "hd-stat-label" }, props.label, " ", props.f ? h(StatusDot, { f: props.f }) : null),
        h("span", { className: "hd-stat-value" }, props.value));
    }
    return h("div", { className: "hd-stat" },
      h("div", { className: "hd-stat-label" }, props.label, " ", props.f ? h(StatusDot, { f: props.f }) : null),
      h("div", { className: "hd-stat-value" }, props.value),
      h("div", { className: "hd-stat-sub", title: typeof props.sub === "string" ? props.sub : undefined }, props.sub));
  }

  // A context value served marked unverified (activeAssetCtx carries no source timestamp): the mark and the
  // receipt age go under it; the reason is on hover. Never shown as fresh.
  // The context values' sub line carries no receipt age (Kevin, Nov 10: noise to a user); an unverified status
  // stays on the label's dot and in the card's reasons when a value is withheld.
  // A price at a fixed number of decimals, so a value a tick more or less never changes the text's width (Kevin,
  // Nov 10): none at 1,000 and above, two from 100, three from 1, five below.
  function pxFixed(v) {
    if (!isNum(v)) return "?";
    const a = Math.abs(v);
    const d = a >= 1000 ? 0 : (a >= 100 ? 2 : (a >= 1 ? 3 : 5));
    return v.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
  }

  function HeaderStats(props) {
    const m = props.m;
    const ctx = g(m, "context") || {};
    const fr = g(m, "freshness") || {};
    const unitsNote = ctx.units_note || "";
    // When every context value is withheld for the same reason (today: activeAssetCtx carries no source timestamp),
    // the reason is written once under the four labels instead of four times (Kevin, Nov 9).
    const fields = [ctx.mark, ctx.oracle, ctx.funding_pct_per_hour, ctx.open_interest_usd, ctx.day_notional_volume];
    const reasons = fields.map(function (f) { return valueOf(f) === null ? reasonOf(f) : null; });
    const shared = reasons[0] && reasons.every(function (x) { return x === reasons[0]; }) ? reasons[0] : null;
    const inline = !!props.inline;
    return h("div", { className: cx("hd-stats", inline && "hd-stats-inline") },
      h(Stat, {
        inline: inline, slot: "mark", label: "Mark / oracle", f: fr.ctx,
        value: h(Fragment, null, h(V, { m: ctx.mark, fmt: inline ? pxFixed : px, compact: true }), " / ", h(V, { m: ctx.oracle, fmt: inline ? pxFixed : px, compact: true })),
        sub: shared ? null : firstReason([ctx.mark, ctx.oracle]) || (valueOf(ctx.prev_day_px) !== null ? "prev day px " + px(ctx.prev_day_px.value) : "prev day px: " + reasonOf(ctx.prev_day_px))
      }),
      h(Stat, {
        inline: inline, slot: "funding", label: "Funding, 1h", f: fr.ctx,
        value: h(V, { m: ctx.funding_pct_per_hour, fmt: pctSigned6, compact: true, title: unitsNote }),
        sub: shared ? null : firstReason([ctx.funding_pct_per_hour]) || ("per 1 hour \u00b7 fraction " + (valueOf(ctx.funding) !== null ? String(ctx.funding.value) : "unavailable"))
      }),
      h(Stat, {
        inline: inline, slot: "oi", label: "Open interest", f: fr.ctx,
        value: h(V, { m: ctx.open_interest_usd, fmt: usd, compact: true, title: unitsNote }),
        sub: shared ? null : firstReason([ctx.open_interest_usd]) || (valueOf(ctx.open_interest) !== null ? sz(ctx.open_interest.value) + " " + (ctx.open_interest.unit || "") : "coin: " + reasonOf(ctx.open_interest))
      }),
      h(Stat, {
        inline: inline, slot: "vol", label: "Day volume", f: fr.ctx,
        value: h(V, { m: ctx.day_notional_volume, fmt: usd, compact: true, title: unitsNote }),
        sub: shared ? null : firstReason([ctx.day_notional_volume]) || "notional, Hyperliquid's day window"
      }),
      shared ? h("div", { className: "hd-stat-shared", title: shared }, "all four unavailable for one reason: " + shared) : null);
  }

  function CollectorBox(props) {
    const c = props.collector || {};
    const state = c.state || "disconnected";          // no state known: nothing is flowing to the tab
    const tone = state === "connected" ? "ok" : (state === "stopped" || state === "disconnected" ? "bad" : "warn");
    // This page has stopped receiving snapshots (aged opens "no new snapshot for"): the line is dated as of the snapshot
    // on screen in its hover, with what the lag means (agedWhy), its dot takes the late tone and the mode badge is left
    // out, since neither the state nor the mode is current.
    const lagged = typeof props.aged === "string" && props.aged.indexOf("no new snapshot for ") === 0;
    // One control for the state (the owner, Nov 10): Start while stopped; small Stop and Restart links once it runs.
    const running = state === "connected" || state === "connecting" || state === "warming_up";
    const actions = running ? [["stop", "Stop"], ["restart", "Restart"]] : [["start", "Start"]];
    const a = props.action;
    let result = null;
    if (a) {
      const body = a.body || {};
      const act = g(body, "result", "action");
      const ok = a.error ? false : (act ? act.ok : body.ok);
      const text = a.error || (act ? act.message : (body.error || "no message"));
      // Inline, on the collector's own line (the owner, Nov 10): a second line pushed the Start button off centre.
      result = h("span", { className: cx("hd-collector-res", ok ? "hd-tone-text-ok" : "hd-tone-text-bad"),
        title: a.action + ": " + text + (act && act.at ? " (" + hms(act.at) + " UTC)" : "") },
        " \u00b7 " + a.action + ": " + text);
    }
    return h("div", { className: "hd-collector", "aria-label": "Data feed" },
      h("div", { className: "hd-collector-line", title: lagged ? "as of the snapshot on screen; " + props.aged + (props.agedWhy ? "; " + props.agedWhy : "") : undefined },
        props.mode && !lagged ? h(ModeBadge, { mode: props.mode, title: props.modeTitle }) : null,
        h("span", { className: "hd-sdot hd-tone-" + (lagged ? "late" : tone), "aria-hidden": "true" }),
        "Data feed ", h("b", null, feedWord(state)),
        isNum(c.conn) ? " \u00b7 conn #" + c.conn : null,
        isNum(c.reconnects) ? " \u00b7 reconnects " + intf(c.reconnects) : null,
        c.note ? " \u00b7 " + c.note : null,
        result),
      c.last_error ? h("div", { className: "hd-collector-err", title: c.last_error }, "last error: " + c.last_error) : null,
      state === "disconnected" && isNum(c.next_retry_s)
        ? h("div", { className: "hd-dim" }, "next retry " + c.next_retry_s + " s after " + hms(c.since) + " UTC") : null,
      h("div", { className: "hd-btn-row", role: "group", "aria-label": "Data feed control" },
        actions.map(function (x) {
          return h("button", {
            key: x[0], type: "button", className: cx("hd-btn", running ? "hd-btn-xs hd-btn-quiet" : "hd-btn-primary"), disabled: !!props.busy,
            onClick: function () { props.onControl(x[0]); }
          }, props.busy === x[0] ? x[1] + ELLIPSIS : x[1]);
        })));
  }

  // The synthesized fallback for the alert sound, the one that plays when no clip can (the bundled clip not loaded yet,
  // refused by the route or by the browser; a custom clip likewise, see playAlertSound): a two-note chime, 660 Hz then
  // 520 Hz, 120 ms each, 40 ms apart, two sine oscillators through one gain with an 8 ms attack and a 60 ms release at
  // a peak of 0.12 (about 280 ms in all). A no-op without an audio context; the caller resumes a suspended context
  // first (AppInner's playSound).
  function playChime(ctx) {
    if (!ctx) return;
    try {
      const t0 = ctx.currentTime;
      const gain = ctx.createGain();
      gain.gain.setValueAtTime(0, t0);
      gain.connect(ctx.destination);
      [[660, t0], [520, t0 + 0.16]].forEach(function (tone) {
        const osc = ctx.createOscillator();
        osc.type = "sine";
        osc.frequency.setValueAtTime(tone[0], tone[1]);
        osc.connect(gain);
        gain.gain.setValueAtTime(0, tone[1]);
        gain.gain.linearRampToValueAtTime(0.12, tone[1] + 0.008);
        gain.gain.setValueAtTime(0.12, tone[1] + 0.06);
        gain.gain.linearRampToValueAtTime(0, tone[1] + 0.12);
        osc.start(tone[1]);
        osc.stop(tone[1] + 0.12);
      });
    } catch (e) { /* the audio context refused; nothing plays */ }
  }

  // One alert sound, in this fallback order: mode custom plays the custom clip when it is loaded, else the bundled
  // clip, else the synthesized chime; mode chime plays the bundled clip, else the chime. A clip the browser refuses
  // (its play() promise rejects, or play() throws) falls through to the next. False when the page has had no gesture
  // yet (no audio context): a media play() outside a gesture is refused as well, its chime fallback silent, so the
  // locked note would wrongly go away; the clips count only with a context for the same reason. Reads the audio record
  // (ctx, clip, url, builtinClip, builtinUrl) and plays; nothing else is read or written.
  // <pure:playAlertSound>
  function playClip(el, fallback) {
    try {
      el.currentTime = 0;
      const p = el.play();
      if (p && p.catch) p.catch(fallback);
      return true;
    } catch (e) { return false; }
  }
  function playAlertSound(a, kind, chime) {
    const ctx = a.ctx;
    if (!ctx) return false;
    function builtin() {
      if (a.builtinClip && a.builtinUrl && playClip(a.builtinClip, function () { chime(ctx); })) return;
      chime(ctx);
    }
    if (kind === "custom" && a.clip && a.url && playClip(a.clip, builtin)) return true;
    builtin();
    return true;
  }
  // </pure:playAlertSound>

  // The header's bell (the owner, Dec 2): the alert-sound choice as one small control at the top row's far right, its
  // label reading the current choice (off, the built-in clip, or the file named in alert_sound_file), and under it a
  // menu of the three with a preview beside each sound. The choice is this browser's (keptSound). Browsers let a page
  // play sound only after a user gesture: the click that opens the menu is that gesture, and a pick or a preview plays
  // inside its own click. The hint beside the bell says when the page has yet to be clicked; the menu items' titles say
  // their clip's state and what plays instead. The document listeners (Escape, a click outside) live only while the
  // menu is open, added on open and removed on close like the tab's gesture listener.
  function BellControl(props) {
    const RULE = "Sound for new move alerts; the choice is kept in this browser.";
    const NOTES = "Browsers let a page play sound only after you click on it or press a key, so picking a sound also plays a short preview. " +
      "The (!) title prefix of a new alert stops as soon as this window is focused. " +
      "A tab in the background does not poll, so it sounds and flashes only while it is on screen (a visible but unfocused window counts); " +
      "alerts raised meanwhile appear in the banner when it comes back, without a sound. Only an alert the snapshot itself says is under a minute old sounds, once.";
    const ITEMS = [["off", "Off", "no sound; the banner and the title flash still show"],
      ["chime", "Chime", "the built-in throwback two-note uh-oh clip"],
      ["custom", "Custom file", "the file named in alert_sound_file"]];
    const mode = props.mode;
    const locked = mode !== "off" && !props.unlocked;
    const builtinTitle = !props.builtinOk ? "built-in clip unavailable: " + (props.builtinReason || "no reason given") + "; a synthesized chime plays instead"
      : (props.builtinState === "loading" ? "built-in clip: loading"
        : (props.builtinState === "ready" ? "built-in clip: ready; if the browser refuses to play it, a synthesized chime plays instead"
          : (props.builtinState === "failed" ? "built-in clip failed to load; a synthesized chime plays instead"
            : "built-in clip: not loaded yet (loads on your first click)")));
    const customTitle = !props.customOk ? "no custom sound: " + (props.customReason || "no reason given") + "; the built-in clip plays instead"
      : (props.clipState === "loading" ? "custom sound: loading"
        : (props.clipState === "ready" ? "custom sound: ready; if the browser refuses to play it, the built-in clip plays instead"
          : (props.clipState === "failed" ? "custom sound failed to load; the built-in clip plays instead"
            : "custom sound: not loaded yet (loads on your first click)")));
    // the custom item's one-line state: the reason while the file isn't served, else the load's state
    const customState = !props.customOk ? (props.customReason || "not served")
      : (props.clipState === "loading" ? "loading" : (props.clipState === "ready" ? "ready" : (props.clipState === "failed" ? "failed to load" : "not loaded yet")));
    // the file isn't served, or its load failed: the built-in clip plays instead, and the label says so
    const customDown = !props.customOk || props.clipState === "failed";
    const label = mode === "custom" ? (customDown ? "Alerts: custom (unavailable)" : "Alerts: custom file") : (mode === "chime" ? "Alerts: chime" : "Alerts: off");
    const detail = mode === "off" ? "Off: " + ITEMS[0][2] + "." : (mode === "chime" ? builtinTitle + "." : customTitle + ".");
    const title = RULE + " " + (locked ? "Click the page to enable sound. " : "") + detail + " " + NOTES;
    const [open, setOpen] = useState(false);
    const boxRef = useRef(null);
    const bellRef = useRef(null);
    function items() { return boxRef.current ? Array.prototype.slice.call(boxRef.current.querySelectorAll('[role="menuitemradio"]')).filter(function (el) { return !el.disabled; }) : []; }
    function close(refocus) {
      setOpen(false);
      if (refocus && bellRef.current) bellRef.current.focus();
    }
    useEffect(function () {
      if (!open) return undefined;
      function onKey(e) { if (e.key === "Escape") { e.preventDefault(); close(true); } }
      function onDown(e) { if (boxRef.current && !boxRef.current.contains(e.target)) setOpen(false); }
      document.addEventListener("keydown", onKey);
      document.addEventListener("mousedown", onDown);
      const list = items();
      const checked = list.filter(function (el) { return el.getAttribute("aria-checked") === "true"; })[0] || list[0];
      if (checked) checked.focus();
      return function () {
        document.removeEventListener("keydown", onKey);
        document.removeEventListener("mousedown", onDown);
      };
    }, [open]);
    // Up/Down (and Home/End) move between the items; Enter or Space on an item is its click, which picks
    function onMenuKey(e) {
      if (e.key !== "ArrowDown" && e.key !== "ArrowUp" && e.key !== "Home" && e.key !== "End") return;
      const list = items();
      if (!list.length) return;
      e.preventDefault();
      let i = list.indexOf(document.activeElement);
      if (e.key === "Home") i = 0;
      else if (e.key === "End") i = list.length - 1;
      else if (e.key === "ArrowDown") i = i < 0 ? 0 : (i + 1) % list.length;
      else i = i <= 0 ? list.length - 1 : i - 1;
      list[i].focus();
    }
    function onBellKey(e) { if (e.key === "ArrowDown" && !open) { e.preventDefault(); setOpen(true); } }
    // focus leaving the control (Tab) closes the menu; a click outside is the document listener's
    function onBlur(e) { if (open && e.relatedTarget && boxRef.current && !boxRef.current.contains(e.relatedTarget)) setOpen(false); }
    return h("div", { className: "hd-bellbox", ref: boxRef, onBlur: onBlur },
      locked ? h("span", { className: "hd-dim hd-small hd-sound-hint" }, "click the page to enable") : null,
      h("button", { type: "button", className: cx("hd-bell", mode === "off" && "hd-bell-off"), ref: bellRef, title: title, "aria-label": label,
        "aria-haspopup": "menu", "aria-expanded": open ? "true" : "false", onClick: function () { setOpen(!open); }, onKeyDown: onBellKey },
        h("svg", { width: 14, height: 14, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", className: "hd-bell-icon", "aria-hidden": "true" },
          h("path", { d: "M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9" }),
          h("path", { d: "M13.73 21a2 2 0 0 1-3.46 0" }),
          mode === "off" ? h("path", { d: "M4 4l16 16" }) : null),
        h("span", { className: "hd-bell-label" }, label)),
      open ? h("div", { className: "hd-bell-menu", role: "menu", "aria-label": "Alert sound", onKeyDown: onMenuKey },
        ITEMS.map(function (x) {
          const checked = mode === x[0];
          const isCustom = x[0] === "custom";
          const stateTitle = isCustom ? customTitle : (x[0] === "chime" ? builtinTitle : null);
          return h("div", { key: x[0], className: "hd-bell-row", role: "none" },
            h("button", { type: "button", role: "menuitemradio", "aria-checked": checked ? "true" : "false", className: "hd-bell-item",
              disabled: isCustom && !props.customOk, title: x[2] + (stateTitle ? "; " + stateTitle : ""),
              onClick: function () { props.onPick(x[0]); close(true); } },
              h("span", { className: "hd-bell-name" }, x[1]),
              h("span", { className: "hd-bell-desc" }, isCustom ? x[2] + ": " + customState : x[2])),
            x[0] === "off" ? null : h("button", { type: "button", className: "hd-bell-play", title: "preview", role: "menuitem", "aria-label": "preview " + x[1],
              disabled: isCustom && !props.customOk, onClick: function () { props.onPreview(x[0]); } }, "play"));
        })) : null);
  }

  function Header(props) {
    const r = props.resp;
    const m = g(r, "market");
    const markets = (r && r.markets) || [];
    const prov = g(m, "provenance") || {};
    const collector = props.noSnap ? g(props.noSnap, "runtime", "collector") : (g(props.gap, "runtime", "collector") || g(r, "collector"));
    const shown = m ? m.market : null;
    return h("header", { className: "hd-card hd-header" },
      // the top row: the title, the Desk/Node switch, the market tabs and, at the far right, the bell (the owner, Dec 2)
      h("div", { className: "hd-header-top" },
        h("div", { className: "hd-brand" },
          h("svg", { width: 24, height: 24, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", className: "hd-logo", "aria-hidden": "true" },
            h("path", { d: "M3 16l5-6 4 3 5-7 4 5" }), h("path", { d: "M3 20h18" })),
          h("div", null,
            h("h1", null, "Hyperliquid Desk"),
            h("div", { className: "hd-brand-sub" }, "Public Hyperliquid data \u00b7 read-only, no orders"))),
        props.onView ? h("nav", { className: "hd-views", "aria-label": "Pages" },
          [["desk", "Desk"], ["node", "Node"]].map(function (v) {
            const on = props.view === v[0];
            return h("button", { key: v[0], type: "button", className: cx("hd-view", on && "hd-view-on"), "aria-pressed": on ? "true" : "false",
              onClick: function () { props.onView(v[0]); } }, v[1]);
          })) : null,
        h("nav", { className: "hd-markets", "aria-label": "Markets" },
          markets.length ? markets.map(function (name) {
            const pressed = name === props.selected;
            return h("button", {
              key: name, type: "button", className: cx("hd-market", pressed && "hd-market-on"),
              "aria-pressed": pressed ? "true" : "false", onClick: function () { props.onMarket(name, true); }
            }, name);
          }) : h("span", { className: "hd-dim" }, "no markets in the snapshot")),
        props.onSound ? h(BellControl, { mode: props.soundMode, customOk: props.customOk, customReason: props.customReason,
          clipState: props.clipState, builtinOk: props.builtinOk, builtinReason: props.builtinReason, builtinState: props.builtinState,
          unlocked: props.soundUnlocked, onPick: props.onSound, onPreview: props.onSoundPreview }) : null),
      // the feed row: the data feed's state, its Start or Stop and Restart, and the Ask Hermes button at the right
      h("div", { className: "hd-header-feed" },
        h(CollectorBox, { collector: collector, busy: props.busy, action: props.action, onControl: props.onControl,
          mode: r ? r.mode : null, modeTitle: prov.source, aged: props.aged, agedWhy: props.agedWhy }),
        r && shown ? h(AskButton, { question: askQuestion("market", shown, r.snapshot_id) }) : null),
      m ? null : h("div", { className: "hd-pad hd-dim" }, "waiting for the first snapshot"));
  }

  // ------------------------------------------------------------------ instant read ("At a glance")

  function Tile(props) {
    return h("div", { className: cx("hd-tile", props.wide && "hd-tile-wide") },
      h("div", { className: "hd-tile-label" }, props.label, props.f ? h(StatusDot, { f: props.f }) : null, props.extra || null),
      h("div", { className: cx("hd-tile-value", props.plain && "hd-tile-plain") }, props.value),
      props.sub !== undefined && props.sub !== null
        ? h("div", { className: "hd-tile-sub", title: typeof props.sub === "string" ? props.sub : undefined }, props.sub) : null);
  }

  // The instant read at the top of the tab: mid price, spread, regime, net flow, top wallet, and which values are
  // unavailable and why, straight from the snapshot (no AI, no wait). Each tile keeps the freshness dot of the field
  // it reads; a missing value shows its reason, never 0. The context row under it holds mark, oracle, funding,
  // open interest and day volume.
  function Glance(props) {
    const m = props.m;
    const r = props.resp;
    const top = g(m, "book", "top") || {};
    const fr = g(m, "freshness") || {};
    const fl = g(m, "flow") || {};
    const fv = fl.values || {};
    const fw = fl.window || {};
    const d = g(r, "deck", m.market) || {};
    const card = d.card || {};
    const n = card.numbers || {};
    const conf = card.confirmed_regime;
    const live = card.live_classification;
    const pending = card.pending;
    const lc = card.last_confirmed;
    const tw = n.top_wallet;
    const net = valueOf(fv.net);
    const cardWhy = live ? null : reasonOf(card.regime);
    // The confirmed (latched) regime, and this tick's classification only when it differs from it.
    const sameNow = !!(conf && live && conf.state === live.state);
    // One badge in the value row (the latched regime, or NOT CONFIRMED); this tick's own classification is in the
    // sub line ("now ..."), so the row never wraps and the card keeps one height (Kevin, Nov 10: no jumping boxes).
    const regimeValue = live
      ? (conf ? h(RegimeBadge, { regime: conf.state, title: "confirmed: the latched regime (needs 2 consecutive ticks)" + (sameNow ? "" : "; this tick classifies as " + live.state) })
          : h("span", { className: "hd-regime hd-regime-none", title: reasonOf(card.regime) }, "NOT CONFIRMED"))
      : h(Unavailable, { reason: cardWhy, compact: true });     // the reason in the tooltip: the row keeps its height
    const regimeSub = live
      ? [conf ? "confirmed since " + (conf.since ? hms(conf.since) + "Z" : "?") + (isNum(conf.held_s) ? " (held " + heldS(conf.held_s) + ")" : "")
          : reasonOf(card.regime),
        "now " + (sameNow ? "the same" : live.state) + ", tick " + hms(live.tick) + "Z" + (live.sparse ? " (sparse)" : ""),
        pending ? "pending " + pending.state + " " + pending.ticks + " of " + (pending.of || 2) + " ticks" : null].filter(Boolean).join(" \u00b7 ")
      : (lc ? "last confirmed " + lc.regime + " since " + hms(lc.since) + "Z" + (lc.note ? " \u00b7 " + lc.note : "")
        : "90 s window, a tick every " + (card.tick_s || 15) + " s");
    // The card lists no "not fresh" fold (Kevin, Nov 10: not relevant to users): each value carries its own reason,
    // the labels' dots carry the status colour, and a clock-skew warning sits in the header's status line.
    return h("section", { className: "hd-card hd-glance", "aria-label": "At a glance", "data-panel": "glance" },
      h("div", { className: "hd-tiles" },
        h(Tile, {
          label: "Mid price", f: fr.book_fast,
          value: h(V, { m: top.mid, fmt: px, compact: true }),
          sub: h(Fragment, null, "bid ", h(V, { m: top.best_bid, fmt: px, compact: true, className: "hd-bid" }), " \u00b7 ask ",
            h(V, { m: top.best_ask, fmt: px, compact: true, className: "hd-ask" }),
            isNum(top.book_time_ms) ? " \u00b7 " + hmsms(top.book_time_ms) + " UTC" : "")
        }),
        h(Tile, {
          label: "Spread", f: fr.book_fast,
          // One uniform figure (Kevin, Nov 10): the spread in price, then in basis points, in the same type.
          value: h(Fragment, null, h(V, { m: top.spread, fmt: px, compact: true }),
            h("span", { className: "hd-dim" }, "\u00a0\u00b7\u00a0"), h(V, { m: top.spread_bps, fmt: bps, compact: true })),
          sub: "fast l2Book, 5 levels"
        }),
        h(Tile, { label: "Regime", f: d.trades_freshness, value: regimeValue, sub: regimeSub }),
        h(Tile, {
          label: "Net flow", f: fr.trades,
          value: h(V, { m: fv.net, fmt: usdSigned, compact: true, className: net === null ? null : (net >= 0 ? "hd-bid" : "hd-ask") }),
          sub: fw.reason ? h(Unavailable, { reason: fw.reason, compact: true })
            : h(Fragment, null, "buy ", h(V, { m: fv.buy_aggressive_notional, fmt: usd, compact: true }), " \u00b7 sell ",
              h(V, { m: fv.sell_aggressive_notional, fmt: usd, compact: true }),
              isNum(fw.length_s) ? " \u00b7 " + secs(fw.length_s) + " window" : "")
        }),
        h(Tile, {
          label: "Top wallet", f: d.trades_freshness,
          value: tw && tw.value ? h(Fragment, null,
            h("span", null, isNum(tw.share_pct) ? pct(tw.share_pct, 0) : "share unavailable"),
            h("span", { className: "hd-tile-value-sm" }, h(Addr, { address: tw.value, onOpen: props.onOpen })))
            : h(Unavailable, { reason: reasonOf(tw), compact: true }),
          sub: tw && tw.value ? (tw.share_label || "share label not in snapshot") + " \u00b7 net aggr " +
            (isNum(tw.net_aggressive_usd) ? usdSigned(tw.net_aggressive_usd) : "unavailable") : "the card's 90 s window"
        })),
      null);   // the context values (mark/oracle, funding, open interest, day volume) sit in the chart card's head since Nov 10
  }

  // Public mode: one banner says what node mode adds and how to turn it on, in place of a note on every panel.
  const NODE_ADDS = [
    ["Node ladder (L4)", "each price level's order count, its largest and oldest order, and the waiting triggers up to the next level"],
    ["Waiting stops", "stop and take-profit orders resting at each price, which the public feed never shows"],
    ["Wall watch", "the largest single resting orders near the price; public levels are aggregated, so no level can be shown as one order"],
    ["Liquidity heatmap and thinning", "the node's full book, sampled over 15 minutes and banded out to 10% from the price"],
    ["Stop and liquidity map", "waiting triggers per 0.5% band beside the resting depth, walk ratios, the clusters and a census of the waiting set, every figure a lower bound where sizes are unknown"],
    ["Order flow map", "taker flow over eight 15-minute buckets by what each fill did to the taker's position, with account shares and readings"],
    ["Node tape", "the node's fills with liquidation, TWAP, incomplete and conflict flags"],
    ["Activity buckets and wallet splits", "new long, cover, new short and exit from node fills, on the Flow Deck cards, bursts and wallets"],
    ["Alerts", "burst alerts from node fills, ranked against Nov 3 to 7, and liquidation alerts"]
  ];
  function NodeOffBanner(props) {
    const cfg = props.ns ? props.ns.configured : null;
    return h("section", { className: "hd-card hd-nodeoff", role: "status", "aria-label": "Node mode is off", "data-panel": "node-status", "data-node-hook": "node-mode" },
      h("span", { className: "hd-nodeoff-title" }, h(Badge, { kind: "node", title: props.reason }, "NODE"), "Node mode is off"),
      h("span", { className: "hd-nodeoff-text" }, "Public data only. The node panels need the engine's node feed: set ",
        h("code", null, "node_feed"), " to its local socket or a relay wss:// URL, then restart the data feed."),
      h(Why, { label: "what it adds" },
        h("p", null, h("b", null, "Why: "), props.reason),
        h("ul", { className: "hd-nodeoff-list" }, NODE_ADDS.map(function (x) { return h("li", { key: x[0] }, h("b", null, x[0] + ": "), x[1]); })),
        h("p", { className: "hd-dim" }, cfg
          ? "configured: node_feed " + (cfg.node_feed || "not set") + " \u00b7 node_replay_file " +
            (cfg.node_replay_file ? baseName(cfg.node_replay_file) : "not set") + " \u00b7 key " + (cfg.key || "not stated")
          : "configured: not in this snapshot")));
  }

  // ------------------------------------------------------------------ ladder

  // Grouping of the public ladder (schema 1.3.0, book.ladders): the venue's own coarser l2Books at nSigFigs 4, 3
  // and 2 beside the full-precision one, each with its own freshness, withheld whole when it lapses. The option
  // label is the price step read off consecutive levels (display only); the rows are the venue's aggregation and
  // are never re-bucketed here.
  const LADDER_FAM = { "nSigFigs=4": "book_sf4", "nSigFigs=3": "book_sf3", "nSigFigs=2": "book_sf2" };
  function ladderStep(bids, asks) {
    let best = null;
    [bids || [], asks || []].forEach(function (side) {
      for (let i = 1; i < side.length; i++) {
        const d = Math.abs(side[i].px - side[i - 1].px);
        if (isNum(d) && d > 0 && (best === null || d < best)) best = d;
      }
    });
    return best;
  }
  function stepLabel(step) {
    if (!isNum(step)) return "?";
    return step >= 1 ? num(step, 0) : num(step, 8);
  }

  function Ladder(props) {
    const m = props.m;
    const full = g(m, "book", "ladder") || {};
    const ladders = g(m, "book", "ladders") || {};
    const kinds = Object.keys(ladders);
    const [group, setGroup] = useState("full");
    const sel = group !== "full" && ladders[group] ? ladders[group] : null;
    const lad = sel || full;
    const top = g(m, "book", "top") || {};
    const f = sel ? (g(m, "freshness", LADDER_FAM[group]) || sel.freshness) : g(m, "freshness", "book_full");
    const groupSelect = kinds.length ? h("label", { className: "hd-group" }, "group",
      h("select", { value: group, "aria-label": "Price grouping", onChange: function (e) { setGroup(e.target.value); } },
        h("option", { value: "full" }, stepLabel(ladderStep(full.bids, full.asks)) + " (full precision)"),
        kinds.map(function (k) {
          const L = ladders[k] || {};
          const withheld = !(L.bids || []).length && !(L.asks || []).length;
          return h("option", { key: k, value: k }, (withheld ? "unavailable" : stepLabel(ladderStep(L.bids, L.asks))) + " (" + k + ")");
        }))) : null;
    // The ten levels nearest the spread on each side (Kevin, Nov 10): the ladder fits its card without an inner
    // scroll; the grouping dropdown widens the view. The venue's 20 levels per side stay in the snapshot.
    const LADDER_SIDE_ROWS = 9;       // a shorter ladder (Kevin, Nov 10): the card ends with the chart beside it
    const bids = (lad.bids || []).slice(0, LADDER_SIDE_ROWS);
    const asks = (lad.asks || []).slice(0, LADDER_SIDE_ROWS);
    const boxRef = useRef(null);
    const spreadRef = useRef(null);
    const centredFor = useRef(null);

    // Centre the spread once per market, not on every poll, so a user's scroll is kept.
    useEffect(function () {
      if (centredFor.current === m.market + "/" + group) return;
      const box = boxRef.current;
      const row = spreadRef.current;
      if (box && row) {
        box.scrollTop = Math.max(0, row.offsetTop - box.clientHeight / 2);
        centredFor.current = m.market + "/" + group;
      }
    });

    // Display order: highest ask at the top, best bid under the spread (presentation only).
    const rows = [];
    asks.slice().reverse().forEach(function (l, i) { rows.push({ kind: "ask", l: l, key: "a" + i }); });
    rows.push({ kind: "spread", key: "spread" });
    bids.forEach(function (l, i) { rows.push({ kind: "bid", l: l, key: "b" + i }); });
    let maxN = 0;
    bids.concat(asks).forEach(function (l) { if (isNum(l.notional_usd) && l.notional_usd > maxN) maxN = l.notional_usd; });
    const lpx = pxWith(decimalsOf(bids.concat(asks).map(function (l) { return l.px; })));
    const noteText = lad.api_count_note || "API count is Hyperliquid's n for an aggregated level.";

    const body = rows.map(function (r) {
      if (r.kind === "spread") {
        return h("tr", { key: r.key, ref: spreadRef, className: "hd-spread-row" },
          h("td", { colSpan: 4, className: "hd-spread-cell", title: "spread and mid from the fast (5-level) l2Book" },
            "spread ", h(V, { m: top.spread, fmt: px, compact: true }), " (", h(V, { m: top.spread_bps, fmt: bps, compact: true }), ")",
            " \u00b7 mid ", h(V, { m: top.mid, fmt: px, compact: true })));
      }
      const l = r.l;
      const w = maxN > 0 && isNum(l.notional_usd) ? Math.max(1, Math.round(l.notional_usd / maxN * 100)) : 0;
      return h("tr", { key: r.key },
        h("td", { className: cx("hd-r", r.kind === "bid" ? "hd-bid" : "hd-ask") }, isNum(l.px) ? lpx(l.px) : missing()),
        h("td", { className: "hd-r" }, isNum(l.sz) ? sz(l.sz) : missing()),
        h("td", { className: "hd-r hd-barcell", title: isNum(l.notional_usd) ? usdFull(l.notional_usd) : undefined },
          h("span", { className: cx("hd-bar", r.kind === "bid" ? "hd-bar-bid" : "hd-bar-ask"), style: { width: w + "%" }, "aria-hidden": "true" }),
          h("span", { className: "hd-barval" }, isNum(l.notional_usd) ? usd(l.notional_usd) : missing())),
        h("td", { className: "hd-r hd-dim", title: noteText }, isNum(l.api_count) ? intf(l.api_count) : missing()));
    });

    // No WHY fold on the ladder (Kevin, Nov 10).
    return h(Panel, {
      id: "ladder", className: "hd-p-ladder", title: "Price ladder (aggregated levels)", label: "Aggregated price ladder",
      badges: h(Fragment, null, groupSelect,
        h(Prov, { mode: g(m, "provenance", "mode"), source: g(m, "provenance", "source"), what: sel ? "l2Book 20 \u00b7 " + group : "l2Book 20" })),
      status: h(Fragment, null, h(Fresh, { f: f, label: sel ? "l2Book " + group : "l2Book full" }),
        sel ? h("span", { className: "hd-chip hd-tone-info" }, "grouped: step " + stepLabel(ladderStep(lad.bids, lad.asks))) : null,
        isNum(lad.book_time_ms) ? h("span", { className: "hd-dim" }, "book time " + hmsms(lad.book_time_ms) + " UTC") : null),
      flush: true
    },
    lad.reason && !bids.length && !asks.length
      ? h("div", { className: "hd-pad" }, h(Unavailable, { reason: lad.reason, block: true }))
      : h("div", { className: "hd-scroll hd-ladder-scroll", ref: boxRef },
        h("table", { className: "hd-table hd-ladder" },
          h("thead", null, h("tr", null,
            h("th", { scope: "col", className: "hd-r" }, "Price"),
            h("th", { scope: "col", className: "hd-r" }, "Size"),
            h("th", { scope: "col", className: "hd-r" }, "Notional"),
            h("th", { scope: "col", className: "hd-r", title: noteText }, "API count"))),
          h("tbody", null, body))));
  }

  // ------------------------------------------------------------------ price chart (Lightweight Charts)

  // Volume bars: the buy and sell colours at 50 % (the palette's rule), by the candle's close against its open.
  const VOL_UP = "rgba(24, 229, 137, 0.5)";
  const VOL_DOWN = "rgba(255, 69, 77, 0.5)";
  // Candle intervals: "15s" is the snapshot's own candles (the collector's trades, last 15 min); the others come from
  // the plugin's /candles route (schema 1.3.0: the venue's candleSnapshot history plus the websocket's in-progress
  // candle, volume in the coin's units). The tab polls that route only for the selected interval.
  const INTERVALS = [["15s", 15], ["1m", 60], ["5m", 300], ["15m", 900], ["30m", 1800], ["1h", 3600], ["4h", 14400], ["1d", 86400]];
  function intervalSeconds(iv) { for (let i = 0; i < INTERVALS.length; i++) if (INTERVALS[i][0] === iv) return INTERVALS[i][1]; return 60; }
  // The route never touches the venue on the request path (measured by the plugin: about 1 ms), and the websocket
  // updates the in-progress candle about once a second, so short intervals poll every 2 s, long ones every 15 s.
  function intervalPollMs(iv) { const sec = intervalSeconds(iv); return sec <= 300 ? 2000 : (sec <= 3600 ? 5000 : 15000); }
  function coinOf(market) { const t = String(market || ""); const i = t.lastIndexOf(":"); return i >= 0 ? t.slice(i + 1) : t; }

  // Seen beside the taker-flow bars (Kevin's question, Nov 11): a green candle over a red bar is not a bug. The readout's
  // taker-flow cell carries it as its title, and the chart shows it as a legend line while the bars are on.
  const FLOW_LEGEND = "taker flow bars: the bar's colour is taker direction (buys against sells by the aggressor), the candle's colour is price (close against open); two measures that often disagree, and the disagreement is the point";

  // The readout at the chart's top left: the candle under the crosshair, or the latest one when the pointer is away.
  // Every number is the snapshot's own (open, high, low, close, volume_usd, complete); the change is close minus open.
  function ChartReadout(props) {
    const k = props.k;
    if (!k || !isNum(k.close)) return null;
    const up = !isNum(k.open) || k.close >= k.open;
    const cls = "hd-ro-v " + (up ? "hd-ro-up" : "hd-ro-down");
    const chg = isNum(k.open) ? k.close - k.open : null;
    const chgPct = isNum(k.open) && k.open !== 0 ? (k.close - k.open) / k.open * 100 : null;
    function cell(label, v) { return h("span", { className: "hd-ro-cell" }, label + " ", h("b", { className: cls }, isNum(v) ? px(v) : "?")); }
    const tSec = isNum(k._t) ? k._t : k.time;
    const flag = k._route ? (k.state === "in_progress" ? " in progress (unverified)" : "") : (k.complete === false ? " partial" : "");
    const vol = k._route
      ? (isNum(k.volume_base) ? num(k.volume_base, 4) + " " + (props.unit || "") : "unavailable")
      : (isNum(k.volume_usd) ? usd(k.volume_usd) : (isNum(k.volume_base) ? num(k.volume_base, 4) + " " + (props.unit || "") : "unavailable"));
    return h("div", { className: "hd-chart-readout", "aria-label": "Candle readout" },
      h("span", { className: "hd-ro-t" }, hms(tSec * 1000) + " UTC" + (props.hovering ? "" : " (latest)") + flag),
      cell("O", k.open), cell("H", k.high), cell("L", k.low), cell("C", k.close),
      chg !== null ? h("span", { className: cls }, signOf(chg, true) + num(Math.abs(chg), 8) +
        (chgPct !== null ? " (" + signOf(chgPct, true) + num(Math.abs(chgPct), 2, 2) + "%)" : "")) : null,
      h("span", { className: "hd-ro-cell" }, "Vol ", h("b", { className: "hd-ro-v" }, vol)),
      props.late ? h("span", { className: "hd-ro-cell hd-dim" }, props.late) : null,
      props.flow ? h("span", { className: "hd-ro-cell", title: FLOW_LEGEND + (props.flow.reason ? "; " + props.flow.reason : "") }, "Taker flow ",
        h("b", { className: props.flow.net_usd >= 0 ? "hd-ro-v hd-ro-up" : "hd-ro-v hd-ro-down" }, usdSigned(props.flow.net_usd)),
        " (buy " + usd(props.flow.buy_usd) + " / sell " + usd(props.flow.sell_usd) + (props.flow.complete === false ? (props.flow.in_progress ? ", in progress" : ", partial") : "") + ")") : null);
  }

  // Axis prices (Kevin, Nov 10): thousands separators, and the market's own decimals, at least two where it has them
  // (BTC 75,000 and 74,775.5; HYPE 74.80; SP500 7,563.45; XYZ100 27,900).
  function axisPrice(v, d) {
    if (!isNum(v)) return "";
    const dec = isNum(d) ? Math.max(0, Math.min(6, d)) : 2;
    const min = dec >= 2 ? 2 : 0;
    return Number(v).toLocaleString("en-US", { minimumFractionDigits: min, maximumFractionDigits: Math.max(min, dec) });
  }

  // The chart's liquidity overlay (Kevin, Nov 10): the node's stop clusters and resting depth drawn as translucent
  // bands over the candles, in the plugin's own 0.5 % bands out to 10 %. Each band's opacity follows its notional
  // against the largest band of its kind on screen; the hover text quotes the served figures with their lower-bound
  // wording. Nothing is computed here beyond the mapping of prices to pixels.
  function overlayBands(node, ov) {
    const out = [];
    if (!node || node.available === false) return out;
    const stops = node.stops;
    const mp = stops && stops.map;
    const foot = (mp && mp.as_of && isNum(mp.as_of.book_time_ms) ? "node book " + hms(mp.as_of.book_time_ms) + " UTC" + (isNum(mp.as_of.block) ? ", block " + mp.as_of.block : "") + "; " : "") +
      "triggers and resting orders, not positions: no liquidation level";
    const ranks = {};
    (stops && Array.isArray(stops.clusters) ? stops.clusters : []).forEach(function (c) { ranks[c.fires_on + ":" + c.k] = c; });
    if (ov.stops && mp && mp.available !== false && mp.sides) {
      // Each band's bar is its stated notional (solid) plus, when the plugin serves one, the estimate for its
      // whole-position orders at their owners' positions (hatched, Kevin, Nov 10); the scale is the largest total, so a
      // band with no stated size but a large estimate is drawn too, hatched only.
      const estOf = function (b) { return b.estimate && isNum(b.estimate.notional_usd) ? b.estimate.notional_usd : 0; };
      const statedOf = function (b) { return isNum(b.notional_usd) ? b.notional_usd : 0; };
      let mx = 0;
      ["fall", "rise"].forEach(function (k) { ((mp.sides[k] || {}).bands || []).forEach(function (b) { const t = statedOf(b) + estOf(b); if (t > mx) mx = t; }); });
      ["fall", "rise"].forEach(function (k) {
        ((mp.sides[k] || {}).bands || []).forEach(function (b) {
          const stated = statedOf(b), est = estOf(b);
          if (!b.band || (stated <= 0 && est <= 0)) return;
          const w = b.walk || {};
          const cl = ranks[k + ":" + b.k];
          const where = (k === "fall" ? "Sell-side triggers " : "Buy-side triggers ") + dpx(b.band.near_px) + " to " + dpx(b.band.far_px) +
            " (" + (k === "fall" ? "-" : "+") + qp(b.band.from_pct, 1) + " to " + (k === "fall" ? "-" : "+") + qp(b.band.to_pct, 1) + "%): ";
          const sizeText = est > 0
            ? (stated > 0 ? (b.lower_bound ? "at least " : "") + usd(stated) + " stated" : "no stated size") + ", about " + usd(stated + est) +
              " with whole-position orders at their owners' positions"
            : (b.lower_bound ? "at least " : "") + usd(stated);
          const unsizedText = !b.unknown_size_orders ? "" : (est > 0
            ? "; " + intf(b.unknown_size_orders) + " whole-position, " + intf(b.estimate.orders) + " estimated" + (b.estimate.unknown_orders ? ", " + intf(b.estimate.unknown_orders) + " unknown" : "")
            : "; " + intf(b.unknown_size_orders) + " report no size, so this is understated");
          out.push({
            key: "s:" + k + ":" + b.k, kind: "stops", ranked: !!cl, lo: Number(b.band.lo), hi: Number(b.band.hi),
            share: mx > 0 ? stated / mx : 0, shareEst: mx > 0 ? est / mx : 0,
            foot: foot,
            text: (cl ? "#" + cl.rank + " cluster. " + cl.text : where + sizeText + " across " + intf(b.orders) + " orders from " + intf(b.accounts) + " accounts" + unsizedText +
              (isNum(w.ratio_pct) ? "; " + (w.lower_bound ? "at least " : "") + walkPct(w.ratio_pct) + " of the resting " + (k === "fall" ? "bids" : "asks") + " at and beyond it" +
                (est > 0 && isNum(w.ratio_pct_est) ? ", about " + walkPct(w.ratio_pct_est) + " with the estimate" : "") : ""))
          });
        });
      });
    }
    const th = node.thinning;
    if (ov.depth && th && th.available !== false) {
      let mx = 0;
      [th.bids_below, th.asks_above].forEach(function (sd) { ((sd && sd.bands) || []).forEach(function (b) { if (isNum(b.depth_usd) && b.depth_usd > mx) mx = b.depth_usd; }); });
      [["bid", th.bids_below], ["ask", th.asks_above]].forEach(function (pair) {
        (((pair[1]) && pair[1].bands) || []).forEach(function (b, i) {
          if (!isNum(b.depth_usd) || b.depth_usd <= 0) return;
          out.push({
            key: "d:" + pair[0] + ":" + i, kind: pair[0] === "bid" ? "depthbid" : "depthask", lo: Number(b.lo), hi: Number(b.hi), share: mx > 0 ? b.depth_usd / mx : 0, foot: foot,
            text: (pair[0] === "bid" ? "Resting bids " : "Resting asks ") + dpx(b.lo) + " to " + dpx(b.hi) + " (" + qp(b.from_pct, 1) + " to " + qp(b.to_pct, 1) + "% " +
              (pair[0] === "bid" ? "below" : "above") + "): " + usd(b.depth_usd) + (isNum(b.orders) ? " across " + intf(b.orders) + " orders" : "") +
              (isNum(b.cumulative_from_price_usd) ? "; " + usd(b.cumulative_from_price_usd) + " from the price out to here" : "")
          });
        });
      });
    }
    return out.filter(function (b) { return isNum(b.lo) && isNum(b.hi) && b.hi > b.lo; });
  }

  function PriceChart(props) {
    const m = props.m;
    const node = props.node || null;
    const nodeOn = !!(node && node.available !== false);
    // Why a band layer can't be drawn right now: the node view withheld (a lapsed family) says so in the toggle's title.
    // The Taker flow layer's reason is flowWhy below: its block rides with the candles, not with the node view.
    const ovWhy = function (k) {
      if (!nodeOn) return "needs node mode";
      const part = k === "stops" ? (node.stops && node.stops.available === false ? node.stops : (node.stops && node.stops.map)) : node.thinning;
      if (!part) return "not in this snapshot";
      if (part.available === false) return (part.loading === true ? "loading: " : "withheld: ") + (part.reason || "no reason given");
      return null;
    };
    const chart = g(m, "chart") || {};
    const boxRef = useRef(null);
    const api = useRef(null);
    const [failure, setFailure] = useState(LWC ? null : "Lightweight Charts isn't loaded (dist/index.js should carry it)");
    const [hover, setHover] = useState(null);
    const [iv, setIv] = useState("15m");       // 15 minutes by default (Kevin, Nov 10): 15 s loads too little to read
    // The liquidity overlay: which layers are on, the bands' pixel rectangles, and the band under the pointer.
    const [ov, setOv] = useState({ stops: false, depth: false, flow: false });
    const [rects, setRects] = useState([]);
    const [bandTip, setBandTip] = useState(null);
    const bandsRef = useRef([]);
    const rectSig = useRef("");
    const syncOverlay = useCallback(function () {
      const a = api.current;
      if (!a) return;
      const list = bandsRef.current;
      const out = [];
      let axisW = 0;
      try { axisW = a.chart.priceScale("right").width(); } catch (e) { axisW = 0; }
      list.forEach(function (b) {
        const y1 = a.series.priceToCoordinate(b.hi);
        const y2 = a.series.priceToCoordinate(b.lo);
        if (y1 === null || y2 === null || !isNum(y1) || !isNum(y2)) return;
        out.push({ key: b.key, kind: b.kind, ranked: !!b.ranked, share: b.share, shareEst: b.shareEst || 0, top: Math.min(y1, y2), height: Math.max(1, Math.abs(y2 - y1)), right: axisW });
      });
      const sig = out.map(function (r) { return r.key + ":" + Math.round(r.top) + ":" + Math.round(r.height) + ":" + r.right; }).join("|");
      if (sig !== rectSig.current) { rectSig.current = sig; setRects(out); }
    }, []);
    useEffect(function () {
      bandsRef.current = (ov.stops || ov.depth) ? overlayBands(node, ov) : [];
      syncOverlay();
      if (!ov.stops && !ov.depth) { setBandTip(null); return undefined; }
      const id = setInterval(syncOverlay, 500);        // the price scale moves with new data and with a user's zoom
      return function () { clearInterval(id); };
    }, [node, ov, iv, syncOverlay]);
    const [cd, setCd] = useState(null);   // the /candles route's latest answer for iv (null for 15s)
    const fromRoute = iv !== "15s";
    const routeCandles = fromRoute && cd && cd.state === "ok" && cd.data ? (cd.data.candles || []) : [];
    // The Taker flow layer's source (Kevin, Nov 11: every interval, not only 15m): the snapshot's chart.taker_flow beside
    // its 15 s candles, or the route's taker_flow beside the venue's candles (schema 1.3.0 chart.taker_flow). One bar
    // per candle the node's fills cover, net taker flow (buy minus sell, the taker side only, each fill once), each bar
    // with its coverage; a candle the plugin has no bar for stays empty. Nothing is computed here.
    const flowSrc = fromRoute ? (cd && cd.state === "ok" && cd.data ? (cd.data.taker_flow || null) : null) : (chart.taker_flow || null);
    const flowBars = ov.flow && flowSrc && flowSrc.available !== false && Array.isArray(flowSrc.bars) ? flowSrc.bars : null;
    const flowByTime = {};
    (flowBars || []).forEach(function (b) { if (isNum(b.time_ms) && isNum(b.net_usd)) flowByTime[Math.floor(b.time_ms / 1000)] = b; });
    // Why the layer can't be drawn right now, in the toggle's title: node mode off, the route's candles still loading or
    // failed (the layer waits with them), the block missing, or withheld (a lapsed family) with the plugin's reason.
    const flowWhy = function () {
      if (!nodeOn) return "needs node mode";
      if (fromRoute && !(cd && cd.state === "ok")) return cd && cd.state === "error" ? "no " + iv + " candles: " + cd.error : null;
      if (!flowSrc) return fromRoute ? "not in the plugin's candles answer" : "not in this snapshot";
      if (flowSrc.available === false) return (flowSrc.loading === true ? "loading: " : "withheld: ") + (flowSrc.reason || "no reason given");
      return null;
    };

    // Poll the plugin's /candles route for the selected interval only, at a cadence tied to the interval
    // (5 s to 60 s); a "loading" answer is retried in 2 s, an error in 10 s. Nothing is fetched for 15s.
    useEffect(function () {
      if (!fromRoute) { setCd(null); return undefined; }
      let stop = false;
      let timer = null;
      const url = API + "/candles?market=" + encodeURIComponent(m.market) + "&interval=" + iv + "&limit=500";
      function tick() {
        SDK.fetchJSON(url).then(function (data) {
          if (stop) return;
          let next;
          if (data && data.ok) { setCd({ state: "ok", data: data, at: Date.now() }); next = intervalPollMs(iv); }
          else if (data && data.state === "loading") { setCd({ state: "loading", data: data, at: Date.now() }); next = 2000; }
          else { setCd({ state: "error", error: (data && (data.reason || data.error)) || "the route answered without candles", data: data, at: Date.now() }); next = 10000; }
          timer = setTimeout(tick, next);
        }).catch(function (e) {
          if (stop) return;
          setCd({ state: "error", error: errText(e), at: Date.now() });
          timer = setTimeout(tick, 10000);
        });
      }
      setCd({ state: "loading", at: Date.now() });
      tick();
      return function () { stop = true; if (timer) clearTimeout(timer); };
    }, [iv, m.market]);

    // Create the chart once; destroy it on unmount.
    useEffect(function () {
      if (!LWC || !boxRef.current) return undefined;
      let c = null;
      try {
        c = LWC.createChart(boxRef.current, {
          autoSize: true,
          layout: {
            background: { type: LWC.ColorType.Solid, color: C.pane },
            textColor: C.text, fontFamily: MONO, fontSize: 11,
            attributionLogo: true
          },
          grid: { vertLines: { color: C.grid }, horzLines: { color: C.grid } },
          rightPriceScale: { borderColor: C.border, scaleMargins: { top: 0.08, bottom: 0.24 } },
          timeScale: { borderColor: C.border, timeVisible: true, secondsVisible: true },
          crosshair: { mode: LWC.CrosshairMode.Normal },
          // The wheel zooms (Kevin, Nov 11: wanted as a universal chart feature; the Nov 9 audit's wheel-off setting is
          // gone) and dragging pans; the wheel never pans. Pinch zooms too, the axes drag-scale, a double click on an
          // axis resets, and the interval buttons still set the range.
          handleScroll: { mouseWheel: false, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false },
          handleScale: { mouseWheel: true, pinch: true, axisPressedMouseMove: true, axisDoubleClickReset: true },
          localization: { locale: "en-US", priceFormatter: function (v) { return axisPrice(v, api.current ? api.current.decimals : null); } }
        });
        const series = c.addSeries(LWC.CandlestickSeries, {
          upColor: C.bid, downColor: C.ask, borderVisible: true, borderUpColor: C.bid, borderDownColor: C.ask, wickUpColor: C.bid, wickDownColor: C.ask,
          // One dashed line at the last price, in the last candle's colour, as a trading terminal draws it (Kevin, Nov 10).
          priceLineVisible: true, priceLineStyle: LWC.LineStyle.Dotted, priceLineWidth: 1, lastValueVisible: true
        });
        const markers = typeof LWC.createSeriesMarkers === "function" ? LWC.createSeriesMarkers(series, []) : null;
        // Volume bars in the bottom fifth, on their own hidden scale, under the candles' margin.
        const vol = c.addSeries(LWC.HistogramSeries, {
          priceFormat: { type: "volume" }, priceScaleId: "vol", priceLineVisible: false, lastValueVisible: false
        });
        c.priceScale("vol").applyOptions({ scaleMargins: { top: 0.8, bottom: 0 }, visible: false });
        // The node's net taker flow per candle (the plugin's chart.taker_flow, one bar per candle on every interval:
        // Kevin, Nov 11), on its own hidden scale above the volume bars.
        const nflow = c.addSeries(LWC.HistogramSeries, {
          priceFormat: { type: "volume" }, priceScaleId: "nflow", priceLineVisible: false, lastValueVisible: false, base: 0
        });
        c.priceScale("nflow").applyOptions({ scaleMargins: { top: 0.6, bottom: 0.21 }, visible: false });
        api.current = { chart: c, series: series, vol: vol, nflow: nflow, lines: {}, markers: markers, market: null, decimals: null, byTime: {}, hoverT: null };
        // The readout follows the crosshair: the candle under it, or none (the latest is shown then).
        c.subscribeCrosshairMove(function (param) {
          const a2 = api.current;
          if (!a2) return;
          const k = param && param.seriesData ? param.seriesData.get(a2.series) : null;
          const cand = k && isNum(k.time) ? a2.byTime[k.time] || null : null;
          const t = cand ? cand.time : null;
          if (t !== a2.hoverT) { a2.hoverT = t; setHover(cand); }
          // The overlay band under the pointer, by the price at the pointer's height (the bands take no pointer events,
          // so the chart's own crosshair, zoom and scroll keep working).
          const bands = bandsRef.current;
          if (param && param.point && bands.length) {
            const pr = a2.series.coordinateToPrice(param.point.y);
            const hit = isNum(pr) ? bands.filter(function (b) { return pr >= b.lo && pr <= b.hi; }) : [];
            setBandTip(hit.length ? { x: param.point.x, y: param.point.y, texts: hit.map(function (b) { return b.text; }).concat([hit[0].foot]) } : null);
          } else {
            setBandTip(null);
          }
        });
      } catch (e) {
        setFailure("chart could not be created: " + errText(e));
      }
      return function () {
        if (c) c.remove();
        api.current = null;
      };
    }, []);

    // Update the existing chart in place on every poll (15s: the snapshot's candles; other intervals: the route's).
    useEffect(function () {
      const a = api.current;
      if (!a) return;
      try {
        const src = fromRoute ? routeCandles : (chart.candles || []);
        const rows = src.map(function (k) {
          const t = fromRoute ? (isNum(k.time) ? Math.floor(k.time / 1000) : null) : k.time;
          return { t: t, k: k };
        }).filter(function (x) {
          return isNum(x.t) && isNum(x.k.open) && isNum(x.k.high) && isNum(x.k.low) && isNum(x.k.close);
        });
        const candles = rows.map(function (x) {
          const k = x.k;
          const o = { time: x.t, open: k.open, high: k.high, low: k.low, close: k.close };
          if (fromRoute && k.state === "in_progress") {   // the venue's in-progress candle: hollow, it is unverified
            const edge = k.close >= k.open ? C.bid : C.ask;
            o.color = C.pane; o.borderColor = edge; o.wickColor = edge;
          }
          return o;
        });
        const byTime = {};
        rows.forEach(function (x) { byTime[x.t] = Object.assign({ _t: x.t, _route: fromRoute }, x.k); });
        a.byTime = byTime;
        if (a.vol) {
          const volKey = fromRoute ? "volume_base" : "volume_usd";
          a.vol.setData(candles.filter(function (k) { return isNum((byTime[k.time] || {})[volKey]); }).map(function (k) {
            return { time: k.time, value: byTime[k.time][volKey], color: k.close >= k.open ? VOL_UP : VOL_DOWN };
          }));
        }
        const vals = [];
        candles.forEach(function (k) { vals.push(k.open, k.high, k.low, k.close); });
        const d = decimalsOf(vals);
        if (d !== a.decimals) {
          a.series.applyOptions({ priceFormat: { type: "price", precision: d, minMove: Math.pow(10, -d) } });
          a.decimals = d;
        }
        a.series.setData(candles);
        // The last-price line takes the colour of the last candle (the one in progress when there is one): green when
        // it closes at or above its open, red below, as a trading terminal draws it (Kevin, Nov 10).
        const lk = candles.length ? candles[candles.length - 1] : null;
        if (lk && isNum(lk.close) && isNum(lk.open)) a.series.applyOptions({ priceLineColor: lk.close >= lk.open ? C.bid : C.ask });

        // No other price lines since Nov 10 (Kevin: too many lines); the snapshot's price_lines stay in the data.
        Object.keys(a.lines).forEach(function (k) { a.series.removePriceLine(a.lines[k]); delete a.lines[k]; });

        // A gap that ends inside the drawn range gets a marker on the first candle after it.
        if (a.markers) {
          const marks = [];
          const step = isNum(chart.candle_s) ? chart.candle_s : 0;
          (fromRoute ? [] : (chart.gaps || [])).forEach(function (gp) {
            if (!isNum(gp.end_ms) || !candles.length) return;
            const endS = gp.end_ms / 1000;
            if (endS < candles[0].time - step || endS > candles[candles.length - 1].time + step) return;
            for (let i = 0; i < candles.length; i++) {
              if (candles[i].time + step > endS) {
                marks.push({ time: candles[i].time, position: "aboveBar", shape: "square", color: C.gap, text: "gap" });
                break;
              }
            }
          });
          a.markers.setMarkers(marks);
        }
        if (a.market !== m.market || a.iv !== iv) {
          a.chart.timeScale().fitContent();
          a.market = m.market;
          a.iv = iv;
        }
      } catch (e) {
        setFailure("chart update failed: " + errText(e));
      }
    }, [m, iv, cd]);

    // The Taker flow layer: one histogram bar per candle from the plugin's per-candle taker flow (flowByTime above),
    // under the candles on every interval, green for net buying and red for net selling, faded when the bar is partial
    // (the node's fills don't cover its whole span). Runs after the candle update above, so a.byTime is current, and a
    // bar is drawn only where a candle stands.
    useEffect(function () {
      const a = api.current;
      if (!a || !a.nflow) return;
      const data = [];
      Object.keys(flowByTime).forEach(function (k) {
        const t = Number(k);
        if (!a.byTime[t]) return;                        // no candle at this time: nothing to draw under
        const b = flowByTime[t];
        const up = b.net_usd >= 0;
        const faded = b.complete === false && !b.in_progress;
        data.push({ time: t, value: b.net_usd, color: up ? (faded ? "rgba(24, 229, 137, 0.35)" : "rgba(24, 229, 137, 0.85)") : (faded ? "rgba(255, 69, 77, 0.35)" : "rgba(255, 69, 77, 0.85)") });
      });
      data.sort(function (x, y) { return x.time - y.time; });
      try { a.nflow.setData(data); } catch (e) { /* a bar the chart can't place is dropped */ }
    }, [m, iv, cd, ov.flow]);

    const gaps = chart.gaps || [];
    const lines = chart.price_lines || [];
    const nCandles = fromRoute ? routeCandles.length : (chart.candles || []).length;
    const latestSrc = nCandles ? (fromRoute ? routeCandles[nCandles - 1] : chart.candles[nCandles - 1]) : null;
    const latest = latestSrc ? Object.assign({ _t: fromRoute ? Math.floor(latestSrc.time / 1000) : latestSrc.time, _route: fromRoute }, latestSrc) : null;
    const rd = fromRoute && cd && cd.data ? cd.data : null;
    const inProg = rd && rd.in_progress ? rd.in_progress : null;
    const ivBar = h("div", { className: "hd-toggle hd-ivbar", role: "group", "aria-label": "Candle interval" }, INTERVALS.map(function (x) {
      return h("button", { key: x[0], type: "button", className: cx("hd-btn hd-btn-xs", iv === x[0] && "hd-btn-on"),
        "aria-pressed": iv === x[0] ? "true" : "false", onClick: function () { setIv(x[0]); } }, x[0]);
    }));
    // Only the interval buttons above the chart (Kevin, Nov 10): the candle count, the in-progress candle's status
    // and the feeds' freshness chips are gone from the card; a failed candle load still says so in one chip.
    const routeChip = fromRoute && cd && cd.state === "error" ? h("span", { className: "hd-chip hd-tone-bad", title: cd.error }, iv + " candles \u00b7 unavailable") : null;
    return h(Panel, {
      id: "chart", className: "hd-p-chart", title: "Price chart",
      label: "Price chart",
      // No WHY fold on the chart (Kevin, Nov 10).
      badges: h(Fragment, null,
        h("div", { className: "hd-ctx-inline" }, h(HeaderStats, { m: m, inline: true })),
        h(Prov, { mode: g(m, "provenance", "mode"), source: g(m, "provenance", "source"), what: "trades + l2Book + ctx" })),
      status: h(Fragment, null, ivBar, routeChip,
        h("div", { className: "hd-toggle hd-ovbar", role: "group", "aria-label": "Liquidity overlay" },
          [["stops", "Stop clusters"], ["depth", "Resting depth"], ["flow", "Taker flow"]].map(function (x) {
            const why = x[0] === "flow" ? flowWhy() : ovWhy(x[0]);
            return h("button", { key: x[0], type: "button", className: cx("hd-btn hd-btn-xs", ov[x[0]] && !why && "hd-btn-on"), disabled: !!why,
              title: why ? why : (x[0] === "stops" ? "waiting stop and take-profit orders per 0.5% band, from the node: solid for the stated sizes (lower bounds where orders report none), hatched for the estimate of whole-position orders at their owners\u0027 positions, when the feed carries positions"
                : x[0] === "depth" ? "resting depth per 0.5% band, from the node's full book"
                : "net taker flow per candle from the node's fills (buy minus sell, the taker side only, each fill once), under the candles on every interval; faded where the fills don't cover the whole candle"),
              "aria-pressed": ov[x[0]] ? "true" : "false", onClick: function () { setOv(Object.assign({}, ov, { [x[0]]: !ov[x[0]] })); } }, x[1]);
          })))
    },
    h("div", { className: "hd-chart-wrap" },
      h("div", { className: "hd-chart", ref: boxRef, role: "img", "aria-label": "Candlestick chart of " + m.market }),
      rects.length ? h("div", { className: "hd-chart-ov", "aria-hidden": "true" }, rects.map(function (r) {
        // A profile, not a fill: resting depth as bars from the right edge, stop clusters as bars from the left edge,
        // each bar's width by its notional against the largest of its kind; the candles stay clear between them.
        const solid = 5 + 25 * Math.min(1, Math.max(0, r.share));
        const w = solid.toFixed(1) + "%";
        const st = { top: r.top + "px", height: r.height + "px", width: w };
        if (r.kind === "stops") st.left = "0px"; else st.right = r.right + "px";
        if (r.kind !== "stops" || !(r.shareEst > 0)) {
          return h("div", { key: r.key, className: cx("hd-chart-band", "hd-band-" + r.kind, r.ranked && "hd-band-ranked"), style: st });
        }
        // The estimate extends the stated bar as a hatched segment of the same scale (a band with no stated size is
        // hatched from the edge); the hover text carries both figures.
        const ext = 25 * Math.min(1, Math.max(0, r.shareEst));
        const stated = r.share > 0;
        return h(Fragment, { key: r.key },
          stated ? h("div", { className: cx("hd-chart-band", "hd-band-stops", r.ranked && "hd-band-ranked"), style: st }) : null,
          h("div", { className: cx("hd-chart-band", "hd-band-stops-est", !stated && r.ranked && "hd-band-ranked"),
            style: { top: r.top + "px", height: r.height + "px", left: (stated ? solid : 0).toFixed(1) + "%", width: (ext + (stated ? 0 : 5)).toFixed(1) + "%" } }));
      })) : null,
      bandTip ? h("div", { className: "hd-band-tip", style: { left: Math.min(bandTip.x + 14, 420) + "px", top: Math.max(4, bandTip.y - 10) + "px" } },
        bandTip.texts.map(function (t, i) { return h("div", { key: i, className: i === bandTip.texts.length - 1 ? "hd-dim" : undefined }, t); })) : null,
      !failure ? h(ChartReadout, { k: hover || latest, hovering: !!hover, unit: coinOf(m.market),
        // A late note: the taker flow block's own "as of" (the plugin's, at the request or the build) when that layer is
        // on, else the node view's for the band layers.
        late: ((ov.stops || ov.depth || ov.flow) && node ? (lateNote(node, "book") || lateNote(node, "flow", "fills")) : null) || (flowBars && flowSrc.as_of_note) || null,
        flow: (function () { const k = hover || latest; if (!k || !flowBars) return null; const t = isNum(k._t) ? k._t : k.time; return flowByTime[t] || null; })() }) : null,
      failure ? h("div", { className: "hd-chart-overlay" }, h(Unavailable, { reason: failure })) : null,
      !failure && nCandles === 0 ? h("div", { className: "hd-chart-overlay" },
        fromRoute
          ? (cd && cd.state === "error" ? h(Unavailable, { reason: iv + " candles: " + cd.error, block: true })
            : (cd && cd.state === "ok" ? "The plugin has no " + iv + " candles for " + m.market + " yet." : "Loading " + iv + " candles from the plugin" + ELLIPSIS))
          : "No candles in this snapshot: no trades in the current coverage segment yet.") : null),
    // No footnotes under the chart since Nov 10 (Kevin): gaps are marked on the candles themselves and listed in the
    // snapshot; the candle history's count and fetch time live in the data, not on the card.
    // The taker-flow legend (Kevin's question, Nov 11) sits over the attribution while the layer is on.
    flowBars && flowBars.length > 0 ? h("div", { className: "hd-chart-legend" }, FLOW_LEGEND) : null,
    h("div", { className: "hd-attribution" }, ATTRIBUTION,
      h("a", { href: TV_URL, target: "_blank", rel: "noopener noreferrer" }, TV_URL)));
  }

  // ------------------------------------------------------------------ node mode (Handoff 1c Part B)
  //
  // The node panels read market.node (its live view, and its replay view only inside the REPLAY area; both
  // built by hl_desk/node/panels.py), the top-level node_status, the Flow Deck card's activity_buckets, burst
  // events' node_activity, liquidation_burst events and the wallets panel's node_activity_split. As in the
  // rest of the tab nothing is computed: values are laid out and formatted.
  // Rules kept here:
  // - every node panel names its source, its mode (LIVE or REPLAY) and the producer epoch, and shows the
  //   state of the families it is built on (book, triggers, flow);
  // - a panel built on the node book shows INVALID with the book's reason while the book is invalid, a
  //   crossed book included, never its last values;
  // - node data is order-level, so it sits in its own panels and is never mixed into the public aggregated
  //   ladder's numbers; live and replay never share a panel, and the replay is never started by the tab.

  const NODE_FAMILIES = ["book", "triggers", "depth", "bands", "flow"];
  // late: shown in the normal tone with a label; dim is reserved for absent data (release 1.1.0).
  const FAMILY_TONE = { LIVE: "ok", REPLAY: "replay", STALE: "late", BEHIND: "late", DELAYED: "late", UNKNOWN: "info", INVALID: "bad" };
  // A hosted relay adds: idle (node data paused, nothing on screen used it), full (at capacity), stopped (switched
  // off by its operator); each comes with the plugin's plain reason beside the chip.
  const CONN_TONE = { connected: "ok", connecting: "warn", disconnected: "bad", refused: "bad", dropped: "bad",
    idle: "dim", full: "warn", stopped: "bad" };
  const FLAG_TONE = { liquidation: "bad", twap: "info", incomplete: "warn", conflict: "bad" };
  const CHANGE_KEYS = ["added", "absorbed", "pulled", "unknown"];
  const REPLAY_SPEEDS = ["0.25", "0.5", "1", "2", "4", "8", "16"];
  const NO_NODE = "needs node mode: no node feed configured (setting node_feed)";
  // The heatmap's own fills (Kevin, Nov 11: the bright red and green were distracting): a deep teal for resting bids
  // and a dusty brick for resting asks, muted, drawn at a low alpha at the dim end and never fully saturated at the
  // bright end (alpha = lo + span * log(1 + usd) / log(1 + max)); the mid line is thin and off-white. Only the
  // heatmap canvas uses these; the legend swatches in the stylesheet match.
  const HEAT_RGB = { bid: "38,166,154", ask: "196,92,98" };
  const HEAT_ALPHA = { lo: 0.1, span: 0.62 };
  const HEAT_MID = "#E0E0E0";

  function famTone(s) { return FAMILY_TONE[s] || "dim"; }

  // <pure:lateLabel> One phrase per node family state (release 1.1.0, the owner's rule: delayed data is shown in the
  // normal tone with a quiet label; dim is for absent data). lateLabel gives the panel chip's phrase, lateWord the
  // node strip's bare word (the figure sits in its own field there), lateHead the tooltip's first line, lateTone the
  // tone. LIVE, REPLAY and UNKNOWN (reserved) are their own token; INVALID reads "loading" (info) while the plugin
  // flags the family's snapshot as expected (loading) and INVALID (bad) otherwise; BEHIND and STALE read, first match
  // first: "no new snapshot for N s" when this page has stopped receiving snapshots (screen_lag_ms, set on screen past
  // the allowance), "feed silent <s>" when the connection is up but no watermark has arrived for over the silence
  // threshold (silent_ms), "catching up, <d> behind" while the feed replays what it buffered, "delayed <d>",
  // "measuring delay" before the first timed watermark, "stale: no watermark for N s" after that, else "delayed" /
  // "stale"; a family status carrying the feed connection's state appends ", feed <state>" (INVALID included).
  // lateHead appends the data's state in brackets when the word differs from it ("book: delayed (STALE)"). The block
  // reads FAMILY_TONE (declared above) and nothing else, so the test can run it under node.
  function lateNum(v) { return typeof v === "number" && isFinite(v); }
  function latePad(n) { return (n < 10 ? "0" : "") + n; }
  function lateFigure(ms) {
    const s = ms / 1000;
    if (s < 60) return s.toFixed(0) + " s";
    if (s < 3600) return Math.floor(s / 60) + "m " + latePad(Math.floor(s % 60)) + "s";
    return Math.floor(s / 3600) + "h " + latePad(Math.floor((s % 3600) / 60)) + "m";
  }
  function lateLoading(state, f) { return state === "INVALID" && !!f && f.loading === true; }
  function lateFeed(f) { return f && typeof f.connection === "string" && f.connection !== "connected" ? ", feed " + f.connection : ""; }
  function lateLabel(state, f) {
    if (!state) return "?";
    if (state === "INVALID") return (lateLoading(state, f) ? "loading" : "INVALID") + lateFeed(f);
    if (state === "LIVE") return "LIVE" + lateFeed(f);
    if (state !== "BEHIND" && state !== "STALE") return state;
    const x = f || {};
    let t;
    if (lateNum(x.screen_lag_ms)) t = "no new snapshot for " + Math.round(x.screen_lag_ms / 1000) + " s";
    else if (lateNum(x.silent_ms)) t = "feed silent " + lateFigure(x.silent_ms);
    else if (lateNum(x.delay_ms)) t = x.catching_up ? "catching up, " + lateFigure(x.delay_ms) + " behind" : "delayed " + lateFigure(x.delay_ms);
    else if (x.measuring) t = "measuring delay";
    else if (lateNum(x.no_watermark_ms)) t = "stale: no watermark for " + Math.round(x.no_watermark_ms / 1000) + " s";
    else t = state === "BEHIND" ? "delayed" : "stale";
    return t + lateFeed(f);
  }
  function lateWord(state, f) {
    if (!state) return "?";
    if (state === "INVALID") return lateLoading(state, f) ? "loading" : "INVALID";
    if (state !== "BEHIND" && state !== "STALE") return state;
    const x = f || {};
    if (lateNum(x.screen_lag_ms)) return "no new snapshot";
    if (lateNum(x.silent_ms)) return "feed silent";
    if (lateNum(x.delay_ms)) return x.catching_up ? "catching up" : "delayed";
    return x.measuring ? "measuring" : (state === "BEHIND" ? "delayed" : "stale");
  }
  function lateHead(name, state, f) {
    if (!state) return name + ": state not in snapshot";
    const w = lateWord(state, f);
    return name + ": " + w + (w.toUpperCase() !== state ? " (" + state + ")" : "");
  }
  function lateTone(state, f) { return lateLoading(state, f) ? "info" : (FAMILY_TONE[state] || "dim"); }
  // </pure:lateLabel>

  // BEHIND is shown as "delayed": since Nov 8 it means the node feed's averaged delay is above the delayed limit.
  // Late node data keeps the normal tone with a quiet label (the owner's rule of Nov 24, release 1.1.0): BEHIND and
  // STALE read "delayed <d>" (or "catching up, <d> behind") in the panel's own colour, the figure inside the label and
  // counting up as the snapshot ages; the muted tone is for absent data only. Where a node panel implies the present
  // (the book's depth, the walls, the stop map, the fills), a late family says "as of the node's book at <block time>,
  // <delay> behind" (the wording of Nov 10), and only when it carries a figure to say it with; a silent feed adds
  // "(feed silent <s>)", and a page that has stopped receiving snapshots dates the figures and says "no new snapshot
  // for N s" instead of a lag the node doesn't have.
  // What the on-screen aging says (the owner's rule): a page that has stopped receiving snapshots keeps its values
  // under the label "no new snapshot for N s". SCREEN_LAG_NOTE is the as-of line's tooltip then (the same sentence the
  // ageShown block writes into the re-judged reasons; the two copies must stay identical). AGED_PAUSED and AGED_BUSY are
  // the renderer's reading of what the lag means, from state the pure blocks don't have (whether this tab was hidden),
  // shown after the aging note in the node strip, the provenance row and the header's data-feed line.
  const SCREEN_LAG_NOTE = "the dashboard has not received a new snapshot since this one; its values stay shown with this label";
  const AGED_PAUSED = "polling was paused while this tab was in the background; a new snapshot is on its way";
  const AGED_BUSY = "the plugin is busy or this page's connection to it is interrupted; it recovers by itself; if it persists, use the Start/Stop buttons at the top of the page";
  function lateNote(v, fam, what) {
    const f = g(v, "families", fam);
    if (!f || (f.state !== "BEHIND" && f.state !== "STALE")) return null;
    if (!isNum(f.delay_ms)) return null;
    const conn = g(v, "connection", "state");
    const at = isNum(f.watermark_block_time_ms) ? hms(f.watermark_block_time_ms) + "Z" : "its last block";
    const left = f.delay_ms >= 60000 ? dur(f.delay_ms) : (f.delay_ms / 1000).toFixed(0) + " s";
    // This page has stopped receiving snapshots (screen_lag_ms, set on screen past the allowance): the line dates the
    // figures and says so; the node isn't the one behind.
    if (isNum(f.screen_lag_ms)) return "as of the node's " + (what || "book") + " at " + at + "; no new snapshot for " + Math.round(f.screen_lag_ms / 1000) + " s";
    const feed = conn && conn !== "connected" ? " (feed " + conn + ")" : "";
    // A feed replaying what it buffered (a fresh connection, a reconnect) is loading, not lagging (Nov 11); the plugin never
    // claims it while the connection is down, and a copy that says both names the drop too.
    if (f.catching_up) return "catching up: the node's " + (what || "book") + " at " + at + ", " + left + " behind and falling" + feed;
    return "as of the node's " + (what || "book") + " at " + at + ", " + left + " behind" +
      (isNum(f.silent_ms) ? " (feed silent " + lateFigure(f.silent_ms) + ")" : "") + feed;
  }
  function LateLine(props) {
    const fam = props.fam || "book";
    const t = lateNote(props.v, fam, props.what);
    if (!t) return null;
    const lag = isNum(g(props.v, "families", fam, "screen_lag_ms"));
    return h("span", { className: "hd-late", title: lag ? SCREEN_LAG_NOTE : "the figures are the node's at this block time; the node feed can run behind the chain, especially in busy sessions" }, t);
  }
  function famLabel(s, f) { return lateLabel(s, f); }
  function famOk(f) { return !!f && (f.state === "LIVE" || f.state === "REPLAY"); }
  // A view from a configured node source always names its provenance; the "no node feed" placeholder doesn't.
  function nodeOn(v) { return !!(v && v.provenance); }
  function pad2(n) { return (n < 10 ? "0" : "") + n; }
  function dur(ms) {
    if (!isNum(ms)) return "unavailable";
    if (ms < 0) return MINUS + dur(-ms);
    const s = ms / 1000;
    if (s < 60) return num(s, 1, 1) + " s";
    if (s < 3600) return Math.floor(s / 60) + "m " + pad2(Math.floor(s % 60)) + "s";
    if (s < 86400) return Math.floor(s / 3600) + "h " + pad2(Math.floor((s % 3600) / 60)) + "m";
    return Math.floor(s / 86400) + "d " + Math.floor((s % 86400) / 3600) + "h";
  }
  function shortId(s) { return typeof s === "string" && s.length > 12 ? s.slice(0, 8) + ELLIPSIS : String(s); }
  // A feed source for the screen: the plugin already serves a label, never a path; an older snapshot's raw path is
  // reduced here the same way (a Unix socket by its file name, a relay by its host).
  function srcLabel(s) {
    const t = String(s || "");
    if (/^(unix:)?[\/~]/.test(t)) return "local socket (" + baseName(t.replace(/^unix:/, "")) + ")";
    const m = /^wss?:\/\/([^\/:?#]+)/.exec(t);
    return m ? "relay " + m[1] : t;
  }
  function streamLabel(st) {
    const t = String(st || "");
    const i = t.indexOf(" \u00b7 ");
    return i > 0 ? srcLabel(t.slice(0, i)) + t.slice(i) : srcLabel(t);
  }
  function baseName(p) {
    const t = String(p);
    const i = Math.max(t.lastIndexOf("/"), t.lastIndexOf("\\"));
    return i >= 0 ? t.slice(i + 1) : t;
  }
  function pct1(v) { return pct(v, 1); }
  // Inside running text a missing number reads "?" (as elsewhere in the tab); never 0.
  function qz(v) { return isNum(v) ? sz(v) : "?"; }
  function qi(v) { return isNum(v) ? intf(v) : "?"; }
  function qp(v, d) { return isNum(v) ? num(v, d, d) : "?"; }
  // Node prices and band edges arrive as exact decimal strings: shown with their own decimals, separators added.
  function dpx(s) {
    if (s === null || s === undefined || s === "") return null;
    const t = String(s);
    const n = Number(t);
    if (!isFinite(n)) return t;
    const i = t.indexOf(".");
    const d = i >= 0 && t.indexOf("e") < 0 ? Math.min(t.length - i - 1, 8) : 0;
    return signOf(n) + num(Math.abs(n), d, d);
  }
  // The stop map's prices (review of Nov 11): whole dollars with separators from 1,000 (74,131), two decimals below
  // it (31.42); the shared dpx keeps a served decimal's own precision everywhere else.
  function pxCard(s) {
    if (s === null || s === undefined || s === "") return null;
    const n = Number(s);
    if (!isFinite(n)) return String(s);
    const a = Math.abs(n);
    return signOf(n) + (a >= 1000 ? num(a, 0, 0) : num(a, 2, 2));
  }
  function DPx(props) {
    const t = (props.fmt || dpx)(props.v);
    return t === null ? missing() : h("span", { className: cx("hd-num", props.className) }, t);
  }
  // A size the snapshot computed (0 is a real zero here, dimmed); a missing one says so.
  function zsz(v) {
    if (!isNum(v)) return missing();
    return v === 0 ? h("span", { className: "hd-dim" }, "0") : sz(v);
  }
  function bookSide(s) { return s === "B" ? "bid" : (s === "A" ? "ask" : String(s)); }
  function orderSide(s) { return s === "B" ? "buy" : (s === "A" ? "sell" : String(s)); }
  // A UTC time; with its date when it is more than 20 h away from refMs.
  function whenAt(ms, refMs) {
    if (!isNum(ms)) return "(no time)";
    const s = isoOf(ms);
    return isNum(refMs) && Math.abs(refMs - ms) > 72e6 ? s.slice(0, 10) + " " + s.slice(11, 19) : s.slice(11, 19);
  }
  function bandPct(a) { return Array.isArray(a) && a.length === 2 ? qp(a[0], 1) + "\u2013" + qp(a[1], 1) + "%" : "band not in snapshot"; }

  function famTitle(name, f) {
    const out = [lateHead(name, f.state, f)];
    if (f.reason) out.push("reason: " + f.reason);
    if (isNum(f.watermark_block)) out.push("watermark block " + f.watermark_block);
    if (isNum(f.watermark_block_time_ms)) out.push("watermark block time " + dateTime(f.watermark_block_time_ms));
    if (isNum(f.applied_through)) out.push("applied through seq " + f.applied_through);
    if (isNum(f.watermark_age_ms)) out.push("last watermark received " + secs(f.watermark_age_ms / 1000) + " before the snapshot was built");
    if (isNum(f.source_age_ms)) out.push("source block age " + dur(f.source_age_ms));
    if (isNum(f.clock_skew_ms)) out.push("clock skew " + (f.clock_skew_ms / 1000).toFixed(1) + " s (counted in the delay)");
    if (f.measuring) out.push("measuring the delay before the first timed watermark");
    if (isNum(f.silent_ms)) out.push("no watermark received for " + secs(f.silent_ms / 1000) + " while connected");
    if (isNum(f.screen_lag_ms)) out.push("the snapshot on screen is about " + secs(f.screen_lag_ms / 1000) + " old and nothing newer has arrived");
    if (typeof f.connection === "string") out.push("feed connection: " + f.connection);
    return out.join("\n");
  }

  function FamChip(props) {
    const f = props.f;
    if (!f) return h("span", { className: "hd-chip hd-tone-dim" }, props.name + ": not in snapshot");
    return h("span", { className: "hd-chip hd-tone-" + lateTone(f.state, f), title: famTitle(props.name, f) },
      h("span", { className: "hd-dot", "aria-hidden": "true" }), props.name + " \u00b7 " + famLabel(f.state, f));
  }

  function FamChips(props) {
    const fams = props.fams || {};
    return h(Fragment, null, (props.names || NODE_FAMILIES).map(function (n) {
      return h(FamChip, { key: n, name: n, f: fams[n] });
    }));
  }

  // The reasons of families that aren't LIVE or REPLAY, written out (not only on hover). A late family with a figure,
  // one measuring its delay, one whose feed is silent or one shown under "no new snapshot" is skipped: its chip and the
  // as-of line carry it (release 1.1.0).
  function FamNotes(props) {
    const fams = props.fams || {};
    const list = (props.names || NODE_FAMILIES).filter(function (n) {
      const f = fams[n];
      const st = f && f.state;
      return f && !famOk(f) && !((st === "BEHIND" || st === "STALE") && (isNum(f.delay_ms) || f.measuring || isNum(f.screen_lag_ms) || isNum(f.silent_ms)));
    });
    if (!list.length) return null;
    // Families with the same state and reason are written once, named together.
    const groups = [];
    list.forEach(function (n) {
      const f = fams[n];
      const key = f.state + "\n" + (f.reason || "no reason given");
      const gr = groups.filter(function (x) { return x.key === key; })[0];
      if (gr) gr.names.push(n);
      else groups.push({ key: key, names: [n], state: f.state, reason: f.reason || "no reason given" });
    });
    return h("div", { className: cx("hd-fresh-notes", props.pad && "hd-pad hd-pad-tight") }, groups.map(function (gr) {
      return h("div", { key: gr.key, className: "hd-tone-text-" + lateTone(gr.state, fams[gr.names[0]]) },
        h("b", null, gr.names.join(", ") + " " + famLabel(gr.state, fams[gr.names[0]]) + ": "), gr.reason);
    }));
  }

  // The node mode badge only when it isn't LIVE (the rule the public Prov follows), so "LIVE" never sits beside a late chip.
  function NodeProv(props) {
    const p = g(props.v, "provenance") || {};
    return h(Fragment, null,
      p.mode && p.mode !== "LIVE" ? h(ModeBadge, { mode: p.mode, title: streamLabel(p.stream) }) : null,
      h(Badge, { kind: "node", title: (props.what ? props.what + " \u00b7 " : "") + (p.stream ? streamLabel(p.stream) : "node feed") }, "NODE"));
  }

  // A node panel's status row: its families' states, then source, the mode (only when it isn't LIVE), producer epoch
  // and replay session.
  function NodeStatus(props) {
    const v = props.v || {};
    const p = v.provenance || {};
    return h(Fragment, null,
      h(FamChips, { fams: v.families, names: props.fams }),
      h("span", { className: "hd-prov-item", title: p.stream ? streamLabel(p.stream) : undefined },
        (p.source || "source not in snapshot") + (p.mode ? (p.mode !== "LIVE" ? " \u00b7 " + p.mode : "") : " \u00b7 mode not in snapshot") +
        " \u00b7 epoch " + (p.epoch !== null && p.epoch !== undefined ? p.epoch : "none yet") +
        (p.replay_session ? " \u00b7 replay session " + shortId(p.replay_session) : "")),
      props.extra || null);
  }

  // A panel built on the node book: "loading" (info) while the book family's snapshot is expected (the plugin's flag),
  // INVALID with the book's reason otherwise, or null when valid.
  function bookInvalid(v) {
    const b = v.book;
    if (!b) return h(Unavailable, { reason: "the node book's validity isn't in this snapshot", block: true });
    if (b.valid === true) return null;
    const bf = g(v, "families", "book");
    if (bf && bf.loading === true) return h(Unavailable, { reason: b.reason || "the node book is loading", loading: true, block: true });
    return h("div", { className: "hd-invalid", role: "status" },
      h("span", { className: "hd-invalid-tag" }, "INVALID"), " ",
      b.reason || "the node book isn't valid, and no reason was given",
      b.crossed ? h("div", { className: "hd-small hd-dim" },
        (isNum(b.crossed.since_block_time_ms) ? "crossed at block time " + dateTime(b.crossed.since_block_time_ms) + "; " : "") +
        "the book and every panel built on it stay INVALID until a fresh snapshot clears it") : null);
  }

  // Why a node panel can't show values (null when it can).
  function nodeGate(v, part, onBook) {
    if (!v) return h(Unavailable, { reason: "no node view in this snapshot", block: true });
    if (v.available === false) return h(Unavailable, { reason: v.reason || "node view unavailable, and no reason was given", loading: v.loading === true, block: true });
    if (onBook) {
      const inv = bookInvalid(v);
      if (inv) return inv;
    }
    const x = v[part];
    if (!x) return h(Unavailable, { reason: part + " not in this snapshot", block: true });
    if (x.available === false) return h(Unavailable, { reason: x.reason || "unavailable, and no reason was given", loading: x.loading === true, block: true });
    return null;
  }

  // ---- node status strip (connection and delay)

  // The node feed's delay for the market on screen: the age of the latest watermark averaged over the last 5 s, from
  // each snapshot (about once a second), with the state it gives. In the node strip since Nov 9 (the owner; from Nov 8
  // it was a row of its own under the summary). A delay never blanks the page: the next snapshot replaces the one on
  // screen in place.
  // Since the owner's review of Nov 11 the strip shows the figure and its chip only: what the delay is (the watermark's
  // age, the averaging window, the delayed and stale limits, as served) sits on the chip's hover and, in words, in
  // the page's bottom legend; nothing is written out on the card.
  // The chip's hover (release 1.1.0): what the delay is, the limits that label it (each part only when the block
  // carries it, never a "?"), that late data stays on screen, the clock-skew correction when one is counted, and the
  // connection's "clock ahead" note when the plugin set one.
  function delayNote(d, skew) {
    const s = function (ms) { return (ms / 1000) + " s"; };
    const parts = ["the age of the node feed's latest watermark (the feed's marker that everything through block N at time T has been sent)"];
    if (isNum(d.window_ms)) parts[0] += ", averaged over " + s(d.window_ms);
    const lim = [];
    if (isNum(d.delayed_after_ms)) lim.push("delayed above " + s(d.delayed_after_ms));
    if (isNum(d.stale_after_ms)) lim.push("stale above " + s(d.stale_after_ms));
    if (lim.length) parts.push("labelled " + lim.join(" and "));
    parts.push("late data stays on screen with its label");
    if (isNum(d.clock_skew_ms)) parts.push("clock skew " + (d.clock_skew_ms / 1000).toFixed(1) + " s counted in the delay");
    return parts.join("; ") + (skew && typeof skew.ahead_note === "string" ? "\n" + skew.ahead_note : "");
  }
  // The strip's chip is a bare word (lateWord): the figure beside it is the node feed delay, as the row's key says.
  // Precedence: "no new snapshot" (late) whenever the delay block carries screen_lag_ms (this page has stopped
  // receiving snapshots; the figure is the bound the block was advanced to); "feed <state>" in the connection's tone
  // while the connection isn't up; "as built" (ok) while the block is LIVE as built and the screen's advancing figure
  // has passed the delayed limit within the 30 s allowance (the public chips' own rule: the screen re-judges a held
  // snapshot only past it); else lateWord. Before the first timed watermark the block is unavailable with `measuring`:
  // the chip reads "measuring" (late tone), the value is a dash and the plugin's reason is written beside it in the
  // same tone; an unavailable block flagged `loading` reads "loading" (info) the same way. The note under the row
  // carries the aging note with what it means (aged, agedWhy) and a failed poll's note: the late text tone under
  // "no new snapshot for N s", the warn tone otherwise and whenever a poll failed.
  function DelayBar(props) {
    const d = props.delay;
    const live = props.nodeOn && d && d.available;
    const down = props.conn && props.conn !== "connected" && props.conn !== "state not in snapshot";
    const measuring = !!(!live && props.nodeOn && d && d.measuring);
    const lag = !!(props.nodeOn && d && isNum(d.screen_lag_ms));
    const loading = !!(!live && props.nodeOn && d && d.available === false && d.loading === true && !measuring);
    const asBuilt = !!(live && !down && d.state === "LIVE" && isNum(d.delay_ms) && isNum(d.delayed_after_ms) && d.delay_ms > d.delayed_after_ms && !lag);
    const tone = lag ? "late" : live ? (down ? (CONN_TONE[props.conn] || "bad") : famTone(d.state)) : (measuring ? "late" : (loading ? "info" : null));
    const label = lag ? "no new snapshot" : live ? (down ? "feed " + props.conn : (asBuilt ? "as built" : lateWord(d.state, d))) : (measuring ? "measuring" : (loading ? "loading" : null));
    const value = live && isNum(d.delay_ms) ? (d.delay_ms / 1000).toFixed(1) + " s" : "\u2013";
    const why = !props.nodeOn ? "no node feed configured" : !d ? "the node delay isn't in this snapshot" :
      d.available ? null : (d.reason || "not available");
    const lagNote = typeof props.aged === "string" && props.aged.indexOf("no new snapshot for ") === 0;
    const noteText = (props.pollNote ? props.pollNote + (props.aged ? " \u00b7 " : "") : "") + (props.aged ? props.aged + (props.agedWhy ? "; " + props.agedWhy : "") : "");
    return h("div", { className: "hd-delaybar", role: "status", "aria-live": "off" },
      h("span", { className: "hd-delaybar-k" }, "Node feed delay"),
      h("b", { className: cx("hd-delaybar-v", live && "hd-tone-text-" + tone) }, value),
      h("span", { className: "hd-delaybar-state" }, label ? h("span", { className: "hd-chip hd-tone-" + tone,
        title: [asBuilt ? "LIVE when the snapshot was built; the screen re-judges a held snapshot only after 30 s on it" : null, d.reason, delayNote(d, props.skew)].filter(Boolean).join("\n") },
        h("span", { className: "hd-dot", "aria-hidden": "true" }), label) : null),
      live ? null : h("span", { className: cx("hd-delaybar-sub", measuring ? "hd-late" : (loading ? "hd-tone-text-info" : "hd-dim")) }, why),
      h("span", { className: cx("hd-delaybar-note", props.pollNote ? "hd-tone-text-warn" : (props.aged ? (lagNote ? "hd-tone-text-late" : "hd-tone-text-warn") : null)),
        title: noteText || undefined }, noteText));
  }

  // Which market the relay sends in full (release 1.0.1): one per connection, chosen by the plugin among the dashboard
  // tabs it has seen (the tab last clicked holds it; otherwise it stays while a tab shows it; hl_desk/node/demand.py).
  // A tab showing another market gets that market's executions only: the line names the full market and offers to
  // take the full view here. A click is followed within a few seconds; a change the tabs made by themselves (the
  // tab holding the view closed or expired) waits up to 15 s after the last switch, and the line says which wait
  // applies (full_by_click). With no full market (no tab seen within the linger names one) it claims no switch. The
  // line reads the same demand status the cards' reasons are worded from, so the two never disagree. Nothing is
  // decided in the tab.
  function FullMarketLine(props) {
    const relay = props.live ? props.live.relay : null;
    const d = relay ? relay.demand : null;
    if (!d) return null;
    const full = d.full_market || null;
    const here = props.market;
    const mine = relay.views ? relay.views[here] : null;
    const tabs = d.tabs || {};
    const n = isNum(tabs.count) ? tabs.count : null;
    const connected = props.conn === "connected";
    const claim = props.onClaim ? h("button", { type: "button", className: "hd-btn hd-btn-xs", onClick: function () { props.onClaim(here); } },
      "Open " + here + " in full here") : null;
    let note = null;
    if (connected && full === here && mine !== "full") {
      // The plugin wants this market in full and the relay has yet to follow (the cards say the same meanwhile).
      note = h("span", { className: "hd-dim" }, "switching the relay's full view to " + here + (d.full_by_click ? " (a few seconds)" : " (within 15 s)"));
    } else if (connected && full && full !== here && mine !== "full" && isNum(tabs.on_full) && tabs.on_full > 0 &&
               isNum(tabs.count) && tabs.count > tabs.on_full) {
      note = h("span", { className: "hd-tone-text-warn" },
        "the relay sends one market in full and " + full + " holds it (another dashboard tab, which keeps it for up to a minute after it closes); ", claim);
    } else if (connected && full && full !== here && mine !== "full") {
      note = h("span", { className: "hd-tone-text-warn" }, "the relay sends one market in full and " + full + " holds it; ", claim);
    }
    return h("div", { className: "hd-nodestrip-line hd-small" },
      h("span", { className: "hd-prov-item", title: "the market the plugin has the relay send in full (a click is followed within a few seconds, a change the tabs made by themselves within 15 s); every market's executions flow beside it" },
        "full market " + (full || "none")),
      n !== null && n > 1 ? h("span", { className: "hd-prov-item", title: "the dashboard tabs whose visible poll the plugin has seen in the last 60 s, and the markets they show; each page load counts as a tab of its own, so a duplicated tab is a second tab and a reloaded page's old record (on the same market) counts until it expires, 60 s after its last poll" },
        n + " dashboard tabs seen in the last minute (" + (tabs.markets || []).join(", ") + ")") : null,
      note);
  }

  function NodeStrip(props) {
    const ns = props.ns;
    const v = props.v;
    const live = ns ? ns.live : null;
    const rep = ns ? ns.replay : null;
    const conn = (live && live.connection) || {};
    const cstate = conn.state || "state not in snapshot";
    // The connection's clock judgement (release 1.1.0): a clock behind the producer's is a chip and a correction
    // counted in the delay, never a reason to withhold; its note says what was measured and on which lines.
    const skew = (live && live.skew) || null;
    // The owner's review of Nov 11: the card keeps the connection (state, since, source; never a local path, the Nov 9
    // audit) and the delay. The configured settings, the producer epoch and the session stay in the data and the
    // tools; the families' chips and notes are on each node panel, beside its title. The connection chip's hover adds
    // when the last line of any kind arrived (last_line_age_ms) and, once this page has stopped receiving snapshots
    // (screen_lag_ms, set on screen), that it is as of the snapshot on screen.
    return h("section", { className: "hd-card hd-nodestrip", "aria-label": "Node feed status", "data-panel": "node-status" },
      h("div", { className: "hd-nodestrip-line" },
        h(Badge, { kind: "node", title: "l4-livefeed v2 node feed: order-level book, waiting triggers and fills" }, "NODE FEED"),
        live ? h(Fragment, null,
          h("span", { className: "hd-chip hd-tone-" + (CONN_TONE[cstate] || "dim"), title: "connection " + cstate + (conn.reason ? "\nreason: " + conn.reason : "") +
            (isNum(conn.last_line_age_ms) ? "\nlast line received " + secs(conn.last_line_age_ms / 1000) + " ago" : "") +
            (isNum(conn.screen_lag_ms) ? "\nas of the snapshot on screen, built about " + secs(conn.screen_lag_ms / 1000) + " ago; no new snapshot since" : "") },
            h("span", { className: "hd-dot", "aria-hidden": "true" }), cstate),
          conn.reason ? h("span", { className: cx("hd-nodestrip-why", "hd-tone-text-" + (CONN_TONE[cstate] || "warn")) }, conn.reason) : null,
          isNum(conn.since_wall_ms) ? h("span", { className: "hd-prov-item" }, "since " + hms(conn.since_wall_ms) + " UTC") : null,
          isNum(conn.retry_in_s) ? h("span", { className: "hd-prov-item" }, "retry in " + conn.retry_in_s + " s") : null,
          h("span", { className: "hd-prov-item" }, "source " + (live.source ? srcLabel(live.source) : "not in snapshot")),
          skew && skew.suspected && isNum(skew.behind_ms) ? h("span", { className: "hd-chip hd-tone-late", title: skew.note || "" },
            h("span", { className: "hd-dot", "aria-hidden": "true" }),
            "clock skew " + (skew.behind_ms / 1000).toFixed(1) + " s" +
            (isNum(skew.last_sample_age_ms) && isNum(skew.window_ms) && skew.last_sample_age_ms > skew.window_ms ? " \u00b7 judged on lines received " + Math.round(skew.last_sample_age_ms / 1000) + " s ago" : "")) : null)
          : h(Unavailable, { reason: (v && !nodeOn(v) && v.reason) || (ns ? NO_NODE : "needs node mode: the node status isn't in this snapshot") })),
      // The node feed's delay (the latest watermark's age, 5 s average): in this strip since Nov 9, no longer a bar of its
      // own; the note under it says when this page has stopped receiving snapshots, and why, and when a poll failed.
      h(DelayBar, { delay: props.delay, nodeOn: true, conn: cstate, skew: skew, aged: props.aged, agedWhy: props.agedWhy, pollNote: props.pollNote }),
      h(FullMarketLine, { live: live, market: props.market, conn: cstate, onClaim: props.onClaim }),
      live && v && v.available === false ? h("div", { className: "hd-small" }, h(Unavailable, { reason: props.market + ": " + v.reason, loading: v.loading === true })) : null,
      rep ? h("div", { className: "hd-nodestrip-line hd-small" },
        h(ModeBadge, { mode: "REPLAY" }),
        "a replay is loaded (" + String(rep.state).toUpperCase() + (isNum(rep.speed) ? ", " + rep.speed + "\u00d7" : "") +
        "); it is shown only in the Node replay area at the bottom, never in these live panels") : null);
  }

  // ---- node ladder (L4)

  // A trigger group's stated size: unknown (never 0) when every order is a whole-position TP/SL, and a lower bound
  // when some are (they have no stated size).
  function stopSize(r) {
    if (r && r.sz === null && r.unknown_size_orders) {
      return h("span", { className: "hd-na", title: r.sz_reason || "" }, "unknown (" + intf(r.unknown_size_orders) + " whole-position)");
    }
    if (r && r.sz_lower_bound) return h("span", { title: r.sz_note || "" }, "\u2265 ", zsz(r.sz));
    return zsz(r ? r.sz : null);
  }

  function stopsTitle(st, label) {
    if (!st) return label + "\nno next level is shown after this one, so there is no range to count";
    if (st.available === false) return label + "\n" + (st.loading === true ? "loading: " : "unavailable: ") + (st.reason || "trigger state not usable");
    return label + "\n" + qi(st.orders) + " orders, " + (st.sz === null ? "stated size unknown" : qz(st.sz) + " stated size" +
      (st.sz_lower_bound ? " (a lower bound)" : "")) +
      (st.unknown_size_orders ? "; " + qi(st.unknown_size_orders) + " of the orders have no stated size (whole-position TP/SL)" : "");
  }

  function stopsCell(st) {
    if (!st) return h(Unavailable, { reason: "no next level shown after this one, so there is no range to count", compact: true });
    if (st.available === false) return h(Unavailable, { reason: st.reason || "trigger state not usable", compact: true, loading: st.loading === true });
    if (!isNum(st.orders)) return missing();
    if (st.orders === 0) return h("span", { className: "hd-dim" }, "0");
    return h(Fragment, null, intf(st.orders), h("span", { className: "hd-dim" }, " \u00b7 "),
      st.sz === null && st.unknown_size_orders ? h("span", { className: "hd-na" }, "size unknown") : (isNum(st.sz) ? sz(st.sz) : missing()),
      st.unknown_size_orders ? h("span", { className: "hd-dim" }, " +" + intf(st.unknown_size_orders) + " no size") : null);
  }

  function ageCell(t, bookMs) {
    if (!isNum(t)) return h(Unavailable, { reason: "placement time not in this snapshot", compact: true });
    if (!isNum(bookMs)) return h(Unavailable, { reason: "book time not in this snapshot", compact: true });
    return dur(bookMs - t);
  }

  function NodeLadderTable(props) {
    const lad = props.lad;
    const limit = props.limit || 1000;
    const asks = (lad.asks || []).slice(0, limit);
    const bids = (lad.bids || []).slice(0, limit);
    const labels = lad.labels || {};
    const bt = lad.book_time_ms;
    const boxRef = useRef(null);
    const spreadRef = useRef(null);
    const centredFor = useRef(null);
    useEffect(function () {
      if (centredFor.current === props.centreKey) return;
      const box = boxRef.current;
      const row = spreadRef.current;
      if (box && row) {
        box.scrollTop = Math.max(0, row.offsetTop - box.clientHeight / 2);
        centredFor.current = props.centreKey;
      }
    });
    const rows = [];
    asks.slice().reverse().forEach(function (l, i) { rows.push({ kind: "ask", l: l, key: "a" + i }); });
    rows.push({ kind: "spread", key: "spread" });
    bids.forEach(function (l, i) { rows.push({ kind: "bid", l: l, key: "b" + i }); });
    let maxN = 0;
    bids.concat(asks).forEach(function (l) { if (isNum(l.notional_usd) && l.notional_usd > maxN) maxN = l.notional_usd; });
    const lgT = labels.largest_order_sz || "largest order size at this level";
    const oldT = labels.oldest_order_time_ms || "oldest resting order at this level";
    const stT = labels.stops_to_next_level || "waiting stop/take-profit orders between this level and the next one shown";
    const chT = labels.change_10s || "size changes at this level in the last 10 s";
    const ltT = labels.largest_order_time_ms || "placement time of that same largest order";
    const body = rows.map(function (r) {
      if (r.kind === "spread") {
        return h("tr", { key: r.key, ref: spreadRef, className: "hd-spread-row" },
          h("td", { colSpan: 11, className: "hd-spread-cell" },
            "node book: best bid ", h(DPx, { v: lad.best_bid, className: "hd-bid" }), " \u00b7 best ask ", h(DPx, { v: lad.best_ask, className: "hd-ask" }),
            " \u00b7 mid ", h(DPx, { v: lad.mid }), isNum(bt) ? " \u00b7 book time " + hmsms(bt) + " UTC" : " \u00b7 book time not in snapshot"));
      }
      const l = r.l;
      const ch = l.change_10s || {};
      const w = maxN > 0 && isNum(l.notional_usd) ? Math.max(1, Math.round(l.notional_usd / maxN * 100)) : 0;
      return h("tr", { key: r.key },
        h("td", { className: cx("hd-r", r.kind === "bid" ? "hd-bid" : "hd-ask") }, h(DPx, { v: l.px })),
        h("td", { className: "hd-r" }, isNum(l.total_sz) ? sz(l.total_sz) : missing()),
        h("td", { className: "hd-r hd-barcell", title: isNum(l.notional_usd) ? usdFull(l.notional_usd) : undefined },
          h("span", { className: cx("hd-bar", r.kind === "bid" ? "hd-bar-bid" : "hd-bar-ask"), style: { width: w + "%" }, "aria-hidden": "true" }),
          h("span", { className: "hd-barval" }, isNum(l.notional_usd) ? usd(l.notional_usd) : missing())),
        h("td", { className: "hd-r" }, isNum(l.orders) ? intf(l.orders) : missing()),
        h("td", { className: "hd-r", title: lgT + (isNum(l.largest_order_time_ms) ? "\n" + ltT + ": " + dateTime(l.largest_order_time_ms) : "") },
          isNum(l.largest_order_sz) ? sz(l.largest_order_sz) : missing()),
        h("td", { className: "hd-r", title: oldT + (isNum(l.oldest_order_time_ms) ? ": placed " + dateTime(l.oldest_order_time_ms) + ", age at book time" : "") },
          ageCell(l.oldest_order_time_ms, bt)),
        h("td", { className: "hd-r", title: stopsTitle(l.stops_to_next_level, stT) }, stopsCell(l.stops_to_next_level)),
        CHANGE_KEYS.map(function (k) {
          return h("td", { key: k, className: "hd-r hd-chg-" + k, title: k + " in the last 10 s\n" + chT }, zsz(ch[k]));
        }));
    });
    return h("div", { className: "hd-scroll hd-nladder-scroll", ref: boxRef, style: props.maxHeight ? { maxHeight: props.maxHeight } : undefined },
      h("table", { className: "hd-table hd-ladder hd-nladder" },
        h("thead", null, h("tr", null,
          h("th", { scope: "col", className: "hd-r" }, "Price"),
          h("th", { scope: "col", className: "hd-r" }, "Size"),
          h("th", { scope: "col", className: "hd-r" }, "Notional"),
          h("th", { scope: "col", className: "hd-r", title: "resting orders at this level in the node's book" }, "Orders"),
          h("th", { scope: "col", className: "hd-r hd-th-wide", title: lgT + "; " + ltT }, lgT),
          h("th", { scope: "col", className: "hd-r hd-th-wide", title: oldT + ", as an age at the book time" }, oldT + " (age)"),
          h("th", { scope: "col", className: "hd-r hd-th-wide", title: stT }, "Stops to next level (orders \u00b7 size)"),
          CHANGE_KEYS.map(function (k) {
            return h("th", { key: k, scope: "col", className: "hd-r hd-chg-" + k, title: chT }, k + " 10 s");
          }))),
        h("tbody", null, body)));
  }

  function NodeLadderPanel(props) {
    const v = props.v;
    const gate = nodeGate(v, "ladder", true);
    const lad = gate ? null : v.ladder;
    const lps = (lad && lad.levels_per_side) || {};
    const labels = (lad && lad.labels) || {};
    return h(Panel, {
      id: "node-ladder", className: "hd-p-nladder", title: "Node ladder (L4, full book)", nodeHook: "node-ladder",
      why: h(Fragment, null,
        h("p", null, "The node's order-level book: each price level's order count, its largest order and its oldest order, the waiting triggers up to the next level, and lifecycle-labelled size changes over 10 s. Separate from the public aggregated ladder."),
        h("p", null, h("b", null, "Largest order size at this level and oldest resting order at this level are two separate statistics, not one order's size and age."),
          labels.change_10s ? " Changes: " + labels.change_10s + "." : "",
          labels.stops_to_next_level ? " Stops: " + labels.stops_to_next_level + "." : "")),
      badges: h(NodeProv, { v: v, what: "L4 book" }),
      status: h(NodeStatus, { v: v, fams: ["book", "triggers"], extra: h(LateLine, { v: v, fam: "book" }) }),
      flush: true
    },
    // A withheld panel's box already names the family and its reason, so the family notes are shown only with values.
    gate ? null : h(FamNotes, { fams: v && v.families, names: ["book", "triggers"], pad: true }),
    gate ? h("div", { className: "hd-pad" }, gate) : h(NodeLadderTable, { lad: lad, limit: 10, centreKey: g(v, "provenance", "market") }),
    lad ? h("div", { className: "hd-note" },
      "Full book: " + (isNum(lps.bids) ? intf(lps.bids) : "?") + " bid levels, " + (isNum(lps.asks) ? intf(lps.asks) : "?") + " ask levels; the " +
      Math.min(10, Math.max((lad.bids || []).length, (lad.asks || []).length)) + " nearest per side are shown (the snapshot carries " +
      Math.max((lad.bids || []).length, (lad.asks || []).length) + ").") : null);
  }

  // ---- waiting stops (conditional interest)

  function stopKind(k) { return k === "take_profit" ? "take profit" : (k ? String(k).replace(/_/g, " ") : "kind not in snapshot"); }

  function SizeCheckCell(props) {
    const r = props.r;
    const lg = r.largest_order;
    if (r.dominated) {
      return h("td", { className: "hd-sizecheck" },
        h("b", null, r.size_check || "one order is most of this band's stated size"),
        lg ? h("span", null, ": " + qz(lg.sz) + " of " + qz(r.sz) + " ") : null,
        lg && lg.user ? h(Addr, { address: lg.user }) : null);
    }
    if (!lg) return h("td", { className: "hd-dim" }, r.orders > 0 ? "no stated size" : "none");
    return h("td", { className: "hd-dim", title: lg.user || undefined },
      "largest " + qz(lg.sz) + (isNum(lg.share_pct) ? " (" + pct(lg.share_pct, 0) + ")" : ""));
  }

  function stopCells(r) {
    return [
      h("td", { key: "o", className: "hd-r" }, isNum(r.orders) ? intf(r.orders) : missing()),
      h("td", { key: "z", className: "hd-r" }, stopSize(r)),
      h("td", { key: "u", className: "hd-r" }, isNum(r.unknown_size_orders) ? (r.unknown_size_orders ? intf(r.unknown_size_orders) : h("span", { className: "hd-dim" }, "0")) : missing()),
      h(SizeCheckCell, { key: "c", r: r })
    ];
  }

  function StopsBody(props) {
    const px = props.fmt || dpx;      // the Stop map's price rule when given; other panels keep dpx
    const st = props.st;
    const rows = st.rows || [];
    const out = st.outside || {};
    const acc = st.accounted || {};
    const ex = st.excluded_by_engine || {};
    const ref = Number(st.ref_px);
    const flagged = rows.filter(function (r) { return r.dominated; }).length;
    const body = [];
    let divided = !(st.ref_px && isFinite(ref));
    rows.forEach(function (r, i) {
      if (!divided && isFinite(Number(r.hi)) && Number(r.hi) <= ref) {
        divided = true;
        body.push(h("tr", { key: "ref", className: "hd-ref-row" }, h("td", { colSpan: 7 }, "reference price ", h(DPx, { v: st.ref_px, fmt: props.fmt }), " (node book mid)")));
      }
      body.push(h("tr", { key: i, className: r.dominated ? "hd-dominated" : undefined },
        h("td", null, h(DPx, { v: r.lo, fmt: props.fmt }), "\u2013", h(DPx, { v: r.hi, fmt: props.fmt })),
        h("td", null, stopKind(r.kind)),
        h("td", { className: r.side === "B" ? "hd-bid" : "hd-ask" }, orderSide(r.side)),
        stopCells(r)));
    });
    const outside = [["below", "below " + (px(st.lo) || "the range")], ["above", "above " + (px(st.hi) || "the range")],
      ["no_reference_price", "no reference price"]];
    const accOk = isNum(acc.waiting_triggers) && acc.waiting_triggers === acc.placed;
    const head = function (first) {
      return h("thead", null, h("tr", null,
        h("th", { scope: "col", colSpan: first ? 1 : 3 }, first ? "Band" : "Outside the rows"),
        first ? h("th", { scope: "col" }, "Kind") : null,
        first ? h("th", { scope: "col" }, "Side") : null,
        h("th", { scope: "col", className: "hd-r" }, "Orders"),
        h("th", { scope: "col", className: "hd-r", title: "sum of the orders' stated sizes" }, "Stated size"),
        h("th", { scope: "col", className: "hd-r", title: "whole-position TP/SL orders: no stated size, counted here" }, "No stated size"),
        h("th", { scope: "col", title: st.size_check_rule || "" }, "Size check")));
    };
    return h(Fragment, null,
      h("div", { className: "hd-small" },
        h(KV, { k: "reference" }, st.ref_px ? h(DPx, { v: st.ref_px, fmt: props.fmt }) : h(Unavailable, { reason: st.ref_px_reason || "no reference price, and no reason given", compact: true })),
        h(KV, { k: "bands of" }, dpx(st.width) || "?"),
        h(KV, { k: "rows within" }, isNum(st.range_bps) ? "\u00b1" + num(st.range_bps / 100, 2) + "%" : "?", st.lo && st.hi ? " (" + px(st.lo) + "\u2013" + px(st.hi) + ")" : "")),
      !st.ref_px && st.ref_px_reason ? h(Unavailable, { reason: "reference price: " + st.ref_px_reason, block: true }) : null,
      h("div", { className: flagged ? "hd-sizecheck-sum" : "hd-small hd-dim" },
        flagged ? h(Fragment, null, h("b", null, "Size check: "), intf(flagged) + " of " + intf(rows.length) + " bands are mostly one order (highlighted): most of their stated size is a single order.")
          : "Size check: no band below is mostly one order."),
      h("div", { className: "hd-scroll hd-stops-scroll hd-np-scroll" },
        h("table", { className: "hd-table hd-stops" }, head(true),
          h("tbody", null, body.length ? body : h("tr", null, h("td", { colSpan: 7, className: "hd-dim" }, "No waiting trigger orders within the rows' range."))))),
      h("div", { className: "hd-scroll hd-np-scroll" },
        h("table", { className: "hd-table hd-stops hd-stops-out" }, head(false),
          h("tbody", null, outside.map(function (o) {
            const r = out[o[0]];
            return h("tr", { key: o[0], className: r && r.dominated ? "hd-dominated" : undefined },
              h("td", { colSpan: 3 }, o[1]),
              r ? stopCells(r) : h("td", { colSpan: 4 }, missing()));
          })))),
      h("div", { className: cx("hd-small", accOk ? null : "hd-tone-text-bad") },
        h("b", null, "Accounted: "), isNum(acc.waiting_triggers) ? intf(acc.waiting_triggers) + " waiting triggers, " : "waiting count not in snapshot, ",
        isNum(acc.placed) ? intf(acc.placed) + " placed" : "placed count not in snapshot",
        accOk ? "" : " (they differ: not every trigger is accounted for)",
        acc.note ? h("span", { className: "hd-dim" }, " \u00b7 " + acc.note) : null),
      h("div", { className: "hd-small" },
        h("b", null, "Excluded by the engine: "),
        "trailing stops " + (isNum(ex.trailing_stops) ? intf(ex.trailing_stops) : "count not in snapshot") +
        " \u00b7 unclassified " + (isNum(ex.unclassified) ? intf(ex.unclassified) : "count not in snapshot"),
        ex.note ? h("span", { className: "hd-dim" }, " \u00b7 " + ex.note) : null),
      st.size_check_rule ? h("div", { className: "hd-note" }, st.size_check_rule + ".") : null);
  }

  function StopsPanel(props) {
    const v = props.v;
    const gate = nodeGate(v, "stops", false);
    const st = gate ? null : v.stops;
    return h(Panel, {
      id: "waiting-stops", className: "hd-p-stops hd-p-stops-node", title: "Waiting stops", nodeHook: "waiting-stops",
      why: h("p", null, "Conditional interest: waiting stop and take-profit orders, which do nothing unless the price reaches them. Rows are price bands around the reference price (the node book mid); a band whose stated size is mostly one order is highlighted."),
      sub: h(Fragment, null, st && st.label ? st.label : null,
        h("span", { className: "hd-venue-check", title: (st && st.venue_check) || "" },
          "Checked against the venue only at restart: during a run, nothing compares this set with the venue's.")),
      badges: h(NodeProv, { v: v, what: "triggers" }),
      status: h(NodeStatus, { v: v, fams: ["triggers", "book"] })
    },
    gate ? null : h(FamNotes, { fams: v && v.families, names: ["triggers", "book"] }),
    gate || h(StopsBody, { st: st }));
  }

  // ---- wall watch

  // Both tables share one column grid (Kevin, Nov 11: the columns lined up badly and the headings differed): the same
  // nine columns in the same order at the same fixed widths, so a current wall and a gone one read down the same
  // lines. Only the time column holds something different, so only its heading differs: a current wall shows when
  // its order was placed (and its age at the book time); a gone wall shows the span it was seen as a wall. The
  // "unknown" size is no longer a column: it is appended to the outcome cell when it is non-zero, with the Labels
  // line's definition in its title.
  const WALL_COL_PX = [52, 84, 90, 84, 280, 90, 90, 136, null];     // null: the last column takes what is left, so the numbers stay together
  function wallCols() {
    return h("colgroup", null, WALL_COL_PX.map(function (w, i) { return h("col", { key: i, style: w ? { width: w + "px" } : undefined }); }));
  }
  function wallHead(t) {
    return h("thead", null, h("tr", null,
      h("th", { scope: "col" }, "Side"), h("th", { scope: "col", className: "hd-r" }, "Price"),
      h("th", { scope: "col", className: "hd-r", title: t.sizeTitle }, "Size"), h("th", { scope: "col", className: "hd-r" }, "Notional"),
      h("th", { scope: "col" }, "Outcome"),
      h("th", { scope: "col", className: "hd-r" }, "Absorbed"), h("th", { scope: "col", className: "hd-r" }, "Pulled"),
      h("th", { scope: "col", title: t.timeTitle }, t.timeLabel), h("th", { scope: "col" }, "Trader")));
  }
  function wallUnknown(v, labels) {
    if (!isNum(v) || v === 0) return null;
    return h("span", { className: "hd-dim", title: labels || "unknown: no lifecycle record explains the change" }, " \u00b7 " + sz(v) + " unknown");
  }

  function WallsBody(props) {
    const wl = props.wl;
    const bt = props.bookMs;
    const cur = wl.current || [];
    const gone = wl.recently_gone || [];
    const none = function (text) { return h("tr", null, h("td", { colSpan: 9, className: "hd-dim" }, text)); };
    return h(Fragment, null,
      h("div", { className: "hd-small" }, h("b", null, "Definition: "), wl.definition || "not in snapshot",
        isNum(wl.observed_since_ms) ? h("span", { className: "hd-dim" }, " \u00b7 observed since " + hmsms(wl.observed_since_ms) + " UTC") : null),
      h("div", { className: "hd-subhead" }, "Current walls"),
      h("div", { className: "hd-scroll hd-np-walls-scroll hd-np-scroll" },
        h("table", { className: "hd-table hd-walls hd-np-walls" }, wallCols(),
          wallHead({ timeLabel: "Placed (UTC)", timeTitle: "when the order was placed (UTC), and its age at the book time", sizeTitle: "the order's resting size at the book time" }),
          h("tbody", null, cur.length ? cur.map(function (w) {
            return h("tr", { key: w.oid, title: "order " + w.oid + (isNum(w.first_seen_ms) ? "\nfirst seen as a wall " + dateTime(w.first_seen_ms) : "") },
              h("td", { className: w.side === "B" ? "hd-bid" : "hd-ask" }, bookSide(w.side)),
              h("td", { className: "hd-r" }, h(DPx, { v: w.px })),
              h("td", { className: "hd-r" }, isNum(w.sz) ? sz(w.sz) : missing()),
              h("td", { className: "hd-r" }, isNum(w.notional_usd) ? usd(w.notional_usd) : missing()),
              h("td", { className: "hd-wall-outcome", title: "still resting at the book time" }, "resting", wallUnknown(w.unknown_sz, wl.labels)),
              h("td", { className: "hd-r" }, zsz(w.absorbed_sz)), h("td", { className: "hd-r" }, zsz(w.pulled_sz)),
              h("td", { className: "hd-np-time", title: isNum(w.placed_ms) ? dateTime(w.placed_ms) : undefined },
                whenAt(w.placed_ms, bt), isNum(w.placed_ms) && isNum(bt) ? h("span", { className: "hd-dim" }, " (" + dur(bt - w.placed_ms) + ")") : null),
              h("td", null, h(Addr, { address: w.user })));
          }) : none("No order meets the definition right now.")))),
      h("div", { className: "hd-subhead" }, "Recently gone",
        h("span", { className: "hd-np-subnote" }, "size: the peak while it was a wall \u00b7 notional: not in the snapshot once a wall has gone")),
      h("div", { className: "hd-scroll hd-walls-gone hd-np-walls-scroll hd-np-scroll" },
        h("table", { className: "hd-table hd-walls hd-np-walls" }, wallCols(),
          wallHead({ timeLabel: "Seen (UTC)", timeTitle: "first seen as a wall to when it left the list (UTC)", sizeTitle: "the order's peak size while it was a wall" }),
          h("tbody", null, gone.length ? gone.map(function (w, i) {
            const o = w.outcome || {};
            return h("tr", { key: w.oid + ":" + i, title: "order " + w.oid },
              h("td", { className: w.side === "B" ? "hd-bid" : "hd-ask" }, bookSide(w.side)),
              h("td", { className: "hd-r" }, h(DPx, { v: w.px })),
              h("td", { className: "hd-r" }, isNum(w.peak_sz) ? sz(w.peak_sz) : missing()),
              h("td", { className: "hd-r" }, isNum(w.notional_usd) ? usd(w.notional_usd) : null),     // the plugin serves no notional for a gone wall: an empty cell
              h("td", { className: "hd-wall-outcome" }, o.label || h(Unavailable, { reason: "outcome not in snapshot", compact: true }), wallUnknown(o.unknown_sz, wl.labels)),
              h("td", { className: "hd-r" }, zsz(o.absorbed_sz)), h("td", { className: "hd-r" }, zsz(o.pulled_sz)),
              h("td", { className: "hd-np-time" }, hms(w.first_seen_ms) + "\u2013" + hms(w.left_ms)),
              h("td", null, h(Addr, { address: w.user })));
          }) : none("None has left the list in the observed window.")))),
      wl.labels ? h("div", { className: "hd-note" }, h("b", null, "Labels: "), wl.labels + ".") : null);
  }

  function WallsPanel(props) {
    const v = props.v;
    const gate = nodeGate(v, "walls", true);
    return h(Panel, {
      id: "wall-watch", className: "hd-p-walls hd-p-walls-node", title: "Wall watch", nodeHook: "wall-watch",
      why: h("p", null, "The largest single resting orders near the price (node book, order level), and what happened to each one that left."),
      badges: h(NodeProv, { v: v, what: "L4 orders" }),
      status: h(NodeStatus, { v: v, fams: ["book"], extra: h(LateLine, { v: v, fam: "book" }) })
    },
    gate ? null : h(FamNotes, { fams: v && v.families, names: ["book"] }),
    gate || h(WallsBody, { wl: v.walls, bookMs: g(v, "book", "book_time_ms") }));
  }

  // ---- node tape (fills, with flags)

  function effectText(r) {
    const e = r.taker_effect;
    if (!e) return h(Unavailable, { reason: r.taker_effect_unavailable || "the taker's position effect isn't in this snapshot", compact: true });
    const keys = ["new_long", "cover", "new_short", "exit"].filter(function (k) { return isNum(e[k]); });
    const nz = keys.filter(function (k) { return e[k] !== 0; });
    return (nz.length ? nz : keys).map(function (k) { return k.replace("_", " ") + " " + sz(e[k]); }).join(" \u00b7 ") || "no effect fields";
  }

  function Flags(props) {
    const f = props.flags || [];
    if (!f.length) return h("span", { className: "hd-dim" }, "none");
    return h(Fragment, null, f.map(function (x) {
      return h("span", { key: x, className: "hd-flag hd-tone-" + (FLAG_TONE[x] || "dim") }, x);
    }));
  }

  // ---- Stop and liquidity map (node triggers against the full book; Kevin's stop and liquidity map report): per 0.5 %
  // band out to 10 % on each side, the resting depth from the thinning panel beside the waiting triggers that would
  // fire into it, the walk ratio (the band's trigger notional over the depth at and beyond it), the plugin's cluster
  // sentences quoted verbatim, the exclusions it counted and the census of the waiting set. Everything is
  // market.node.live.stops.{map, clusters, exclusions, census} and thinning (schema 1.3.0); nothing is computed here.
  // Every notional and ratio is a lower bound where orders report no size; a null is shown with its reason, never 0.
  function walkPct(v) { return !isNum(v) ? "?" : (v > 0 && v < 0.005) ? "<0.01%" : num(v, 2, 2) + "%"; }     // two decimals (release 1.0.1): the served 4 significant figures (0.9153, 7.947, 11.41) printed at one width
  function countOf(x) { return isNum(x) ? x : (x && isNum(x.orders) ? x.orders : null); }
  const CAT_LABEL = { sell_stop_on_fall: "sell stops", buy_take_profit_on_fall: "buy take-profits", buy_stop_on_rise: "buy stops", sell_take_profit_on_rise: "sell take-profits" };
  function catText(by) {
    if (!by || typeof by !== "object") return "";
    return Object.keys(by).map(function (k) {
      const c = by[k];
      if (isNum(c)) return (CAT_LABEL[k] || k) + " " + intf(c);
      if (!c || typeof c !== "object" || !isNum(c.orders)) return null;
      return (CAT_LABEL[k] || k) + " " + intf(c.orders) + (isNum(c.notional_usd) ? " (" + (c.lower_bound ? "at least " : "") + usd(c.notional_usd) + ")" : "");
    }).filter(Boolean).join(", ");
  }
  function bandTip(b, th) {
    const w = b.walk || {};
    const lines = [qp(b.band.from_pct, 1) + " to " + qp(b.band.to_pct, 1) + "% " + (b.fires_on === "fall" ? "below" : "above") + " the reference: " + pxCard(b.band.near_px) + " to " + pxCard(b.band.far_px),
      "resting depth in the band " + (th && isNum(th.depth_usd) ? usd(th.depth_usd) : "?") + (th && isNum(th.cumulative_from_price_usd) ? ", from the price out to it " + usd(th.cumulative_from_price_usd) : ""),
      "triggers: " + intf(b.orders) + " orders from " + intf(b.accounts) + " accounts, " + intf(b.unknown_size_orders) + " with no stated size" + (isNum(b.notional_usd) ? "; stated notional " + (b.lower_bound ? "at least " : "") + usd(b.notional_usd) : "; " + (b.notional_reason || "no stated notional")),
      catText(b.by_category)];
    if (b.largest_order && isNum(b.largest_order.notional_usd)) lines.push("largest order " + usd(b.largest_order.notional_usd) + " at " + pxCard(b.largest_order.trigger_px) + (isNum(b.largest_order.share_pct) ? " (" + num(b.largest_order.share_pct, 1, 1) + "% of the band's stated notional)" : ""));
    lines.push(isNum(w.ratio_pct) ? "walk: " + (w.lower_bound ? "at least " : "") + walkPct(w.ratio_pct) + " of the " + usd(w.depth_at_and_beyond_usd) + " resting at and beyond the band" + (isNum(w.depth_between_usd) ? "; " + usd(w.depth_between_usd) + " rests between the price and the band" : "")
      : "walk: " + (w.ratio_reason || "not given"));
    return lines.join("\n");
  }
  function StopMapSide(props) {
    const side = props.side || {};
    const bands = side.bands || [];
    const thBands = (props.th && props.th.bands) || [];
    const isFall = side.fires_on === "fall";
    return h("div", { className: "hd-thin-side hd-smap-side" },
      h("div", { className: "hd-wt-title" }, h("b", { className: isFall ? "hd-ask" : "hd-bid" }, side.label || (isFall ? "Sell-side triggers" : "Buy-side triggers")),
        h("span", { className: "hd-dim", title: typeof side.members === "string" ? side.members : "" }, isFall ? " fire on a fall, into the bids below" : " fire on a rise, into the asks above",
          isNum(side.depth_total_usd) ? " \u00b7 " + usd(side.depth_total_usd) + " resting out to 10%" : "")),
      h("div", { className: "hd-scroll hd-np-scroll" },
        h("table", { className: "hd-table hd-thin hd-smap" },
          h("thead", null, h("tr", null,
            h("th", { scope: "col" }, "Band"), h("th", { scope: "col", className: "hd-r", title: "the edge the move reaches first" }, "From"),
            h("th", { scope: "col", className: "hd-r", title: "resting depth in the band, from the thinning panel" }, "Resting depth"),
            h("th", { scope: "col", className: "hd-r", title: "stated notional of the waiting triggers in the band; a lower bound where orders report no size" }, "Triggers"),
            props.est ? h("th", { scope: "col", className: "hd-r", title: "estimated: the band's whole-position orders at their owners' positions, if triggered now; each band counted as if it fires first; never in the stated figures" }, "Est.") : null,
            h("th", { scope: "col", className: "hd-r", title: "the band's trigger notional over the depth resting at and beyond it, out to 10%" + (props.est ? "; below it, stated plus the estimate over the same depth" : "") }, "Walk"))),
          h("tbody", null, bands.map(function (b, i) {
            const th = thBands[i] && thBands[i].from_pct === b.band.from_pct ? thBands[i] : null;
            const dW = props.depthMax > 0 && th && isNum(th.depth_usd) ? Math.max(th.depth_usd > 0 ? 1 : 0, Math.round(th.depth_usd / props.depthMax * 100)) : 0;
            const tW = props.trigMax > 0 && isNum(b.notional_usd) ? Math.max(b.notional_usd > 0 ? 1 : 0, Math.round(b.notional_usd / props.trigMax * 100)) : 0;
            const w = b.walk || {};
            return h("tr", { key: b.k, className: cx(props.ranked[b.fires_on + ":" + b.k] && "hd-smap-cluster"), title: bandTip(b, th) },
              h("td", null, qp(b.band.from_pct, 1) + "\u2013" + qp(b.band.to_pct, 1) + "%", props.ranked[b.fires_on + ":" + b.k] ? h("span", { className: cx("hd-smap-rank", isFall ? "hd-ask" : "hd-bid") }, " #" + props.ranked[b.fires_on + ":" + b.k]) : null),
              h("td", { className: "hd-r hd-dim" }, h(DPx, { v: b.band.near_px, fmt: pxCard })),
              h("td", { className: "hd-r hd-barcell" },
                h("span", { className: cx("hd-bar", isFall ? "hd-bar-bid" : "hd-bar-ask"), style: { width: dW + "%" }, "aria-hidden": "true" }),
                h("span", { className: "hd-barval" }, th && isNum(th.depth_usd) ? usd(th.depth_usd) : missing())),
              h("td", { className: "hd-r hd-barcell" },
                h("span", { className: cx("hd-bar hd-bar-trig", b.lower_bound && "hd-bar-lb"), style: { width: tW + "%" }, "aria-hidden": "true" }),
                h("span", { className: "hd-barval" }, isNum(b.notional_usd) ? h(Fragment, null, (b.lower_bound ? "\u2265 " : "") + usd(b.notional_usd), h0(b))
                  : h("span", { className: "hd-dim" }, b.orders ? intf(b.orders) + " unsized" : "none"))),
              props.est ? h("td", { className: "hd-r hd-num" }, h(EstCell, { b: b })) : null,
              h("td", { className: "hd-r hd-num" }, isNum(w.ratio_pct) ? (w.lower_bound ? "\u2265 " : "") + walkPct(w.ratio_pct) : h("span", { className: "hd-dim" }, b.orders ? "?" : ""),
                props.est && isNum(w.ratio_pct_est) ? h("div", { className: "hd-dim hd-smap-est", title: w.ratio_est_label || "estimated" }, "\u2248 " + walkPct(w.ratio_pct_est)) : null));
          })))));
  }
  // A band's estimate cell: "~ $37K" with the unknown count, or why there is none; nothing when the band has no
  // whole-position orders.
  function EstCell(props) {
    const e = props.b.estimate;
    if (!e) return h("span", { className: "hd-dim" }, props.b.unknown_size_orders ? "?" : "");
    const unk = isNum(e.unknown_orders) ? e.unknown_orders : 0;
    const why = Object.keys(e.unknown_reasons || {}).map(function (k) { return e.unknown_reasons[k] + " " + k; }).join("; ");
    return h("span", { title: (e.label || "estimated") + (why ? "\nunknown: " + why : "") + (e.outsized ? "\n" + e.outsized.note : "") },
      isNum(e.notional_usd) ? "\u2248 " + usd(e.notional_usd) : (unk ? h("span", { className: "hd-dim" }, "?") : ""),
      unk && isNum(e.notional_usd) ? h("span", { className: "hd-smap-unsized" }, " " + intf(unk) + " unknown") : null,
      e.outsized ? h("span", { className: "hd-tone-text-warn", title: e.outsized.note }, " outsized") : null);
  }
  // The estimate's one line under the clusters (Kevin, Nov 10): what it is as of and how many orders it covers, or
  // the reason there is none, in the quiet style of the rest of the panel.
  function EstimateLine(props) {
    const e = props.e;
    if (!e) return null;
    if (e.available !== true) {
      // A feed without position streams (the common case on an older runner) gets the short line; any other reason
      // is quoted, since it names what to fix.
      const none = /carries no owner positions|no owner position stream/.test(e.reason || "");
      return h("div", { className: "hd-small hd-dim", title: (e.rule || "") + (e.reason ? "\n" + e.reason : "") },
        none ? "Whole-position orders: size unknown; this feed carries no owner positions."
             : "Whole-position orders: size unknown; no position estimate (" + (e.reason || "unavailable") + ").");
    }
    const unk = Object.keys(e.unknown || {}).reduce(function (n, k) { return n + e.unknown[k]; }, 0);
    const why = Object.keys(e.unknown || {}).map(function (k) { return e.unknown[k] + " " + k; }).join("; ");
    return h("div", { className: "hd-small hd-dim", title: (e.rule || "") + "\n" + (e.basis || "") },
      h("b", null, "Estimate: "), intf(e.estimated) + " of " + intf(e.whole_position_orders) + " whole-position orders at their owners' positions, " +
      (e.as_of_note || "if triggered now") + (unk ? "; " + intf(unk) + " unknown (" + why + ")" : "") +
      (e.counted_at_nearer ? "; " + intf(e.counted_at_nearer) + " counted at a nearer trigger" : "") +
      (e.upper_bound ? "; " + intf(e.upper_bound) + " upper bounds" : "") + (e.same_block === false ? "; the two families stand at different blocks" : "") +
      (e.defects ? "; " + intf(e.defects) + " owner(s) missing from the stream (feed defect)" : "") + ".");
  }
  function h0(b) { return b.unknown_size_orders ? h("span", { className: "hd-smap-unsized" }, " " + intf(b.unknown_size_orders) + "/" + intf(b.orders) + " unsized") : null; }
  function Exclusions(props) {
    const ex = props.ex;
    if (!ex) return null;
    if (ex.available === false) return h("div", { className: "hd-small" }, h("b", null, "Exclusions: "), h(Unavailable, { reason: ex.reason || "unavailable", compact: true }));
    // In the plugin's order of classification (each trigger once, first match): the size test comes last, inside the bands.
    const items = [["trailing_stops", "trailing stops"], ["unclassified_by_engine", "unclassified by the engine"], ["implausible_price", "implausible trigger price"],
      ["already_true_at_price", "already true at the price"], ["beyond_range", "beyond 10%"], ["size_outlier", "size outliers"]];
    const acc = ex.accounted || {};
    return h("div", { className: "hd-smap-excl" },
      h("div", { className: "hd-small" }, h("b", null, "Left out of the bands, each trigger once: "), items.map(function (it, i) {
        const x = ex[it[0]];
        if (!x || !isNum(x.orders) || x.orders === 0) return null;
        return h("span", { key: it[0], className: "hd-smap-ex", title: (x.rule || x.reason || "") + (x.by_category ? "\n" + catText(x.by_category) : "") },
          it[1] + " " + intf(x.orders) + (isNum(x.notional_usd) ? " (" + (x.lower_bound ? "\u2265 " : "") + usd(x.notional_usd) + ")" : (x.reason && it[0] === "trailing_stops" ? " (count only)" : "")));
      }).filter(Boolean).reduce(function (acc2, el, i) { return i ? acc2.concat([" \u00b7 ", el]) : [el]; }, []),
        isNum(acc.waiting_triggers) ? h("span", { className: cx("hd-dim", acc.complete === false && "hd-tone-text-bad") }, " \u00b7 accounted " + intf(acc.waiting_triggers) + " waiting = " + intf(acc.in_bands) + " in the bands + " + intf(acc.excluded_here) + " left out" + (acc.complete === false ? " (they differ)" : "")) : null),
      ex.size_outlier && ex.size_outlier.rule ? h("div", { className: "hd-small hd-dim" }, "Size-outlier rule: " + ex.size_outlier.rule) : null);
  }
  // One census count as two cells of the grid below (review of Nov 11): the label dim, the value a mono figure, so the
  // counts line up in columns instead of running on as inline pairs (style.css .hd-smap-kvs).
  function censusKv(label, v, reason, title) {
    return h(Fragment, null,
      h("span", { className: "hd-smap-cen-k hd-dim" }, label),
      h("b", { className: "hd-smap-cen-v hd-num" }, v !== null && v !== undefined ? h("span", { title: title || undefined }, v) : h(Unavailable, { reason: reason || "not in snapshot", compact: true })));
  }
  function Census(props) {
    const c = props.c;
    if (!c) return null;
    const bv = c.bands_view || null;
    const st = c.snapshot_totals || null;
    const ew = c.executable_within_10pct;
    const w10 = countOf(c.within_10pct), out = countOf(c.outside), u10 = countOf(c.unsized_within_10pct);
    return h("div", { className: "hd-smap-census" },
      h("div", { className: "hd-subhead" }, c.label || "Census of the waiting set"),
      h("div", { className: "hd-small hd-smap-kvs" },
        censusKv("waiting triggers", isNum(c.triggers_total) ? intf(c.triggers_total) : null, c.triggers_total_reason, isNum(c.triggers_through_seq) ? "through seq " + c.triggers_through_seq : null),
        censusKv("with no stated size", isNum(c.unsized_total) ? intf(c.unsized_total) : null, c.unsized_total_reason),
        censusKv("within \u00b110% (engine's bands view)", isNum(w10) ? intf(w10) + (isNum(u10) ? ", " + intf(u10) + " unsized" : "") : null, c.within_10pct_reason, bv ? "ref " + (props.fmt || dpx)(bv.ref_px) + (isNum(bv.block) ? " at block " + bv.block : "") : null),
        censusKv("outside \u00b110%", isNum(out) ? intf(out) : null, c.outside_reason, bv && bv.outside ? intf(countOf(bv.outside.below)) + " below, " + intf(countOf(bv.outside.above)) + " above" : null),
        censusKv("executable orders now", isNum(c.executable_orders_total) ? intf(c.executable_orders_total) : null, c.executable_orders_total_reason),
        censusKv("executable within \u00b110%", ew && isNum(ew.orders) ? intf(ew.orders) : null, c.executable_within_10pct_reason, ew ? "ref " + (props.fmt || dpx)(ew.ref_px) + " (" + (ew.ref_px_source || "") + ")" : null),
        censusKv("executable per trigger, now", isNum(c.executable_to_trigger_ratio) ? num(c.executable_to_trigger_ratio, 2, 2) : null, c.executable_to_trigger_ratio_reason),
        censusKv("snapshot totals", st ? intf(g(st, "book", "total_orders")) + " orders / " + intf(g(st, "triggers", "total_triggers")) + " triggers = " + (isNum(st.executable_to_trigger_ratio) ? num(st.executable_to_trigger_ratio, 2, 2) : "?") : null, c.snapshot_totals_reason, st ? (isNum(g(st, "book", "block")) ? "book snapshot at block " + g(st, "book", "block") : "") + (st.note ? "\n" + st.note : "") : null)),
      c.note ? h("div", { className: "hd-small hd-dim" }, c.note) : null);
  }
  function thinMax(th) {
    let maxV = 0;
    [th && th.bids_below, th && th.asks_above].forEach(function (sd) {
      ((sd && sd.bands) || []).forEach(function (b) { if (isNum(b.usd_per_1_price) && b.usd_per_1_price > maxV) maxV = b.usd_per_1_price; });
    });
    return maxV;
  }
  // The last accepted value, replaced at most every `ms` (review of Nov 11): the stop map's sentences and tables
  // changed with every tick, too fast to read. The first value shows at once; a new `key` (another market, or the
  // data going away or coming back) resets at once, so an outage or a recovery is never held back.
  function useHeld(value, ms, key) {
    const ref = useRef(null);
    const now = Date.now();
    const avail = value !== null && value !== undefined;
    const cur = ref.current;
    if (!cur || cur.key !== key || cur.avail !== avail || now - cur.at >= ms) ref.current = { value: value, at: now, key: key, avail: avail };
    return ref.current.value;
  }
  function StopMapPanel(props) {
    const v = props.v;
    const gate = nodeGate(v, "stops", false);
    // The body's figures (clusters, estimate, band tables, sharpest drops) are held for 10 s; the chips, badges and
    // ages above them keep ticking from the live `v`. The map's and the thinning's availability are part of the key.
    const live = gate ? null : { stops: v.stops, thinning: v.thinning };
    const mpOk = !!(live && live.stops && live.stops.map && live.stops.map.available !== false);
    const thOk = !!(live && live.thinning && live.thinning.available !== false);
    const held = useHeld(live, 10000, (props.market || "") + (mpOk ? "|map" : "|nomap") + (thOk ? "+thin" : ""));
    const st = held ? held.stops : null;
    const mp = st && st.map;
    const th = held ? held.thinning : null;
    const ok = !gate && mp && mp.available !== false;
    let depthMax = 0, trigMax = 0;
    const ranked = {};
    if (ok) {
      [g(th, "bids_below", "bands"), g(th, "asks_above", "bands")].forEach(function (bs) { (bs || []).forEach(function (b) { if (isNum(b.depth_usd) && b.depth_usd > depthMax) depthMax = b.depth_usd; }); });
      ["fall", "rise"].forEach(function (k) { ((mp.sides[k] || {}).bands || []).forEach(function (b) { if (isNum(b.notional_usd) && b.notional_usd > trigMax) trigMax = b.notional_usd; }); });
      (st.clusters || []).forEach(function (c) { ranked[c.fires_on + ":" + c.k] = c.rank; });
    }
    const rules = (ok && mp.rules) || {};
    return h(Panel, {
      id: "stop-map", className: "hd-p-smap", title: "Stop and liquidity map (node triggers against the full book)", nodeHook: "stop-map thinning",
      why: h(Fragment, null,
        h("p", null, "Per 0.5% band out to 10% on each side of the node book mid: the resting depth in the band (the thinning panel's own bands, so the two never disagree on an edge) " +
          "beside the waiting trigger orders that would fire into it, sell-side triggers below the price and buy-side triggers above. The walk column is the band's trigger notional " +
          "over everything resting at and beyond it out to 10%, the share of that liquidity the triggers could walk through if they all fired. The two largest bands per side are the " +
          "clusters, quoted as the plugin wrote them. Where orders report no size (whole-position stops and take-profits), every money figure and ratio is a lower bound and says so; " +
          "a band whose orders are all unsized shows no number, never a 0. This is a census of the engine's memory at the book time, not a history scan, and nothing here is a liquidation level."),
        ok ? h("p", { className: "hd-dim" }, [rules.band, rules.notional, rules.walk, rules.clusters, rules.accounts].filter(Boolean).join(" ")) : null),
      // A muted caption, not a lateness line: the census sentence, the block, and that the figures are held 10 s at a
      // time (useHeld above); the panel's as-of line is the status row's LateLine.
      sub: h("span", { className: "hd-dim" }, [ok && mp.as_of ? mp.as_of.note : null, ok && mp.as_of && isNum(mp.as_of.block) ? "block " + mp.as_of.block : null, "updated in 10 s steps"].filter(Boolean).join(" \u00b7 ")),
      badges: h(NodeProv, { v: v, what: "triggers + L4 book" }),
      status: h(NodeStatus, { v: v, fams: ["triggers", "book", "bands"], extra: h(LateLine, { v: v, fam: "book" }) })
    },
    gate ? null : h(FamNotes, { fams: v && v.families, names: ["triggers", "book"] }),
    gate ? gate : h(Fragment, null,
      ok ? h("div", { className: "hd-small" },
        h(KV, { k: "reference" }, h(DPx, { v: mp.ref_px, fmt: pxCard }), h("span", { className: "hd-dim" }, " " + (mp.ref_px_rule || "node book mid"))),
        h(KV, { k: "bands" }, (isNum(mp.band_pct) ? pct(mp.band_pct, 1) : "0.5%") + " out to " + (isNum(mp.out_to_pct) ? pct(mp.out_to_pct, 0) : "10%")),
        isNum(g(mp, "as_of", "book_time_ms")) ? h(KV, { k: "book time" }, hmsms(mp.as_of.book_time_ms) + " UTC") : null)
        : h(Unavailable, { reason: (mp && mp.reason) || "stop map not in this snapshot", block: true }),
      // The liquidity thinning's two sharpest-drop lines live here now (Kevin, Nov 10: one map instead of three tables);
      // its per-band tables are behind the fold further down.
      th && th.available !== false ? h("div", { className: "hd-thin-pair hd-smap-drops" },
        h(ThinDrop, { d: g(th, "bids_below", "sharpest_drop"), side: "bid", fmt: pxCard }),
        h(ThinDrop, { d: g(th, "asks_above", "sharpest_drop"), side: "ask", fmt: pxCard })) : null,
      h("div", { className: "hd-subhead" }, "Clusters"),
      // Each cluster on its own two-column row (review of Nov 11): the rank in a fixed column, coloured like its side's
      // title, and the sentence wrapping under itself.
      st.clusters && st.clusters.length ? h("ol", { className: "hd-smap-clusters hd-smap-ranked" }, st.clusters.map(function (c) {
        return h("li", { key: c.fires_on + ":" + c.k, title: bandTip(c, null) },
          h("span", { className: cx("hd-smap-rank", c.fires_on === "fall" ? "hd-ask" : "hd-bid") }, "#" + c.rank), h("span", null, c.text));
      })) : h("div", { className: "hd-small hd-dim" }, st.clusters_reason || (st.clusters ? "No band has a stated notional, so nothing ranks." : "clusters not in this snapshot")),
      // The whole-position estimate (Kevin, Nov 10): facts rank; when the estimate's largest band differs, the plugin's
      // one sentence per side is quoted; the basis line says what the estimate is as of, or why there is none.
      (st.clusters_by_estimate || []).length ? h("ul", { className: "hd-smap-clusters hd-smap-byest" }, st.clusters_by_estimate.map(function (x) {
        return h("li", { key: x.fires_on + ":" + x.k, className: "hd-dim" }, x.text);
      })) : null,
      h(EstimateLine, { e: st.estimate }),
      ok ? h("div", { className: "hd-thin-pair hd-smap-pair" },
        h(StopMapSide, { side: mp.sides.fall, th: th && th.bids_below, depthMax: depthMax, trigMax: trigMax, ranked: ranked, est: !!(st.estimate && st.estimate.available) }),
        h(StopMapSide, { side: mp.sides.rise, th: th && th.asks_above, depthMax: depthMax, trigMax: trigMax, ranked: ranked, est: !!(st.estimate && st.estimate.available) })) : null,
      ok ? h("div", { className: "hd-small hd-dim" }, "Bars: resting depth to the largest band on either side; triggers to the largest stated trigger notional; a hatched trigger bar is a lower bound (some orders in it report no size). Hover a row for its categories, largest order and depths.") : null,
      // The accounted line stays visible; the exclusions' detail and the census sit behind one fold (Kevin, Nov 10).
      (function () {
        const acc = st.exclusions && st.exclusions.accounted;
        return acc && isNum(acc.waiting_triggers) ? h("div", { className: cx("hd-small", acc.complete === false && "hd-tone-text-bad") },
          h("b", null, "Accounted: "), intf(acc.waiting_triggers) + " waiting triggers = " + intf(acc.in_bands) + " in the bands + " + intf(acc.excluded_here) + " left out" + (acc.complete === false ? " (they differ)" : "")) : null;
      })(),
      h("div", { className: "hd-smap-folds" },
        st.exclusions || st.census ? h(Why, { className: "hd-smap-fold", label: "exclusions and census" }, h(Exclusions, { ex: st.exclusions }), h(Census, { c: st.census, fmt: pxCard })) : null,
        th && th.available !== false ? h(Why, { className: "hd-smap-fold", label: "resting depth per band, $ per $1 of price" },
          h("div", { className: "hd-thin-pair" },
            h(ThinSide, { s: th.bids_below, side: "bid", maxV: thinMax(th) }),
            h(ThinSide, { s: th.asks_above, side: "ask", maxV: thinMax(th) }))) : null,
        // The waiting stops rows (the former panel), behind a fold (Kevin, Nov 10): the map supersedes them.
        st.rows ? h(Why, { className: "hd-smap-fold", label: "waiting stops by band" }, h(StopsBody, { st: st, fmt: pxCard })) : null),
      mp && mp.venue_check ? h("div", { className: "hd-small hd-venue-check" }, mp.venue_check) : null));
  }

  // ---- What the node sees (Kevin, Nov 10): the plugin's own sentences from the node data, on the Desk page where a
  // trader reads first: the order flow map's readings, the largest stop cluster on each side, the largest resting
  // orders near the price with who placed them and when, and the Watch verdict. Every line is served text or served
  // fields in words; nothing is computed here. Only with a node feed.
  function NodeBrief(props) {
    const v = props.node;
    const r = props.resp;
    const name = props.m.market;
    if (!v || v.available === false) return null;
    const fm = v.flow_map;
    const readings = fm && fm.available !== false && Array.isArray(fm.readings) ? fm.readings : [];
    const st = v.stops;
    const clusters = st && Array.isArray(st.clusters) ? st.clusters.filter(function (c) { return c.rank === 1; }) : [];
    const wl = v.walls;
    const bt = wl && isNum(wl.book_time_ms) ? wl.book_time_ms : (v.book && isNum(v.book.book_time_ms) ? v.book.book_time_ms : null);
    const walls = wl && Array.isArray(wl.current) ? wl.current.slice().sort(function (a, b) { return (b.placed_ms || 0) - (a.placed_ms || 0); }).slice(0, 3) : [];
    const w = g(r, "deck", name, "watch");
    const verdict = w && w.verdict;
    const lines = [];
    readings.forEach(function (x, i) { lines.push({ k: i === 0 ? "order flow, 2 h" : "", t: x.text }); });
    clusters.forEach(function (c, i) { lines.push({ k: i === 0 ? "stop clusters" : "", t: c.text }); });
    (st && Array.isArray(st.clusters_by_estimate) ? st.clusters_by_estimate : []).forEach(function (x, i) {
      lines.push({ k: clusters.length || i ? "" : "stop clusters", t: x.text });     // the plugin's own sentence, when the estimate's largest band differs
    });
    walls.forEach(function (o, i) {
      lines.push({ k: i === 0 ? "large resting orders" : "", el: h(Fragment, null,
        h("span", { className: o.side === "B" ? "hd-bid" : "hd-ask" }, bookSide(o.side)), " " + (isNum(o.sz) ? sz(o.sz) : "?") + " (" + (isNum(o.notional_usd) ? usd(o.notional_usd) : "?") + ") at ",
        h(DPx, { v: o.px }), " by ", h(Addr, { address: o.user }),
        isNum(o.placed_ms) ? ", placed " + (isNum(bt) ? dur(bt - o.placed_ms) + " ago" : "at " + hms(o.placed_ms) + "Z") : "",
        isNum(o.absorbed_sz) || isNum(o.pulled_sz) ? h(Fragment, null, " \u00b7 absorbed ", zsz(o.absorbed_sz), ", pulled ", zsz(o.pulled_sz)) : null) });
    });
    if (verdict) lines.push({ k: "watch", el: h(Fragment, null, h("span", { className: "hd-chip hd-tone-" + (WATCH_TONE[verdict.tone] || "dim") }, verdict.label), " " + verdict.text) });
    const late = lateNote(v, "book") || lateNote(v, "flow", "fills");
    // Under "no new snapshot" or a silent feed the node isn't the one behind, so the clause about it is left out.
    const lf = lateNote(v, "book") ? g(v, "families", "book") : g(v, "families", "flow");
    const quiet = !!(lf && (isNum(lf.screen_lag_ms) || isNum(lf.silent_ms)));
    if (late && lines.length) lines.push({ k: "node feed", el: h("span", { className: "hd-late" }, late + (!quiet ? "; the node information can run behind, especially in busy sessions" : "")) });
    // With the node families lapsed, the card says so in one line rather than disappearing (the screen keeps its shape).
    if (!lines.length) {
      const why = (fm && fm.available === false && fm.reason) || (st && st.available === false && st.reason) || (v.families && v.families.book && v.families.book.reason) || null;
      if (!why) return null;
      // A snapshot the plugin still expects (loading) says so in the info tone; a lapse says what there is nothing for.
      const ld = !!((fm && fm.available === false && fm.loading === true) || (st && st.available === false && st.loading === true) || g(v, "families", "book", "loading") === true);
      lines.push({ k: "node feed", el: ld ? h(Unavailable, { reason: why, loading: true }) : h("span", { className: "hd-dim" }, "nothing to show right now: " + why) });
    }
    // Folded (the owner, Nov 10): the one line a trader scans, the Watch verdict (else the first line), with the feed's
    // delay after it; EXPAND in the head shows the whole brief.
    const open = props.open === true;
    let shown = lines;
    if (!open) {
      const pick = lines.filter(function (ln) { return ln.k === "watch"; })[0] || lines[0];
      shown = [late && pick.k !== "node feed"
        ? { k: pick.k, el: h(Fragment, null, pick.el || pick.t, h("span", { className: "hd-late" }, " \u00b7 " + late)) }
        : pick];
    }
    return h(Panel, {
      id: "node-brief", className: "hd-p-brief", title: "What the node sees \u00b7 " + name, label: "What the node sees",
      why: h("p", null, "Sentences the plugin writes from the node's own order-level data: the order flow map's readings over the last two hours " +
        "(each fill placed by what it did to the taker's position), the largest waiting-trigger cluster on each side with its lower-bound " +
        "wording, the largest single resting orders near the price with who placed them and when (public addresses; the plugin never guesses " +
        "who owns one), and the Watch verdict. Descriptions, not signals, and nothing here is a liquidation level. The full " +
        "panels are on the Node page."),
      badges: h(NodeProv, { v: v, what: "fills + triggers + book" }),
      open: open, onToggle: props.onToggle
    },
    h("div", { className: "hd-brief" }, shown.map(function (ln, i) {
      return h("div", { key: i, className: "hd-brief-row" }, h("span", { className: "hd-brief-k" }, ln.k), h("span", { className: "hd-brief-t" }, ln.el || ln.t));
    })),
    open ? h("div", { className: "hd-notes-foot" }, "Descriptions, not signals. ",
      props.onNode ? h("button", { type: "button", className: "hd-btn hd-btn-xs hd-btn-quiet", onClick: props.onNode }, "open the Node page") : null) : null);
  }

  // ---- Order Flow Map (node fills; Kevin's order-flow map report): eight clock-aligned 15-minute buckets of taker
  // flow, buys up and sells down, each split by what the fill did to the taker's own position (opened risk solid,
  // closed risk faded, flips striped), the account shares and the plugin's readings quoted verbatim. Everything is
  // market.node.live.flow_map (schema 1.3.0 node.flow_map); nothing is scaled, filled in or computed here.
  function hm(t) { const s = isoOf(t); return s ? s.slice(11, 16) : "?"; }
  function ofmSeg(cls, v, scale) {
    if (!isNum(v) || v <= 0 || !(scale > 0)) return null;
    return h("i", { className: cls, style: { flexBasis: (v / scale * 100).toFixed(2) + "%" } });
  }
  function ofmTip(b) {
    const lines = [hm(b.start_ms) + " to " + hm(b.end_ms) + " UTC" + (b.in_progress ? " (in progress)" : ""),
      "buy " + usd(b.buy_usd) + " = open long " + usd(b.open_long_usd) + " + close short " + usd(b.close_short_usd) + " + flips to long " + usd(b.flip_to_long_usd),
      "sell " + usd(b.sell_usd) + " = close long " + usd(b.close_long_usd) + " + open short " + usd(b.open_short_usd) + " + flips to short " + usd(b.flip_to_short_usd),
      "net " + usd(b.net_usd, true) + " \u00b7 risk added " + usd(b.risk_added_usd) + " \u00b7 risk removed " + usd(b.risk_removed_usd),
      intf(b.fills) + " fills, " + intf(b.accounts) + " taker accounts" + (isNum(b.top_account_share_pct) ? ", top account " + num(b.top_account_share_pct, 1, 1) + "%" : "") +
        (b.unclassified_fills ? ", " + intf(b.unclassified_fills) + " unclassified (" + usd(b.unclassified_usd) + ")" : "") + (b.unreadable_fills ? ", " + intf(b.unreadable_fills) + " unreadable" : "")];
    if (b.complete === false && b.reason) lines.push(b.reason);
    return lines.join("\n");
  }
  function OfmColumns(props) {
    const bks = props.buckets || [];
    const scale = bks.reduce(function (m, b) { return Math.max(m, isNum(b.buy_usd) ? b.buy_usd : 0, isNum(b.sell_usd) ? b.sell_usd : 0); }, 0);
    return h("div", { className: "hd-ofm-cols", role: "img", "aria-label": "Order flow map: eight 15-minute buckets, buys up and sells down" },
      bks.map(function (b, i) {
        return h("div", { key: b.start_ms || i, className: cx("hd-ofm-col", b.complete === false && !b.in_progress && "hd-ofm-partial", b.in_progress && "hd-ofm-live"), title: ofmTip(b) },
          h("div", { className: "hd-ofm-up" }, ofmSeg("hd-bg-bid hd-ofm-flip", b.flip_to_long_usd, scale), ofmSeg("hd-bg-bid hd-ofm-close", b.close_short_usd, scale), ofmSeg("hd-bg-bid", b.open_long_usd, scale)),
          h("div", { className: "hd-ofm-dn" }, ofmSeg("hd-bg-ask", b.open_short_usd, scale), ofmSeg("hd-bg-ask hd-ofm-close", b.close_long_usd, scale), ofmSeg("hd-bg-ask hd-ofm-flip", b.flip_to_short_usd, scale)),
          h("div", { className: "hd-ofm-t" }, hm(b.start_ms), b.in_progress ? h("span", { className: "hd-ofm-now" }, " now") : null, b.complete === false && !b.in_progress ? h("span", { className: "hd-dim" }, " part") : null));
      }),
      scale > 0 ? h("div", { className: "hd-ofm-scale" }, "full height = " + usd(scale) + ", the largest single side (buys or sells) of one bucket") : null);
  }
  function OfmTable(props) {
    const bks = props.buckets || [];
    const cols = [["start", function (b) { return hm(b.start_ms); }], ["buy", function (b) { return usd(b.buy_usd); }], ["sell", function (b) { return usd(b.sell_usd); }],
      ["net", function (b) { return usd(b.net_usd, true); }], ["open long", function (b) { return usd(b.open_long_usd); }], ["close short", function (b) { return usd(b.close_short_usd); }],
      ["open short", function (b) { return usd(b.open_short_usd); }], ["close long", function (b) { return usd(b.close_long_usd); }], ["flips", function (b) { return usd(b.flip_usd); }],
      ["fills", function (b) { return intf(b.fills); }], ["accounts", function (b) { return intf(b.accounts); }],
      ["covered", function (b) { return isNum(b.coverage_s) ? num(b.coverage_s, 1) + " s" : "?"; }]];
    return h("div", { className: "hd-scroll" }, h("table", { className: "hd-table hd-ofm-table" },
      h("thead", null, h("tr", null, cols.map(function (c) { return h("th", { key: c[0], className: c[0] === "start" ? "" : "hd-r" }, c[0]); }))),
      h("tbody", null, bks.map(function (b, i) {
        return h("tr", { key: b.start_ms || i, className: cx(b.complete === false && "hd-dim"), title: b.complete === false ? (b.reason || "") : "" },
          cols.map(function (c) { return h("td", { key: c[0], className: c[0] === "start" ? "hd-num" : "hd-r hd-num" }, c[1](b)); }));
      }))));
  }
  function OfmWindow(props) {
    const w = props.w;
    if (!w) return null;
    const holes = w.uncovered || [];
    return h("div", { className: "hd-ofm-win" },
      h("span", null, "window ", h("b", null, hm(w.start_ms) + " to " + hm(w.end_ms) + " UTC"), " \u00b7 " + intf(w.buckets) + " buckets of " + intf((w.bucket_s || 0) / 60) + " min"),
      h("span", null, "covered by node fills: ", h("b", null, isNum(w.coverage_s) ? (w.coverage_s >= 120 ? num(w.coverage_s / 60, 1) + " min" : num(w.coverage_s, 1) + " s") : "?"),
        w.complete ? " \u00b7 complete" : holes.length ? " \u00b7 " + intf(holes.length) + (holes.length === 1 ? " hole: " : " holes: ") + holes.map(function (u) { return hm(u.start_ms) + " to " + hm(u.end_ms) + (u.why ? " (" + u.why + ")" : ""); }).join("; ") : ""));
  }
  function OfmBody(props) {
    const fm = props.fm;
    const acc = fm.accounts || {};
    const top = acc.top || null;
    return h(Fragment, null,
      h(OfmWindow, { w: fm.window }),
      h(OfmColumns, { buckets: fm.buckets }),
      h("div", { className: "hd-ofm-legend" },
        h("span", null, h("i", { className: "hd-bg-bid" }), "open long"), h("span", null, h("i", { className: "hd-bg-bid hd-ofm-close" }), "close short"),
        h("span", null, h("i", { className: "hd-bg-ask" }), "open short"), h("span", null, h("i", { className: "hd-bg-ask hd-ofm-close" }), "close long"),
        h("span", null, h("i", { className: "hd-bg-bid hd-ofm-flip" }), "flips"), h("span", { className: "hd-dim" }, "hatched column: not fully covered; hover a column for its numbers")),
      h("ul", { className: "hd-ofm-readings" }, (fm.readings || []).map(function (r, i) {
        return h("li", { key: i }, h("span", { className: "hd-ofm-kind" }, r.kind || ""), r.text);
      })),
      // The shares are in the concentration reading above, so this line only adds what it can't carry: the address
      // (one click to its wallet view), the count of accounts and the basis.
      top || isNum(acc.distinct) ? h("div", { className: "hd-ofm-acc" },
        top && top.address ? h(Fragment, null, "most active taker account ", h(Addr, { address: top.address })) : null,
        isNum(acc.distinct) ? " \u00b7 " + intf(acc.distinct) + " taker accounts" : "", isNum(acc.basis_usd) ? " \u00b7 shares of " + usd(acc.basis_usd) + " aggressive flow" : "",
        isNum(acc.unattributed_usd) && acc.unattributed_usd > 0 ? " \u00b7 " + usd(acc.unattributed_usd) + " unattributed" : "") : null,
      props.compact ? null : h("details", { className: "hd-ofm-fold" }, h("summary", null, "Per-bucket table"), h(OfmTable, { buckets: fm.buckets })),
      props.compact ? null : h("div", { className: "hd-notes-foot" }, "Descriptions, not signals: direction from each taker's own position effect, never from price; each fill once, the taker side only; " +
        (fm.totals ? intf(fm.totals.fills) + " fills in the window" : "") + "."));
  }
  function OrderFlowMapPanel(props) {
    const v = props.v;
    const fm = v && v.flow_map;
    const gate = nodeGate(v, "flow_map", false);
    return h(Panel, {
      id: "node-flow-map", className: "hd-p-ofm", title: "Order flow map (node fills, 2 h)", nodeHook: "flow-map",
      why: h(Fragment, null,
        h("p", null, "Taker flow from the node's fills over the last two hours in eight 15-minute buckets aligned to the clock: buys up, sells down, " +
          "full height the largest single bucket. Each fill is placed by what it did to the taker's own position, read from the position before the fill: " +
          "opening a long or a short adds risk (solid), closing one removes it (faded), a fill that carried a position through zero is a flip (striped). " +
          "That is the split a trader reads: whether selling is longs leaving or shorts arriving. The sentences are the plugin's readings of the same numbers, " +
          "quoted as served. Buckets not fully covered by the node fills say so and are never scaled up; the last bucket is still in progress."),
        fm && fm.counting ? h("p", { className: "hd-dim" }, fm.counting) : null),
      badges: h(NodeProv, { v: v, what: "fills" }),
      status: h(NodeStatus, { v: v, fams: ["flow"], extra: h(Fragment, null, fm && fm.totals && isNum(fm.totals.fills)
        ? h("span", { className: "hd-prov-item" }, listCount("window", fm.totals.fills, "fills", null)) : null, h(LateLine, { v: v, fam: "flow", what: "fills" })) })
    },
    gate ? null : h(FamNotes, { fams: v && v.families, names: ["flow"] }),
    gate ? h(Fragment, null, fm && fm.window ? h(OfmWindow, { w: fm.window }) : null, gate) : h(OfmBody, { fm: fm }));
  }

  function NodeTapeTable(props) {
    const rows = props.rows || [];
    if (!rows.length) return h("div", { className: "hd-empty hd-pad" }, "No node fills in the observed window yet.");
    return h("div", { className: "hd-scroll hd-ntape-scroll", style: props.maxHeight ? { maxHeight: props.maxHeight } : undefined },
      h("table", { className: "hd-table hd-ntape" },
        h("thead", null, h("tr", null,
          h("th", { scope: "col" }, "Time"), h("th", { scope: "col", title: "aggressor: Buy = the buyer took, Sell = the seller took" }, "Side"),
          h("th", { scope: "col", className: "hd-r" }, "Price"), h("th", { scope: "col", className: "hd-r" }, "Size"),
          h("th", { scope: "col", className: "hd-r" }, "Notional"), h("th", { scope: "col" }, "Taker"), h("th", { scope: "col" }, "Maker"),
          h("th", { scope: "col", title: "the taker's own position effect (coin), from its signed position just before the fill" }, "Taker effect"),
          h("th", { scope: "col", title: "liquidation and TWAP only where the raw record carries them; incomplete = a participant record is missing; conflict = the records disagree" }, "Flags"))),
        h("tbody", null, rows.map(function (r, i) {
          return h("tr", { key: r.tid + ":" + i, title: "tid " + r.tid },
            h("td", null, hmsms(r.time_ms)),
            h("td", { className: r.aggressor === "B" ? "hd-bid hd-b" : (r.aggressor === "A" ? "hd-ask hd-b" : "hd-dim") },
              r.aggressor === "B" ? "Buy" : (r.aggressor === "A" ? "Sell" : "unknown")),
            h("td", { className: "hd-r" }, h(DPx, { v: r.px })),
            h("td", { className: "hd-r" }, isNum(r.sz) ? sz(r.sz) : missing()),
            h("td", { className: "hd-r" }, isNum(r.notional_usd) ? usd(r.notional_usd) : missing()),
            h("td", null, r.taker ? h(Addr, { address: r.taker }) : h(Unavailable, { reason: "no single taker in this execution", compact: true })),
            h("td", null, r.maker ? h(Addr, { address: r.maker }) : h(Unavailable, { reason: "maker not in this execution", compact: true })),
            h("td", { className: "hd-effect" }, effectText(r)),
            h("td", null, h(Flags, { flags: r.flags })));
        }))));
  }

  function TapeCoverage(props) {
    const c = props.c;
    if (!c) return h("div", { className: "hd-window" }, h(Unavailable, { reason: "the node tape's coverage isn't in this snapshot" }));
    const cn = c.counters || {};
    const earlier = c.earlier_windows || [];
    return h("div", { className: "hd-window", title: c.stream || undefined },
      isNum(c.since_ms) ? "node fills since " + hmsms(c.since_ms) + " UTC" + (isNum(c.since_block) ? " (block " + c.since_block + ")" : "") +
        " through " + (isNum(c.through_ms) ? hmsms(c.through_ms) + " UTC" : "(not yet)") + (isNum(c.through_block) ? " (block " + c.through_block + ")" : "")
        : "no node fills observed yet",
      c.restart_pending ? h("div", { className: "hd-tone-text-warn" }, "window restart pending: " + (c.restart_reason || "no reason given")) :
        (c.restart_reason ? h("div", { className: "hd-dim" }, "window restarted: " + c.restart_reason) : null),
      earlier.length ? h("div", { className: "hd-dim", title: JSON.stringify(earlier) }, intf(earlier.length) + " earlier window(s), not bridged into this one") : null,
      h("div", { className: "hd-dim" }, "duplicates " + (isNum(cn.duplicates) ? intf(cn.duplicates) : "?") + " \u00b7 before window " +
        (isNum(cn.before_window) ? intf(cn.before_window) : "?") + " \u00b7 malformed " + (isNum(cn.malformed) ? intf(cn.malformed) : "?") +
        " \u00b7 conflicts " + (isNum(cn.conflicts) ? intf(cn.conflicts) : "?")));
  }

  function NodeTapePanel(props) {
    const v = props.v;
    const tp = v && v.tape;
    const gate = nodeGate(v, "tape", false);
    return h(Panel, {
      id: "node-tape", className: "hd-p-ntape", title: "Node tape (fills, with flags)", nodeHook: "tape-flags",
      why: h("p", null, "Executions from the node's fills, newest first, each counted once, times in UTC. Flags come from the raw records only. Public trades stay in the Tape panel; the two are never summed."),
      badges: h(NodeProv, { v: v, what: "fills" }),
      status: h(NodeStatus, { v: v, fams: ["flow"], extra: tp && tp.rows && tp.rows.length
        ? h("span", { className: "hd-prov-item" }, listCount("latest", tp.rows.length, "executions", null)) : null }),
      flush: true
    },
    gate ? null : h(FamNotes, { fams: v && v.families, names: ["flow"], pad: true }),
    tp ? h("div", { className: "hd-pad hd-pad-tight" }, h(TapeCoverage, { c: tp.coverage })) : null,
    gate ? h("div", { className: "hd-pad" }, gate) : h(NodeTapeTable, { rows: (tp.rows || []).slice(0, 15) }),
    !gate && tp && (tp.rows || []).length > 15 ? h("div", { className: "hd-note" }, "The newest 15 of " + intf(tp.rows.length) + " executions in the snapshot.") : null);
  }

  // ---- liquidity thinning (step 18)

  function ThinDrop(props) {
    const d = props.d;
    const below = props.side === "bid";
    if (!d) return h("div", { className: "hd-thin-drop hd-dim" }, "No band is thinner than the one before it, out to the last band.");
    const dist = isNum(d.distance_pct) ? pct(d.distance_pct, 1) + (below ? " below" : " above") + " the current price" : "distance not in snapshot";
    return h("div", { className: "hd-thin-drop" },
      h("b", null, "Sharpest drop"), " at ", h(DPx, { v: d.at_price, fmt: props.fmt }), ", " + dist + ": ",
      d.empty_band ? h("b", { className: "hd-thin-x" }, "empty band")
        : (isNum(d.times_thinner) ? h("b", { className: "hd-thin-x" }, num(d.times_thinner, 2, 2) + "\u00d7 thinner") : h(Unavailable, { reason: "ratio not in snapshot", compact: true })),
      d.empty_band ? " (the " + bandPct(d.to_band_pct) + " band has nothing resting, after " + bandPct(d.from_band_pct) + ")"
        : " (" + bandPct(d.to_band_pct) + " against " + bandPct(d.from_band_pct) + ", in $ per $1 of price)");
  }

  function ThinSide(props) {
    const s = props.s || {};
    const isBid = props.side === "bid";
    const bands = s.bands || [];
    const maxV = props.maxV;
    // This table's own formats (review of Nov 11), not the tab's shared price and size formatters: a band edge with no
    // decimals from 1,000 up and with cents below (a price under $1 keeps its own decimals); the largest order's size
    // to two decimals, its notional and share as before.
    function edgePx(s) {
      const n = Number(s);
      if (s === null || s === undefined || s === "" || !isFinite(n)) return dpx(s);
      const a = Math.abs(n);
      return a >= 1000 ? signOf(n) + num(a, 0, 0) : (a >= 1 ? signOf(n) + num(a, 2, 2) : dpx(s));
    }
    function edge(s) { const t = edgePx(s); return t === null ? missing() : h("span", { className: "hd-num" }, t); }
    function lgSz(v) { return isNum(v) ? num(v, 2, 2) : "?"; }
    return h("div", { className: "hd-thin-side" },
      h("div", { className: "hd-wt-title" }, h("b", { className: isBid ? "hd-bid" : "hd-ask" }, isBid ? "Bids below" : "Asks above"),
        h("span", { className: "hd-dim" }, " the current price")),
      h(ThinDrop, { d: s.sharpest_drop, side: props.side }),
      h("div", { className: "hd-scroll hd-np-scroll" },
        h("table", { className: "hd-table hd-thin" },
          h("thead", null, h("tr", null,
            h("th", { scope: "col" }, "Band"), h("th", { scope: "col", className: "hd-r" }, "Price range"),
            h("th", { scope: "col", className: "hd-r" }, "Depth"), h("th", { scope: "col", className: "hd-r", title: "depth divided by the band's width in dollars of price" }, "$ per $1"),
            h("th", { scope: "col", className: "hd-r" }, "Orders"), h("th", { scope: "col" }, "Largest single order"))),
          h("tbody", null, bands.map(function (b) {
            const lg = b.largest_order;
            const w = maxV > 0 && isNum(b.usd_per_1_price) ? Math.max(b.usd_per_1_price > 0 ? 1 : 0, Math.round(b.usd_per_1_price / maxV * 100)) : 0;
            return h("tr", { key: b.from_pct, className: b.dominated ? "hd-dominated" : undefined },
              h("td", null, qp(b.from_pct, 1) + "\u2013" + qp(b.to_pct, 1) + "%"),
              h("td", { className: "hd-r hd-dim" }, edge(b.lo), "\u2013", edge(b.hi)),
              h("td", { className: "hd-r" }, isNum(b.depth_usd) ? usd(b.depth_usd) : missing()),
              h("td", { className: "hd-r hd-barcell", title: isNum(b.usd_per_1_price) ? usdFull(b.usd_per_1_price) + " per $1 of price" : undefined },
                h("span", { className: cx("hd-bar", isBid ? "hd-bar-bid" : "hd-bar-ask"), style: { width: w + "%" }, "aria-hidden": "true" }),
                h("span", { className: "hd-barval" }, isNum(b.usd_per_1_price) ? usd(b.usd_per_1_price) : missing())),
              h("td", { className: "hd-r" }, isNum(b.orders) ? intf(b.orders) : missing()),
              h("td", { className: b.dominated ? "hd-sizecheck" : "hd-dim", title: lg && lg.user ? lg.user : undefined },
                lg ? h(Fragment, null, lgSz(lg.sz) + (isNum(lg.usd) ? " (" + usd(lg.usd) + ")" : ""),
                  isNum(lg.share_pct) ? (b.dominated ? h("b", null, " one order is " + pct(lg.share_pct, 0) + " of this band") : " " + pct(lg.share_pct, 0) + " of band") : null)
                  : (b.orders === 0 ? "none: nothing resting" : missing())));
          })))));
  }

  function ThinningPanel(props) {
    const v = props.v;
    const gate = nodeGate(v, "thinning", true);
    const th = v && v.thinning;
    const ok = !gate;
    let maxV = 0;
    if (ok) {
      [th.bids_below, th.asks_above].forEach(function (s) {
        ((s && s.bands) || []).forEach(function (b) { if (isNum(b.usd_per_1_price) && b.usd_per_1_price > maxV) maxV = b.usd_per_1_price; });
      });
    }
    const units = (ok && th.units) || {};
    return h(Panel, {
      id: "thinning", className: "hd-p-thin", title: "Liquidity thinning (full book)", nodeHook: "thinning",
      why: h("p", null, "Resting depth per " + (ok && isNum(th.band_pct) ? pct(th.band_pct, 1) : "0.5%") + " price band, bids below and asks above, out to " +
        (ok && isNum(th.out_to_pct) ? pct(th.out_to_pct, 0) : "10%") + " from the current price, in dollars and in dollars per $1 of price."),
      badges: h(NodeProv, { v: v, what: "L4 book" }),
      status: h(NodeStatus, {
        v: v, fams: ["book"],
        extra: ok ? h("span", { className: "hd-prov-item" }, "book time " + (isNum(th.book_time_ms) ? hmsms(th.book_time_ms) + " UTC" : "not in snapshot") +
          " \u00b7 freshness " + (th.freshness || "not in snapshot")) : null
      })
    },
    gate ? null : h(FamNotes, { fams: v && v.families, names: ["book"] }),
    th && th.note ? h("div", { className: "hd-thin-note" }, th.note) : null,
    gate || h(Fragment, null,
      h("div", { className: "hd-small" },
        h(KV, { k: "current price (node book mid)" }, h(DPx, { v: th.mid })),
        h(KV, { k: "band width" }, isNum(th.band_width_usd) ? usdFull(th.band_width_usd) + " of price" : "?")),
      h("div", { className: "hd-thin-pair" },
        h(ThinSide, { s: th.bids_below, side: "bid", maxV: maxV }),
        h(ThinSide, { s: th.asks_above, side: "ask", maxV: maxV })),
      h("div", { className: "hd-note" },
        units.depth_usd ? "Depth: " + units.depth_usd + ". " : "", units.usd_per_1_price ? "$ per $1: " + units.usd_per_1_price + ". " : "",
        th.size_check ? "Size check: " + th.size_check + "." : "")));
  }

  // ---- liquidity heatmap (15-minute history of the node book)

  function heatLayout(hist) {
    const samples = ((hist && hist.samples) || []).filter(function (s) { return Array.isArray(s) && isNum(s[0]) && Array.isArray(s[2]); });
    const bw = Number(hist && hist.bin_width);
    if (!samples.length || !(bw > 0)) return { samples: samples, bw: bw, ok: false };
    let pLo = Infinity, pHi = -Infinity, vMax = 0, nulls = 0;
    samples.forEach(function (s) {
      s[2].forEach(function (b) {
        if (!Array.isArray(b) || !isNum(b[0])) { nulls++; return; }
        pLo = Math.min(pLo, b[0]);
        pHi = Math.max(pHi, b[0] + bw);
        [b[1], b[2]].forEach(function (x) { if (isNum(x)) vMax = Math.max(vMax, x); else nulls++; });
      });
      if (isNum(s[1])) { pLo = Math.min(pLo, s[1]); pHi = Math.max(pHi, s[1]); }
    });
    const step = isNum(hist.interval_ms) && hist.interval_ms > 0 ? hist.interval_ms : 5000;
    const span = isNum(hist.span_ms) && hist.span_ms > 0 ? hist.span_ms : 900000;
    const tEnd = samples[samples.length - 1][0] + step;
    return { samples: samples, bw: bw, ok: isFinite(pLo) && pHi > pLo, pLo: pLo, pHi: pHi, vMax: vMax, nulls: nulls,
      step: step, span: span, tEnd: tEnd, tStart: tEnd - span };
  }

  function HeatCanvas(props) {
    const hist = props.hist;
    const height = props.height || 320;
    const wrapRef = useRef(null);
    const canRef = useRef(null);
    const geo = useRef(null);
    const [width, setWidth] = useState(0);
    const [hover, setHover] = useState(null);
    const L = heatLayout(hist);

    useEffect(function () {
      const el = wrapRef.current;
      if (!el) return undefined;
      function measure() { setWidth(Math.max(0, Math.floor(el.clientWidth))); }
      measure();
      let ro = null;
      if (typeof ResizeObserver === "function") {
        ro = new ResizeObserver(measure);
        ro.observe(el);
      } else {
        window.addEventListener("resize", measure);
      }
      return function () {
        if (ro) ro.disconnect();
        else window.removeEventListener("resize", measure);
      };
    }, []);

    // Drawing only: each sample is a column, each bin a cell; colour by side, brightness by the bin's USD.
    useEffect(function () {
      const cv = canRef.current;
      if (!cv || !width) return;
      const dpr = window.devicePixelRatio || 1;
      cv.width = Math.round(width * dpr);
      cv.height = Math.round(height * dpr);
      const ctx = cv.getContext("2d");
      if (!ctx) return;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.fillStyle = C.pane;
      ctx.fillRect(0, 0, width, height);
      geo.current = null;
      if (!L.ok) return;
      const AX = 82, BX = 18;
      const pw = Math.max(10, width - AX), ph = Math.max(10, height - BX);
      const X = function (t) { return (t - L.tStart) / L.span * pw; };
      const Y = function (p) { return ph - (p - L.pLo) / (L.pHi - L.pLo) * ph; };
      const lv = Math.log(1 + L.vMax);
      const since = isNum(hist.since_ms) ? hist.since_ms : L.samples[0][0];
      if (since > L.tStart) {
        const xs = Math.min(pw, Math.max(0, X(since)));
        ctx.fillStyle = "rgba(147,161,174,0.06)";
        ctx.fillRect(0, 0, xs, ph);
        ctx.strokeStyle = "rgba(147,161,174,0.12)";
        ctx.lineWidth = 1;
        ctx.beginPath();
        for (let k = -ph; k < xs; k += 10) { ctx.moveTo(Math.max(0, k), Math.max(0, -k) ); ctx.lineTo(Math.min(xs, k + ph), Math.min(ph, xs - k)); }
        ctx.stroke();
        ctx.fillStyle = C.text;
        ctx.font = "10px " + MONO;
        ctx.textBaseline = "top";
        if (xs > 120) ctx.fillText("no history before " + hms(since), 6, 6);
      }
      L.samples.forEach(function (s, i) {
        const next = i + 1 < L.samples.length ? L.samples[i + 1][0] : s[0] + L.step;
        const x0 = X(s[0]);
        const x1 = X(Math.min(next, s[0] + 2 * L.step));
        const wpx = Math.max(1, x1 - x0);
        s[2].forEach(function (b) {
          if (!Array.isArray(b) || !isNum(b[0])) return;
          const y0 = Y(b[0] + L.bw), y1 = Y(b[0]);
          const hpx = Math.max(1, y1 - y0);
          [[b[1], HEAT_RGB.bid], [b[2], HEAT_RGB.ask]].forEach(function (k) {
            if (!isNum(k[0]) || k[0] <= 0 || lv <= 0) return;
            const a = HEAT_ALPHA.lo + HEAT_ALPHA.span * Math.log(1 + k[0]) / lv;
            ctx.fillStyle = "rgba(" + k[1] + "," + a.toFixed(3) + ")";
            ctx.fillRect(x0, y0, wpx, hpx);
          });
        });
      });
      ctx.strokeStyle = HEAT_MID;
      ctx.lineWidth = 1;
      ctx.beginPath();
      // The mid line joins consecutive samples only: a gap of more than two sample steps (an interval the book
      // wasn't observed, or was invalid) is left open, never drawn as continuous history.
      let on = false, prevT = null;
      L.samples.forEach(function (s) {
        if (!isNum(s[1])) { on = false; return; }
        const x = X(s[0] + L.step / 2), y = Y(s[1]);
        if (on && prevT !== null && s[0] - prevT <= 2 * L.step) ctx.lineTo(x, y); else ctx.moveTo(x, y);
        on = true;
        prevT = s[0];
      });
      ctx.stroke();
      ctx.fillStyle = C.border;
      ctx.fillRect(pw, 0, 1, ph);
      ctx.fillRect(0, ph, pw, 1);
      ctx.fillStyle = C.text;
      ctx.font = "10px " + MONO;
      ctx.textBaseline = "middle";
      const f = pxWith(decimalsOf([L.bw, L.pLo]));
      for (let k = 0; k <= 4; k++) {
        const p = L.pLo + (L.pHi - L.pLo) * k / 4;
        ctx.fillText(f(p), pw + 6, Math.min(ph - 6, Math.max(6, Y(p))));
      }
      ctx.textBaseline = "top";
      ctx.fillText(hms(L.tStart), 2, ph + 4);
      const tm = hms(L.tStart + L.span / 2);
      ctx.fillText(tm, pw / 2 - ctx.measureText(tm).width / 2, ph + 4);
      const te = hms(L.tEnd);
      ctx.fillText(te, pw - ctx.measureText(te).width - 2, ph + 4);
      geo.current = { pw: pw, ph: ph };
    }, [hist, width, height]);

    function onMove(e) {
      const gm = geo.current;
      const cv = canRef.current;
      if (!gm || !cv || !L.ok) return;
      const r = cv.getBoundingClientRect();
      const x = e.clientX - r.left, y = e.clientY - r.top;
      if (x < 0 || x > gm.pw || y < 0 || y > gm.ph) { setHover(null); return; }
      const t = L.tStart + x / gm.pw * L.span;
      const p = L.pLo + (gm.ph - y) / gm.ph * (L.pHi - L.pLo);
      let s = null;
      for (let i = L.samples.length - 1; i >= 0; i--) { if (L.samples[i][0] <= t) { s = L.samples[i]; break; } }
      if (!s || t > s[0] + 2 * L.step) { setHover({ t: t, p: p }); return; }
      let bin = null;
      for (let j = 0; j < s[2].length; j++) {
        const b = s[2][j];
        if (Array.isArray(b) && p >= b[0] && p < b[0] + L.bw) { bin = b; break; }
      }
      setHover({ s: s, bin: bin, p: p, t: t });
    }

    const f = L.ok ? pxWith(decimalsOf([L.bw, L.pLo])) : px;
    let tip = "Hover the map for a cell's values.";
    if (hover) {
      if (!hover.s) tip = hms(hover.t) + " UTC: no sample at this time (before the history starts, or between samples).";
      else if (!hover.bin) tip = hms(hover.s[0]) + " UTC, price " + f(hover.p) + ": no bin in this sample (nothing resting there, or outside the sampled range of that sample's mid).";
      else tip = hms(hover.s[0]) + " UTC \u00b7 bin " + f(hover.bin[0]) + "\u2013" + f(hover.bin[0] + L.bw) + " \u00b7 bids " +
        (isNum(hover.bin[1]) ? usdFull(hover.bin[1]) : "unavailable") + " \u00b7 asks " + (isNum(hover.bin[2]) ? usdFull(hover.bin[2]) : "unavailable") +
        (isNum(hover.s[1]) ? " \u00b7 mid " + f(hover.s[1]) : "");
    }
    return h("div", { className: "hd-heat" },
      h("div", { className: "hd-heat-wrap", ref: wrapRef },
        h("canvas", {
          ref: canRef, className: "hd-heat-canvas", style: { height: height + "px" }, role: "img",
          "aria-label": "Heatmap of resting bid and ask notional per price bin over time", onMouseMove: onMove,
          onMouseLeave: function () { setHover(null); }
        }),
        !L.ok ? h("div", { className: "hd-chart-overlay" }, L.samples.length ? "The history's bin width isn't usable, so nothing is drawn." : "No history samples yet.") : null),
      h("div", { className: "hd-heat-tip hd-small" }, tip),
      L.ok ? h("div", { className: "hd-legend-lines" },
        h("span", { className: "hd-legend-line" }, h("span", { className: "hd-heat-sw hd-heat-sw-bid", "aria-hidden": "true" }), "resting bids"),
        h("span", { className: "hd-legend-line" }, h("span", { className: "hd-heat-sw hd-heat-sw-ask", "aria-hidden": "true" }), "resting asks"),
        h("span", { className: "hd-legend-line" }, h("span", { className: "hd-ll-swatch hd-heat-mid", "aria-hidden": "true" }), "node book mid"),
        h("span", { className: "hd-dim" }, "brightness: log scale, brightest = " + usd(L.vMax) + " in one bin \u00b7 " + intf(L.samples.length) + " samples"),
        L.nulls ? h("span", { className: "hd-na" }, intf(L.nulls) + " cell values unavailable (not drawn)") : null) : null);
  }

  function heatGate(v) {
    if (!v) return h(Unavailable, { reason: "no node view in this snapshot", block: true });
    if (v.available === false) return h(Unavailable, { reason: v.reason || "node view unavailable, and no reason was given", loading: v.loading === true, block: true });
    const inv = bookInvalid(v);
    if (inv) return inv;
    const hs = v.history;
    if (!hs) return h(Unavailable, { reason: "history not in this snapshot", block: true });
    if (hs.available === false) return h(Unavailable, { reason: hs.reason || "history unavailable, and no reason was given", loading: hs.loading === true, block: true });
    return null;
  }

  function HeatPartial(props) {
    const hs = props.hs;
    return h("div", { className: "hd-note" },
      hs.partial ? h("span", { className: "hd-pill hd-pill-warn" }, "partial") : h("span", { className: "hd-pill" }, "full 15 min"), " ",
      isNum(hs.since_ms) ? "history since " + dateTime(hs.since_ms) + ". " : "history hasn't started. ",
      hs.partial_note ? hs.partial_note + "." : "");
  }

  function HeatmapPanel(props) {
    const v = props.v;
    const gate = heatGate(v);
    const hs = gate ? null : v.history;
    // Collapsible (Kevin, Nov 11): folded, the panel keeps its head and status row only (the Panel frame's own
    // COLLAPSE / EXPAND chip, as the Desk cards). Open unless this browser folded it; the parent keeps the choice.
    const open = props.open !== false;
    return h(Panel, {
      id: "heatmap", className: "hd-p-heat", title: "Liquidity heatmap (node book, 15 min)", nodeHook: "heatmap",
      open: open, onToggle: props.onToggle,
      why: h("p", null, "Resting bid and ask notional per " + (hs && hs.bin_width ? dpx(hs.bin_width) : "") + " price bin, sampled from the node's full book every " +
        (hs && isNum(hs.interval_ms) ? secs(hs.interval_ms / 1000) : "5 s") + " within \u00b1" + (hs && isNum(hs.range_pct) ? hs.range_pct : 2) +
        "% of the mid. What rested, not trades; orders can be added or pulled at any moment. Times in UTC."),
      badges: h(NodeProv, { v: v, what: "book history" }),
      status: h(NodeStatus, { v: v, fams: ["book"] })
    },
    open && !gate ? h(FamNotes, { fams: v && v.families, names: ["book"] }) : null,
    open ? (gate || h(Fragment, null, h(HeatCanvas, { hist: hs, height: 340 }), h(HeatPartial, { hs: hs }))) : null);
  }

  // ---- node replay (explicit, separate, REPLAY everywhere)

  function ReplayBox(props) {
    return h("div", { className: cx("hd-replay-box", props.wide && "hd-replay-wide") },
      h("div", { className: "hd-replay-box-head" }, h(ModeBadge, { mode: props.mode || "REPLAY" }), h("b", null, props.title)),
      props.children);
  }

  function ReplayPanels(props) {
    const v = props.v;
    if (!v) {
      return h("div", { className: "hd-empty" }, props.loaded
        ? "This recording has no replay view for " + props.market + " in this snapshot."
        : "No replay loaded. Start one with the controls above; nothing replays by itself.");
    }
    const mode = g(v, "provenance", "mode") || "REPLAY";
    const fam = h(ReplayBox, { title: "Families", mode: mode, wide: true },
      h("div", { className: "hd-chips" }, h(FamChips, { fams: v.families })), h(FamNotes, { fams: v.families }),
      h("div", { className: "hd-small hd-dim", title: streamLabel(g(v, "provenance", "stream")) }, h(NodeStatus, { v: { provenance: v.provenance }, fams: [] })));
    if (v.available === false) return h("div", { className: "hd-replay-grid" }, fam, h(ReplayBox, { title: props.market, mode: mode }, h(Unavailable, { reason: v.reason, block: true })));
    const lg = nodeGate(v, "ladder", true);
    const lad = v.ladder || {};
    const sg = nodeGate(v, "stops", false);
    const st = v.stops || {};
    const stRows = st.rows || [];
    const dom = stRows.filter(function (r) { return r.dominated; }).sort(function (a, b) {
      return (g(b, "largest_order", "share_pct") || 0) - (g(a, "largest_order", "share_pct") || 0);
    }).slice(0, 4);
    const out = st.outside || {};
    const acc = st.accounted || {};
    const wg = nodeGate(v, "walls", true);
    const tg = nodeGate(v, "thinning", true);
    const tpg = nodeGate(v, "tape", false);
    const fmg = nodeGate(v, "flow_map", false);
    const hg = heatGate(v);
    return h("div", { className: "hd-replay-grid" },
      fam,
      h(ReplayBox, { title: "Ladder summary (L4)", mode: mode, wide: true },
        lg || h(Fragment, null,
          h("div", { className: "hd-small" },
            h(KV, { k: "best bid" }, h(DPx, { v: lad.best_bid, className: "hd-bid" })), h(KV, { k: "best ask" }, h(DPx, { v: lad.best_ask, className: "hd-ask" })),
            h(KV, { k: "mid" }, h(DPx, { v: lad.mid })),
            h(KV, { k: "book time" }, isNum(lad.book_time_ms) ? dateTime(lad.book_time_ms) : "not in snapshot"),
            h(KV, { k: "levels" }, (isNum(g(lad, "levels_per_side", "bids")) ? intf(lad.levels_per_side.bids) : "?") + " bid \u00b7 " +
              (isNum(g(lad, "levels_per_side", "asks")) ? intf(lad.levels_per_side.asks) : "?") + " ask")),
          h(NodeLadderTable, { lad: lad, limit: 6, maxHeight: "300px", centreKey: "replay:" + props.market }))),
      h(ReplayBox, { title: "Waiting stops summary", mode: mode },
        sg || h("div", { className: "hd-small hd-replay-kv" },
          h(KV, { k: "reference" }, st.ref_px ? h(DPx, { v: st.ref_px }) : h(Unavailable, { reason: st.ref_px_reason || "no reference price", compact: true })),
          h(KV, { k: "accounted" }, (isNum(acc.waiting_triggers) ? intf(acc.waiting_triggers) : "?") + " waiting \u00b7 " + (isNum(acc.placed) ? intf(acc.placed) : "?") + " placed"),
          h(KV, { k: "band rows" }, intf(stRows.length) + " (" + intf(stRows.filter(function (r) { return r.dominated; }).length) + " mostly one order)"),
          h(KV, { k: "below / above / no reference" }, ["below", "above", "no_reference_price"].map(function (k) {
            return isNum(g(out, k, "orders")) ? intf(out[k].orders) : "?";
          }).join(" / ") + " orders"),
          h(KV, { k: "trailing stops excluded" }, isNum(g(st, "excluded_by_engine", "trailing_stops")) ? intf(st.excluded_by_engine.trailing_stops) : "not in snapshot"),
          dom.length ? h("ul", { className: "hd-notes" }, dom.map(function (r, i) {
            return h("li", { key: i }, (dpx(r.lo) || "?") + "\u2013" + (dpx(r.hi) || "?") + " " + stopKind(r.kind) + " " + orderSide(r.side) + ": ",
              h("b", { className: "hd-tone-text-warn" }, r.size_check || "mostly one order"),
              r.largest_order ? " (" + qz(r.largest_order.sz) + " of " + qz(r.sz) + ")" : "");
          })) : null)),
      h(ReplayBox, { title: "Walls", mode: mode },
        wg || h("div", { className: "hd-small hd-replay-kv" },
          h(KV, { k: "current" }, intf((v.walls.current || []).length)),
          h(KV, { k: "recently gone" }, intf((v.walls.recently_gone || []).length)),
          h("ul", { className: "hd-notes" }, (v.walls.recently_gone || []).slice(0, 4).map(function (w, i) {
            return h("li", { key: i }, bookSide(w.side) + " " + (dpx(w.px) || "?") + " peak " + qz(w.peak_sz) + ": " + (g(w, "outcome", "label") || "outcome not in snapshot"));
          })))),
      h(ReplayBox, { title: "Liquidity thinning", mode: mode },
        tg || h(Fragment, null,
          v.thinning.note ? h("div", { className: "hd-thin-note" }, v.thinning.note) : null,
          h(ThinDrop, { d: g(v, "thinning", "bids_below", "sharpest_drop"), side: "bid" }),
          h(ThinDrop, { d: g(v, "thinning", "asks_above", "sharpest_drop"), side: "ask" }))),
      h(ReplayBox, { title: "Stop map (clusters)", mode: mode, wide: true },
        sg || h(Fragment, null,
          v.stops.clusters && v.stops.clusters.length ? h("ol", { className: "hd-smap-clusters" }, v.stops.clusters.map(function (c) { return h("li", { key: c.fires_on + ":" + c.k }, h("span", { className: "hd-smap-rank" }, "#" + c.rank + " "), c.text); }))
            : h("div", { className: "hd-small hd-dim" }, v.stops.clusters_reason || "no clusters in this replay view"),
          v.stops.map && v.stops.map.available === false ? h("div", { className: "hd-small hd-dim" }, v.stops.map.reason) : null)),
      h(ReplayBox, { title: "Order flow map", mode: mode, wide: true },
        fmg || h(OfmBody, { fm: v.flow_map, compact: true })),
      h(ReplayBox, { title: "Node tape (latest fills)", mode: mode, wide: true },
        v.tape ? h(TapeCoverage, { c: v.tape.coverage }) : null,
        tpg || h(NodeTapeTable, { rows: (v.tape.rows || []).slice(0, 8), maxHeight: "260px" })),
      h(ReplayBox, { title: "Heatmap (this replay's own history)", mode: mode, wide: true },
        hg || h(Fragment, null, h(HeatCanvas, { hist: v.history, height: 220 }), h(HeatPartial, { hs: v.history }))));
  }

  function ReplayArea(props) {
    const ns = props.ns || {};
    const v = props.v;
    const st = ns.replay || g(v, "replay") || null;
    const cfg = ns.configured || {};
    const busy = props.busy;
    const [seekTo, setSeekTo] = useState(null);
    const [speed, setSpeed] = useState("1");
    const loaded = !!st;
    const state = loaded ? String(st.state || "state not in snapshot") : "not loaded";
    const t0 = loaded ? st.recording_start_ms : null;
    const t1 = loaded ? st.recording_end_ms : null;
    const pos = loaded ? st.position_ms : null;
    const span = isNum(t0) && isNum(t1) && t1 > t0 ? t1 - t0 : null;
    const frac = span && isNum(pos) ? Math.min(1, Math.max(0, (pos - t0) / span)) : null;
    const seekVal = seekTo !== null ? seekTo : (isNum(pos) ? pos : t0);
    const act = props.act;
    function btn(cmd, label, enabled, arg) {
      return h("button", {
        key: cmd, type: "button", className: "hd-btn", disabled: !!busy || !enabled,
        onClick: function () { props.onCmd(cmd, arg); if (cmd === "seek") setSeekTo(null); }
      }, busy === cmd ? label + ELLIPSIS : label);
    }
    let result = null;
    if (act) {
      const body = act.body || {};
      const ok = act.error ? false : body.ok === true;
      result = h("div", { className: cx("hd-small", ok ? "hd-tone-text-ok" : "hd-tone-text-bad") },
        "replay " + act.cmd + (act.arg !== undefined && act.arg !== null ? " " + act.arg : "") + ": " +
        (act.error || (ok ? "ok" + (g(body, "replay", "replay_session") ? ", replay session " + shortId(body.replay.replay_session) : "") : (body.error || "no answer text"))) +
        " (" + localClock(act.at) + " local)");
    }
    return h("section", { className: "hd-card hd-replay", "aria-label": "Node replay (REPLAY, separate from the live panels)", "data-panel": "node-replay" },
      h("div", { className: "hd-card-head hd-replay-head" },
        h("div", { className: "hd-card-titles" },
          h("h2", null, "Node replay"),
          h(Why, null, h("p", null, "A recorded node feed played back on its own clock, with its original timestamps. Separate from every live panel above: never drawn over live prices and never part of current metrics or commentary. It starts only from these controls."))),
        h("div", { className: "hd-badges" }, h(ModeBadge, { mode: "REPLAY", title: "every value in this area is REPLAY, ended included" }),
          h(Badge, { kind: "node", title: streamLabel(g(v, "provenance", "stream")) || "recording" }, "NODE \u00b7 recording"))),
      h("div", { className: "hd-card-body" },
        h("div", { className: "hd-replay-status" },
          h("span", { className: cx("hd-replay-state", "hd-replay-" + state.replace(/\s+/g, "-")) }, state.toUpperCase()),
          loaded && state === "ended" ? h("span", { className: "hd-small hd-dim" }, "the recording has ended; it stays REPLAY, never live") : null,
          loaded ? h(Fragment, null,
            h(KV, { k: "recording" }, isNum(t0) ? dateTime(t0) : "start not in snapshot", " \u2013 ", isNum(t1) ? dateTime(t1) : "end not in snapshot"),
            h(KV, { k: "position" }, isNum(pos) ? dateTime(pos) : "not in snapshot"),
            h(KV, { k: "speed" }, isNum(st.speed) ? st.speed + "\u00d7" : "not in snapshot"),
            h(KV, { k: "history" }, st.partial_history === true ? "partial: the recording starts with full snapshots, nothing before it" : (st.partial_history === false ? "complete" : "not stated")),
            h(KV, { k: "replay session" }, st.replay_session ? h("span", { title: st.replay_session }, shortId(st.replay_session)) : "none"),
            h(KV, { k: "recording id" }, st.recording_id ? h("span", { title: st.recording_id }, shortId(st.recording_id)) : "not in snapshot"),
            h(KV, { k: "file" }, st.file || (cfg.node_replay_file ? baseName(cfg.node_replay_file) : "not in snapshot")),
            h(KV, { k: "gaps in recording" }, isNum(st.gaps) ? intf(st.gaps) : "not in snapshot"))
            : h("span", { className: "hd-small" }, "recording to start: " + (cfg.node_replay_file ? baseName(cfg.node_replay_file) : "none configured (setting node_replay_file)"))),
        loaded && st.error ? h(Unavailable, { reason: st.error, block: true }) : null,
        frac !== null ? h("div", { className: "hd-replay-bar", title: "playback position within the recording" },
          h("div", { className: "hd-replay-fill", style: { width: (frac * 100).toFixed(2) + "%" } })) : null,
        h("div", { className: "hd-btn-row hd-replay-controls", role: "group", "aria-label": "Replay control" },
          btn("start", loaded ? "Start again" : "Start", true),
          btn("pause", "Pause", loaded && state === "playing"),
          btn("resume", "Resume", loaded && state === "paused"),
          btn("restart", "Restart", loaded),
          btn("stop", "Stop", loaded)),
        loaded && span ? h("div", { className: "hd-replay-controls hd-small" },
          h("label", { className: "hd-replay-seek" }, "seek to ",
            h("input", {
              type: "range", min: t0, max: t1, step: 1000, value: isNum(seekVal) ? seekVal : t0,
              onChange: function (e) { setSeekTo(Number(e.target.value)); }, "aria-label": "Seek position"
            }),
            " " + (isNum(seekVal) ? hms(seekVal) + " UTC" : "")),
          btn("seek", "Seek", isNum(seekVal), isNum(seekVal) ? Math.round(seekVal) : null),
          h("label", null, " speed ",
            h("select", { value: speed, onChange: function (e) { setSpeed(e.target.value); }, "aria-label": "Replay speed" },
              REPLAY_SPEEDS.map(function (s) { return h("option", { key: s, value: s }, s + "\u00d7"); }))),
          btn("speed", "Set speed", true, speed)) : null,
        result,
        h("div", { className: "hd-sep" }),
        h("div", { className: "hd-subhead" }, "Replay view of " + props.market + " (its own partition: source, epoch and replay session)"),
        h(ReplayPanels, { v: v, market: props.market, loaded: loaded })));
  }

  // ---- wallets: each listed wallet's own activity split (node fills)

  const SPLIT_COLS = [["new_long", "New long", "buying"], ["cover", "Cover", "buying"], ["new_short", "New short", "selling"], ["exit", "Exit", "selling"]];

  // <pure:splitWindowLabel> The window sentence under the Wallet activity split's title, in one shape every poll
  // (review of Nov 11): the plugin's own label when the node's window is behind the panel's, otherwise the same
  // sentence built here from the served window, ending "the panel's own window". Null without a usable window.
  function splitWindowLabel(s) {
    if (!s || s.available !== true) return null;
    if (s.window_label) return s.window_label;
    const w = s.window || {};
    if (typeof w.start_exclusive_ms !== "number" || typeof w.end_ms !== "number" || !(w.end_ms >= w.start_exclusive_ms)) return null;
    const len = w.end_ms - w.start_exclusive_ms;
    const span = len >= 120000 ? Math.round(len / 60000) + " min" : Math.round(len / 1000) + " s";
    const clock = function (ms) { return new Date(ms).toISOString().slice(11, 19); };
    return "these wallets' node split over the node's last " + span + ", " + clock(w.start_exclusive_ms) + " to " + clock(w.end_ms) + " UTC, the panel's own window";
  }
  // </pure:splitWindowLabel>

  function WalletSplit(props) {
    const p = props.p;
    const s = p.node_activity_split;
    const nv = props.nv;
    // Two lines whatever the poll brings (review of Nov 11): the title with the flow chip pinned at its right end,
    // then the window sentence in one shape, behind the panel's window or not, followed by the provenance. Nothing
    // changes line from one poll to the next.
    const label = splitWindowLabel(s);
    const head = h("div", { className: "hd-wt-title hd-wsplit-head" },
      h("div", { className: "hd-wsplit-line" },
        h("span", { className: "hd-wsplit-name" }, h(Badge, { kind: "node", title: "node fills" }, "NODE"), " ",
          h("b", null, "Wallet activity split"), h("span", { className: "hd-dim" }, " (new long, cover, new short, exit), from each wallet's own fills")),
        nodeOn(nv) ? h(FamChip, { name: "flow", f: g(nv, "families", "flow") }) : null),
      label || nodeOn(nv) ? h("div", { className: "hd-wsplit-line hd-wsplit-sub" },
        label ? h("span", { className: "hd-dim hd-wsplit-win", title: s.as_of_note || label }, label) : null,
        nodeOn(nv) ? h("span", { className: "hd-dim hd-wsplit-prov", title: streamLabel(g(nv, "provenance", "stream")) }, (g(nv, "provenance", "mode") || "?") + " \u00b7 " +
          (g(nv, "provenance", "source") ? srcLabel(nv.provenance.source) : "source not in snapshot") + " \u00b7 epoch " + (isNum(g(nv, "provenance", "epoch")) ? nv.provenance.epoch : "none yet")) : null) : null);
    if (!s) {
      return h("div", { className: "hd-dim hd-small", "data-node-hook": "wallet-activity-split" },
        "Wallet activity split (new long, cover, new short, exit): needs node mode.");
    }
    if (s.available !== true) {
      return h("div", { className: "hd-wsplit", "data-node-hook": "wallet-activity-split" }, head,
        h(Unavailable, { reason: s.reason || "unavailable, and no reason was given", loading: s.loading === true, block: true }));
    }
    const ws = s.wallets || {};
    const order = [];
    [p.buyers, p.sellers].forEach(function (side) {
      ((side && side.listed) || []).forEach(function (x) { if (order.indexOf(x.address) < 0) order.push(x.address); });
    });
    Object.keys(ws).forEach(function (a) { if (order.indexOf(a) < 0) order.push(a); });
    const reasons = [];
    function note(r) { if (r && reasons.indexOf(r) < 0) reasons.push(r); }
    const rows = [];
    order.forEach(function (a) {
      const w = ws[a];
      if (!w) {
        rows.push(h("tr", { key: a }, h("td", null, h(Addr, { address: a })), h("td", { colSpan: 7 }, h(Unavailable, { reason: "this wallet's split isn't in the snapshot", compact: false }))));
        return;
      }
      [["full", w.full], ["aggressive", w.aggressive]].forEach(function (pair, j) {
        const sp = pair[1];
        const cells = [];
        if (!sp) {
          cells.push(h("td", { key: "na", colSpan: 6 }, h(Unavailable, { reason: pair[0] + " split not in this snapshot" })));
        } else {
          cells.push(h("td", { key: "b", className: "hd-r" }, isNum(sp.bought_usd) ? usd(sp.bought_usd) : missing()));
          cells.push(h("td", { key: "s", className: "hd-r" }, isNum(sp.sold_usd) ? usd(sp.sold_usd) : missing()));
          if (sp.available !== true) {
            cells.push(h("td", { key: "na", colSpan: 4 }, h(Unavailable, { reason: sp.reason || "unavailable, and no reason was given" }),
              isNum(sp.unclassified_usd) ? h("span", { className: "hd-dim" }, " \u00b7 unclassified " + usd(sp.unclassified_usd)) : null));
          } else {
            // A side with nothing filled has no percentage: a share of zero notional has no value, and that is not
            // missing data. Its cells say so in plain words, the plugin's reason in the tooltip and in the notes under
            // the table (Kevin, Nov 11); both sides at zero say it once across the four cells. "unavailable" stays for
            // a percentage the snapshot withholds with notional on that side (or without saying why).
            const noSide = { buying: sp.bought_usd === 0, selling: sp.sold_usd === 0 };
            const sideWhy = { buying: g(sp, "pct_reason", "buying"), selling: g(sp, "pct_reason", "selling") };
            const noPct = SPLIT_COLS.every(function (c) { return !isNum(g(sp, "pct", c[0])); });
            if (noSide.buying && noSide.selling && noPct) {
              note(sideWhy.buying); note(sideWhy.selling);
              cells.push(h("td", { key: "none", colSpan: 4, className: "hd-dim", title: [sideWhy.buying, sideWhy.selling].filter(Boolean).join("; ") || undefined },
                pair[0] === "aggressive" ? "no taker fills" : "no fills"));
            } else {
              SPLIT_COLS.forEach(function (c) {
                const uv = g(sp, "usd", c[0]);
                const pv = g(sp, "pct", c[0]);
                const why = sideWhy[c[2]];
                if (isNum(pv)) {
                  cells.push(h("td", { key: c[0], className: "hd-r" }, isNum(uv) ? usd(uv) : missing(), " ", h("b", { className: "hd-dim" }, pct(pv, 1))));
                  return;
                }
                note(why);
                // A bucket without a percentage shows only a word (the tab's own rule: never a 0 beside "unavailable").
                cells.push(h("td", { key: c[0], className: "hd-r" }, noSide[c[2]]
                  ? h("span", { className: "hd-dim", title: why || undefined }, c[2] === "buying" ? "no buys" : "no sells")
                  : h(Unavailable, { reason: why || "percentage not in snapshot", compact: true })));
              });
            }
          }
        }
        rows.push(h("tr", { key: a + ":" + pair[0], className: j ? "hd-split-aggr" : undefined },
          j === 0 ? h("td", { rowSpan: 2 }, h(Addr, { address: a, onOpen: props.onOpen })) : null,
          h("td", { className: "hd-dim" }, (sp && sp.label) || pair[0]),
          cells));
      });
    });
    const win = s.window || {};
    return h("div", { className: "hd-wsplit", "data-node-hook": "wallet-activity-split" }, head,
      h("div", { className: "hd-window" }, (s.stream || "node fills") + ", window (", hmsms(win.start_exclusive_ms), ", ", hmsms(win.end_ms), "] UTC"),
      h("div", { className: "hd-scroll hd-wt-scroll" },
        h("table", { className: "hd-table hd-wallets hd-wsplit-table" },
          h("thead", null, h("tr", null,
            h("th", { scope: "col" }, "Address"), h("th", { scope: "col" }, "Split shown"),
            h("th", { scope: "col", className: "hd-r" }, "Bought"), h("th", { scope: "col", className: "hd-r" }, "Sold"),
            SPLIT_COLS.map(function (c) {
              return h("th", { key: c[0], scope: "col", className: "hd-r", title: c[2] === "buying" ? "% of this split's bought notional" : "% of this split's sold notional" }, c[1]);
            }))),
          h("tbody", null, rows.length ? rows : h("tr", null, h("td", { colSpan: 8, className: "hd-dim" }, "No wallets listed in this window."))))),
      reasons.length ? h("ul", { className: "hd-notes" }, reasons.map(function (r) { return h("li", { key: r }, r); })) : null,
      h("div", { className: "hd-note" }, "Each wallet's own position effects. Full split: new long and cover over the wallet's bought notional, new short and exit over its sold notional, maker and taker fills included. Aggressive split: its taker fills only, over its own aggressive bought or sold notional. Not a change in open interest."));
  }

  // ---- Flow Deck: activity buckets (node fills) on a card and on a burst

  const BUCKET_SIDES = {
    buying: { label: "buy", keys: [["new_long", "new long"], ["cover", "cover"]], agg: "buying_aggressive_usd", unc: "buying_unclassified_usd", what: "aggressive buying" },
    selling: { label: "sell", keys: [["new_short", "new short"], ["exit", "exit"]], agg: "selling_aggressive_usd", unc: "selling_unclassified_usd", what: "aggressive selling" }
  };

  function BucketSide(props) {
    const ab = props.ab || {};
    const s = BUCKET_SIDES[props.side];
    const a = ab[s.keys[0][0]], b = ab[s.keys[1][0]];
    const sideNa = valueOf(a) === null && valueOf(b) === null;
    return h("div", { className: "hd-bucket" },
      h("span", { className: "hd-dn-label" }, s.label), " ",
      sideNa ? h(Fragment, null, s.keys[0][1] + " \u00b7 " + s.keys[1][1] + " ", h(Unavailable, { reason: reasonOf(a) }),
        valueOf(ab[s.unc]) !== null ? h("span", { className: "hd-dim" }, " \u00b7 unclassified ", h(V, { m: ab[s.unc], fmt: usd, compact: true })) : null)
        : s.keys.map(function (k, i) {
          const mv = ab[k[0]];
          return h(Fragment, { key: k[0] }, i ? " \u00b7 " : null, k[1] + " ", h(V, { m: mv, fmt: usd, compact: true }),
            valueOf(mv) !== null ? h(Fragment, null, " (", h(V, { m: ab[k[0] + "_pct"], fmt: pct1, compact: true }), ")") : null);
        }),
      ab[s.agg] ? h("span", { className: "hd-dim" }, " of " + s.what + " ", h(V, { m: ab[s.agg], fmt: usd, compact: true })) : null);
  }

  // Where node fills come from: the live node source and its producer epoch (the replay never feeds these).
  function nodeSrcText(src) {
    if (!src) return "node source not in this snapshot";
    return "LIVE \u00b7 " + (src.source ? srcLabel(src.source) : "source not in snapshot") + " \u00b7 epoch " +
      (src.epoch !== null && src.epoch !== undefined ? src.epoch : "none yet");
  }

  function DeckBuckets(props) {
    const ab = props.ab || {};
    const w = ab.window || {};
    const head = h("div", { className: "hd-bucket-head" },
      h(Badge, { kind: "node", title: (ab.population || "node fills") + "\n" + nodeSrcText(props.nodeSrc) }, "NODE \u00b7 " + (ab.stream || "node fills")), " ",
      props.flowFam ? h(FamChip, { name: "flow", f: props.flowFam }) : null,
      // A shifted window (the node behind the card's window, Kevin, Nov 10) names its own times in the label; the
      // "as of" note is its tooltip. A current window shows the card's times after the label.
      h("span", { className: "hd-dim", title: ab.as_of_note || undefined }, (ab.window_label || "activity buckets") +
        (!ab.as_of_note && isNum(w.start_ms) && isNum(w.end_ms) ? " (" + hms(w.start_ms) + "\u2013" + hms(w.end_ms) + " UTC)" : "")),
      props.nodeSrc ? h("span", { className: "hd-dim", title: srcLabel(props.nodeSrc.source) }, nodeSrcText(props.nodeSrc)) : null);
    if (ab.available === true) {
      return h(Fragment, null, head,
        h(BucketSide, { ab: ab, side: "buying" }),
        h(BucketSide, { ab: ab, side: "selling" }),
        h("div", { className: "hd-dim hd-small" },
          "unclassified: buying ", h(V, { m: ab.buying_unclassified_usd, fmt: usd, compact: true }),
          " \u00b7 selling ", h(V, { m: ab.selling_unclassified_usd, fmt: usd, compact: true }),
          " \u00b7 no single taker ", h(V, { m: ab.no_single_taker_usd, fmt: usd, compact: true })),
        ab.population ? h("div", { className: "hd-dim hd-small" }, ab.population) : null);
    }
    if (ab.available === false) {
      return h(Fragment, null, head, h(Unavailable, { reason: ab.reason || reasonOf(ab.new_long), loading: ab.loading === true, block: true }));
    }
    if (props.nodeCfg && props.cardIncomplete) {
      return h(Fragment, null, h("div", { className: "hd-bucket-head" }, h(Badge, { kind: "node" }, "NODE \u00b7 node fills"), " activity buckets"),
        h(Unavailable, { reason: "the card's 90 s window isn't complete, so there is no window to count node fills over", block: true }));
    }
    // Public mode: the four buckets are null with their reason (needs node mode), said once per card; the banner at
    // the top of the tab says how to turn node mode on.
    const allNode = ["new_long", "cover", "new_short", "exit"].every(function (k) {
      return valueOf(ab[k]) === null && String(reasonOf(ab[k])).indexOf("needs node mode") === 0;
    });
    if (allNode) {
      return h("div", { className: "hd-dim hd-small", title: reasonOf(ab.new_long) },
        "activity buckets (new long \u00b7 cover \u00b7 new short \u00b7 exit): ", h(Unavailable, { reason: reasonOf(ab.new_long), compact: true }));
    }
    return h(Fragment, null,
      bucketLine("buy", "new-long", ab.new_long, "cover", ab.cover),
      bucketLine("sell", "new-short", ab.new_short, "exit", ab.exit),
      valueOf(ab.new_long) === null ? h("div", { className: "hd-dim hd-small" }, reasonOf(ab.new_long)) : null);
  }

  // A burst's own activity buckets: only the burst's side, from exactly the node fills its window covers.
  function BurstNode(props) {
    const na = props.na || {};
    const side = props.side === "selling" ? "selling" : "buying";
    const w = na.window || {};
    return h("div", { className: "hd-ev-node" },
      h(Badge, { kind: "node", title: (na.population || "node fills") + "\n" + nodeSrcText(props.nodeSrc) }, "NODE"), " ",
      h("span", { className: "hd-dim" }, (na.stream || "node fills") + ", " + (na.window_label || "the burst's window") +
        (isNum(w.start_ms) && isNum(w.end_ms) ? " (" + hms(w.start_ms) + "\u2013" + hms(w.end_ms) + " UTC)" : "") + ": "),
      na.available === true ? h(BucketSide, { ab: na, side: side })
        : h(Unavailable, { reason: na.reason || reasonOf(na[BUCKET_SIDES[side].keys[0][0]]), loading: na.loading === true }),
      na.available === true && na.population ? h("div", { className: "hd-dim hd-small" }, na.population) : null);
  }

  // ------------------------------------------------------------------ flow ("Who is aggressive")

  function CvdChart(props) {
    const cvd = props.cvd || {};
    const b = cvd.buckets || [];
    if (!b.length) {
      return h("div", { className: "hd-empty" },
        cvd.reason ? h(Unavailable, { reason: cvd.reason }) : "No buckets in this snapshot yet.");
    }
    const W = 360;
    const H = 120;
    const cum = b.map(function (x) { return x.cumulative_usd; });
    const finite = cum.filter(isNum);
    const lo = Math.min.apply(null, finite.concat([0]));
    const hi = Math.max.apply(null, finite.concat([0]));
    const span = hi - lo || 1;
    const y = function (v) { return (H - 10) - (v - lo) / span * (H - 20); };
    const x = function (i) { return (i + 0.5) / b.length * W; };
    const pts = [];
    b.forEach(function (k, i) { if (isNum(k.cumulative_usd)) pts.push(x(i).toFixed(1) + "," + y(k.cumulative_usd).toFixed(1)); });
    let maxAbs = 0;
    b.forEach(function (k) { if (isNum(k.delta_usd)) maxAbs = Math.max(maxAbs, Math.abs(k.delta_usd)); });
    const bucketS = isNum(cvd.bucket_s) ? cvd.bucket_s : null;
    function tip(k) {
      return hms(k.start) + " UTC" + (bucketS ? " (" + bucketS + " s)" : "") +
        "\nbuy " + (isNum(k.buy_usd) ? usdFull(k.buy_usd) : "unavailable") +
        "\nsell " + (isNum(k.sell_usd) ? usdFull(k.sell_usd) : "unavailable") +
        "\ndelta " + (isNum(k.delta_usd) ? usdFull(k.delta_usd) : "unavailable") +
        "\ncumulative " + (isNum(k.cumulative_usd) ? usdFull(k.cumulative_usd) : "unavailable") +
        (k.complete ? "\ncomplete" : "\nINCOMPLETE: partly outside coverage or still filling");
    }
    const anyIncomplete = b.some(function (k) { return !k.complete; });
    return h("div", { className: "hd-cvd" },
      h("div", { className: "hd-cvd-line" },
        h("svg", { viewBox: "0 0 " + W + " " + H, preserveAspectRatio: "none", "aria-hidden": "true" },
          h("line", { x1: 0, x2: W, y1: y(0), y2: y(0), className: "hd-zero" }),
          h("polyline", { points: pts.join(" "), className: "hd-cvd-poly" }),
          b.map(function (k, i) {
            return isNum(k.cumulative_usd) ? h("circle", { key: i, cx: x(i), cy: y(k.cumulative_usd), r: 2.2, className: k.complete ? "hd-cvd-pt" : "hd-cvd-pt hd-cvd-pt-inc" }) : null;
          })),
        h("span", { className: "hd-cvd-tag hd-cvd-tag-hi" }, "cum. " + usd(hi, true)),
        h("span", { className: "hd-cvd-tag hd-cvd-tag-lo" }, "cum. " + usd(lo, true))),
      h("div", { className: "hd-cvd-bars", role: "list", "aria-label": "delta per bucket" }, b.map(function (k, i) {
        const v = isNum(k.delta_usd) ? k.delta_usd : null;
        const hgt = v === null || maxAbs === 0 ? 0 : Math.abs(v) / maxAbs * 48;
        return h("div", { key: i, role: "listitem", className: cx("hd-cvd-slot", !k.complete && "hd-cvd-inc"), title: tip(k) },
          v === null ? h("span", { className: "hd-cvd-na" }, "n/a") : h("div", {
            className: cx("hd-cvd-bar", v >= 0 ? "hd-bg-bid" : "hd-bg-ask"),
            style: { height: hgt.toFixed(1) + "%", bottom: v >= 0 ? "50%" : (50 - hgt).toFixed(1) + "%" }
          }));
      })),
      h("div", { className: "hd-axis" },
        h("span", null, hms(b[0].start)),
        h("span", null, "delta per " + (bucketS ? bucketS + " s" : "bucket") + ", UTC"),
        h("span", null, hms(b[b.length - 1].start))),
      h("div", { className: "hd-note" },
        anyIncomplete ? h(Fragment, null, h("span", { className: "hd-inc-swatch", "aria-hidden": "true" }), "hatched = incomplete bucket. ") : null,
        "Cumulative from " + (cvd.cumulative_from ? hms(cvd.cumulative_from) + " UTC" : "the first complete bucket") +
        (cvd.resets_at_gap ? "; it resets at every gap." : ".")));
  }

  // The figures at the top of "Who is aggressive" (Kevin, Nov 11): two rows that share their columns, net (the
  // largest, coloured by its sign) with volume and trades beside it, then the buy and sell aggressor notionals.
  // Folded, the first row only. A withheld figure says "unavailable" in its cell with the reason in its tooltip, and
  // the reasons are written out once under the grid, each with the figures it covers.
  const FLOW_ROWS = [
    [["net", "net"], ["volume", "volume"], ["trade_count", "trades"]],
    [["buy_aggressive_notional", "buy aggressor"], ["sell_aggressive_notional", "sell aggressor"]]
  ];
  const FLOW_FMT = { net: usdSigned, trade_count: intf };
  function FlowFigures(props) {
    const v = props.v || {};
    const net = valueOf(v.net);
    const cells = [];
    const reasons = [];
    (props.open ? FLOW_ROWS : FLOW_ROWS.slice(0, 1)).forEach(function (row) {
      row.forEach(function (x) {
        const key = x[0];
        if (valueOf(v[key]) === null) {
          const why = reasonOf(v[key]);
          const same = reasons.filter(function (r) { return r.reason === why; })[0];
          if (same) same.labels.push(x[1]); else reasons.push({ reason: why, labels: [x[1]] });
        }
        cells.push(h("div", { key: key, className: cx("hd-flow-cell", key === "net" && "hd-flow-net", key === "sell_aggressive_notional" && "hd-flow-cell-wide") },
          h("span", { className: "hd-flow-label" }, x[1]),
          h(V, { m: v[key], fmt: FLOW_FMT[key] || usd, compact: true, className: key === "net" && net !== null ? (net >= 0 ? "hd-bid" : "hd-ask") : null })));
      });
    });
    return h(Fragment, null,
      h("div", { className: "hd-flow-top" }, cells),
      reasons.length ? h("div", { className: "hd-note hd-flow-why" }, reasons.map(function (r, i) {
        return h("div", { key: i }, r.labels.join(", ") + ": " + r.reason);
      })) : null);
  }

  function FlowPanel(props) {
    const m = props.m;
    const fl = g(m, "flow") || {};
    const v = fl.values || {};
    const w = fl.window || {};
    const lp = fl.large_prints || {};
    // Folded (Kevin, Nov 11): the first row of figures only; the window, the CVD and the large prints need EXPAND.
    const open = props.open !== false;
    return h(Panel, {
      id: "flow", className: "hd-p-flow", title: "Who is aggressive",
      why: h("p", null, "Aggressive flow: buys minus sells that crossed the spread, by the documented aggressor side, each trade counted once, over the observed window."),
      badges: h(Prov, { mode: g(m, "provenance", "mode"), source: g(m, "provenance", "source"), what: "trades" }),
      status: h(Fresh, { f: g(m, "freshness", "trades"), label: "trades" }),
      open: open, onToggle: props.onToggle
    },
    h(FlowFigures, { v: v, open: open }),
    open ? h(Fragment, null,
      h("div", { className: "hd-window" },
        w.reason ? h(Unavailable, { reason: w.reason })
          : h(Fragment, null, "window (", hmsms(w.start), ", ", hmsms(w.end), "] UTC \u00b7 ",
            isNum(w.length_s) ? secs(w.length_s) : "length not in snapshot", w.since ? " \u00b7 since " + w.since : "")),
      h(CvdChart, { cvd: fl.cvd }),
      h("div", { className: "hd-lp" },
        h("div", null, h("b", null, "Large prints"), " \u2265 ", isNum(lp.threshold_usd) ? usd(lp.threshold_usd) : "threshold not in snapshot",
          ": ", isNum(lp.count) ? intf(lp.count) : ("count unavailable" + (lp.reason ? ": " + lp.reason : "")),
          isNum(lp.count) && (lp.prints || []).length && lp.count > Math.min(8, lp.prints.length)
            ? h("span", { className: "hd-dim" }, " \u00b7 " + listCount("latest", Math.min(8, lp.prints.length), "listed", lp.count)) : null,
          lp.note ? h("span", { className: "hd-dim" }, " \u00b7 " + lp.note) : null),
        (lp.prints || []).length ? h("ul", { className: "hd-lp-list" }, lp.prints.slice(0, 8).map(function (t, i) {
          return h("li", { key: t.tid || i },
            h("span", { className: "hd-num" }, hmsms(t.time)), " ",
            h("b", { className: t.side === "B" ? "hd-bid" : "hd-ask" }, t.side === "B" ? "Buy" : "Sell"), " ",
            h("span", { className: "hd-num" }, isNum(t.notional_usd) ? usd(t.notional_usd) : missing()), " @ ",
            h("span", { className: "hd-num" }, isNum(t.px) ? px(t.px) : missing()));
        })) : null)) : null);
  }

  // ------------------------------------------------------------------ observed depth ("Book pressure")

  function covered(s) { return !!s && s.status === "covered" && valueOf(s.notional_usd) !== null; }

  function DepthSide(props) {
    const s = props.s || {};
    const side = props.side;
    if (!covered(s)) {
      return h("div", { className: cx("hd-depth-side", "hd-depth-" + side) },
        h("div", { className: "hd-depth-nc", title: reasonOf(s.notional_usd) }, "not covered"));
    }
    return h("div", { className: cx("hd-depth-side", "hd-depth-" + side) },
      h("div", { className: "hd-depth-barbox" },
        h("div", {
          className: cx("hd-depth-bar", side === "bid" ? "hd-bg-bid" : "hd-bg-ask"),
          style: { width: Math.max(4, props.w) + "%" }, title: usdFull(s.notional_usd.value) + (isNum(s.size_coin) ? " \u00b7 " + sz(s.size_coin) + " coin" : "")
        }, usd(s.notional_usd.value))),
      h("div", { className: "hd-small hd-dim" },
        (s.book || "book not named") + (isNum(s.edge_resolution) ? " \u00b7 edge \u00b1" + px(s.edge_resolution) : "") +
        (isNum(s.levels_counted) ? " \u00b7 " + intf(s.levels_counted) + " levels" : "")));
  }

  // Written out under a band whose side isn't covered: the reason, then that side's observed
  // depth within the returned levels of each book; and the imbalance reason when it's null.
  function DepthBandNote(props) {
    const b = props.b;
    const obs = props.observed || {};
    const lines = [];
    ["bid", "ask"].forEach(function (side) {
      const s = b[side] || {};
      if (covered(s)) return;
      const kinds = Object.keys(obs);
      lines.push(h("div", { key: side },
        h("b", { className: side === "bid" ? "hd-bid" : "hd-ask" }, side === "bid" ? "bids" : "asks"), ": ",
        h("span", { className: "hd-na" }, reasonOf(s.notional_usd)),
        ". Observed depth within returned levels: ",
        kinds.length ? kinds.map(function (k, i) {
          const o = g(obs, k, side);
          return h("span", { key: k }, (i ? " \u00b7 " : "") + k + " ",
            o ? h(Fragment, null, h(V, { m: o.notional_usd, fmt: usd, compact: true }), isNum(o.span_pct) ? " to " + pct(o.span_pct, 2) + " from mid" : "")
              : h(Unavailable, { reason: g(obs, k, "reason") || "not in snapshot", compact: true }));
        }) : "not in snapshot", "."));
    });
    if (valueOf(b.imbalance) === null) {
      lines.push(h("div", { key: "imb", className: "hd-dim" }, "imbalance unavailable: " + reasonOf(b.imbalance)));
    }
    return lines.length ? h("div", { className: "hd-depth-note" }, lines) : null;
  }

  // The coarse-bucket approximation for one band: never shown as exact.
  function ApproxLine(props) {
    const a = props.a || {};
    function side(s, cls) {
      if (!s || s.status !== "approximate") return h(Unavailable, { reason: reasonOf(s && s.approx_usd) || "unavailable", compact: true });
      const r = s.range_usd || [];
      return h("span", { className: cls, title: (s.aggregation || "") + (isNum(s.bucket_width) ? " \u00b7 bucket " + px(s.bucket_width) : "") },
        "~" + usd(valueOf(s.approx_usd)) + (isNum(r[0]) && isNum(r[1]) ? " [" + usd(r[0]) + "\u2013" + usd(r[1]) + "]" : ""));
    }
    const imb = valueOf(a.imbalance);
    return h("div", { className: "hd-depth-approx hd-small", title: a.convention || "" },
      h("span", { className: "hd-pill" }, "approx"), " ",
      h("span", { className: "hd-dim" }, (g(a, "bid", "aggregation") || g(a, "ask", "aggregation") || "aggregated") + ": "),
      "bids ", side(a.bid, "hd-bid"), " \u00b7 asks ", side(a.ask, "hd-ask"),
      " \u00b7 imbalance ", imb === null ? h("span", { className: "hd-dim" }, "unavailable") : ratioSigned(imb) + " (approx)");
  }

  function DepthPanel(props) {
    const m = props.m;
    const depth = g(m, "book", "depth") || {};
    const bands = depth.bands || [];
    const observed = depth.observed || {};
    const bbo = g(m, "book", "bbo") || {};
    const fr = g(m, "freshness") || {};
    return h(Panel, {
      id: "depth", className: "hd-p-depth", title: "Observed depth",
      label: "Book pressure position: observed depth",
      why: h("p", null, "Exact notional within \u00b10.25/0.5/1% of mid only from full-precision levels that reach the band; aggregated buckets give a labeled approximation with its range. Imbalance is (bid \u2212 ask) / (bid + ask) for the band; positive means more bid depth."),
      badges: h(Prov, { mode: g(m, "provenance", "mode"), source: g(m, "provenance", "source"), what: "l2Book" }),
      status: h(Fragment, null, h(Fresh, { f: fr.book_full, label: "full" }), h(Fresh, { f: fr.book_sf4, label: "nSigFigs=4" }), h(Fresh, { f: fr.book_sf3, label: "nSigFigs=3" }),
        fr.book_sf2 ? h(Fresh, { f: fr.book_sf2, label: "nSigFigs=2" }) : null)
    },
    h("div", { className: "hd-depth-head" }, h("span", null, "band"), h("span", { className: "hd-bid" }, "bids"), h("span", { className: "hd-ask" }, "asks"), h("span", { className: "hd-r" }, "imbalance")),
    bands.length ? bands.map(function (band) {
      const b = band.exact || {};
      const bid = valueOf(g(b, "bid", "notional_usd"));
      const ask = valueOf(g(b, "ask", "notional_usd"));
      const mx = Math.max(bid || 0, ask || 0);
      const imb = valueOf(b.imbalance);
      return h("div", { key: band.band_pct, className: "hd-depth-row" },
        h("span", { className: "hd-num hd-depth-label" }, "\u00b1" + band.band_pct + "%"),
        h(DepthSide, { s: b.bid, side: "bid", w: mx > 0 && bid !== null ? bid / mx * 100 : 0 }),
        h(DepthSide, { s: b.ask, side: "ask", w: mx > 0 && ask !== null ? ask / mx * 100 : 0 }),
        h("span", { className: "hd-r hd-num", title: "(bid \u2212 ask) / (bid + ask) for this band; positive = more bid depth" },
          imb === null ? h(Unavailable, { reason: reasonOf(b.imbalance), compact: true })
            : h(Fragment, null, ratioSigned(imb), h("span", { className: "hd-dim" }, imb > 0 ? " bid" : (imb < 0 ? " ask" : "")))),
        h(DepthBandNote, { b: b, observed: observed }),
        h(ApproxLine, { a: band.approximate }));
    }) : h("div", { className: "hd-empty" }, "No depth bands in this snapshot."),
    h("div", { className: "hd-sep" }),
    h("div", { className: "hd-subhead" }, "Observed depth within returned levels"),
    Object.keys(observed).length ? Object.keys(observed).map(function (k) {
      const o = observed[k] || {};
      if (o.reason) {
        return h("div", { key: k, className: "hd-obs-row" },
          h("span", { className: "hd-obs-book" }, k),
          h("span", { className: "hd-obs-span2" }, h(Unavailable, { reason: o.reason })));
      }
      function cell(s, side) {
        if (!s) return h("span", { className: "hd-depth-" + side }, h(Unavailable, { reason: "side not in snapshot", compact: true }));
        return h("span", {
          className: "hd-obs-cell hd-depth-" + side,
          title: (s.label || "") + (isNum(s.deepest_px) ? "\ndeepest level " + px(s.deepest_px) : "") + (isNum(s.size_coin) ? "\n" + sz(s.size_coin) + " coin" : "")
        },
        h(V, { m: s.notional_usd, fmt: usd, compact: true, className: side === "bid" ? "hd-bid" : "hd-ask" }),
        h("span", { className: "hd-dim hd-small" }, (isNum(s.levels) ? " " + s.levels + " lv" : "") + (isNum(s.span_pct) ? " \u00b7 to " + pct(s.span_pct, 2) : "")));
      }
      return h("div", { key: k, className: "hd-obs-row" },
        h("span", { className: "hd-obs-book" }, k, isNum(o.edge_resolution) ? h("span", { className: "hd-dim hd-small" }, " \u00b7 res " + px(o.edge_resolution)) : null),
        cell(o.bid, "bid"), cell(o.ask, "ask"));
    }) : h("div", { className: "hd-empty" }, "No observed depth in this snapshot."),
    depth.note ? h("div", { className: "hd-note" }, depth.note + ".") : null,
    h("div", { className: "hd-note" }, h("b", null, "bbo: "), String(bbo.status || "status not in snapshot").replace("_", " "),
      ", prices never shown",
      bbo.last_event_source_time ? " \u00b7 last event " + hmsms(bbo.last_event_source_time) + " UTC" : "",
      bbo.matches_fast_book_top === true ? " \u00b7 matches the fast book top" : (bbo.matches_fast_book_top === false ? " \u00b7 differs from the fast book top" : ""),
      bbo.reason ? h("details", { className: "hd-details" }, h("summary", null, "why"), bbo.reason) : null));
  }

  // ------------------------------------------------------------------ tape

  function TapePanel(props) {
    const m = props.m;
    const tape = g(m, "flow", "tape") || [];
    const anySnapshot = tape.some(function (t) { return t.counted === false; });
    const anyEarlier = tape.some(function (t) { return t.segment && t.segment !== "current"; });
    const uncounted = tape.filter(function (t) { return t.counted === false || (t.segment && t.segment !== "current"); }).length;
    const tpx = pxWith(decimalsOf(tape.map(function (t) { return t.px; })));
    return h(Panel, {
      id: "tape", className: "hd-p-tape", title: "Tape",
      why: h(Fragment, null,
        h("p", null, "Public trades, newest first, times in UTC. Side is the aggressor: Buy = buyer took, Sell = seller took."),
        h("p", null, props.nodeOn
          ? "Whether a stop, TWAP slice or liquidation caused a trade isn't in public trades; those flags are on the node's own fills, in the Node tape panel. Public trades and node fills are separate streams and are never summed."
          : "Whether a stop, TWAP slice or liquidation caused a trade isn't in public trades; node mode adds a Node tape with those flags on the node's own fills.")),
      badges: h(Prov, { mode: g(m, "provenance", "mode"), source: g(m, "provenance", "source"), what: "trades" }),
      status: h(Fragment, null, h(Fresh, { f: g(m, "freshness", "trades"), label: "trades" }),
        tape.length ? h("span", { className: "hd-dim" },
          listCount("latest", tape.length, "trades", g(m, "flow", "values", "trade_count"), "in the window") +
          (uncounted ? " (" + intf(uncounted) + " of the " + intf(tape.length) + " not counted: before coverage or before a gap, dimmed)" : "")) : null),
      flush: true
    },
    tape.length ? h("div", { className: "hd-scroll hd-tape-scroll" },
      h("table", { className: "hd-table hd-tape" },
        h("thead", null, h("tr", null,
          h("th", { scope: "col" }, "Time"), h("th", { scope: "col" }, "Side"), h("th", { scope: "col", className: "hd-r" }, "Price"),
          h("th", { scope: "col", className: "hd-r" }, "Size"), h("th", { scope: "col", className: "hd-r" }, "Notional"),
          h("th", { scope: "col" }, "Buyer"), h("th", { scope: "col" }, "Seller"))),
        h("tbody", null, tape.map(function (t, i) {
          const snap = t.counted === false;
          const earlier = !!t.segment && t.segment !== "current";
          const side = t.side === "B" ? "Buy" : (t.side === "A" ? "Sell" : String(t.side));
          const rowTitle = earlier ? "from an earlier coverage segment (" + t.segment + "): not in the current window"
            : (snap ? "from the subscription snapshot, before coverage: not counted in flow" : undefined);
          return h("tr", { key: (t.tid || "") + ":" + i, className: (snap || earlier) ? "hd-dimrow" : undefined, title: rowTitle },
            h("td", { className: "hd-num" }, hmsms(t.time), earlier ? h("span", { className: "hd-pill" }, "before gap")
              : (snap ? h("span", { className: "hd-pill" }, "snapshot") : null)),
            h("td", { className: t.side === "B" ? "hd-bid hd-b" : "hd-ask hd-b", title: t.aggressor ? "aggressor: " + t.aggressor : undefined }, side),
            h("td", { className: "hd-r hd-num" }, isNum(t.px) ? tpx(t.px) : missing()),
            h("td", { className: "hd-r hd-num" }, isNum(t.sz) ? sz(t.sz) : missing()),
            h("td", { className: "hd-r hd-num" }, isNum(t.notional_usd) ? usd(t.notional_usd) : missing()),
            h("td", null, h(Addr, { address: t.buyer })),
            h("td", null, h(Addr, { address: t.seller })));
        })))) : h("div", { className: "hd-empty" }, "No trades on the tape in this snapshot."),
    anySnapshot ? h("div", { className: "hd-note" }, h("span", { className: "hd-pill" }, "snapshot"),
      " dimmed rows came with the subscription snapshot, before coverage started; flow doesn't count them.") : null,
    anyEarlier ? h("div", { className: "hd-note" }, h("span", { className: "hd-pill" }, "before gap"),
      " dimmed rows belong to an earlier coverage segment, before the last gap; the current windows don't include them.") : null);
  }

  // ------------------------------------------------------------------ Flow Deck ("Alerts")

  function RegimeBadge(props) {
    const r = props.regime;
    return h("span", {
      className: cx("hd-regime", "hd-regime-" + (r ? (REGIME_TONE[r] || "dim") : "none"), props.unconfirmed && "hd-regime-unconf"),
      title: props.title
    }, r || "NO REGIME");
  }

  function DeckNum(props) {
    // One "label value" pair; key = the regime's key number (highlighted with a "<" marker).
    return h("div", { className: cx("hd-dn", props.isKey && "hd-dn-key") },
      h("span", { className: cx("hd-dn-label", props.strong && "hd-dn-strong") }, props.label),
      h("span", { className: "hd-dn-val" }, props.children),
      props.isKey ? h("span", { className: "hd-dn-mark", title: "the number this regime is read by" }, "<") : null);
  }

  function bucketLine(side, n1, m1, n2, m2) {
    const bothNode = valueOf(m1) === null && valueOf(m2) === null &&
      String(reasonOf(m1)).indexOf("needs node mode") === 0 && String(reasonOf(m2)).indexOf("needs node mode") === 0;
    return h("div", { className: "hd-bucket" },
      h("span", { className: "hd-dn-label" }, side), " ",
      bothNode ? h(Fragment, null, n1 + " \u00b7 " + n2 + " ", h("span", { className: "hd-node-inline", title: reasonOf(m1) }, "needs node mode"))
        : h(Fragment, null, n1 + " ", h(V, { m: m1, fmt: usd, compact: true }), " \u00b7 " + n2 + " ", h(V, { m: m2, fmt: usd, compact: true })));
  }

  function DeckCard(props) {
    const name = props.name;
    const d = props.d || {};
    const card = d.card || {};
    const n = card.numbers || {};
    const conf = card.confirmed_regime;              // the latched regime
    const live = card.live_classification;           // what this tick's window numbers classify as
    const pending = card.pending;
    const unavailable = !live;                       // incomplete window, unverified trades, warming up
    const cardReason = unavailable ? reasonOf(card.regime) : null;
    const liveMeaning = live && live.meaning;
    const key = liveMeaning && liveMeaning.key_number ? KEY_NUMBER_FIELD[liveMeaning.key_number] : null;
    const compactIf = function (mm) {
      return !!(mm && mm.reason && ((cardReason && mm.reason === cardReason) || String(mm.reason).indexOf("needs node mode") === 0));
    };
    const tw = n.top_wallet;
    const ab = card.activity_buckets || {};
    const lc = card.last_confirmed;
    function num_(label, field, fmt, strong) {
      return h(DeckNum, { label: label, isKey: key === field, strong: strong },
        h(V, { m: n[field], fmt: fmt, compact: compactIf(n[field]) }));
    }
    const head = h("div", { className: "hd-deck-head" },
        h("span", { className: "hd-deck-mkt" }, name),
        h("span", { className: "hd-deck-px" }, h(V, { m: n.price, fmt: px, compact: true })));
    const reasonEl = unavailable ? h("div", { className: "hd-deck-reason" }, h(Unavailable, { reason: cardReason })) : null;
    const lcEl = lc ? h("div", { className: "hd-dim hd-small" }, "last confirmed: ", h(RegimeBadge, { regime: lc.regime }), " since " + hms(lc.since) + "Z" +
        (isNum(lc.as_of_tick_ms) ? " as of tick " + hms(lc.as_of_tick_ms) + "Z" : "") + " \u00b7 " + (lc.note || "historical")) : null;
    const states = !unavailable ? h("div", { className: "hd-deck-states" },
        h("div", { className: "hd-deck-state" },
          h("span", { className: "hd-dn-label" }, "confirmed"),
          conf ? h(Fragment, null, h(RegimeBadge, { regime: conf.state, title: "the latched regime (needs 2 consecutive ticks)" }),
            h("span", { className: "hd-deck-since" }, " since " + (conf.since ? hms(conf.since) + "Z" : "?") +
              " (" + (isNum(conf.held_s) ? heldS(conf.held_s) : "held unavailable") + ")"),
            conf.tag ? h("span", { className: "hd-deck-tag" }, " [" + conf.tag + "]") : null)
            : h("span", { className: "hd-dim" }, reasonOf(card.regime))),
        h("div", { className: "hd-deck-state" },
          h("span", { className: "hd-dn-label" }, "now"),
          h(RegimeBadge, { regime: live.state, unconfirmed: !conf || conf.state !== live.state, title: "this tick's window classifies as " + live.state }),
          h("span", { className: "hd-deck-since" }, " tick " + hms(live.tick) + "Z" + (live.tag ? " [" + live.tag + "]" : "")),
          live.sparse ? h("span", { className: "hd-pill", title: live.sparse_note || "" }, "sparse") : null),
        pending ? h("div", { className: "hd-deck-state hd-deck-pending" },
          h("span", { className: "hd-dn-label" }, "pending"),
          h(RegimeBadge, { regime: pending.state, unconfirmed: true }),
          h("span", { className: "hd-deck-since" }, " " + pending.ticks + " of " + (pending.of || 2) + " ticks")) : null) : null;
    const rule = h("div", { className: "hd-deck-rule", "aria-hidden": "true" });
    const grid = h("div", { className: "hd-deck-grid" },
        num_("move", "move_bps", bpsSigned),
        num_("net flow", "net_flow_usd", usdSigned),
        num_("vol", "volume_usd", usd),
        num_("trades", "trades", intf),
        h("div", { className: "hd-dn-wide", title: valueOf(n.impact) !== null ? n.impact.unit : undefined },
          num_("IMPACT", "impact", function (v) { return num(v, 2, 1) + " bps/$M"; }, true)),
        h("div", { className: "hd-dn-wide", title: "aggressive buy notional / aggressive sell notional" },
          num_("PRESSURE", "pressure", function (v) { return num(v, 2, 2) + " buy/sell"; }, true)),
        h("div", { className: "hd-dn-wide" }, num_("accounts", "accounts", function (v) {
          return intf(v) + (n.accounts && n.accounts.unit ? " " + n.accounts.unit : "");
        })));
    // The window's path: six 15 s points (the card's own tick data), each with its last price, move from the previous
    // point and net aggressive flow; absent on a withheld card. Nothing computed here.
    const path = card.path;
    const pathEl = path && Array.isArray(path.points) ? h("div", { className: "hd-deck-path" },
      h("span", { className: "hd-dn-label", title: path.note || "" }, "path"),
      path.first_trade && isNum(path.first_trade.price) ? h("span", { className: "hd-dim" }, "from " + px(path.first_trade.price) + " at " + hms(path.first_trade.time_ms) + "Z") : null,
      path.points.map(function (pt, i) {
        const tone = isNum(pt.move_bps) ? (pt.move_bps > 0 ? "hd-bid" : (pt.move_bps < 0 ? "hd-ask" : "hd-dim")) : "hd-dim";
        return h("span", { key: i, className: "hd-pp", title: pt.reason || ("to " + hms(pt.tick_ms) + "Z: " + (isNum(pt.trades) ? intf(pt.trades) + " trades" : "")) },
          h("span", { className: "hd-dim" }, hms(pt.tick_ms).slice(3) + " "),
          isNum(pt.price) ? px(pt.price) : "no trades", " ",
          isNum(pt.move_bps) ? h("b", { className: tone }, bpsSigned(pt.move_bps)) : null, " ",
          isNum(pt.net_flow_usd) ? h("span", { className: pt.net_flow_usd >= 0 ? "hd-bid" : "hd-ask" }, usdSigned(pt.net_flow_usd)) : null);
      })) : null;
    const dom = card.dominated_by;
    const domEl = dom && dom.summary ? h("div", { className: cx("hd-deck-dom", dom.any && "hd-deck-dom-on"), title: dom.rule || "" },
      h("span", { className: "hd-dn-label" }, dom.any ? "dominated" : "no dominance"), " ", dom.summary) : null;
    const valid = (conf && conf.validation) || (live && live.validation) || (pending && pending.validation) || null;
    const validEl = valid ? h("div", { className: "hd-dim hd-small" }, "labels: " + valid) : null;
    const twEl = h("div", { className: "hd-deck-tw" },
        h("span", { className: "hd-dn-label" }, "top wallet"),
        tw && tw.value ? h(Fragment, null,
          h("b", { className: "hd-num" }, isNum(tw.share_pct) ? pct(tw.share_pct, 0) : "share unavailable"), " ",
          h(Addr, { address: tw.value }), " ",
          h("span", { className: "hd-num", title: tw.net_label || undefined },
            "net aggr " + (isNum(tw.net_aggressive_usd) ? usdSigned(tw.net_aggressive_usd) : "unavailable") +
            (isNum(tw.aggressive_bought_usd) && isNum(tw.aggressive_sold_usd)
              ? " (bought " + usd(tw.aggressive_bought_usd) + " \u00b7 sold " + usd(tw.aggressive_sold_usd) + ")" : "")),
          h("div", { className: "hd-dim hd-small" }, (tw.share_label || "share label not in snapshot") + (tw.note ? " \u00b7 " + tw.note : "")))
          : h(Unavailable, { reason: reasonOf(tw), compact: compactIf(tw) }));
    const buckets = h("div", { className: "hd-deck-buckets", "data-node-hook": "deck-activity-buckets", title: ab.hook ? "hook: " + ab.hook : undefined },
        h(DeckBuckets, { ab: ab, nodeCfg: !!props.nodeSrc, nodeSrc: props.nodeSrc, flowFam: props.flowFam, cardIncomplete: card.complete !== true }));
    const meaning = liveMeaning ? h("div", { className: "hd-deck-meaning" },
        h("div", { className: "hd-deck-what" }, "now " + liveMeaning.state + " (this window):"),
        h("p", null, liveMeaning.text),
        conf && conf.meaning && conf.state !== live.state ? h(Fragment, null,
          h("div", { className: "hd-deck-what" }, "confirmed " + conf.meaning.state + ":"),
          h("p", null, conf.meaning.text)) : null,
        live.sparse && live.sparse_note ? h("div", { className: "hd-dim hd-small" }, "sparse: " + live.sparse_note) : null,
        h("div", { className: "hd-dim hd-small" }, "Regimes are heuristic classifications of these window numbers; they don't establish a cause.")) : null;
    const foot = h("div", { className: "hd-deck-foot" },
        isNum(card.window_start_ms) && isNum(card.window_end_ms)
          ? "window " + hms(card.window_start_ms) + "\u2013" + hms(card.window_end_ms) + " UTC (" + card.window_s + " s, tick every " + card.tick_s + " s)"
          : "window " + (card.window_s || "?") + " s, tick every " + (card.tick_s || "?") + " s",
        " ", h(Fresh, { f: d.trades_freshness, label: "trades" }),
        g(d, "provenance", "mode") && g(d, "provenance", "mode") !== "LIVE" ? h(ModeBadge, { mode: d.provenance.mode, title: d.provenance.source }) : null,
        props.snapshotId ? h(AskButton, { small: true, label: "ask Hermes",
          question: askQuestion("card", name, props.snapshotId, conf ? conf.state : (live ? live.state : null)) }) : null);
    // Wide (the card under the summary): three columns, regime and foot; numbers and top wallet; buckets and meaning.
    if (props.wide) {
      return h("article", { className: "hd-deck-card hd-deck-wide", "aria-label": "Flow Deck " + name },
        h("div", { className: "hd-dw-col" }, head, reasonEl, lcEl, states, validEl, foot),
        h("div", { className: "hd-dw-col" }, grid, pathEl, domEl, twEl),
        h("div", { className: "hd-dw-col" }, buckets, meaning));
    }
    return h("article", { className: "hd-deck-card", "aria-label": "Flow Deck " + name },
      head, reasonEl, lcEl, states, validEl, rule, grid, pathEl, domEl, twEl, buckets, meaning, foot);
  }

  // The compact card (Kevin, Nov 10: the original deck's density, the key information in a line): a header line with
  // the market, price, the latched regime with its confirmation time and what is pending; one line of the window's
  // numbers with the regime's key number marked; one line of the node fills split; the rest (path, dominance, top
  // wallet detail, meaning, window and freshness) behind a closed "details" fold. Every value is the card's own.
  function DeckLine(props) {
    const name = props.name;
    const d = props.d || {};
    const card = d.card || {};
    const n = card.numbers || {};
    const conf = card.confirmed_regime;
    const live = card.live_classification;
    const pending = card.pending;
    const unavailable = !live;
    const cardReason = unavailable ? reasonOf(card.regime) : null;
    const liveMeaning = live && live.meaning;
    const key = liveMeaning && liveMeaning.key_number ? KEY_NUMBER_FIELD[liveMeaning.key_number] : null;
    const tw = n.top_wallet;
    const ab = card.activity_buckets || {};
    const sameNow = !!(conf && live && conf.state === live.state);
    function cell(label, field, fmt, strong) {
      return h("span", { className: cx("hd-dl-cell", key === field && "hd-dl-key", strong && "hd-dl-strong") },
        h("span", { className: "hd-dl-k" }, label), " ", h(V, { m: n[field], fmt: fmt, compact: true }),   // the reason in the tooltip
        key === field ? h("span", { className: "hd-dl-mark", title: "the number to watch for this regime" }, " <") : null);
    }
    const head = h("div", { className: "hd-dl-row hd-dl-head" },
      h("span", { className: "hd-deck-mkt" }, name),
      h("span", { className: "hd-deck-px hd-num" }, h(V, { m: n.price, fmt: px, compact: true })),
      unavailable
        ? h("span", { className: "hd-dl-reason", title: cardReason || "" }, h("span", { className: "hd-regime hd-regime-none" }, "NO REGIME"), " " + (cardReason || "unavailable"))
        : h(Fragment, null,
          conf ? h(RegimeBadge, { regime: conf.state, title: "the latched regime (needs 2 consecutive ticks)" })
            : h("span", { className: "hd-regime hd-regime-none", title: reasonOf(card.regime) }, "NOT CONFIRMED"),
          h("span", { className: "hd-deck-since" }, conf ? "since " + (conf.since ? hms(conf.since) + "Z" : "?") + (isNum(conf.held_s) ? " (" + heldS(conf.held_s) + ")" : "") : ""),
          !sameNow ? h("span", { className: "hd-dl-now", title: "this tick's window classifies as " + live.state + ", not confirmed" }, "now ", h(RegimeBadge, { regime: live.state, unconfirmed: true })) : null,
          pending ? h("span", { className: "hd-deck-pending" }, "pending " + pending.ticks + " of " + (pending.of || 2)) : null,
          live.sparse ? h("span", { className: "hd-pill", title: live.sparse_note || "" }, "sparse") : null),
      props.snapshotId ? h("span", { className: "hd-dl-ask" }, h(AskButton, { small: true, label: "ask Hermes",
        question: askQuestion("card", name, props.snapshotId, conf ? conf.state : (live ? live.state : null)) })) : null);
    const nums = h("div", { className: "hd-dl-row hd-dl-nums" },
      cell("move", "move_bps", bpsSigned), cell("net flow", "net_flow_usd", usdSigned), cell("vol", "volume_usd", usd), cell("trades", "trades", intf),
      cell("IMPACT", "impact", function (v) { return num(v, 2, 1) + " bps/$M"; }, true),
      cell("PRESSURE", "pressure", function (v) { return num(v, 2, 2); }, true),
      cell("accounts", "accounts", intf),
      h("span", { className: "hd-dl-cell" }, h("span", { className: "hd-dl-k" }, "top wallet"), " ",
        tw && tw.value ? h(Fragment, null, h("b", { className: "hd-num" }, isNum(tw.share_pct) ? pct(tw.share_pct, 0) : "?"), " ", h(Addr, { address: tw.value })) : h(Unavailable, { reason: reasonOf(tw), compact: true })));
    const split = h("div", { className: "hd-dl-row hd-dl-split", "data-node-hook": "deck-activity-buckets" },
      h("span", { className: "hd-dl-cell" }, h("span", { className: "hd-dl-k hd-bid" }, "buy"), " new-long ", h(V, { m: ab.new_long, fmt: usd, compact: true }), " \u00b7 cover ", h(V, { m: ab.cover, fmt: usd, compact: true })),
      h("span", { className: "hd-dl-cell" }, h("span", { className: "hd-dl-k hd-ask" }, "sell"), " new-short ", h(V, { m: ab.new_short, fmt: usd, compact: true }), " \u00b7 exit ", h(V, { m: ab.exit, fmt: usd, compact: true })),
      ab.stream ? h("span", { className: "hd-dim hd-dl-src" }, ab.stream) : null);
    // Everything else, closed by default.
    const path = card.path;
    const dom = card.dominated_by;
    const valid = (conf && conf.validation) || (live && live.validation) || (pending && pending.validation) || null;
    const lc = card.last_confirmed;
    const details = h(Why, { className: "hd-dl-fold", label: "details" },
      h("div", { className: "hd-dl-details" },
        liveMeaning ? h("div", null, h("b", null, "what " + liveMeaning.state + " means: "), liveMeaning.text) : null,
        conf && conf.meaning && live && conf.state !== live.state ? h("div", null, h("b", null, "what " + conf.meaning.state + " means: "), conf.meaning.text) : null,
        path && Array.isArray(path.points) ? h("div", null, h("b", null, "path: "), path.points.map(function (pt, i) {
          return h("span", { key: i, className: "hd-pp", title: pt.reason || "" }, hms(pt.tick_ms).slice(3) + " " + (isNum(pt.price) ? px(pt.price) : "no trades") + " " +
            (isNum(pt.move_bps) ? bpsSigned(pt.move_bps) : "") + " " + (isNum(pt.net_flow_usd) ? usdSigned(pt.net_flow_usd) : ""));
        })) : null,
        dom && dom.summary ? h("div", null, h("b", null, (dom.any ? "dominated: " : "no dominance: ")), dom.summary) : null,
        tw && tw.value ? h("div", null, h("b", null, "top wallet: "), (tw.share_label || "") + " \u00b7 net aggr " + (isNum(tw.net_aggressive_usd) ? usdSigned(tw.net_aggressive_usd) : "unavailable") +
          (isNum(tw.aggressive_bought_usd) && isNum(tw.aggressive_sold_usd) ? " (bought " + usd(tw.aggressive_bought_usd) + " \u00b7 sold " + usd(tw.aggressive_sold_usd) + ")" : "")) : null,
        h("div", { className: "hd-deck-buckets" }, h(DeckBuckets, { ab: ab, nodeCfg: !!props.nodeSrc, nodeSrc: props.nodeSrc, flowFam: props.flowFam, cardIncomplete: card.complete !== true })),
        lc ? h("div", null, h("b", null, "last confirmed: "), lc.regime + " since " + hms(lc.since) + "Z \u00b7 " + (lc.note || "historical")) : null,
        valid ? h("div", { className: "hd-dim" }, "labels: " + valid) : null,
        h("div", { className: "hd-dim" }, (isNum(card.window_start_ms) && isNum(card.window_end_ms)
          ? "window " + hms(card.window_start_ms) + "\u2013" + hms(card.window_end_ms) + " UTC (" + card.window_s + " s, tick every " + card.tick_s + " s)"
          : "window " + (card.window_s || "?") + " s, tick every " + (card.tick_s || "?") + " s"), " ", h(Fresh, { f: d.trades_freshness, label: "trades" }),
          g(d, "provenance", "mode") && g(d, "provenance", "mode") !== "LIVE" ? h(ModeBadge, { mode: d.provenance.mode, title: d.provenance.source }) : null),
        h("div", { className: "hd-dim" }, "Regimes are heuristic classifications of these window numbers; they don't establish a cause.")));
    return h("article", { className: "hd-deck-card hd-dl", "aria-label": "Flow Deck " + name }, head, nums, split, details);
  }

  // Every event row has the same five columns (review of Nov 11): time | market | TYPE | body | meta, so the chips and
  // the text line up down the list, and a row's detail lines sit under the body column. The TYPE chip says what the row is.
  const EVENT_TYPES = {
    regime_change: ["REGIME", "regime", "regime change: the market's regime over its 90 s window moved to another class"],
    regime_ended_by_gap: ["GAP", "gap", "the regime ended at a coverage gap; no regime or burst spans a gap"],
    burst: ["BURST", "burst", "burst: aggressive notional above the market's burst rule within 60 s"],
    liquidation_burst: ["LIQUIDATION", "liq", "liquidation alert: liquidations in the window at or above the alert's count or notional"],
    move: ["MOVE", "move", "move alert: the price moved at least the market's threshold within 5 min or 1 h, from the first to the last counted trade of the window, as it stood when the alert fired"]
  };

  function EventType(props) {
    const k = EVENT_TYPES[props.type] || [String(props.type || "event").replace(/_/g, " ").toUpperCase(), "other", props.type || "event"];
    return h("span", { className: cx("hd-evtype", "hd-evtype-" + k[1], props.className), title: props.title || k[2] }, k[0]);
  }

  function EventRow(props) {
    const e = props.e;
    const t = h("span", { className: "hd-ev-time" }, hms(isNum(e.at_ms) ? e.at_ms : e.at));
    const mk = h("span", { className: "hd-ev-mkt" }, e.market);
    const held = h("span", { className: "hd-ev-held" }, "(held " + (isNum(e.held_s) ? heldS(e.held_s) : "?") + ")");
    if (e.type === "regime_change") {
      return h("li", { className: "hd-ev hd-ev-regime", title: e.text }, t, mk, h(EventType, { type: e.type }),
        h("span", { className: "hd-ev-body" }, h(RegimeBadge, { regime: e.from }), " -> ", h(RegimeBadge, { regime: e.to })),
        held);
    }
    if (e.type === "regime_ended_by_gap") {
      return h("li", { className: "hd-ev hd-ev-gap", title: e.text }, t, mk, h(EventType, { type: e.type }),
        h("span", { className: "hd-ev-body" }, h(RegimeBadge, { regime: e.from }), " -> ", h("span", { className: "hd-gaptag" }, "gap"),
          h("span", { className: "hd-dim" }, " " + (e.reason || ""))),
        held);
    }
    if (e.type === "burst") {
      const w = e.wallets || {};
      const node = e.stream === "node fills";
      return h("li", { className: "hd-ev hd-ev-burst", title: e.text }, t, mk,
        h(EventType, { type: e.type, className: e.side === "selling" ? "hd-bg-ask" : "hd-bg-bid",
          title: "burst: aggressive " + e.side + " above the market's burst rule within 60 s" }),
        h("span", { className: "hd-ev-body" },
          "aggressive " + e.side + " ", h("b", { className: "hd-num" }, isNum(e.aggressive_notional_usd) ? usd(e.aggressive_notional_usd) : "?"),
          " within 60 s \u00b7 threshold " + (isNum(e.threshold_usd) ? usd(e.threshold_usd) : "?") +
          (isNum(e.executions) ? " \u00b7 " + intf(e.executions) + " executions" : ""),
          node ? h("div", { className: "hd-small" },
            h("span", { className: "hd-dim" }, "node fills \u00b7 " + ((e.threshold && e.threshold.label) || "threshold label not in snapshot")), " \u00b7 ",
            e.rank && e.rank.available ? h("b", { title: e.rank.reference || "" }, e.rank.label)
              : h("span", null, "rank ", h(Unavailable, { reason: (e.rank && e.rank.reason) || "not in snapshot" }))) : null),
        h("span", { className: "hd-ev-held" }, node ? h(Badge, { kind: "node", title: e.rule || "node fills" }, "NODE") : null),
        h("div", { className: "hd-ev-wallets" },
          (w.listed || []).length ? h("ol", null, w.listed.map(function (x) {
            return h("li", { key: x.address },
              h("span", { className: "hd-dim" }, "#" + x.rank + " "), h(Addr, { address: x.address }), " ",
              h("span", { className: "hd-num" }, isNum(x.amount_usd) ? usd(x.amount_usd) : missing()), " ",
              h("b", { className: "hd-num" }, isNum(x.share_pct) ? pct(x.share_pct, 1) : missing()));
          })) : null,
          w.summary ? h("div", { className: "hd-summary" }, w.summary) : null,
          e.node_activity ? h(BurstNode, { na: e.node_activity, side: e.side, nodeSrc: props.nodeSrc }) : null));
    }
    if (e.type === "liquidation_burst") {
      const traders = e.traders || [];
      const th = e.threshold || {};
      return h("li", { className: "hd-ev hd-ev-liq", title: e.text }, t, mk, h(EventType, { type: e.type }),
        h("span", { className: "hd-ev-body" }, e.text || "liquidation burst (no text in snapshot)"),
        h("span", { className: "hd-ev-held" }, h(Badge, { kind: "node", title: (e.source || "node fills") + "\n" + nodeSrcText(props.nodeSrc) }, "NODE")),
        h("div", { className: "hd-ev-wallets" },
          h("div", null,
            "longs liquidated ", h("b", { className: "hd-num" }, isNum(e.longs_liquidated_usd) ? usd(e.longs_liquidated_usd) : "unavailable"),
            " \u00b7 shorts liquidated ", h("b", { className: "hd-num" }, isNum(e.shorts_liquidated_usd) ? usd(e.shorts_liquidated_usd) : "unavailable"),
            isNum(e.unknown_usd) && e.unknown_usd > 0 ? h(Fragment, null, " \u00b7 position unknown ", h("b", { className: "hd-num hd-na" }, usd(e.unknown_usd))) : null,
            " \u00b7 " + (isNum(e.liquidations) ? intf(e.liquidations) : "?") + " liquidations, " + (isNum(e.notional_usd) ? usd(e.notional_usd) : "?") +
            " in " + (isNum(e.window_ms) ? secs(e.window_ms / 1000) : "the window"),
            h("span", { className: "hd-dim" }, " \u00b7 alert at \u2265 " + (isNum(th.count) ? th.count : "?") + " liquidations or \u2265 " +
              (isNum(th.notional_usd) ? usd(th.notional_usd) : "?"))),
          traders.length ? h("ol", null, traders.map(function (a) { return h("li", { key: a }, h(Addr, { address: a })); })) : null,
          e.counting ? h("div", { className: "hd-dim hd-small" }, "counting: " + e.counting) : null));
    }
    // A move alert (schema alerts/move): the snapshot's text, the chip in the direction's colour, the counted trades behind
    // it. Never e.from or e.to here: those names belong to regime events (a move alert has from_time and to_time).
    if (e.type === "move") {
      return h("li", { className: "hd-ev hd-ev-move", title: e.text }, t, mk,
        h(EventType, { type: e.type, className: e.direction === "down" ? "hd-bg-ask" : "hd-bg-bid" }),
        h("span", { className: "hd-ev-body" }, e.text || e.type),
        h("span", { className: "hd-ev-held hd-dim" }, g(e, "basis", "samples") !== undefined ? intf(e.basis.samples) + " trades" : ""));
    }
    return h("li", { className: "hd-ev" }, t, mk, h(EventType, { type: e.type }),
      h("span", { className: "hd-ev-body" }, e.text || e.type), h("span", { className: "hd-ev-held" }));
  }

  // Which burst rule a market uses and its threshold: node fills (node mode, automatic from the dated calibration or
  // manual from node_burst_min_usd) or public trades (public mode, burst_min_usd).
  function burstRuleText(b) {
    if (!b) return "(rule not in snapshot)";
    if (b.mode === "public") return "public trades, " + (isNum(b.threshold_usd) ? usd(b.threshold_usd) : "?") + " (burst_min_usd)";
    if (b.available === false) return "node fills: unavailable (" + (b.reason || "no reason given") + ")";
    const th = b.threshold || {};
    return "node fills, " + (isNum(th.usd) ? usd(th.usd) : "no threshold") + " (" + (th.label || "?") + ")";
  }

  // The same rule as one short value for the compact line: the threshold, or why there is none.
  function burstRuleShort(b) {
    if (!b) return "rule not in snapshot";
    if (b.mode === "public") return isNum(b.threshold_usd) ? usd(b.threshold_usd) : "?";
    if (b.available === false) return "unavailable";
    const th = b.threshold || {};
    return isNum(th.usd) ? usd(th.usd) : "no threshold";
  }

  // The burst rule per market on one line (review of Nov 11): the market and its threshold. The stream, the calibration
  // text and the setting advice (burstRuleText) stay in the tooltips, the line's and each market's; nothing is dropped.
  function BurstRuleLine(props) {
    const names = props.names;
    const deck = props.deck;
    const streams = [];
    names.forEach(function (n) { const s = g(deck[n], "bursts", "stream"); if (s && streams.indexOf(s) < 0) streams.push(s); });
    const uniform = streams.length <= 1;
    const full = "Burst rule, per market:\n" + names.map(function (n) { return n + ": " + burstRuleText(deck[n].bursts); }).join("\n");
    return h("div", { className: "hd-dim hd-small hd-ev-rule", title: full },
      "Burst rule (" + (uniform && streams.length ? streams[0] + ", " : "") + "per market, within 60 s): ",
      names.map(function (n, i) {
        const b = deck[n].bursts;
        return h(Fragment, { key: n }, i ? " \u00b7 " : "",
          h("span", { className: "hd-ev-rule-m", title: n + ": " + burstRuleText(b) }, h("b", null, n), " " + (uniform ? burstRuleShort(b) : burstRuleText(b))));
      }));
  }

  function MoveRuleLine(props) {
    // The move rule per market on one line: the ONLY reader of deck[n].move values in the tab (the Python side withholds
    // them under the trades reason at build and at serve; here the trades freshness is checked first, before any value
    // is read, so a lapse on screen withholds them too). The measurement is shown while the trades feed advances (the
    // block's values "shown": fresh, delayed or clock-unverified, the owner's rule of Nov 24; an older block without the
    // key is read by its status, as ageShown reads one), with the status beside it in the quiet late tone when it isn't
    // fresh and the reason in the hover; it is withheld with the reason otherwise (stale, a quiet feed, warming up,
    // disconnected, stopped), as the build and the serving gate withhold it. When deck[n].move is absent (an older
    // plugin build) nothing is rendered. The alert reports the move when it fired; this line is the current move.
    const names = props.names;
    const deck = props.deck;
    const have = names.filter(function (n) { return !!(deck[n] && deck[n].move && deck[n].move.windows); });
    if (!have.length) return null;
    const WIN = [["5m", "5 min"], ["1h", "1 h"]];
    return h("div", { className: "hd-dim hd-small hd-ev-rule hd-ev-rule-move" },
      "Move rule (public trades, per market, 5 min and 1 h): ",
      have.map(function (n, i) {
        const mv = deck[n].move;
        const tf = deck[n].trades_freshness;
        const shown = !!tf && (tf.values === undefined ? tf.status === "fresh" : tf.values === "shown");
        const why = tf ? tf.field + " " + tf.status + ": " + tf.reason : "trades freshness not in snapshot";
        const late = shown && tf.status !== "fresh" ? h("span", { className: "hd-late", title: why }, " " + tf.status) : null;
        const title = n + ": " + (mv.rule || "(rule not in snapshot)") + "\n" + WIN.map(function (x) {
          const w = g(mv, "windows", x[0]) || {};
          return x[1] + ": " + (w.complete === true ? "complete" : "incomplete") + ", " + (isNum(w.buckets_covered) ? intf(w.buckets_covered) : "?") +
            " of " + (isNum(w.buckets_wanted) ? intf(w.buckets_wanted) : "?") + " buckets covered";
        }).join("\n") + "\nthe alert reports the move when it fired; this line is the current move";
        return h(Fragment, { key: n }, i ? " \u00b7 " : "",
          h("span", { className: "hd-ev-rule-m", title: title }, h("b", null, n),
            WIN.map(function (x) {
              const w = g(mv, "windows", x[0]);
              if (!w) return null;
              let figure;
              if (!shown) figure = h(Unavailable, { reason: why, compact: true });
              else if (w.enabled === false) figure = "off";
              else figure = h(Fragment, null, h(V, { m: w.move_pct, fmt: function (v) { return (v > 0 ? "+" : "") + num(v, 2, 2) + "%"; }, compact: true }), " of " + w.threshold_pct + "%", late);
              const cu = g(w, "cooldown_remaining_s", "up"), cd = g(w, "cooldown_remaining_s", "down");
              return h(Fragment, { key: x[0] }, " " + x[1] + " ", figure,
                (isNum(cu) && cu > 0 ? " (cooldown up " + dur(cu * 1000) + ")" : "") + (isNum(cd) && cd > 0 ? " (cooldown down " + dur(cd * 1000) + ")" : ""));
            })));
      }));
  }

  function DeckPanel(props) {
    const r = props.resp;
    const deck = r.deck || {};
    const names = (r.markets || []).filter(function (n) { return deck[n]; });
    const nodeSrc = g(r, "node_status", "live") || null;
    const chosen = g(r, "market", "market");
    const others = names.filter(function (n) { return n !== chosen; });
    const flowFam = g(r, "market", "node", "live", "families", "flow") || null;
    const events = [];
    names.forEach(function (n) { (deck[n].events || []).forEach(function (e) { events.push(e); }); });
    events.sort(function (a, b) { return (b.at_ms || 0) - (a.at_ms || 0); });
    const nodeBursts = names.some(function (n) { return g(deck[n], "bursts", "mode") === "node"; });
    // Folded (Kevin, Nov 11): the newest event only (or the empty line); the counts, the burst rules and the list need EXPAND.
    const open = props.open !== false;
    return h(Panel, {
      id: "deck", className: "hd-p-deck", title: "Alerts",
      label: "Alerts",
      why: h("p", null, "Each market's regime over a 90 s window, ported from hl_deck; regime changes, burst alerts and move alerts below. In node mode, burst alerts come from node fills, ranked against Nov 3 to 7, and liquidation alerts are added. The agent can explain any card or event (hl_alerts): a card's ask button copies a ready question and opens the Chat page."),
      badges: h(Prov, { mode: r.mode, source: g(deck, names[0], "provenance", "source"), what: "trades" }),
      open: open, onToggle: props.onToggle
    },
    // The other markets' cards are gone (Kevin, Nov 10): the Watch fold covers the other markets; this panel is the events.
    h("div", { className: "hd-events" },
      // The head line says what an event is (review of Nov 11), then the counts and the caveats.
      open ? h("div", { className: "hd-events-head" }, "EVENTS", h("span", { className: "hd-dim" }, ": " +
        (nodeBursts ? "regime changes, bursts (node fills above the market's burst rule), liquidation alerts and move alerts (price moves over the market's 5 min or 1 h threshold, as they stood when they fired)"
          : "regime changes, bursts (public trades above the market's burst rule) and move alerts (price moves over the market's 5 min or 1 h threshold, as they stood when they fired)") + " \u00b7 " +
        (events.length > 40 ? listCount("newest", 40, "events", events.length, "in this snapshot") : intf(events.length) + " events, newest first") +
        " \u00b7 up to 20 per market \u00b7 no regime, burst or move alert spans a gap \u00b7 UTC")) : null,
      open ? h(BurstRuleLine, { names: names, deck: deck }) : null,
      open ? h(MoveRuleLine, { names: names, deck: deck }) : null,
      events.length ? h("ul", null, events.slice(0, open ? 40 : 1).map(function (e, i) {
        return h(EventRow, { key: e.type + ":" + e.market + ":" + e.at_ms + ":" + (e.side || "") + ":" + i, e: e, nodeSrc: nodeSrc });
      })) : h("div", { className: "hd-empty" }, "No events in the current coverage yet.")));
  }

  // The selected market's Flow Deck card under the summary (Kevin, Nov 9): the regime, the window's numbers and the
  // meaning where a trader looks first. The other markets' cards and the events stay in the Flow Deck panel below.
  function DeckHero(props) {
    const r = props.resp;
    const name = g(r, "market", "market");
    const d = g(r, "deck", name);
    if (!name || !d) return null;
    return h(Panel, {
      id: "deck-hero", className: "hd-p-deckhero", title: "Flow Deck \u00b7 " + name,
      label: "Flow Deck card for " + name,
      why: h("p", null, "This market's regime over a 90 s window, ported from hl_deck: the confirmed regime needs two consecutive ticks; " +
        "'now' appears only when this tick's classification differs from it. The numbers are the window's own, with the regime's key " +
        "number marked; the buy and sell lines split the aggressive flow by what each fill did to the taker's position (node fills). " +
        "The details fold holds the path, the dominance, the top wallet's detail, what the regime means, and the window and freshness. " +
        "The other markets' cards and the events are in the Flow Deck panel further down."),
      badges: h(Prov, { mode: r.mode, source: g(d, "provenance", "source"), what: "trades" })
    },
    h(DeckLine, {
      name: name, d: d, snapshotId: r.snapshot_id,
      nodeSrc: g(r, "node_status", "live") || null,
      flowFam: g(r, "market", "node", "live", "families", "flow") || null
    }));
  }

  // Flow notes (Kevin, Nov 9: comments on the order flow where a trader reads the chart): the plugin's own
  // plain-English texts for the market on screen (regime changes, burst alerts, liquidation bursts, move alerts, large prints),
  // newest first, one line each with its time and an ask button for the narrative. No model is involved and nothing
  // is computed here: every line is the snapshot's text or its numbers formatted.
  const NOTE_TAG = { regime_change: "REGIME", regime_ended_by_gap: "GAP", burst: "BURST", liquidation_burst: "LIQUIDATIONS", move: "MOVE" };
  function FlowNotes(props) {
    const r = props.resp;
    const m = props.m;
    const name = m.market;
    const d = g(r, "deck", name) || {};
    const notes = [];
    (d.events || []).forEach(function (e, i) {
      if (!e || !isNum(e.at_ms)) return;
      const tone = e.type === "move" ? (e.direction === "down" ? "bad" : "ok")
        : (e.type === "burst" ? (e.side === "selling" ? "bad" : "ok") : (e.type === "liquidation_burst" ? "bad" : (e.type === "regime_change" ? "info" : "warn")));
      let text = e.text;
      if (!text && e.type === "regime_change") text = "regime " + e.from + " -> " + e.to + (isNum(e.held_s) ? " (held " + heldS(e.held_s) + ")" : "");
      if (!text && e.type === "regime_ended_by_gap") text = "regime " + e.from + " ended by a gap" + (e.reason ? " (" + e.reason + ")" : "");
      if (!text) text = String(e.type || "event");
      notes.push({ key: "e" + i + ":" + e.at_ms, t: e.at_ms, tag: NOTE_TAG[e.type] || String(e.type || "event").toUpperCase(), tone: tone, text: text });
    });
    const lp = g(m, "flow", "large_prints") || {};
    (lp.prints || []).forEach(function (t, i) {
      const ms = toMs(t.time);
      if (ms === null) return;
      notes.push({ key: "p" + (t.tid || i) + ":" + ms, t: ms, tag: "LARGE PRINT", tone: t.side === "B" ? "ok" : "bad",
        text: (t.side === "B" ? "Buy" : "Sell") + " " + (isNum(t.notional_usd) ? usd(t.notional_usd) : "?") + " at " + (isNum(t.px) ? px(t.px) : "?") +
          (isNum(lp.threshold_usd) ? " (at or above the " + usd(lp.threshold_usd) + " print threshold; one taker order can produce several fills)" : "") });
    });
    // New walls (Kevin, Nov 10: when a major player starts placing large orders): the node's wall watch lists the
    // largest single resting orders near the price with when each was first seen; those first seen in the last
    // 15 minutes are notes here, with their size, price, public address and placement time. Served fields in words.
    const wl = g(m, "node", "live", "walls");
    const wbt = wl && isNum(wl.book_time_ms) ? wl.book_time_ms : g(m, "node", "live", "book", "book_time_ms");
    if (wl && Array.isArray(wl.current) && isNum(wbt)) {
      wl.current.forEach(function (o, i) {
        if (!isNum(o.first_seen_ms) || wbt - o.first_seen_ms > 15 * 60 * 1000) return;
        notes.push({ key: "w" + (o.oid || i) + ":" + o.first_seen_ms, t: o.first_seen_ms, tag: "NEW WALL", tone: o.side === "B" ? "ok" : "bad",
          text: (o.side === "B" ? "Bid" : "Ask") + " " + (isNum(o.notional_usd) ? usd(o.notional_usd) : "?") + (isNum(o.sz) ? " (" + sz(o.sz) + ")" : "") + " resting at " + (dpx(o.px) || "?") +
            (o.user ? " by " + shortAddr(o.user) : "") + (isNum(o.placed_ms) ? ", placed " + hms(o.placed_ms) + "Z" : "") +
            (isNum(o.absorbed_sz) && o.absorbed_sz > 0 ? ", " + sz(o.absorbed_sz) + " absorbed so far" : "") + (isNum(o.pulled_sz) && o.pulled_sz > 0 ? ", " + sz(o.pulled_sz) + " pulled so far" : "") +
            (wl.definition ? " (a wall by the plugin's definition: " + wl.definition + ")" : "") });
      });
    }
    notes.sort(function (a, b) { return b.t - a.t; });
    const shown = notes.slice(0, 6);
    // State lines (the plugin's current numbers as of this snapshot, never a forecast): the activity split of node
    // fills over the card's window (the venue's own Open/Close tags: risk added versus risk unwound), and where the
    // resting depth thins sharpest on each side of the price (the node book). Node mode only.
    const state = [];
    const ab = g(d, "card", "activity_buckets") || {};
    if (ab.available === true) {
      // Read like the original deck: buy = new longs opening + shorts covering; sell = new shorts opening + longs closing.
      // The largest of the four is named in words (a comparison of the plugin's numbers, not a forecast).
      const part = function (k, label) { const v = valueOf(ab[k]); return v === null ? label + " unavailable" : label + " " + usd(v); };
      const WORDS = { new_long: "new longs opening", cover: "shorts covering", new_short: "new shorts opening", exit: "longs closing" };
      let top = null;
      ["new_long", "cover", "new_short", "exit"].forEach(function (k) { const v = valueOf(ab[k]); if (v !== null && (top === null || v > valueOf(ab[top]))) top = k; });
      state.push({ key: "s-split", tag: "FLOW SPLIT", tone: "info",
        text: "buy: " + part("new_long", "new-long") + " \u00b7 " + part("cover", "cover") + " | sell: " + part("new_short", "new-short") + " \u00b7 " + part("exit", "exit") +
          (top ? " | largest: " + WORDS[top] : "") + " (" + (ab.window_label || "node fills over the card's window") + "; the venue's Open/Close tags on taker fills)" });
    }
    const domc = g(d, "card", "dominated_by");
    if (domc && domc.any && domc.summary) {
      state.push({ key: "s-dom", tag: "DOMINATED", tone: "warn", text: domc.summary + " (the card's 90 s window; a total should not stand in for the path)" });
    }
    const nl = g(m, "node", "live");
    if (nl && !nodeGate(nl, "thinning", true)) {
      const th = nl.thinning;
      [["bids_below", "bid", "below"], ["asks_above", "ask", "above"]].forEach(function (x) {
        const dd = th && th[x[0]] ? th[x[0]].sharpest_drop : null;
        if (!dd) return;
        state.push({ key: "s-thin-" + x[1], tag: x[1] === "bid" ? "BID DEPTH" : "ASK DEPTH", tone: "warn",
          text: "resting " + x[1] + " depth thins sharpest at " + (dpx(dd.at_price) || "?") +
            (isNum(dd.distance_pct) ? " (" + pct(dd.distance_pct, 1) + " " + x[2] + " the current price)" : "") + ": " +
            (dd.empty_band ? "an empty band after " + bandPct(dd.from_band_pct)
              : (isNum(dd.times_thinner) ? num(dd.times_thinner, 2, 2) + "\u00d7 thinner than the band before, in $ per $1 of price" : "ratio not in snapshot")) });
      });
    }
    // Folded (Kevin, Nov 11): the newest note only (a state line when there is no event note), or the empty line.
    const open = props.open !== false;
    const stateShown = open ? state : (shown.length ? [] : state.slice(0, 1));
    const noteShown = open ? shown : shown.slice(0, 1);
    return h(Panel, {
      id: "flow-notes", className: "hd-p-notes", title: "Flow notes \u00b7 " + name,
      label: "Flow notes for " + name,
      why: h("p", null, "The plugin's own plain-English texts for this market, newest first: regime changes (with how long the previous regime held), " +
        "burst alerts (the aggressive side and the notional within 60 s; the wallets behind it are in the Flow Deck panel), liquidation bursts " +
        "(node mode) and large prints at or above the threshold. In node mode two kinds of state line come first: the split of node fills into " +
        "new longs, covers, new shorts and exits over the card's window (the venue's own Open/Close tags), and where the resting depth thins " +
        "sharpest on each side of the price. Nothing is generated or computed here: each line is the snapshot's text, or its numbers formatted; " +
        "none of it is a forecast. 'ask' copies a question about that line for Hermes and opens the chat."),
      badges: h(Prov, { mode: g(m, "provenance", "mode"), source: g(m, "provenance", "source"), what: "deck events + trades" }),
      status: h(Fragment, null, h(Fresh, { f: g(m, "freshness", "trades"), label: "trades" }),
        notes.length ? h("span", { className: "hd-dim" }, listCount("newest", noteShown.length, "notes", notes.length, "in this snapshot")) : null),
      open: open, onToggle: props.onToggle
    },
    state.length || shown.length ? h(Fragment, null,
      h("ul", { className: "hd-notes" },
        stateShown.map(function (n) {
          return h("li", { key: n.key, className: "hd-note-row hd-note-state" },
            h("span", { className: "hd-num hd-note-t" }, "now"),
            h("span", { className: "hd-chip hd-tone-" + n.tone }, n.tag),
            h("span", { className: "hd-note-text", title: n.text }, n.text),
            r.snapshot_id ? h(AskButton, { small: true, label: "ask", question: "Using snapshot " + r.snapshot_id + ", explain this " + name +
              " reading: " + n.text + " Use the hyperliquid commentary skill." }) : null);
        }),
        noteShown.map(function (n) {
          return h("li", { key: n.key, className: "hd-note-row" },
            h("span", { className: "hd-num hd-note-t" }, hms(n.t) + " UTC"),
            h("span", { className: "hd-chip hd-tone-" + n.tone }, n.tag),
            h("span", { className: "hd-note-text", title: n.text }, n.text),
            r.snapshot_id ? h(AskButton, { small: true, label: "ask", question: "Using snapshot " + r.snapshot_id + ", explain this " + name +
              " event at " + hms(n.t) + " UTC: " + n.text + " Use the hyperliquid commentary skill." }) : null);
        })),
      open ? h("div", { className: "hd-note hd-notes-foot" }, "Descriptions, not signals: regimes and bursts are heuristic classifications of window numbers; " +
        "they establish no cause and predict nothing. The depth and flow lines are the node book and node fills as of this snapshot.") : null)
      : h("div", { className: "hd-empty" }, "No regime change, burst or large print for " + name + " in the current coverage yet" +
        (nl ? "; the node state lines appear once the node book and fills are usable." : ".")));
  }

  // ---- Hermes in the page (Kevin, Nov 9): Ask Hermes starts a chat turn with the agent through the dashboard's own
  // JSON-RPC socket (/api/ws; the URL comes from SDK.buildWsUrl, the way the plugin SDK says a plugin must open a
  // socket; the token is never read here) and streams the answer into the panel. The session is a normal Hermes chat,
  // kept in the Chat list and openable there; the model is the dashboard's configured one unless another is picked
  // in the panel: the pick is kept in this browser tab's session storage for this profile (release 1.0.1), so the
  // Desk/Node page switch, which unmounts the card, doesn't drop it; nothing is written to the configuration. The
  // tab adds nothing to the answer.
  const HD_ASK_EVENT = "hyperliquid-desk:ask";
  function askInPage(question) {
    if (!window.__hdAskPanel || typeof window.CustomEvent !== "function") return false;
    window.dispatchEvent(new CustomEvent(HD_ASK_EVENT, { detail: { question: question } }));
    const el = document.querySelector('[data-panel="hermes"]');
    if (el && el.scrollIntoView) el.scrollIntoView({ behavior: "smooth", block: "start" });
    return true;
  }
  function openChatResume(storedId) {
    const target = chatPath() + "?resume=" + encodeURIComponent(storedId);
    try {
      window.history.pushState({}, "", target);
      window.dispatchEvent(new PopStateEvent("popstate", { state: {} }));
      setTimeout(function () { if (window.location.pathname + window.location.search !== target) window.location.assign(target); }, 500);
    } catch (e) {
      window.location.assign(target);
    }
  }
  // One chat turn over the dashboard's JSON-RPC socket. opts: question, title, model, provider; on: status, session,
  // delta, done, error. Returns {stop, close}.
  function hermesChat(opts, on) {
    const st = { ws: null, n: 0, pending: {}, sid: null, closed: false };
    function send(method, params) {
      return new Promise(function (resolve, reject) {
        const id = "hd" + (++st.n);
        st.pending[id] = { resolve: resolve, reject: reject };
        try { st.ws.send(JSON.stringify({ jsonrpc: "2.0", id: id, method: method, params: params || {} })); }
        catch (e) { delete st.pending[id]; reject(e); }
      });
    }
    function close() {
      if (st.closed) return;
      st.closed = true;
      try { if (st.ws) st.ws.close(); } catch (e) { /* closing */ }
    }
    function stop() {
      if (st.sid && !st.closed) send("session.interrupt", { session_id: st.sid }).catch(function () {});
    }
    Promise.resolve().then(function () { return SDK.buildWsUrl("/api/ws"); }).then(function (wsUrl) {
      const ws = new WebSocket(wsUrl);
      st.ws = ws;
      ws.onopen = function () {
        on.status("connected; opening a session" + ELLIPSIS);
        const params = { title: opts.title, close_on_disconnect: true };
        if (opts.model) params.model = opts.model;
        if (opts.provider) params.provider = opts.provider;
        send("session.create", params).then(function (res) {
          st.sid = res.session_id;
          on.session({ session_id: res.session_id, stored_session_id: res.stored_session_id || null, info: res.info || null });
          on.status("asking" + ELLIPSIS);
          return send("prompt.submit", { session_id: st.sid, text: opts.question });
        }).catch(function (e) { on.error(errText(e)); close(); });
      };
      ws.onmessage = function (ev) {
        let f;
        try { f = JSON.parse(ev.data); } catch (e) { return; }
        if (f && f.id !== undefined && st.pending[f.id]) {
          const pnd = st.pending[f.id];
          delete st.pending[f.id];
          if (f.error) pnd.reject(new Error((f.error.message || "error") + (f.error.data ? " " + JSON.stringify(f.error.data) : "")));
          else pnd.resolve(f.result);
          return;
        }
        if (!f || f.method !== "event" || !f.params) return;
        const type = f.params.type;
        const pl = f.params.payload || {};
        if (f.params.session_id && st.sid && f.params.session_id !== st.sid && type !== "session.title") return;
        if (type === "message.delta") { if (typeof pl.text === "string") on.delta(pl.text); }
        else if (type === "tool.start") on.status("using " + (pl.name || pl.tool || pl.tool_name || "a tool") + ELLIPSIS);
        else if (type === "tool.complete") on.status("reading the result" + ELLIPSIS);
        else if (type === "status.update" && pl.text) on.status(String(pl.text));
        else if (type === "message.complete") { on.done({ text: pl.text, status: pl.status, error: pl.error }); close(); }
      };
      ws.onerror = function () { if (!st.closed) on.error("the dashboard's chat socket failed"); };
      ws.onclose = function (ev) {
        if (!st.closed) on.error("the chat socket closed (" + ev.code + ")" + (ev.reason ? ": " + ev.reason : "") +
          (ev.code === 4401 ? "; the session token isn't available to this page" : ""));
        st.closed = true;
      };
    }).catch(function (e) { on.error("could not build the socket URL: " + errText(e)); });
    return { stop: stop, close: close };
  }
  // The dashboard's model options, read defensively (the route's shape is the dashboard's, not the plugin's).
  function modelChoices(res) {
    const out = [];
    function add(provider, model, label, configured) {
      if (!model) return;
      out.push({ provider: provider || "", model: String(model), label: label || ((provider ? provider + " / " : "") + model), configured: configured !== false });
    }
    if (!res || typeof res !== "object") return out;
    if (Array.isArray(res.options)) res.options.forEach(function (o) { if (o && typeof o === "object") add(o.provider, o.model || o.id || o.name, o.label, o.configured); });
    if (Array.isArray(res.providers)) res.providers.forEach(function (pv) {
      if (!pv || typeof pv !== "object") return;
      const prov = pv.provider || pv.name || pv.id;
      (Array.isArray(pv.models) ? pv.models : []).forEach(function (mm) {
        if (typeof mm === "string") add(prov, mm, null, pv.configured);
        else if (mm && typeof mm === "object") add(prov, mm.model || mm.id || mm.name, mm.label, mm.configured !== undefined ? mm.configured : pv.configured);
      });
    });
    return out.filter(function (c) { return c.configured; }).slice(0, 60);
  }
  // <pure:mdLite> The agent's answer, lightly formatted without HTML: **bold** spans, lines that start with "- " as
  // bullet rows (indented ones nested), everything else as plain text lines. Nothing is interpreted beyond that.
  function mdLiteLine(line, key) {
    const parts = String(line).split("**");
    return parts.map(function (t, i) { return i % 2 ? h("b", { key: key + ":" + i }, t) : t; });
  }
  function mdLite(text) {
    const lines = String(text || "").replace(/\r/g, "").split("\n");
    return lines.map(function (ln, i) {
      const m = /^(\s*)- (.*)$/.exec(ln);
      if (m) return h("div", { key: i, className: cx("hd-md-li", m[1].length >= 2 && "hd-md-li2") }, "\u2022 ", mdLiteLine(m[2], i));
      if (!ln.trim()) return h("div", { key: i, className: "hd-md-gap" });
      return h("div", { key: i, className: "hd-md-p" }, mdLiteLine(ln, i));
    });
  }
  // </pure:mdLite>

  // <pure:hermesModelChip> The chip beside the Ask Hermes title names the model the next question goes to: the
  // model of the picked choice (the select's value, "provider|model"), else the dashboard's, with its name when known.
  function hermesModelChip(choice, defaultModel) {
    const picked = choice ? String(choice).split("|")[1] : "";
    return "model \u00b7 " + (picked ? picked : "dashboard's" + (defaultModel ? " (" + defaultModel + ")" : ""));
  }
  // </pure:hermesModelChip>

  // The card's model pick, kept in this browser tab's session storage for this profile (release 1.0.1): the card
  // unmounts when the Node page replaces the Desk page, and the pick used to return to the dashboard's model on
  // every switch. Guarded: a blocked storage keeps the pick for the card's life only.
  const HD_MODEL_KEY = "hyperliquid-desk.hermes-model:" + HD_PROFILE;
  function keptModelChoice() {
    try { return window.sessionStorage.getItem(HD_MODEL_KEY) || ""; } catch (e) { return ""; }
  }
  function keepModelChoice(v) {
    try { if (v) window.sessionStorage.setItem(HD_MODEL_KEY, v); else window.sessionStorage.removeItem(HD_MODEL_KEY); } catch (e) { /* storage blocked */ }
  }

  function HermesPanel(props) {
    const r = props.resp;
    const m = props.m;
    const name = m.market;
    const canChat = !!(SDK && typeof SDK.buildWsUrl === "function");
    const [q, setQ] = useState(null);
    const [answer, setAnswer] = useState("");
    const [status, setStatus] = useState(null);
    const [err, setErr] = useState(null);
    const [busy, setBusy] = useState(false);
    const [sess, setSess] = useState(null);
    const [startedAt, setStartedAt] = useState(null);
    const [tick, setTick] = useState(0);
    const [modelInfo, setModelInfo] = useState(null);
    const [choices, setChoices] = useState([]);
    const [choice, setChoiceState] = useState(keptModelChoice);
    const setChoice = useCallback(function (v) { setChoiceState(v); keepModelChoice(v); }, []);
    const chatRef = useRef(null);
    const latest = useRef({});
    latest.current = { name: name, choice: choice };
    // The question and the answer open in an overlay over the page, like the wallet view (Kevin, Nov 10); the card
    // under the chart keeps only the button, the model choice and the copy link.
    const [open, setOpen] = useState(false);
    const [left, setLeft] = useState(0);
    useEffect(function () {
      if (!open) return undefined;
      function onKey(e) { if (e.key === "Escape") setOpen(false); }
      function measure() {
        const root = document.querySelector(".hd-root");
        setLeft(root ? Math.max(0, Math.round(root.getBoundingClientRect().left)) : 0);
      }
      measure();
      document.addEventListener("keydown", onKey);
      window.addEventListener("resize", measure);
      return function () { document.removeEventListener("keydown", onKey); window.removeEventListener("resize", measure); };
    }, [open]);
    function start(question) {
      const L = latest.current;
      if (chatRef.current) { chatRef.current.stop(); chatRef.current.close(); chatRef.current = null; }
      setOpen(true);
      setQ(question); setAnswer(""); setErr(null); setSess(null); setBusy(true); setStartedAt(Date.now()); setStatus("connecting" + ELLIPSIS);
      const parts = L.choice ? L.choice.split("|") : null;
      chatRef.current = hermesChat({
        question: question,
        title: "Hyperliquid Desk \u00b7 " + L.name + " \u00b7 " + hms(Date.now()) + "Z",
        provider: parts ? parts[0] : null, model: parts ? parts[1] : null
      }, {
        status: setStatus,
        session: setSess,
        delta: function (text) { setAnswer(function (a) { return a + text; }); },
        done: function (res) {
          setBusy(false);
          if (res.status === "error") setErr(res.error || "the agent reported an error");
          else setStatus(res.status === "interrupted" ? "stopped" : "done");
          if (typeof res.text === "string" && res.text) setAnswer(function (a) { return a.length >= res.text.length ? a : res.text; });
          chatRef.current = null;
        },
        error: function (text) { setErr(text); setBusy(false); setStatus(null); chatRef.current = null; }
      });
    }
    useEffect(function () {
      window.__hdAskPanel = canChat;
      function onAsk(ev) { const d = ev && ev.detail; if (d && d.question) start(d.question); }
      window.addEventListener(HD_ASK_EVENT, onAsk);
      return function () {
        window.__hdAskPanel = false;
        window.removeEventListener(HD_ASK_EVENT, onAsk);
        if (chatRef.current) chatRef.current.close();
      };
    }, [canChat]);
    useEffect(function () {
      if (!busy) return undefined;
      const id = setInterval(function () { setTick(function (x) { return x + 1; }); }, 1000);
      return function () { clearInterval(id); };
    }, [busy]);
    useEffect(function () {
      if (!SDK || !SDK.api) return;
      if (typeof SDK.api.getModelInfo === "function") {
        Promise.resolve().then(function () { return SDK.api.getModelInfo(); }).then(setModelInfo).catch(function () {});
      }
      if (typeof SDK.api.getModelOptions === "function") {
        Promise.resolve().then(function () { return SDK.api.getModelOptions(); }).then(function (res) {
          const cs = modelChoices(res);
          setChoices(cs);
          // A kept pick the dashboard no longer offers (its provider unconfigured since) returns to the dashboard's.
          const kept = latest.current.choice;
          if (kept && !cs.some(function (c) { return c.provider + "|" + c.model === kept; })) setChoice("");
        }).catch(function () { if (latest.current.choice) setChoice(""); });
      }
    }, []);
    const defaultQ = askQuestion("market", name, r.snapshot_id);
    const elapsed = busy && startedAt ? Math.round((Date.now() - startedAt) / 1000) + tick * 0 : null;
    return h(Panel, {
      id: "hermes", className: "hd-p-hermes", title: "Ask Hermes \u00b7 " + name, label: "Ask Hermes in the page",
      why: h("p", null, "Ask Hermes sends the question, with the snapshot ID on screen, to the agent through the dashboard's own chat " +
        "socket and streams the answer here; the agent uses the hyperliquid commentary skill and the plugin's tools, and the tab adds " +
        "nothing. The session is a normal Hermes chat: open it in the Chat page to continue. The model is the dashboard's configured " +
        "one unless another configured model is picked here; the pick applies to the questions asked from this page, stays while " +
        "this browser tab is open and changes no configuration. Nothing in the answer is a forecast; the skill says so itself."),
      badges: h("span", { className: "hd-chip hd-tone-info",
        title: choice ? "picked here for this page's questions; the dashboard's configured model is unchanged" : (modelInfo ? JSON.stringify(modelInfo) : "") },
        hermesModelChip(choice, modelInfo && modelInfo.model))
    },
    h("div", { className: "hd-hs-row" },
      h("button", { type: "button", className: "hd-btn hd-btn-primary", disabled: !canChat || busy, onClick: function () { start(defaultQ); } },
        busy ? "Asking" + ELLIPSIS : "Ask Hermes"),
      q && !open ? h("button", { type: "button", className: "hd-btn", onClick: function () { setOpen(true); } }, busy ? "Show the answer" : "Show the last answer") : null,
      choices.length ? h("label", { className: "hd-group hd-hs-model" }, "model",
        h("select", { value: choice, disabled: busy, "aria-label": "Model for this question", onChange: function (e) { setChoice(e.target.value); } },
          h("option", { value: "" }, "dashboard's" + (modelInfo && modelInfo.model ? " (" + modelInfo.model + ")" : "")),
          choices.map(function (c) { return h("option", { key: c.provider + "|" + c.model, value: c.provider + "|" + c.model }, c.label); }))) : null,
      h(AskButton, { small: true, label: "copy the question instead", question: defaultQ, inPage: false, open: false }),
      !canChat ? h("span", { className: "hd-dim" }, "this dashboard's SDK has no socket builder, so the question can only be copied") : null),
    // The overlay: the question, the status and the streamed answer; Escape, the backdrop or Close puts it away and
    // keeps the answer for "Show the last answer".
    open ? h("div", { className: "hd-drill-backdrop", style: { left: left + "px" }, onClick: function (e) { if (e.target === e.currentTarget) setOpen(false); } },
      h("div", { className: "hd-drill hd-hs-drill", role: "dialog", "aria-modal": "true", "aria-label": "Hermes on " + name },
        h("div", { className: "hd-drill-head" },
          h("div", { className: "hd-drill-title" }, "Hermes \u00b7 " + name,
            h("span", { className: "hd-chip hd-tone-info" }, (sess && sess.info && sess.info.model) || (choice ? choice.split("|")[1] : (modelInfo && modelInfo.model ? modelInfo.model : "the dashboard's model")))),
          h("div", { className: "hd-hs-row" },
            busy ? h("button", { type: "button", className: "hd-btn", onClick: function () { if (chatRef.current) chatRef.current.stop(); } }, "Stop")
              : h("button", { type: "button", className: "hd-btn", disabled: !canChat, onClick: function () { start(defaultQ); } }, "Ask again"),
            sess && sess.stored_session_id ? h("button", { type: "button", className: "hd-btn", onClick: function () { openChatResume(sess.stored_session_id); } }, "Open in chat") : null,
            h("button", { type: "button", className: "hd-btn", onClick: function () { setOpen(false); } }, "Close"))),
        h("div", { className: "hd-hs-q", title: q || "" }, q || ""),
        status || busy ? h("div", { className: "hd-hs-status" }, (status || "") + (elapsed !== null ? " \u00b7 " + elapsed + " s" : "")) : null,
        err ? h("div", { className: "hd-hs-err" }, h(Unavailable, { reason: err, block: true })) : null,
        h("div", { className: "hd-hs-text hd-hs-text-drill" }, answer ? mdLite(answer) : (busy ? "Waiting for the first words" + ELLIPSIS : "")))) : null);
  }

  // ---- Watch (Kevin's swing-context page, computed by the plugin as deck.<market>.watch; schema 1.3.0): one row per
  // market under the summary: the 24h range track with the hatched middle 30 %, the 7d position, flow imbalance over
  // 15m, 1h and 4h, the 4h wave, taker per hour, the top wallet over the hour and the verdict by his own rule. Every
  // number is the block's; a part the plugin withheld shows its reason. Click a row to switch the tab to that market.
  const WATCH_TONE = { warning: "warn", good: "ok", critical: "bad", serious: "info" };
  function imbBar(v) {
    if (!isNum(v)) return h("span", { className: "hd-wbar" });
    const pct = Math.min(50, Math.abs(v) * 50);
    const left = v > 0 ? 50 : 50 - pct;
    return h("span", { className: "hd-wbar", "aria-hidden": "true" },
      h("i", { className: v > 0 ? "hd-bg-bid" : "hd-bg-ask", style: { left: left + "%", width: pct + "%" } }));
  }
  function watchKv(label, value, title) {
    return h("div", { className: "hd-wkv", title: title || undefined }, h("span", { className: "hd-wk" }, label), h("span", { className: "hd-wv" }, value));
  }
  function flowCell(label, f, reason) {
    if (!f) return watchKv(label, h("span", { className: "hd-dim" }, "unavailable"), reason || "");
    const imb = f.imbalance;
    const title = [f.note, isNum(f.buy_usd) ? "buy " + usd(f.buy_usd) + " / sell " + usd(f.sell_usd) : null, f.gap_inside ? "a gap inside the window" : null].filter(Boolean).join(" \u00b7 ");
    return watchKv(label + (f.complete === false ? " (" + f.minutes_covered + "/" + f.minutes_wanted + " min)" : ""),
      h(Fragment, null, imbBar(imb), isNum(imb) ? h("b", { className: imb > 0 ? "hd-bid" : (imb < 0 ? "hd-ask" : "") }, (imb > 0 ? "+" : "") + num(imb, 2, 2))
        : h("span", { className: "hd-dim" }, f.imbalance_reason || f.reason || "no trades")), title);
  }
  // The watch price's freshness label (deck.watch.price_status: set by the plugin when the price's field was delayed or
  // clock-unverified at build, and by the screen's re-judge when it lapses to delayed): a status dot beside the price in the
  // field's tone, and the status with its reason first in the price's hover. Nothing when the field is fresh (no status is
  // sent then), and nothing beside a withheld price (it carries no status).
  function priceTitle(w) {
    const status = w && typeof w.price_status === "string" ? w.price_status + ": " + (w.price_status_reason || "") + " \u00b7 " : "";
    return status + ((w && (w.price_label || w.price_reason)) || "");
  }
  function priceDot(w) {
    if (!w || typeof w.price_status !== "string") return null;
    return h("span", { className: "hd-sdot hd-tone-" + (STATUS_TONE[w.price_status] || "info"), role: "img",
      "aria-label": "price " + w.price_status, title: w.price_status + ": " + (w.price_status_reason || "") });
  }

  function WatchRow(props) {
    const w = props.w;
    const name = props.name;
    if (!w) {
      return h("div", { className: "hd-wrow" }, h("span", { className: "hd-wsym" }, name), h("span", { className: "hd-dim" }, " no watch block in this snapshot"));
    }
    const v = w.verdict;
    const r24 = w.range_24h || {};
    const r7 = w.range_7d || {};
    const ready24 = r24.state === "ready";
    const pos = ready24 && isNum(r24.position_pct) ? r24.position_pct : null;
    const clamped = pos === null ? null : Math.max(0, Math.min(100, pos));
    const tw = w.top_wallet_1h;
    const tph = w.taker_per_hour;
    return h("div", { className: cx("hd-wrow", props.selected && "hd-wrow-on"), role: "button", tabIndex: 0, onClick: props.onSelect,
      onKeyDown: function (e) { if (e.key === "Enter" || e.key === " ") props.onSelect(); } },
      h("div", { className: "hd-whead" },
        h("span", { className: "hd-wsym" }, name),
        h("span", { className: "hd-num hd-wpx", title: priceTitle(w) }, isNum(w.price) ? px(w.price) : h("span", { className: "hd-dim" }, w.price_reason ? "price unavailable" : "")),
        priceDot(w),
        v ? h("span", { className: "hd-chip hd-tone-" + (WATCH_TONE[v.tone] || "dim"), title: v.rule || "" }, v.label)
          : h("span", { className: "hd-chip hd-tone-dim", title: w.verdict_reason || "" }, "no verdict"),
        h("span", { className: "hd-wwhy" }, v ? v.text : (w.verdict_reason || ""))),
      h("div", { className: "hd-wtrack", title: ready24
        ? "24h range " + px(r24.low) + " to " + px(r24.high) + (pos !== null ? " \u00b7 position " + num(pos, 0) + "%" : "") + (r24.outside ? " \u00b7 outside: " + r24.outside : "") + (r24.position_reason ? " \u00b7 " + r24.position_reason : "")
        : "24h range " + (r24.state || "unavailable") + (r24.reason ? ": " + r24.reason : "") },
        h("div", { className: "hd-wzone" }),
        clamped !== null ? h("div", { className: "hd-wmark", style: { left: "calc(" + clamped.toFixed(1) + "% - 2px)" } }) : null),
      h("div", { className: "hd-wends" },
        h("span", null, ready24 ? px(r24.low) : ""),
        h("span", { className: "hd-dim" }, ready24 ? "24h range \u00b7 hatched = middle" : "24h range: " + (r24.reason || r24.state || "unavailable")),
        h("span", null, ready24 ? px(r24.high) : "")),
      h("div", { className: "hd-wkvs" },
        watchKv("7d position", r7.state === "ready" && isNum(r7.position_pct) ? num(r7.position_pct, 0) + "%" : h("span", { className: "hd-dim" }, r7.state === "ready" ? (r7.position_reason || "unavailable") : (r7.state || "unavailable")),
          r7.state === "ready" ? "7d range " + px(r7.low) + " to " + px(r7.high) + (r7.from ? " (from " + r7.from + " candles)" : "") : (r7.reason || "")),
        flowCell("15m flow", w.flow && w.flow["15m"], w.flow_reason), flowCell("1h flow", w.flow && w.flow["1h"], w.flow_reason), flowCell("4h flow", w.flow && w.flow["4h"], w.flow_reason),
        watchKv("4h wave", w.wave && isNum(w.wave.delta) ? w.wave.state + " (" + (w.wave.delta > 0 ? "+" : "") + num(w.wave.delta, 2, 2) + ")" : h("span", { className: "hd-dim" }, w.wave_reason || "not measurable yet"),
          w.wave ? (w.wave.rule || "") : (w.wave_reason || "")),
        watchKv("taker/hr", tph && isNum(tph.per_hour_usd) ? usd(tph.per_hour_usd) + (isNum(tph.hours_covered) && tph.hours_covered < 4
            ? " (" + (tph.hours_covered < 1 && isNum(tph.minutes_covered) ? intf(tph.minutes_covered) + " min" : num(tph.hours_covered, 1, 1) + " h") + " covered)" : "")
          : h("span", { className: "hd-dim" }, w.taker_per_hour_reason || "unavailable"),
          tph ? (tph.method || "") : (w.taker_per_hour_reason || "")),
        watchKv("top wallet, 1h", tw && isNum(tw.share_pct) ? h(Fragment, null, num(tw.share_pct, 0) + "% ", tw.address ? h(Addr, { address: tw.address }) : null) : h("span", { className: "hd-dim" }, w.top_wallet_1h_reason || "unavailable"),
          tw ? (tw.label || "") : (w.top_wallet_1h_reason || ""))));
  }
  // The other markets, one line each (Kevin, Nov 10: only the selected market in full): name, price, verdict; a
  // click switches the tab to that market and opens its row.
  function WatchMini(props) {
    const w = props.w;
    const v = w && w.verdict;
    return h("div", { className: "hd-wrow hd-wrow-mini", role: "button", tabIndex: 0, onClick: props.onSelect,
      onKeyDown: function (e) { if (e.key === "Enter" || e.key === " ") props.onSelect(); },
      title: "show " + props.name + " in full" },
      h("span", { className: "hd-wsym" }, props.name),
      h("span", { className: "hd-num hd-wpx", title: priceTitle(w) }, w && isNum(w.price) ? px(w.price) : h("span", { className: "hd-dim" }, w ? "price unavailable" : "no watch block")),
      priceDot(w),
      v ? h("span", { className: "hd-chip hd-tone-" + (WATCH_TONE[v.tone] || "dim"), title: v.rule || "" }, v.label)
        : h("span", { className: "hd-chip hd-tone-dim", title: (w && w.verdict_reason) || "" }, "no verdict"),
      h("span", { className: "hd-wwhy hd-wmini-why" }, v ? v.text : ((w && w.verdict_reason) || "")));
  }

  function WatchStrip(props) {
    const r = props.resp;
    const names = (r.markets || []).filter(function (n) { return r.deck && r.deck[n]; });
    if (!names.some(function (n) { return !!r.deck[n].watch; })) return null;   // an older plugin build: nothing to show
    const chosen = g(r, "market", "market");
    return h(Panel, {
      id: "watch", className: "hd-p-watch", title: "Watch \u00b7 " + chosen, label: "Swing context",
      why: h("p", null, "The swing-context panel, computed by the plugin: where the price sits between the 24h low and high (the hatched band is " +
        "the middle 30 %, the condition he identified as his loss-maker), the 7d position, flow imbalance over 15m, 1h and 4h ((taker buys - " +
        "taker sells) / total, so +1 is all buying), the 4h wave (the second half of the last four hours against the first: negative means " +
        "the push is losing force), taker notional per hour, and the top wallet's share of the hour's aggressive flow. The verdict is his own " +
        "rule: MIDDLE between 35 and 65 %, LOW or HIGH outside it, FADING or BUILDING by the wave. Descriptions, not signals. Every window says " +
        "how many minutes it covers; the ranges use closed venue candles only; a part the plugin withholds shows its reason. The selected " +
        "market is shown; the others are rolled up behind the fold below it, one line each, and a click on one switches the tab to it."),
      badges: h(Prov, { mode: r.mode, source: g(r, "market", "provenance", "source"), what: "trades + candles" })
    },
    // The selected market alone; the others rolled up behind a fold, closed by default (Kevin, Nov 10).
    h("div", { className: "hd-wrows" },
      names.indexOf(chosen) >= 0 ? h(WatchRow, { key: chosen, name: chosen, w: r.deck[chosen].watch, selected: true, onSelect: function () { props.onMarket(chosen); } }) : null,
      names.filter(function (n) { return n !== chosen; }).length ? h(Why, { className: "hd-wfold", label: "other markets: " + names.filter(function (n) { return n !== chosen; }).length },
        h("div", { className: "hd-wrows" }, names.filter(function (n) { return n !== chosen; }).map(function (n) {
          return h(WatchMini, { key: n, name: n, w: r.deck[n].watch, onSelect: function () { props.onMarket(n); } });
        }))) : null),
    h("div", { className: "hd-note" }, "Not a forecast: descriptions by a fixed rule, from the plugin's counted trades and the venue's closed candles."));
  }

  // ------------------------------------------------------------------ wallets

  function WalletTable(props) {
    const list = props.list;
    const rows = props.rows || {};
    const isBuy = props.side === "buy";
    if (!list) return h(Unavailable, { reason: props.reason || "not in snapshot", block: true });
    const listed = list.listed || [];
    const total = valueOf(list.total_usd);
    const reached = valueOf(list.share_reached_pct);
    function rowVal(a, k, fmt) {
      const r = rows[a];
      if (!r) return h(Unavailable, { reason: "row not in snapshot", compact: true });
      const v = r[k];
      if (v !== null && typeof v === "object") return h(V, { m: v, fmt: fmt, compact: true });
      return isNum(v) ? fmt(v) : h(Unavailable, { reason: "not in snapshot", compact: true });
    }
    return h("div", { className: "hd-wt" },
      h("div", { className: "hd-wt-title" }, h("b", { className: isBuy ? "hd-bid" : "hd-ask" }, isBuy ? "Buyers" : "Sellers"),
        h("span", { className: "hd-dim" }, isBuy ? " ranked by bought notional" : " ranked by sold notional"),
        h("span", { className: "hd-dim" }, " \u00b7 side total "), total === null ? h(Unavailable, { reason: reasonOf(list.total_usd), compact: true }) : h("b", { className: "hd-num" }, usd(total))),
      h("div", { className: "hd-scroll hd-wt-scroll" },
        h("table", { className: "hd-table hd-wallets" },
          h("thead", null, h("tr", null,
            h("th", { scope: "col", className: "hd-r" }, "#"),
            h("th", { scope: "col" }, "Address"),
            h("th", { scope: "col", className: "hd-r" }, isBuy ? "Bought" : "Sold"),
            h("th", { scope: "col", className: "hd-r" }, isBuy ? "Buy share" : "Sell share"),
            h("th", { scope: "col", className: "hd-r" }, isBuy ? "Sold" : "Bought"),
            h("th", { scope: "col", className: "hd-r", title: "the part where this wallet was the taker" }, "Aggr. bought"),
            h("th", { scope: "col", className: "hd-r", title: "the part where this wallet was the taker" }, "Aggr. sold"),
            h("th", { scope: "col", className: "hd-r", title: "bought minus sold notional; not a position change or PnL" }, "Net bought"),
            h("th", { scope: "col", className: "hd-r", title: "bought + sold; not market volume" }, "Participation"),
            h("th", { scope: "col", className: "hd-r" }, "Execs"))),
          h("tbody", null, listed.length ? listed.map(function (x) {
            return h("tr", { key: x.address },
              h("td", { className: "hd-r hd-dim" }, x.rank),
              h("td", null, h(Addr, { address: x.address, onOpen: props.onOpen })),
              h("td", { className: "hd-r hd-num" }, isNum(x.amount_usd) ? usd(x.amount_usd) : missing()),
              h("td", { className: "hd-r hd-num hd-b" }, isNum(x.share_pct) ? pct(x.share_pct, 1) : h(Unavailable, { reason: "share not in snapshot", compact: true })),
              h("td", { className: "hd-r hd-num" }, rowVal(x.address, isBuy ? "sold_usd" : "bought_usd", usd)),
              h("td", { className: "hd-r hd-num" }, rowVal(x.address, "aggressive_bought_usd", usd)),
              h("td", { className: "hd-r hd-num" }, rowVal(x.address, "aggressive_sold_usd", usd)),
              h("td", { className: "hd-r hd-num" }, rowVal(x.address, "net_bought_usd", usdSigned)),
              h("td", { className: "hd-r hd-num" }, rowVal(x.address, "participation_usd", usd)),
              h("td", { className: "hd-r hd-num hd-dim" }, rowVal(x.address, "executions", intf)));
          }) : h("tr", null, h("td", { colSpan: 10, className: "hd-dim" }, "No wallets listed on this side."))))),
      h("div", { className: "hd-summary" }, list.summary || "summary not in snapshot"),
      h("div", { className: "hd-dim hd-small" },
        "share reached ", reached === null ? h(Unavailable, { reason: reasonOf(list.share_reached_pct), compact: true }) : pct(reached, 1),
        " \u00b7 target " + (isNum(list.target_pct) ? pct(list.target_pct, 0) : "?") +
        " \u00b7 cap " + (isNum(list.cap) ? list.cap : "?") +
        " \u00b7 stopped by " + (list.stopped_by || "?") +
        (isNum(list.wallets_on_side) ? " \u00b7 " + intf(list.wallets_on_side) + " wallets on this side" : "")));
  }

  function WalletsPanel(props) {
    const m = props.m;
    const win = props.win;
    const p = g(m, "wallets", win);
    const w = (p && p.window) || {};
    return h(Panel, {
      id: "wallets", className: "hd-p-wallets", title: "Wallets",
      why: h("p", null, "Public addresses behind this market's volume, from the flow metric's execution set. Each execution counts once to its buyer's bought and once to its seller's sold notional. Addresses only; owners are not identified. Click an address to open it."),
      badges: h(Fragment, null,
        h("div", { className: "hd-toggle", role: "group", "aria-label": "Wallet window" }, WALLET_WINDOWS.map(function (k) {
          return h("button", {
            key: k, type: "button", className: cx("hd-btn hd-btn-xs", win === k && "hd-btn-on"),
            "aria-pressed": win === k ? "true" : "false", onClick: function () { props.onWin(k); }
          }, k.replace("m", " min"));
        })),
        h(Prov, { mode: g(m, "provenance", "mode"), source: g(m, "provenance", "source"), what: "trades (users)" })),
      status: h(Fresh, { f: g(m, "freshness", "trades"), label: "trades" })
    },
    !p ? h(Unavailable, { reason: "the " + win + " wallet window isn't in this snapshot", block: true })
      : p.reason && !p.buyers ? h(Unavailable, { reason: p.reason, block: true })
        : h(Fragment, null,
          h("div", { className: "hd-window" },
            "window (", hmsms(w.start), ", ", hmsms(w.end), "] UTC \u00b7 ",
            isNum(w.length_s) ? secs(w.length_s) : "length not in snapshot",
            isNum(w.requested_min) ? " of " + w.requested_min + " min requested" : "", " \u00b7 ",
            h("span", { className: w.complete ? "hd-tone-text-ok" : "hd-tone-text-warn" }, w.completeness || (w.complete ? "complete" : "incomplete")),
            isNum(p.executions) ? " \u00b7 " + intf(p.executions) + " executions" : "",
            isNum(p.unique_execution_notional_usd) ? " \u00b7 unique execution notional " + usd(p.unique_execution_notional_usd) : ""),
          h("div", { className: "hd-wt-pair" },
            h(WalletTable, { side: "buy", list: p.buyers, rows: p.wallets, onOpen: props.onOpen, reason: p.reason }),
            h(WalletTable, { side: "sell", list: p.sellers, rows: p.wallets, onOpen: props.onOpen, reason: p.reason })),
          (p.notes || []).length ? h("ul", { className: "hd-notes" }, p.notes.map(function (t, i) { return h("li", { key: i }, t); })) : null,
          h(WalletSplit, { p: p, onOpen: props.onOpen, nv: g(m, "node", "live") })));
  }

  function KV(props) {
    return h("div", { className: "hd-kv" }, h("span", { className: "hd-dim" }, props.k), " ", h("b", { className: "hd-num" }, props.children));
  }

  // <pure:snapshotValidity> Whether a served snapshot is still current. Its age is the age the backend reported
  // when serving it plus all the time since the tab sent the request, so delivery delay and the time it stays on
  // screen count (an upper bound). It is no longer current once that age passes the latest-snapshot limit, or once
  // any status it shows as fresh (the chosen market's fields and every market's Flow Deck trades) would no longer
  // be fresh: progress age past its max age, or source age plus the clock bound past its source max age; or once a
  // node family it shows as LIVE would be past the delayed limit by its averaged delay. Since Nov 8 (the owner) the tab
  // never blanks on this: the snapshot stays on screen, the node strip, the provenance row and the header say "no new
  // snapshot for N s" (the renderer adds what it means; this block knows only the age), and the next snapshot
  // replaces it in place. Only "no snapshot at all" shows the empty view.
  function snapshotValidity(data, requestedPerf, nowPerf, latestMaxS) {
    const served = (data && data.served) || {};
    if (served.latest !== true) {
      return { ok: false, reason: "this answer isn't the latest snapshot, so it isn't shown as current" };
    }
    if (typeof served.age_s !== "number" || typeof requestedPerf !== "number") {
      return { ok: false, reason: "the snapshot's age when served or the time it was requested is unknown, so it isn't shown as current" };
    }
    const age = served.age_s + Math.max(0, nowPerf - requestedPerf) / 1000;
    // The screen's allowance (the owner, Nov 10; the same 30 s as ageShown's SCREEN_LAG_S): a snapshot that has been on
    // screen for less than this is shown as current whatever its fields' short limits say, because the page refreshes
    // about once a second and a verdict within seconds was the refresh cadence, not a lag.
    const SCREEN_ALLOWANCE_S = 30;
    if (age <= SCREEN_ALLOWANCE_S) return { ok: true, age: age };
    if (age > latestMaxS) {
      return { ok: false, age: age, reason: "no new snapshot for " + age.toFixed(0) + " s: the one on screen was built about " + age.toFixed(1) +
        " s ago and nothing newer has arrived (limit " + latestMaxS + " s); its values stay shown with this label" };
    }
    const fields = [];
    const m = data.market || {};
    const fr = m.freshness || {};
    Object.keys(fr).forEach(function (k) { fields.push([(m.market || "market") + " " + k, fr[k]]); });
    const deck = data.deck || {};
    Object.keys(deck).forEach(function (k) { fields.push([k + " trades (Flow Deck)", (deck[k] || {}).trades_freshness]); });
    for (let i = 0; i < fields.length; i++) {
      const label = fields[i][0], f = fields[i][1];
      if (!f || f.status !== "fresh") continue;
      if (typeof f.max_age_s === "number" && typeof f.progress_age_s === "number" && f.progress_age_s + age > f.max_age_s) {
        return { ok: false, age: age, reason: label + " was fresh when the snapshot was built, but by now its last progress is about " +
          (f.progress_age_s + age).toFixed(1) + " s old (max " + f.max_age_s + " s), so the snapshot isn't shown as current" };
      }
      if (typeof f.source_max_age_s === "number" && typeof f.source_age_s === "number") {
        const bound = typeof f.clock_bound_s === "number" ? f.clock_bound_s : 0;
        if (f.source_age_s + age + bound > f.source_max_age_s) {
          return { ok: false, age: age, reason: label + " was fresh when the snapshot was built, but by now its source time is about " +
            (f.source_age_s + age).toFixed(1) + " s old (max " + f.source_max_age_s + " s with a " + bound + " s clock bound), so the snapshot isn't shown as current" };
        }
      }
    }
    // Node families age the same way. A family LIVE when the snapshot was built stops being LIVE once the node
    // feed's averaged delay passes its delayed limit, counting the snapshot's age when served and all the time since
    // the tab asked for it; then every node value built on it (node panels, the Flow Deck's node buckets, wallet
    // splits) would no longer be current. REPLAY families run on the replay's own clock and aren't aged.
    const nodes = [];
    const nlive = (m.node && m.node.live) || {};
    Object.keys(nlive.families || {}).forEach(function (k) { nodes.push([(m.market || "market") + " node " + k, nlive.families[k]]); });
    Object.keys(m.wallets || {}).forEach(function (w) {
      const sp = (m.wallets[w] || {}).node_activity_split;
      if (sp && sp.available) nodes.push([(m.market || "market") + " wallet split (" + w + ") node fills", sp.freshness]);
    });
    Object.keys(deck).forEach(function (k) {
      const d = deck[k] || {};
      const ab = d.card && d.card.activity_buckets;
      if (ab && ab.available) nodes.push([k + " Flow Deck node buckets", ab.freshness]);
      (d.events || []).forEach(function (ev) {
        if (ev && ev.node_activity && ev.node_activity.available) nodes.push([k + " burst node buckets", ev.node_activity.freshness]);
      });
    });
    for (let i = 0; i < nodes.length; i++) {
      const label = nodes[i][0], st = nodes[i][1];
      if (!st || st.state !== "LIVE") continue;
      if (typeof st.delay_ms !== "number" || typeof st.delayed_after_ms !== "number") {
        return { ok: false, age: age, reason: label + " was LIVE when the snapshot was built, but its delay or limit isn't in " +
          "the snapshot, so it isn't shown as current" };
      }
      // The 5 s average can grow no faster than time passes: its value now is at most this.
      const delay = st.delay_ms / 1000 + age;
      if (delay > st.delayed_after_ms / 1000) {
        return { ok: false, age: age, reason: label + " was LIVE when the snapshot was built, but by now the node feed's delay is " +
          "up to " + delay.toFixed(1) + " s (5 s average; delayed above " + (st.delayed_after_ms / 1000) + " s)" };
      }
    }
    return { ok: true, age: age, reason: null };
  }
  // </pure:snapshotValidity>

  // How old a served snapshot is now: its age when served plus all the time since the tab asked for it.
  function shownAge(data, requestedPerf) {
    const served = (data && data.served) || {};
    if (typeof served.age_s !== "number" || typeof requestedPerf !== "number") return null;
    return served.age_s + Math.max(0, performance.now() - requestedPerf) / 1000;
  }
  // <pure:ageShown> The snapshot on screen, aged to `ageS` seconds after it was built (a review, B2): the same rules
  // the backend applies when it serves a latest snapshot (hl_desk/serving_public.py for public fields,
  // hl_desk/node/serving.py for node results). Past the screen's allowance a public field fresh at build time that has
  // lapsed reads stale (no progress: every value built on it is withheld with the reason, in the shape the build uses,
  // its block marked values withheld and feed_advancing false), delayed (source time past the limit by more than the
  // clock bound) or unverified (source age within the bound of the limit), the last two relabelled, their values kept
  // and the field listed in labelled (the owner's rule of Nov 24); every node family that isn't REPLAY or INVALID, the delay block and the node connection carry
  // screen_lag_ms and read "no new snapshot for N s" with their ages advanced and the state re-judged by the limits,
  // nothing withheld; a catching-up claim is dropped once its served hold has run out. No diagnosis here (a pure
  // function of the age can't know whether the tab was hidden): the renderer adds what the lag means. The page keeps
  // its layout: nothing greys out, nothing blanks.
  function ageShown(data, ageS) {
    if (!data || typeof ageS !== "number" || !(ageS > 0)) return data;
    const when = "no new snapshot for " + ageS.toFixed(0) + " s";
    const NUM = function (x) { return typeof x === "number" && isFinite(x); };
    // The screen's allowance (the owner, Nov 10): the page refreshes about once a second and shows each snapshot for one
    // to two seconds, so a field with a short limit (the fast book's 3 s, a node family's 2 s) crossed its limit on
    // screen moments before the next snapshot replaced it, and values flickered to "stale" and back with no lag in
    // the feed. Ages keep advancing on screen, but a lapse is declared only once the snapshot has been on screen past
    // SCREEN_LAG_S (30 s, the owner: a real outage, not a slow refresh); until then the plugin's own judgement at build stands.
    const SCREEN_LAG_S = 30;
    const screenLag = ageS > SCREEN_LAG_S;
    // A catching-up claim is held for the milliseconds the plugin served beside it (catching_up_hold_ms; 10 s when a
    // status lacks the field), as serving.py holds a served copy; past it the family reads its own plain reason.
    const HOLD_DEFAULT_MS = 10000;
    const SCREEN_LAG_NOTE = "the dashboard has not received a new snapshot since this one; its values stay shown with this label";
    const NA = function (reason, unit) { const o = { value: null, reason: reason }; if (unit !== undefined) o.unit = unit; return o; };
    const withhold = function (block, reason) {
      const o = {};
      Object.keys(block || {}).forEach(function (k) {
        const v = block[k];
        o[k] = v && typeof v === "object" && !Array.isArray(v) && "value" in v ? NA(reason, v.unit) : v;
      });
      return o;
    };
    // A lapse on screen, as hl_desk/serving_public.lapse judges one at serving: any field whose values are shown (values
    // "shown"; on an older snapshot without the key, a fresh one) lapses to stale once its progress age passes its max age;
    // a field fresh at build is re-judged on its source time by the build's own rule (hl_desk/freshness.py): a source age
    // past its source max age by more than the clock bound reads delayed, one within the bound of the limit reads
    // unverified, the values shown under either label. A field shown delayed or unverified at build is never re-judged on
    // its source time: its label already says so.
    function lapse(f) {
      if (!f || !screenLag) return null;
      const shown = f.values === undefined ? f.status === "fresh" : f.values === "shown";
      if (!shown) return null;
      if (NUM(f.progress_age_s) && NUM(f.max_age_s) && f.progress_age_s + ageS > f.max_age_s) {
        return ["stale", "no progress for " + (f.progress_age_s + ageS).toFixed(1) + " s (max " + f.max_age_s + " s)"];
      }
      if (f.status !== "fresh") return null;
      if (!NUM(f.source_age_s) || !NUM(f.source_max_age_s)) return null;
      const b = NUM(f.clock_bound_s) ? f.clock_bound_s : 0;
      const est = f.source_age_s + ageS;
      if (est - b > f.source_max_age_s) {
        return ["delayed", "source time " + est.toFixed(1) + " s old (max " + f.source_max_age_s + " s with a " + b + " s clock bound)"];
      }
      if (est + b > f.source_max_age_s) {
        return ["unverified", "source age " + est.toFixed(1) + " s is within the clock bound (" + b.toFixed(3) + " s) of its " + f.source_max_age_s.toFixed(1) + " s limit"];
      }
      return null;
    }
    function agedFresh(f, l) {
      // a withheld field (stale) says its feed is no longer advancing; a relabelled one (delayed, unverified) keeps the flag
      const o = Object.assign({}, f, { status: l[0], reason: l[1] + "; " + when, aged_by_s: Math.round(ageS * 1000) / 1000,
        values: l[0] === "stale" ? "withheld" : "shown" });
      if (l[0] === "stale") o.feed_advancing = false;
      ["progress_age_s", "source_age_s", "last_message_age_s"].forEach(function (a) {
        if (NUM(f[a])) o[a] = Math.round((f[a] + ageS) * 1000) / 1000;
      });
      return o;
    }
    // The Flow Deck card exactly as the build makes it when trades aren't fresh (hl_desk/serving_public.withheld_card).
    function withheldCard(card, r) {
      const o = {};
      ["market", "window_s", "tick_s"].forEach(function (k) { if (k in card) o[k] = card[k]; });
      const tick = "last_complete_tick_ms" in card ? card.last_complete_tick_ms : (card.tick_ms === undefined ? null : card.tick_ms);
      o.regime = NA(r); o.confirmed_regime = null; o.live_classification = null; o.pending = null;
      o.last_complete_tick_ms = tick;
      o.numbers = {};
      ["move_bps", "net_flow_usd", "volume_usd", "impact", "pressure", "trades", "accounts", "top_wallet"].forEach(function (k) { o.numbers[k] = NA(r); });
      if ("activity_buckets" in card) o.activity_buckets = card.activity_buckets;
      const cr = card.confirmed_regime;
      if (cr && typeof cr === "object" && cr.state !== undefined && cr.state !== null) {
        o.last_confirmed = { regime: cr.state, since_ms: cr.since_ms === undefined ? null : cr.since_ms,
          since: cr.since === undefined ? null : cr.since, as_of_tick_ms: tick,
          note: "historical: the last complete tick's confirmed regime" };
      } else if (card.last_confirmed) o.last_confirmed = card.last_confirmed;
      return o;
    }
    // --- node (as hl_desk/node/serving.py): a catching-up claim past its hold, a LIVE family's ages advanced within
    // the allowance, and past it every family re-judged under "no new snapshot for N s"
    const USABLE = { LIVE: true, REPLAY: true };
    function nodeState(st) {
      if (!st || st.state === "REPLAY" || st.state === "INVALID") return st;
      const win = (st.delay_window_ms || 5000) / 1000;
      // A BEHIND or STALE family judged while catching up loses that claim once its hold has run out on screen (as
      // serving.py's aged_status does at serving time): the replay it described is over by then, so it reads plainly.
      const hold = NUM(st.catching_up_hold_ms) ? st.catching_up_hold_ms : HOLD_DEFAULT_MS;
      let cur = st;
      if (st.catching_up && ageS * 1000 > hold) {
        // the plain reason of the family's own state, as client.delay_state words it (stale or delayed)
        const plain = !NUM(st.delay_ms) ? st.reason :
          st.state === "STALE" && NUM(st.stale_after_ms) ? "the node feed's delay is " + (st.delay_ms / 1000).toFixed(1) +
            " s (" + win + " s average; stale above " + st.stale_after_ms / 1000 + " s); heartbeats don't count" :
          NUM(st.delayed_after_ms) ? "the node feed's delay is " + (st.delay_ms / 1000).toFixed(1) +
            " s (" + win + " s average; delayed above " + st.delayed_after_ms / 1000 + " s)" : st.reason;
        cur = Object.assign({}, st, { catching_up: false, reason: plain });
      }
      const lagMs = Math.round(ageS * 1000);
      if (!screenLag) {
        if (cur.state !== "LIVE") return cur;              // within the screen's allowance: the state as served
        // a LIVE family's ages advance on screen; its state is as served until the allowance has passed
        const live = Object.assign({}, cur, { aged_by_ms: lagMs });
        ["watermark_age_ms", "source_age_ms", "delay_ms"].forEach(function (k) { if (NUM(cur[k])) live[k] = Math.round(cur[k] + ageS * 1000); });
        return live;
      }
      // Past the allowance this page has had no new snapshot for ageS: every family says so (screen_lag_ms), its ages
      // are advanced by the screen age and its state follows the limits from the advanced delay (a LIVE family without
      // a figure reads BEHIND: the snapshot alone is older than the delayed limit). The values stay; nothing is withheld.
      const out = Object.assign({}, cur, { aged_by_ms: lagMs, screen_lag_ms: lagMs, catching_up: false });
      ["watermark_age_ms", "source_age_ms", "delay_ms"].forEach(function (k) { if (NUM(cur[k])) out[k] = Math.round(cur[k] + ageS * 1000); });
      const state = NUM(out.delay_ms) && NUM(cur.stale_after_ms) && out.delay_ms > cur.stale_after_ms ? "STALE" :
        NUM(out.delay_ms) && NUM(cur.delayed_after_ms) && out.delay_ms > cur.delayed_after_ms ? "BEHIND" :
        cur.state === "LIVE" ? "BEHIND" : cur.state;
      const lim = state === "STALE" ? cur.stale_after_ms : (state === "BEHIND" ? cur.delayed_after_ms : null);
      out.state = state;
      out.reason = when + ": " + SCREEN_LAG_NOTE + "; the figures are as built" +
        (NUM(out.delay_ms) && NUM(lim) ? ", and by now the node feed's delay is up to " + (out.delay_ms / 1000).toFixed(1) + " s (" + win + " s average; " +
          (state === "STALE" ? "stale above " + cur.stale_after_ms / 1000 : "delayed above " + cur.delayed_after_ms / 1000) + " s)" : "");
      return out;
    }
    function fillResult(res) {
      // The node fills' split keeps its numbers under lateness; only its freshness ages (the owner, Nov 10).
      if (!res || !res.available || !res.freshness) return res;
      const st = nodeState(res.freshness);
      return st === res.freshness ? res : Object.assign({}, res, { freshness: st });
    }
    function nodeView(view) {
      if (!view || !view.families) return view;
      const fams = {};
      let changed = false;
      Object.keys(view.families).forEach(function (k) { fams[k] = nodeState(view.families[k]); if (fams[k] !== view.families[k]) changed = true; });
      const dl = view.delay;
      let delay = dl;
      if (dl && typeof dl === "object") {
        // the market's delay block drops its catching-up claim on the same hold as the families (serving.py aged_view)
        const hold = NUM(dl.catching_up_hold_ms) ? dl.catching_up_hold_ms : HOLD_DEFAULT_MS;
        if (dl.catching_up && ageS * 1000 > hold) delay = Object.assign({}, delay, { catching_up: false });
        if (!screenLag) {
          // within the allowance a LIVE block's figure advances and its state is as served (the strip reads "as built"
          // once the figure has passed the delayed limit)
          if (dl.available && dl.state === "LIVE") {
            const d = nodeState(Object.assign({}, delay, { delay_window_ms: dl.window_ms }));
            delay = Object.assign({}, delay, { delay_ms: d.delay_ms, state: d.state, reason: d.state === "LIVE" ? null : d.reason });
          }
        } else if (dl.available) {
          // past the allowance every delay block says this page has had no new snapshot (screen_lag_ms); an available
          // one is advanced and re-judged by its limits, as the families are
          const d = nodeState(Object.assign({}, delay, { delay_window_ms: dl.window_ms }));
          delay = Object.assign({}, delay, { delay_ms: d.delay_ms, state: d.state, reason: d.reason, screen_lag_ms: d.screen_lag_ms, aged_by_ms: d.aged_by_ms, catching_up: false });
          if (NUM(dl.current_ms)) delay.current_ms = Math.round(dl.current_ms + ageS * 1000);
        } else {
          delay = Object.assign({}, delay, { screen_lag_ms: Math.round(ageS * 1000) });
        }
      }
      if (!changed && delay === dl) return view;
      const out = Object.assign({}, view, { families: fams, delay: delay });
      // Late node data is shown, labelled (the owner, Nov 10): the families and the delay keep aging on screen so the
      // chips read "delayed" with a count that grows, or "no new snapshot for N s" past the allowance, but no block is
      // withheld for lateness here; the plugin withholds only for no data, INVALID or UNKNOWN at build time, and the
      // served blocks keep their own freshness.
      const fm = out.flow_map;
      if (fm && typeof fm === "object" && fm.available && fams.flow) out.flow_map = Object.assign({}, fm, { freshness: fams.flow });
      return out;
    }
    function deckNode(deck) {
      if (!deck) return deck;
      const out = Object.assign({}, deck);
      if (deck.card) out.card = Object.assign({}, deck.card, { activity_buckets: fillResult(deck.card.activity_buckets) });
      out.events = (deck.events || []).map(function (ev) {
        if (ev && ev.type === "burst" && ev.node_activity) return Object.assign({}, ev, { node_activity: fillResult(ev.node_activity) });
        if (ev && ev.type === "liquidation_burst" && ev.freshness) return Object.assign({}, ev, { freshness: nodeState(ev.freshness) });
        return ev;
      });
      return out;
    }
    // --- public (as hl_desk/serving_public.py)
    const BOOK_LABEL = { book_full: "full precision", book_sf4: "nSigFigs=4", book_sf3: "nSigFigs=3", book_sf2: "nSigFigs=2" };
    function ageBand(band, lapsedBooks) {
      const out = Object.assign({}, band);
      [["exact", "notional_usd"], ["approximate", "approx_usd"]].forEach(function (pv) {
        const sides = band[pv[0]];
        if (!sides) return;
        const nw = Object.assign({}, sides);
        let why = null;
        ["bid", "ask"].forEach(function (side) {
          const s = sides[side] || {};
          if (lapsedBooks[s.book] && (s.status === "covered" || s.status === "approximate")) {
            why = lapsedBooks[s.book];
            const v = { status: "unavailable", reason: why };
            v[pv[1]] = NA(why, "USD");
            nw[side] = v;
          }
        });
        if (why) { nw.imbalance = NA(why, "ratio"); out[pv[0]] = nw; }
      });
      return out;
    }
    function ageMarket(ms) {
      const fr0 = ms.freshness || {};
      const withholds = {};      // a lapse to stale: the field's values are withheld with the reason, as the build does
      const relabels = {};       // a lapse to delayed or unverified: the values stay, labelled (the owner's rule of Nov 24)
      const fr = Object.assign({}, fr0);
      Object.keys(fr0).forEach(function (k) {
        if (k === "ctx") return;         // the context (values shown marked unverified) has its own rule: ageContext
        const l = lapse(fr0[k]);
        if (!l) return;
        fr[k] = agedFresh(fr0[k], l);
        (l[0] === "stale" ? withholds : relabels)[k] = fr[k].field + " " + fr[k].status + ": " + fr[k].reason;
      });
      Object.keys(fr0).forEach(function (k) {         // every status shows its ages as of now
        if (fr0[k] && !withholds[k] && !relabels[k]) {
          const o = Object.assign({}, fr0[k], { aged_by_s: Math.round(ageS * 1000) / 1000 });
          ["progress_age_s", "source_age_s", "last_message_age_s"].forEach(function (a) {
            if (NUM(fr0[k][a])) o[a] = Math.round((fr0[k][a] + ageS) * 1000) / 1000;
          });
          fr[k] = o;
        }
      });
      const keys = Object.keys(withholds);
      const rk = Object.keys(relabels);
      if (!keys.length && !rk.length) return Object.assign({}, ms, { freshness: fr });
      const out = Object.assign({}, ms, { freshness: fr });
      // As serving_public.age_market: a lapsed field's earlier entry (a field delayed or unverified at build sits in
      // labelled) is replaced, never repeated: a relabel joins labelled, a withhold leaves it for unavailable.
      const lapsedField = {}, withheldField = {};
      rk.concat(keys).forEach(function (k) { lapsedField[fr[k].field] = true; });
      keys.forEach(function (k) { withheldField[fr[k].field] = true; });
      const entry = function (k) { return { field: fr[k].field, status: fr[k].status, reason: fr[k].reason }; };
      const kept = function (list, drop) { return (list || []).filter(function (x) { return !(x && drop[x.field]); }); };
      if (rk.length || ms.labelled) out.labelled = kept(ms.labelled, withheldField).concat(rk.map(entry));
      if (keys.length || ms.unavailable) out.unavailable = kept(ms.unavailable, lapsedField).concat(keys.map(entry));
      const drop = {};
      const book = Object.assign({}, ms.book || {});
      if (withholds.book_fast) {
        const top = Object.assign({}, book.top || {});
        delete top.book_time_ms;
        book.top = withhold(top, withholds.book_fast);
        drop.best_bid = drop.best_ask = withholds.book_fast;
      }
      if (withholds.book_full) {
        book.ladder = { bids: [], asks: [], reason: withholds.book_full, largest: { bid: null, ask: null, reason: withholds.book_full },
          api_count_note: (book.ladder || {}).api_count_note };
        drop.largest_bid_level = drop.largest_ask_level = withholds.book_full;
      }
      const lapsedBooks = {};
      Object.keys(BOOK_LABEL).forEach(function (k) { if (withholds[k]) lapsedBooks[BOOK_LABEL[k]] = withholds[k]; });
      if (Object.keys(lapsedBooks).length && book.depth) {
        const depth = Object.assign({}, book.depth);
        const obs = Object.assign({}, depth.observed || {});
        Object.keys(lapsedBooks).forEach(function (label) { if (label in obs) obs[label] = { reason: lapsedBooks[label] }; });
        depth.observed = obs;
        depth.bands = (depth.bands || []).map(function (b) { return ageBand(b, lapsedBooks); });
        book.depth = depth;
      }
      // Grouped ladders (schema 1.3.0, book.ladders): a lapsed book's entry is withheld whole, as serving_public._age_ladders
      // does; a kept entry (a book relabelled delayed or unverified among them) carries the aged freshness block.
      if (book.ladders) {
        const lads = Object.assign({}, book.ladders);
        Object.keys(lads).forEach(function (label) {
          if (lapsedBooks[label]) { lads[label] = { reason: lapsedBooks[label] }; return; }
          const fk = Object.keys(BOOK_LABEL).filter(function (k) { return BOOK_LABEL[k] === label; })[0];
          if (fk && fr[fk] && lads[label] && typeof lads[label] === "object" && lads[label].bids) lads[label] = Object.assign({}, lads[label], { freshness: fr[fk] });
        });
        book.ladders = lads;
      }
      out.book = book;
      if (withholds.ctx) {
        out.context = withhold(ms.context || {}, withholds.ctx);
        drop.mark = drop.oracle = withholds.ctx;
      }
      if (Object.keys(drop).length && ms.chart) {
        const lines = ms.chart.price_lines || [];
        out.chart = Object.assign({}, ms.chart, { price_lines: lines.filter(function (ln) { return !drop[ln.kind]; }) });
        const gone = lines.filter(function (ln) { return drop[ln.kind]; }).map(function (ln) { return { kind: ln.kind, reason: drop[ln.kind] }; });
        if (gone.length) out.chart.price_lines_withheld = (ms.chart.price_lines_withheld || []).concat(gone);
      }
      if (withholds.trades) {
        const r = withholds.trades;
        const fl = Object.assign({}, ms.flow || {});
        fl.values = withhold(fl.values || {}, r);
        const cvd = Object.assign({}, fl.cvd || {}, { reason: r, cumulative_from_ms: null, cumulative_from: null });
        cvd.buckets = ((fl.cvd || {}).buckets || []).map(function (b) {
          return Object.assign({}, b, { buy_usd: null, sell_usd: null, delta_usd: null, cumulative_usd: null, reason: r });
        });
        fl.cvd = cvd;
        fl.large_prints = Object.assign({}, fl.large_prints || {}, { count: null, reason: r });
        out.flow = fl;
        if (ms.deck && ms.deck.card) out.deck = Object.assign({}, ms.deck, { card: withheldCard(ms.deck.card, r) });
        const w = {};
        Object.keys(ms.wallets || {}).forEach(function (k) {
          w[k] = { window_min: parseInt(k, 10) || null, reason: r, buyers: null, sellers: null };
        });
        out.wallets = w;
      }
      if (ms.deck && ms.deck.watch && (withholds.trades || withholds.book_fast)) {
        const dk = out.deck || ms.deck;
        out.deck = Object.assign({}, dk, { watch: ageWatch(ms.deck.watch, withholds.trades || null, withholds.book_fast || null) });
      }
      // The watch's price keeps its number under a relabelled field and says which status it now carries
      // (serving_public.age_market); a price withheld above stays withheld.
      const w0 = (out.deck || ms.deck || {}).watch;
      if (rk.length && w0 && typeof w0 === "object" && w0.price !== null && w0.price !== undefined) {
        const src = w0.price_from === "book_fast" ? "book_fast" : (w0.price_from === "last_trade" ? "trades" : null);
        if (src && relabels[src]) out.deck = Object.assign({}, out.deck || ms.deck, { watch: Object.assign({}, w0, { price_status: fr[src].status, price_status_reason: fr[src].reason }) });
      }
      return out;
    }
    // The watch block (schema 1.3.0, deck.<market>.watch): the same withholding as hl_desk.watch.withhold, at the
    // same lapses the serving code uses (trades for the flow parts, the price's own source for the position).
    function watchVerdict(pos, delta) {
      if (pos >= 35 && pos <= 65) return { label: "MIDDLE", tone: "warning", text: "mid-range: neither the low nor the high of the range" };
      const edge = pos < 35 ? "low" : "high";
      if (delta === null) return { label: edge.toUpperCase(), tone: "serious", text: "at the " + edge + " of range, wave not measurable yet" };
      if (delta < -0.05) return { label: edge.toUpperCase() + " + FADING", tone: "good", text: "at the " + edge + " of range and the 4h wave is decelerating" };
      if (delta > 0.05) return { label: edge.toUpperCase() + " + BUILDING", tone: "critical", text: "at the " + edge + " of range but the wave is still accelerating" };
      return { label: edge.toUpperCase(), tone: "serious", text: "at the " + edge + " of range, wave flat" };
    }
    function ageWatch(w, tr, bk) {
      if (!w || typeof w !== "object") return w;
      const o = Object.assign({}, w);
      let changed = false;
      if (tr) {
        ["flow", "wave", "taker_per_hour", "top_wallet_1h"].forEach(function (k) {
          o[k] = null; o[k + "_reason"] = tr; changed = true;      // an already-withheld part takes the lapse reason too
        });
      }
      const priceReason = (bk && w.price_from === "book_fast") ? bk : ((tr && w.price_from === "last_trade") ? tr : null);
      if (priceReason && w.price !== null && w.price !== undefined) {
        o.price = null; o.price_reason = priceReason; changed = true;
        delete o.price_status; delete o.price_status_reason;      // a withheld price carries no label (hl_desk.watch.withhold)
        ["range_24h", "range_7d"].forEach(function (k) {
          const rg = o[k];
          if (rg && rg.state === "ready") o[k] = Object.assign({}, rg, { position_pct: null, position_reason: priceReason, outside: null, zone: null });
        });
      }
      if (!changed) return w;
      const r24 = o.range_24h || {};
      const pos = r24.state === "ready" && NUM(r24.position_pct) ? r24.position_pct : null;
      if (pos === null) {
        const whyNot = r24.state !== "ready" ? "the 24h range is " + (r24.state || "unavailable") + ": " + (r24.reason || "") : (r24.position_reason || "no 24h range");
        o.verdict = null; o.verdict_reason = "needs the 24h position: " + whyNot;
      } else {
        const delta = o.wave && NUM(o.wave.delta) ? o.wave.delta : null;
        const v = watchVerdict(pos, delta);
        o.verdict = Object.assign(v, { position_pct: pos, wave_delta: delta, wave_state: o.wave ? o.wave.state : null,
          rule: (w.verdict && w.verdict.rule) || "", kind: (w.verdict && w.verdict.kind) || "a description by a fixed rule, not a signal or a forecast" });
        if (delta === null) o.verdict.wave_reason = o.wave_reason || "no wave";
        delete o.verdict_reason;
      }
      return o;
    }
    // Context values served marked unverified (schema 1.3.0: activeAssetCtx carries no source timestamp, so the
    // plugin serves the value with status "unverified" and received_age_s): on screen the receipt age grows, and
    // past the family's max age the value goes back to null with the reason, as hl_desk/serving_public.py does;
    // the chart's mark and oracle lines go with it. The rule is judged on the build's ctx block alone (`f0`, as
    // serving_public._shown_context and context_lapse read it: unverified within its max age at build), never on
    // the measurements, so a context of nulls (a review of Dec 2) moves its block, its unavailable entry and the
    // nulls' reasons exactly as a context with numbers does; ageMarket has already advanced the block's ages.
    function ageContext(ms, f0) {
      const f = (ms.freshness || {}).ctx;
      if (!f || !f0) return ms;
      const shownCtx = f0.status === "unverified" && NUM(f0.progress_age_s) && NUM(f0.max_age_s) && f0.progress_age_s <= f0.max_age_s;
      if (!shownCtx) return ms;                 // withheld at build: only its ages advanced (ageMarket), as age_market leaves it
      const field = f0.field || "activeAssetCtx";
      const prog = f0.progress_age_s + ageS;    // the receipt age of the last changed context as of now
      const lapsed = screenLag && prog > f0.max_age_s;
      // the block's reason: the lapse (serving_public.context_lapse), or the receipt-only reason restated at this age
      // (freshness.receipt_only_reason), both worded as the tools word them
      const reason = lapsed
        ? "no changed context for longer than the max age (no source time; cadence undocumented) (no progress for " + prog.toFixed(1) + " s, max age " + f0.max_age_s + " s); " + when
        : field + " carries no source timestamp, so its source age is unknown (a changed value was received " + prog.toFixed(1) + " s ago)";
      const gone = lapsed ? field + " unverified: " + reason : null;      // the values' reason once withheld
      const fr2 = Object.assign({}, ms.freshness);
      fr2.ctx = Object.assign({}, f, { reason: reason });
      // withheld values: the block says so too (values withheld, no progress within the max age), as serving_public marks it
      if (lapsed) { fr2.ctx.values = "withheld"; fr2.ctx.feed_advancing = false; }
      const out2 = Object.assign({}, ms, { freshness: fr2 });
      const ctx0 = ms.context;
      if (ctx0 && typeof ctx0 === "object") {
        if (lapsed) out2.context = withhold(ctx0, gone);      // every measurement null with the reason (serving_public._withhold_metrics)
        else {
          // a shown measurement's receipt age grows and its reason says so (util.mark_unverified); a null keeps its own reason
          const ctx = {};
          Object.keys(ctx0).forEach(function (k) {
            const v = ctx0[k];
            const measured = !!(v && typeof v === "object" && !Array.isArray(v) && NUM(v.received_age_s) && v.value !== null && v.value !== undefined);
            if (!measured) { ctx[k] = v; return; }
            const age = Math.round((v.received_age_s + ageS) * 1000) / 1000;
            ctx[k] = Object.assign({}, v, { status: "unverified", received_age_s: age,
              reason: field + " carries no source timestamp; a changed value was received " + age.toFixed(1) + " s ago" });
          });
          out2.context = ctx;
        }
      }
      // the field's entry in unavailable (ctx is listed there, never fresh) carries the block's reason: restated in place
      // while the values are shown, replaced once they are withheld (and labelled never keeps it), as age_market lists them
      const isCtx = function (x) { return !!(x && typeof x === "object" && (x.field === field || x.field === "activeAssetCtx")); };
      if (lapsed) {
        out2.unavailable = (ms.unavailable || []).filter(function (u) { return !isCtx(u); }).concat([{ field: field, status: "unverified", reason: reason }]);
        if (Array.isArray(ms.labelled)) out2.labelled = ms.labelled.filter(function (l) { return !isCtx(l); });
      } else if (Array.isArray(ms.unavailable)) {
        out2.unavailable = ms.unavailable.map(function (u) { return isCtx(u) ? Object.assign({}, u, { reason: reason }) : u; });
      }
      if (gone && ms.chart) {
        const lines = ms.chart.price_lines || [];
        const dropKinds = { mark: true, oracle: true };
        out2.chart = Object.assign({}, ms.chart, { price_lines: lines.filter(function (ln) { return !dropKinds[ln.kind]; }) });
        const removed = lines.filter(function (ln) { return dropKinds[ln.kind]; }).map(function (ln) { return { kind: ln.kind, reason: gone }; });
        if (removed.length) out2.chart.price_lines_withheld = (ms.chart.price_lines_withheld || []).concat(removed);
      }
      return out2;
    }
    const out = Object.assign({}, data);
    if (data.market) {
      const m = Object.assign({}, data.market);
      if (m.node && m.node.live) m.node = Object.assign({}, m.node, { live: nodeView(m.node.live) });
      // The chart's taker flow per candle (chart.taker_flow, the 15 s bars) keeps its bars under lateness; only its
      // freshness ages, as the flow map's does (serving.py aged_taker_flow).
      if (m.chart && m.chart.taker_flow) {
        const tf = fillResult(m.chart.taker_flow);
        if (tf !== m.chart.taker_flow) m.chart = Object.assign({}, m.chart, { taker_flow: tf });
      }
      if (m.deck) m.deck = deckNode(m.deck);
      if (m.wallets) {
        const w = {};
        Object.keys(m.wallets).forEach(function (k) {
          const p = m.wallets[k];
          w[k] = p && p.node_activity_split ? Object.assign({}, p, { node_activity_split: fillResult(p.node_activity_split) }) : p;
        });
        m.wallets = w;
      }
      out.market = ageContext(ageMarket(m), (m.freshness || {}).ctx);
    }
    // Past the allowance the node connection block says so too (the strip's connection chip dates its hover by it).
    if (screenLag && data.node_status && data.node_status.live && data.node_status.live.connection) {
      const live = data.node_status.live;
      out.node_status = Object.assign({}, data.node_status, { live: Object.assign({}, live, { connection: Object.assign({}, live.connection, { screen_lag_ms: Math.round(ageS * 1000) }) }) });
    }
    if (data.deck) {
      const d = {};
      Object.keys(data.deck).forEach(function (k) {
        let x = deckNode(data.deck[k]);
        const l = lapse(x.trades_freshness);
        if (!l && x.trades_freshness) {
          const tf0 = x.trades_freshness;
          const tf = Object.assign({}, tf0, { aged_by_s: Math.round(ageS * 1000) / 1000 });
          ["progress_age_s", "source_age_s", "last_message_age_s"].forEach(function (a) {
            if (NUM(tf0[a])) tf[a] = Math.round((tf0[a] + ageS) * 1000) / 1000;
          });
          x = Object.assign({}, x, { trades_freshness: tf });
        }
        // A lapse to stale withholds the card (the build's shape) and the watch's flow parts; a lapse to delayed or
        // unverified relabels: the card stays whole and the watch's price carries the status (the owner's rule of Nov 24).
        let tr = null, trl = null;
        if (l) {
          const tf = agedFresh(x.trades_freshness, l);
          if (l[0] === "stale") {
            tr = tf.field + " " + tf.status + ": " + tf.reason;
            x = Object.assign({}, x, { trades_freshness: tf, card: x.card ? withheldCard(x.card, tr) : x.card });
          } else {
            trl = tf;
            x = Object.assign({}, x, { trades_freshness: tf });
          }
        }
        // The fast book's own freshness travels with the summary (book_fast_freshness) for the watch row's price.
        let bkr = null, bkl = null;
        const lb = x.book_fast_freshness ? lapse(x.book_fast_freshness) : null;
        if (lb) {
          const bf = agedFresh(x.book_fast_freshness, lb);
          if (lb[0] === "stale") bkr = bf.field + " " + bf.status + ": " + bf.reason;
          else bkl = bf;
          x = Object.assign({}, x, { book_fast_freshness: bf });
        }
        if (x.watch && (tr || bkr)) x = Object.assign({}, x, { watch: ageWatch(x.watch, tr, bkr) });
        const w = x.watch;
        const rl = w && w.price !== null && w.price !== undefined ? (w.price_from === "book_fast" ? bkl : (w.price_from === "last_trade" ? trl : null)) : null;
        if (rl) x = Object.assign({}, x, { watch: Object.assign({}, w, { price_status: rl.status, price_status_reason: rl.reason }) });
        d[k] = x;
      });
      out.deck = d;
    }
    return out;
  }
  // </pure:ageShown>

  // <pure:liveAccountState> An opened wallet's account answer keeps aging, from the moment the tab asked for it.
  // Its age is the source age the backend assessed plus all the time since the request was sent: that covers
  // delivery to the browser and every second the window stays open, and over-counts only the backend's own
  // request time, so it is an upper bound. Once that age, widened by the clock bound, passes the limit, the values
  // are withheld, including immediately on arrival (schema freshness.fields.clearinghouseState).
  function liveAccountState(fr, requestedPerf, nowPerf) {
    if (!fr || fr.status !== "fresh") {
      return { status: fr ? fr.status : null, reason: fr ? fr.reason : null, age: fr ? fr.source_age_s : null, expired: false };
    }
    if (typeof requestedPerf !== "number" || typeof fr.source_age_s !== "number" || typeof fr.source_max_age_s !== "number") {
      return { status: "expired", age: null, expired: true,
        reason: "the time this account answer was requested wasn't recorded, so it can't be shown as current; fetch it again" };
    }
    const age = fr.source_age_s + Math.max(0, nowPerf - requestedPerf) / 1000;
    const bound = typeof fr.clock_bound_s === "number" ? fr.clock_bound_s : 0;
    if (age + bound > fr.source_max_age_s) {
      return { status: "expired", age: age, expired: true,
        reason: "this account state is now about " + age.toFixed(1) + " s old (limit " + fr.source_max_age_s +
          " s), so its values are no longer shown as current; fetch it again" };
    }
    return { status: "fresh", reason: null, age: age, expired: false };
  }
  // </pure:liveAccountState>

  function WalletDrill(props) {
    const d = props.drill;
    const closeRef = useRef(null);
    const backRef = useRef(null);
    // The host page can paint its sidebar above a fixed overlay, so the overlay starts at the tab's own left edge.
    const [left, setLeft] = useState(0);
    useEffect(function () {
      function onKey(e) { if (e.key === "Escape") props.onClose(); }
      function measure() {
        const root = backRef.current && backRef.current.closest(".hd-root");
        setLeft(root ? Math.max(0, Math.round(root.getBoundingClientRect().left)) : 0);
      }
      measure();
      document.addEventListener("keydown", onKey);
      window.addEventListener("resize", measure);
      if (closeRef.current) closeRef.current.focus();
      return function () {
        document.removeEventListener("keydown", onKey);
        window.removeEventListener("resize", measure);
      };
    }, []);
    // Re-render every second so the account section ages while the window is open; the age is computed from the
    // clock at render time, so an answer that arrives already too old is withheld on its first render.
    const [, setTick] = useState(0);
    useEffect(function () {
      const id = setInterval(function () { setTick(function (n) { return n + 1; }); }, 1000);
      return function () { clearInterval(id); };
    }, []);
    const nowPerf = performance.now();
    const data = d.data;
    const wallet = g(data, "wallet") || {};
    const trades = wallet.trades || {};
    const cur = wallet.current || {};
    const curFr = g(cur, "account", "freshness") || {};
    const live = liveAccountState(curFr, d.requested_perf, nowPerf);
    const execs = trades.executions || [];
    const tot = trades.totals || {};
    const row = g(data, "panel", "wallets", d.address);
    let content;
    if (d.loading) content = h("div", { className: "hd-empty" }, "Loading " + ELLIPSIS);
    else if (d.error) content = h(Unavailable, { reason: d.error, block: true });
    else if (data && data.ok === false) content = h(Unavailable, { reason: data.error || "the wallets route said no", block: true });
    else if (wallet.error) content = h(Unavailable, { reason: wallet.error, block: true });
    else {
      content = h(Fragment, null,
        h("section", { className: "hd-drill-sec" },
          h("h3", null, "Trades in this panel's window"),
          h("div", { className: "hd-dim hd-small" }, "From the execution set of snapshot ", h("code", { className: "hd-code" }, data ? data.snapshot_id : d.snapshot_id),
            trades.window ? " \u00b7 window (" + hmsms(trades.window.start) + ", " + hmsms(trades.window.end) + "] UTC" + (trades.window.completeness ? " \u00b7 " + trades.window.completeness : "") : "",
            data && data.snapshot_id && data.snapshot_id !== d.snapshot_id ? " (asked for " + d.snapshot_id + ")" : ""),
          trades.error ? h(Unavailable, { reason: trades.error, block: true }) : h(Fragment, null,
            h("div", { className: "hd-scroll hd-drill-scroll" },
              h("table", { className: "hd-table" },
                h("thead", null, h("tr", null,
                  h("th", { scope: "col" }, "Time"), h("th", { scope: "col" }, "Role"), h("th", { scope: "col" }, "Taker side"),
                  h("th", { scope: "col" }, "This wallet"), h("th", { scope: "col", className: "hd-r" }, "Price"),
                  h("th", { scope: "col", className: "hd-r" }, "Size"), h("th", { scope: "col", className: "hd-r" }, "Notional"),
                  h("th", { scope: "col" }, "Counterparty"), h("th", { scope: "col", className: "hd-r" }, "tid"))),
                h("tbody", null, execs.length ? execs.map(function (x, i) {
                  return h("tr", { key: (x.tid || "") + ":" + i },
                    h("td", { className: "hd-num" }, hmsms(x.time)),
                    h("td", null, x.role),
                    h("td", { className: x.aggressor_side === "B" ? "hd-bid" : "hd-ask" }, x.aggressor_side === "B" ? "buyer took" : (x.aggressor_side === "A" ? "seller took" : String(x.aggressor_side))),
                    h("td", null, x.aggressive ? "taker" : "maker"),
                    h("td", { className: "hd-r hd-num" }, isNum(x.px) ? px(x.px) : missing()),
                    h("td", { className: "hd-r hd-num" }, isNum(x.sz) ? sz(x.sz) : missing()),
                    h("td", { className: "hd-r hd-num" }, isNum(x.notional_usd) ? usdFull(x.notional_usd) : missing()),
                    h("td", null, h(Addr, { address: x.counterparty })),
                    h("td", { className: "hd-r hd-dim hd-num" }, x.tid));
                }) : h("tr", null, h("td", { colSpan: 9, className: "hd-dim" }, "No executions for this address in the window."))))),
            h("div", { className: "hd-drill-totals" },
              h("div", { className: "hd-small hd-dim" }, "Totals of the executions above (they add up to the wallet's row in the panel):"),
              h(KV, { k: "bought" }, isNum(tot.bought_usd) ? usdFull(tot.bought_usd) : "not in answer"),
              h(KV, { k: "sold" }, isNum(tot.sold_usd) ? usdFull(tot.sold_usd) : "not in answer"),
              h(KV, { k: "aggressive bought" }, isNum(tot.aggressive_bought_usd) ? usdFull(tot.aggressive_bought_usd) : "not in answer"),
              h(KV, { k: "aggressive sold" }, isNum(tot.aggressive_sold_usd) ? usdFull(tot.aggressive_sold_usd) : "not in answer"),
              h(KV, { k: "net bought" }, isNum(tot.net_bought_usd) ? signOf(tot.net_bought_usd, true) + usdFull(Math.abs(tot.net_bought_usd)) : "not in answer"),
              row ? h("div", { className: "hd-small hd-dim" }, "Panel row: bought " + usdFull(row.bought_usd) + " \u00b7 sold " + usdFull(row.sold_usd) +
                " \u00b7 aggressive bought " + usdFull(row.aggressive_bought_usd) + " \u00b7 aggressive sold " + usdFull(row.aggressive_sold_usd) +
                " \u00b7 net bought " + usdFull(row.net_bought_usd)) : null,
              h("div", { className: "hd-small hd-dim" }, "Net bought is notional, not a position change or PnL; bought + sold is participation, not market volume.")))),
        h("section", { className: "hd-drill-sec hd-drill-current" },
          h("h3", null, live.expired
            ? "account state as of " + (curFr.source_time ? dateTime(curFr.source_time) : "an unknown time") + ": expired, not current"
            : (cur.label || "current, not part of the snapshot")),
          h("div", { className: "hd-small" },
            h("button", { type: "button", className: "hd-btn", disabled: !!(d.loading || d.refreshing), onClick: props.onRefresh },
              d.refreshing ? "Fetching " + ELLIPSIS : "Fetch account again"),
            d.refresh_error ? h(Unavailable, { reason: "fetching again failed: " + d.refresh_error, block: true }) : null),
          cur.error ? h(Unavailable, { reason: cur.error, block: true }) : h(Fragment, null,
            h("div", { className: "hd-small" },
              h(KV, { k: "both answers in hand at" }, cur.fetched_at ? dateTime(cur.fetched_at) : "not recorded"),
              h(KV, { k: "dex" }, cur.dex || "not in answer"),
              h("div", { className: "hd-tone-text-warn" }, cur.coverage || "coverage not stated"),
              cur.source ? h("div", { className: "hd-dim" }, "source: " + cur.source) : null),
            (function () {
              const acc = cur.account || {};
              const fr = acc.freshness || {};
              const ms = acc.margin_summary || {};
              const pos = acc.positions;
              const posList = pos && Array.isArray(pos.value) ? pos.value : null;
              const oo = cur.open_orders || {};
              // Expired values are withheld exactly like any other non-fresh value: null with the reason.
              const shown = function (metric) { return live.expired ? { value: null, reason: live.reason } : metric; };
              return h(Fragment, null,
                h("div", { className: "hd-small" },
                  h(KV, { k: "account state" }, h("span", { className: "hd-tone-text-" + toneOfStatus(live.status) }, String(live.status || "status not in answer").replace("_", " ")),
                    fr.source_time ? " \u00b7 its time " + dateTime(fr.source_time) : "",
                    isNum(fr.source_age_s) ? " \u00b7 " + fr.source_age_s + " s old when served, request time included (limit " + fr.source_max_age_s + " s)" : "",
                    live.status === "fresh" && isNum(live.age) ? " \u00b7 now about " + live.age.toFixed(1) + " s old" : ""),
                  (live.reason || fr.reason) ? h("div", { className: "hd-na" }, live.reason || fr.reason) : null,
                  h(KV, { k: "account value" }, h(V, { m: shown(ms.account_value_usd), fmt: usdFull, compact: true })),
                  valueOf(shown(ms.account_value_usd)) === 0 && posList !== null && !posList.length
                    ? h("div", { className: "hd-dim hd-small" }, "A zero account value with no positions beside trades in the window usually means an agent (API) wallet trading for another account, or activity on another dex; the trades here are counted by taker address.")
                    : null,
                  h(KV, { k: "total position notional" }, h(V, { m: shown(ms.total_position_notional_usd), fmt: usdFull, compact: true })),
                  h(KV, { k: "margin used" }, h(V, { m: shown(ms.total_margin_used_usd), fmt: usdFull, compact: true }))),
                h("h4", null, "Positions"),
                live.expired ? h(Unavailable, { reason: live.reason, block: true })
                  : posList === null ? h(Unavailable, { reason: reasonOf(pos) || "positions not in answer", block: true })
                  : (posList.length ? h("div", { className: "hd-scroll" }, h("table", { className: "hd-table" },
                    h("thead", null, h("tr", null,
                      h("th", { scope: "col" }, "Coin"), h("th", { scope: "col", className: "hd-r" }, "Size"), h("th", { scope: "col", className: "hd-r" }, "Entry px"),
                      h("th", { scope: "col", className: "hd-r" }, "Position value"), h("th", { scope: "col", className: "hd-r" }, "Unrealized PnL"),
                      h("th", { scope: "col", className: "hd-r" }, "Liq. px"), h("th", { scope: "col", className: "hd-r" }, "Leverage"))),
                    h("tbody", null, posList.map(function (p, i) {
                      return h("tr", { key: (p.coin || "") + i },
                        h("td", null, p.coin || "coin not in answer"),
                        h("td", { className: "hd-r hd-num" }, h(V, { m: p.size_coin, fmt: function (v) { return signOf(v, true) + sz(Math.abs(v)); }, compact: true })),
                        h("td", { className: "hd-r hd-num" }, h(V, { m: p.entry_px, fmt: px, compact: true })),
                        h("td", { className: "hd-r hd-num" }, h(V, { m: p.position_value_usd, fmt: usdFull, compact: true })),
                        h("td", { className: "hd-r hd-num" }, h(V, { m: p.unrealized_pnl_usd, fmt: usdSigned, compact: true })),
                        h("td", { className: "hd-r hd-num" }, h(V, { m: p.liquidation_px, fmt: px, compact: true })),
                        h("td", { className: "hd-r hd-num" }, h(V, { m: p.leverage, fmt: function (v) { return v + "\u00d7" + (p.leverage && p.leverage.type ? " " + p.leverage.type : ""); }, compact: true })));
                    })))) : h("div", { className: "hd-dim hd-small" }, "No positions on this dex (the account answer is fresh and lists none).")),
                h("h4", null, "Open orders"),
                h(Unavailable, { reason: reasonOf(oo.orders) || g(oo, "freshness", "reason") || "open orders not in answer", block: true }));
            })())));
    }
    return h("div", { className: "hd-drill-backdrop", ref: backRef, style: { left: left + "px" }, onClick: function (e) { if (e.target === e.currentTarget) props.onClose(); } },
      h("div", { className: "hd-drill", role: "dialog", "aria-modal": "true", "aria-label": "Wallet " + d.address },
        h("div", { className: "hd-drill-head" },
          h("div", null,
            h("div", { className: "hd-drill-title" }, "Wallet ", h("code", { className: "hd-code" }, d.address), " ", h(CopyButton, { text: d.address, what: "address" })),
            h("div", { className: "hd-dim hd-small" }, (wallet.note || "an address, not an identified owner") + " \u00b7 " + d.market + " \u00b7 " + d.window_min + " min window \u00b7 snapshot " + d.snapshot_id)),
          h("button", { type: "button", className: "hd-btn", onClick: props.onClose, ref: closeRef }, "Close")),
        content));
  }

  // ------------------------------------------------------------------ footer

  // The snapshot's provenance (its id and build time, status notes, source, dex, coverage, schema, versions and the
  // API badge): at the foot of the page since Nov 10 (Kevin: not what a user looks at first). Two fixed rows.
  function ProvRows(props) {
    const r = props.resp;
    const m = g(r, "market");
    const prov = g(m, "provenance") || {};
    const cov = g(prov, "coverage", "trades") || {};
    const unsupported = (r && r.unsupported_markets) || [];
      // Two rows of fixed height that never wrap (Kevin, Nov 10): a long item is cut with an ellipsis and carries its
      // full text in a tooltip, so a width change (the observed seconds, a status note) never moves the badge to a
      // third line and the card never grows. Row 1: identity and status. Row 2: coverage, versions and the badge.
    return h("section", { className: "hd-card hd-provcard", "aria-label": "Snapshot provenance", "data-panel": "provenance" },
        h("div", { className: "hd-prov hd-prov-1" },
          h("span", { className: "hd-prov-item" }, "snapshot ", h("code", { className: "hd-code" }, r.snapshot_id), " ",
            h(CopyButton, { text: r.snapshot_id, what: "snapshot ID" })),
          h("span", { className: "hd-prov-item" }, "built " + dateTime(r.built_at)),
          // When the snapshot on screen has aged past a limit, or the last poll failed, it is said here (it was the
          // delay bar's note until Nov 9); the next snapshot replaces the one on screen in place, nothing blanks. A page
          // that has stopped receiving snapshots reads "no new snapshot for N s" with what it means (agedWhy) in the
          // late text tone; the other reasons, and a failed poll, keep the warn tone.
          props.aged || props.pollNote ? h("span", { className: cx("hd-prov-item", props.pollNote ? "hd-tone-text-warn" : (props.aged && props.aged.indexOf("no new snapshot for ") === 0 ? "hd-tone-text-late" : "hd-tone-text-warn")), role: "status",
            title: [props.pollNote, props.aged, props.agedWhy].filter(Boolean).join("\n") },
            (props.pollNote ? props.pollNote + (props.aged ? " \u00b7 " : "") : "") + (props.aged ? props.aged + (props.agedWhy ? "; " + props.agedWhy : "") : "")) : null,
          g(m, "clock", "clock_skew_suspected") ? h("span", { className: "hd-prov-item hd-tone-text-warn", role: "status",
            title: "clock skew suspected (" + g(m, "clock", "offset_ms") + " ms)" + (g(m, "clock", "note") ? ": " + g(m, "clock", "note") : "") },
            "clock skew suspected (" + g(m, "clock", "offset_ms") + " ms)") : null,
          m ? h("span", { className: "hd-prov-item hd-prov-grow", title: prov.source }, "source: " + prov.source) : null),
        h("div", { className: "hd-prov hd-prov-2" },
          m ? h("span", { className: "hd-prov-item" }, "dex: " + (g(m, "meta", "dex_label") || prov.dex || "not in snapshot")) : null,
          m ? h("span", { className: "hd-prov-item" },
            "trade coverage since " + (cov.segment_start ? hmsms(cov.segment_start) + " UTC" : "(none)") +
            (isNum(cov.observed_s) ? " \u00b7 observed " + secs(cov.observed_s) : "") +
            " \u00b7 gaps " + ((cov.gaps || []).length)) : null,
          r.schema ? h("span", { className: "hd-prov-item", title: r.schema.path }, "schema " + r.schema.schema_id + " v" + r.schema.version) : null,
          h("span", { className: "hd-prov-item" }, "plugin v" + r.plugin_version),
          unsupported.length ? h("span", { className: "hd-prov-item hd-dim", title: unsupported.map(function (u) {
            return u.market + (u.reason ? " (" + u.reason + ")" : "");
          }).join("; ") }, "unsupported: " + unsupported.map(function (u) { return u.market; }).join(", ")) : null,
          h("span", { className: "hd-prov-sep", "aria-hidden": "true" }),
          h(Badge, { kind: "api", title: prov.source }, "PUBLIC API \u00b7 websocket + info")));
  }

  function Footer(props) {
    return h("footer", { className: "hd-card hd-footer" },
      h("details", { className: "hd-legend-fold" }, h("summary", null, "Where each number comes from"),
      h("div", { className: "hd-legend" },
        h("span", { className: "hd-legend-item" }, h(Badge, { kind: "api" }, "PUBLIC API"), "Hyperliquid public websocket (l2Book, trades, bbo, activeAssetCtx) and info endpoint (l2Book nSigFigs, clearinghouseState, frontendOpenOrders)"),
        h("span", { className: "hd-legend-item" }, h(Badge, { kind: "mode-live" }, "LIVE"), "collected now"),
        h("span", { className: "hd-legend-item" }, h(Badge, { kind: "node" }, "NODE"), "from the node feed (l4-livefeed v2): order-level book, waiting trigger orders and fills; one banner at the top says when no node feed is configured (setting node_feed)"),
        h("span", { className: "hd-legend-item" }, h(Badge, { kind: "node" }, "HEATMAP"), "resting bid and ask notional per price bin over 15 min, sampled from the node's full book (node mode)"),
        h("span", { className: "hd-legend-item" }, h(Badge, { kind: "node" }, "NODE FEED DELAY"), "the age of the node feed's latest watermark (the feed's marker that everything through block N at time T has been sent), averaged over 5 s; labelled delayed above 10 s and stale above 30 s, counting up on screen as the snapshot ages; late data stays on screen with its label; \"as built\" while the screen's 30 s allowance still shows the state as judged at build; \"feed silent\" when the connection is up but no watermark has arrived for over 10 s; \"no new snapshot\" when this page has stopped receiving snapshots"))),
      h("div", { className: "hd-legend" }, h("span", { className: "hd-dim" }, "Descriptive public data, not trade advice.")));
  }

  // ------------------------------------------------------------------ app

  // <pure:foldOpen> Whether a folding card starts open: this browser's stored choice ("open" or "closed") wins;
  // anything else, including no choice yet, gives the card's own default.
  function foldOpen(stored, defaultOpen) {
    return stored === "open" ? true : (stored === "closed" ? false : defaultOpen === true);
  }
  // </pure:foldOpen>

  // <pure:moveAlertPlayback> What the tab does with the snapshot's move alerts (schema alerts/move), decided here and
  // nowhere else, on two clocks never mixed: whether an alert is news is judged on the collector's clock alone, the
  // snapshot's built_at_ms against the alert's received_ms (a sound, a banner and a title prefix only for an alert
  // never seen before and at most a minute old by that clock; up to 30 min old it enters the banner without a sound;
  // older ones are remembered silently); the browser's clock only times the title flash. The first call seeds what
  // is already in the snapshot, so a reload replays nothing; at most one sound per call; the mode honoured. JSON in, JSON out.
  function moveAlertPlayback(prev, alerts, nowMs, opts) {
    const NUM = function (v) { return typeof v === "number" && isFinite(v); };
    const o = opts || {};
    const soundMaxAgeMs = o.soundMaxAgeMs === undefined ? 60000 : o.soundMaxAgeMs;
    const bannerMax = o.bannerMax === undefined ? 3 : o.bannerMax;
    const bannerMaxAgeMs = o.bannerMaxAgeMs === undefined ? 1800000 : o.bannerMaxAgeMs;
    const flashMs = o.flashMs === undefined ? 30000 : o.flashMs;
    const seenMaxAgeMs = o.seenMaxAgeMs === undefined ? 7200000 : o.seenMaxAgeMs;
    const mode = o.mode === "chime" || o.mode === "custom" ? o.mode : "off";
    const asOf = NUM(o.asOfMs) ? o.asOfMs : nowMs;   // the fallback is for a malformed call only; the reducer always passes built_at_ms
    const valid = (Array.isArray(alerts) ? alerts : []).filter(function (a) { return !!a && typeof a.id === "string" && NUM(a.raised_ms); });
    // The alert's time on the collector's clock; venue time for an alert from an older build without received_ms.
    const markOf = function (a) { return NUM(a.received_ms) ? a.received_ms : a.raised_ms; };
    const ageOf = function (a) { return asOf - markOf(a); };
    const byNewest = function (a, b) { return (markOf(b) - markOf(a)) || (b.raised_ms - a.raised_ms); };
    const seen = {};
    if (!prev || !prev.primed) {
      valid.forEach(function (a) { seen[a.id] = markOf(a); });
      return { state: { primed: true, seen: seen, recent: [], dismissed: {}, flash_until_ms: null }, fresh: [], sound: null, banner: [], flash_until_ms: null };
    }
    const prevSeen = prev.seen || {};
    const unseen = valid.filter(function (a) { return !Object.prototype.hasOwnProperty.call(prevSeen, a.id); }).sort(byNewest);
    const fresh = unseen.filter(function (a) { return ageOf(a) <= soundMaxAgeMs; });
    const bannerNew = unseen.filter(function (a) { return ageOf(a) <= bannerMaxAgeMs; });
    // seen: the earlier marks and every alert of this snapshot, pruned by age on the snapshot's clock only when the id
    // is also absent from the snapshot; never by absence alone (a snapshot that omits a market must not make an alert
    // sound twice).
    const present = {};
    valid.forEach(function (a) { present[a.id] = true; });
    Object.keys(prevSeen).forEach(function (id) {
      const mk = prevSeen[id];
      if (present[id] || !NUM(mk) || mk >= asOf - seenMaxAgeMs) seen[id] = mk;
    });
    valid.forEach(function (a) { seen[a.id] = markOf(a); });
    const sound = fresh.length === 0 ? null : (mode === "custom" ? (o.customOk ? "custom" : "chime") : (mode === "chime" ? "chime" : null));
    // recent: the new banner entries before the kept ones, one per id, within the banner's age, at most 10.
    const recent = [];
    const have = {};
    bannerNew.concat(Array.isArray(prev.recent) ? prev.recent : []).forEach(function (a) {
      if (!a || typeof a.id !== "string" || !NUM(a.raised_ms) || have[a.id]) return;
      have[a.id] = true;
      if (ageOf(a) <= bannerMaxAgeMs && recent.length < 10) recent.push(a);
    });
    const dismissedPrev = prev.dismissed || {};
    const dismissed = {};
    recent.forEach(function (a) { if (dismissedPrev[a.id] === true) dismissed[a.id] = true; });
    const banner = recent.filter(function (a) { return dismissed[a.id] !== true; }).slice(0, bannerMax);
    const kept = NUM(prev.flash_until_ms) && prev.flash_until_ms > nowMs ? prev.flash_until_ms : null;
    const flashUntil = fresh.length > 0 && !o.reducedMotion ? nowMs + flashMs : kept;
    return { state: { primed: true, seen: seen, recent: recent, dismissed: dismissed, flash_until_ms: flashUntil },
      fresh: fresh, sound: sound, banner: banner, flash_until_ms: flashUntil };
  }
  function moveAlertDismiss(state, ids) {
    const s = state || { primed: false, seen: {}, recent: [], dismissed: {}, flash_until_ms: null };
    const dismissed = Object.assign({}, s.dismissed || {});
    (Array.isArray(ids) ? ids : []).forEach(function (id) { if (typeof id === "string") dismissed[id] = true; });
    return { primed: s.primed === true, seen: Object.assign({}, s.seen || {}), recent: Array.isArray(s.recent) ? s.recent.slice() : [],
      dismissed: dismissed, flash_until_ms: typeof s.flash_until_ms === "number" && isFinite(s.flash_until_ms) ? s.flash_until_ms : null };
  }
  // </pure:moveAlertPlayback>

  // A card's open/closed choice, kept in this browser's local storage under `key` (guarded: a blocked storage
  // leaves the default and the toggle still works for the page's life).
  function useFold(key, defaultOpen) {
    const [open, setOpen] = useState(function () {
      let stored = null;
      try { stored = window.localStorage.getItem(key); } catch (e) { /* storage blocked */ }
      return foldOpen(stored, defaultOpen);
    });
    const toggle = useCallback(function () {
      setOpen(function (o) {
        try { window.localStorage.setItem(key, o ? "closed" : "open"); } catch (e) { /* storage blocked */ }
        return !o;
      });
    }, [key]);
    return [open, toggle];
  }

  // The market this tab shows, kept in the tab's session storage for this profile (release 1.0.1): a reload comes
  // back on the same market and reports it from its first poll, so the relay's full view stays where it was (a
  // reloaded page used to come back on the default market, read "another dashboard tab" holds the view, its own
  // old record, and wait a minute for the full view). A duplicated tab copies it and starts on the same market,
  // which is harmless. Guarded: a blocked storage leaves the first poll without a market, and the plugin answers it
  // with the market the relay sends in full. Nothing but the market is kept here (the tab id never is, see below).
  const HD_MARKET_KEY = "hyperliquid-desk.market:" + HD_PROFILE;
  function keptMarket() {
    try { return window.sessionStorage.getItem(HD_MARKET_KEY) || null; } catch (e) { return null; }
  }
  function keepMarket(name) {
    try { if (name) window.sessionStorage.setItem(HD_MARKET_KEY, name); } catch (e) { /* storage blocked */ }
  }

  // The alert sound choice, kept in this browser's local storage: off (the default), the built-in throwback two-note
  // uh-oh clip, or the file named in alert_sound_file. Guarded like the fold states.
  const HD_SOUND_KEY = "hyperliquid-desk.sound";
  const SOUND_MODES = ["off", "chime", "custom"];
  function keptSound() {
    try { const v = window.localStorage.getItem(HD_SOUND_KEY); return SOUND_MODES.indexOf(v) >= 0 ? v : "off"; } catch (e) { return "off"; }
  }
  function keepSound(mode) {
    try { window.localStorage.setItem(HD_SOUND_KEY, mode); } catch (e) { /* storage blocked */ }
  }

  // One id per page load, kept in memory only. Never in session storage: a browser copies that to a duplicated tab
  // (and to a window opened without noopener), so two tabs would share one id and one record in the plugin, and the
  // relay's full view would alternate between them. The visible poll carries the id, so the plugin keeps the market
  // each tab shows and gives the relay's one full market to the tab last clicked instead of the tab that polled last
  // (release 1.0.1; hl_desk/node/demand.py). A reload is a new id: the page's old record, with the same market (kept
  // above), expires a minute after its last poll, and meanwhile the full market stays where it is while any record
  // shows it. A duplicated tab is a tab of its own.
  let tabIdCache = null;
  function tabId() {
    if (tabIdCache) return tabIdCache;
    let id = null;
    try { if (window.crypto && typeof window.crypto.randomUUID === "function") id = window.crypto.randomUUID(); } catch (e) { id = null; }
    if (!id) id = "t" + Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
    tabIdCache = id;
    return id;
  }

  function AppInner() {
    const [market, setMarket] = useState(keptMarket);   // the market kept in this tab's session storage, else none yet
    // Two pages since Nov 10 (Kevin: one long page floods the reader): Desk, the public reading of the market, and
    // Node, the engine's order-level products. The choice lives in the URL hash (#node) so a link keeps it.
    // The host may rewrite the URL while it routes, so the choice is also kept in this browser's local storage.
    const [view, setView] = useState(function () {
      try { if (window.location.hash === "#node") return "node"; } catch (e) { /* no location */ }
      try { return window.localStorage.getItem("hyperliquid-desk.view") === "node" ? "node" : "desk"; } catch (e) { return "desk"; }
    });
    const chooseView = useCallback(function (v) {
      setView(v);
      try { window.localStorage.setItem("hyperliquid-desk.view", v); } catch (e) { /* storage blocked */ }
      try { window.history.replaceState(null, "", v === "node" ? "#node" : window.location.pathname + window.location.search); } catch (e) { /* no history */ }
    }, []);
    // "What the node sees" folds to its one-line verdict so the chart below stays in view (Kevin, Nov 10); folded
    // unless this browser opened it. Who is aggressive, Flow notes and Alerts fold the same way (Kevin, Nov 11) and
    // start open, as does the liquidity heatmap on the Node page. Each choice is kept in this browser's local storage.
    const [briefOpen, toggleBrief] = useFold("hyperliquid-desk.brief", false);
    const [flowOpen, toggleFlow] = useFold("hyperliquid-desk.fold.flow", true);
    const [notesOpen, toggleNotes] = useFold("hyperliquid-desk.fold.notes", true);
    const [alertsOpen, toggleAlerts] = useFold("hyperliquid-desk.fold.alerts", true);
    const [heatOpen, toggleHeat] = useFold("hyperliquid-desk.heatmap", true);
    const [resp, setResp] = useState(null);
    const [noSnap, setNoSnap] = useState(null);
    const [gap, setGap] = useState(null);      // the route's "no current snapshot" answer while a snapshot stays on screen
    const [pollErr, setPollErr] = useState(null);
    const [lastOkAt, setLastOkAt] = useState(null);
    const [hidden, setHidden] = useState(typeof document !== "undefined" && document.hidden);
    const hiddenAtRef = useRef(0);   // when this tab was last hidden (ms; 0 never): read by the aging note's reading of why
    const shownAtRef = useRef(0);    // when this tab last came back on screen (ms; 0 never)
    const [sinceShown, setSinceShown] = useState(0);   // ms since then, re-judged with the snapshot on screen
    const [action, setAction] = useState(null);
    const [busy, setBusy] = useState(null);
    const [walletWin, setWalletWin] = useState("5m");
    const [drill, setDrill] = useState(null);
    const [replayBusy, setReplayBusy] = useState(null);
    const [replayAct, setReplayAct] = useState(null);
    const marketRef = useRef(market);
    const chosen = useRef(false);   // the user chose a market on this tab (or brought it back on screen) and no poll has told the plugin yet (changed=1)
    const inflight = useRef(false);
    const alive = useRef(false);
    const newest = useRef({});
    const shown = useRef(null);   // {data, requestedPerf}: the snapshot on screen and when the tab asked for it
    const [aged, setAged] = useState(null);   // why the snapshot on screen is no longer current (shown in place)
    // Move alert playback (the sound, the banner, the title flash): the choice of sound, the banner's alerts, the
    // clip's state, whether the page has had its click; the decision state (moveAlertPlayback) and the audio
    // objects live in refs, so the gesture listener keyed on [] never reads a stale closure.
    const [soundMode, setSoundMode] = useState(keptSound);
    const [moves, setMoves] = useState([]);
    const [clipState, setClipState] = useState("none");
    const [builtinState, setBuiltinState] = useState("none");
    const [unlocked, setUnlocked] = useState(false);
    const [soundLocked, setSoundLocked] = useState(false);
    const soundRef = useRef(keptSound());   // kept equal to soundMode
    const playback = useRef(null);   // moveAlertPlayback's state
    const audio = useRef({ ctx: null, clip: null, url: null, loading: false, builtinClip: null, builtinUrl: null, builtinLoading: false });
    const flashUntil = useRef(0);
    const bannerIds = useRef("");
    const customOkRef = useRef(false);   // whether the snapshot says the alert_sound_file would be served; no request for the clip otherwise
    const builtinOkRef = useRef(false);  // the same for the bundled clip (alert_sound.builtin.available)

    const poll = useCallback(function (force) {
      if (!alive.current || document.hidden) return;
      if (inflight.current && !force) return;
      inflight.current = true;
      const asked = marketRef.current;
      const claimed = chosen.current;
      // node=visible: this poll comes from a visible tab, so node data from a relay keeps flowing for its open market
      // (it stops 60 s after the last such poll: handoff 1d step 7). The tab never polls while hidden. tab= names this
      // tab and changed=1 says the user chose the market here, or brought this tab back on screen, since the last poll
      // that said so: that is what gives this tab the relay's one full market when another tab shows a different
      // market (hl_desk/node/demand.py). The first poll after a load carries the market kept for this tab.
      const url = API + "/snapshot?node=visible" + "&tab=" + encodeURIComponent(tabId()) +
        (asked ? "&market=" + encodeURIComponent(asked) : "") + (claimed ? "&changed=1" : "");
      const requestedPerf = performance.now();
      SDK.fetchJSON(url).then(function (data) {
        if (!alive.current) return;
        if (marketRef.current !== null && asked !== marketRef.current) return; // answer for an earlier selection
        if (data && data.ok === true) {
          if (claimed) chosen.current = false;   // the plugin has the choice; a failed poll keeps it for the next one
          const name = data.market ? data.market.market : "";
          const prev = newest.current[name];
          if (isNum(prev) && isNum(data.built_at_ms) && data.built_at_ms < prev) return; // an older answer arriving late
          newest.current[name] = data.built_at_ms;
          // An answer that arrives already aged (a slow delivery) is shown aged to now (ageShown): whatever has
          // lapsed is withheld in place with its reason, and the delay bar says why the snapshot isn't current. The
          // page is never blanked for a delay (Kevin, Nov 8; Codex h1 review 1, B2).
          const v = snapshotValidity(data, requestedPerf, performance.now(), LATEST_MAX_S);
          setAged(v.ok ? null : v.reason);
          const view = ageShown(data, shownAge(data, requestedPerf));
          shown.current = { data: data, requestedPerf: requestedPerf };
          setResp(view);
          setNoSnap(null);
          setGap(null);
          setPollErr(null);
          setLastOkAt(Date.now());
          if (name && marketRef.current !== name) {
            // The first poll before a choice (answered with the market the relay sends in full, else the first by
            // name), or a kept market the deck no longer follows: this tab shows what the plugin answered.
            marketRef.current = name;
            setMarket(name);
            keepMarket(name);
          }
        } else if (shown.current) {
          // No current snapshot while one is on screen (Kevin, Nov 10): the screen freezes and keeps what it has;
          // nothing is blanked, moved or re-labelled. The collector's live state still reaches the header through
          // the answer's runtime, and the gap is said in the status row only once the snapshot on screen has passed
          // the allowance (snapshotValidity), with its values re-judged then as for any lag.
          setGap(data || { error: "empty answer from the snapshot route" });
          setPollErr(null);
        } else {
          // Nothing shown yet (collector stopped, not publishing, or not running): the empty view with the reason.
          shown.current = null;
          setAged(null);
          setResp(null);
          setNoSnap(data || { error: "empty answer from the snapshot route" });
          setPollErr(null);
        }
      }).catch(function (e) {
        if (alive.current) setPollErr({ message: errText(e), at: Date.now() });
      }).then(function () {
        inflight.current = false;
      });
    }, []);

    // The snapshot on screen keeps aging: once it is too old, or a status it shows as fresh would no longer be
    // fresh (snapshotValidity), the delay bar says so, in place, about once a second. The page is never blanked
    // for a delay (Kevin, Nov 8); the next snapshot replaces this one in place.
    useEffect(function () {
      const id = setInterval(function () {
        const s = shown.current;
        if (s === null) return;
        const v = snapshotValidity(s.data, s.requestedPerf, performance.now(), LATEST_MAX_S);
        setAged(v.ok ? null : v.reason);
        setSinceShown(shownAtRef.current ? Date.now() - shownAtRef.current : 0);
        // Re-age what is on screen: statuses and their ages as of now, in place (the layout doesn't move).
        setResp(ageShown(s.data, shownAge(s.data, s.requestedPerf)));
      }, 1000);
      return function () { clearInterval(id); };
    }, []);

    useEffect(function () {
      alive.current = true;
      poll(true);
      const id = setInterval(poll, POLL_MS);
      function onVis() {
        setHidden(document.hidden);
        if (document.hidden) { hiddenAtRef.current = Date.now(); return; }
        // Back on screen after a while: a user action, like a click. The next poll says changed=1 once, so this tab
        // takes the relay's one full market and the switch follows within a few seconds, not up to 15 s (a tab
        // back 60 to 75 s after it was hidden, with node_alerts keeping the executions, used to wait the long
        // spacing). A quick alt-tab (under 30 s away) claims nothing, so two tabs on different markets in one
        // window don't move the full view back and forth with every return.
        if (hiddenAtRef.current && Date.now() - hiddenAtRef.current > 30000) chosen.current = true;
        shownAtRef.current = Date.now();
        setSinceShown(0);
        poll(true);
      }
      document.addEventListener("visibilitychange", onVis);
      return function () {
        alive.current = false;
        clearInterval(id);
        document.removeEventListener("visibilitychange", onVis);
      };
    }, [poll]);

    // ---- Move alert playback: the browser side of moveAlertPlayback's decision. The audio context and the clip elements
    // are created only inside a user gesture (ensureAudio, primeClip); each clip's bytes come once from the plugin's own
    // alert-sound route, by fetchClip through the SDK's authenticated GET: the bundled clip with builtin=1 in loadBuiltin,
    // the file named in alert_sound_file in loadClip. A play runs playAlertSound's fallback order (the custom clip, the
    // bundled clip, the synthesized chime) in playSound. The guards live in the audio ref (ctx, clip, url, loading and
    // builtinClip, builtinUrl, builtinLoading), so a click in the bell's menu that runs pickSound or previewSound and then
    // bubbles to the document's unlock does everything once. These read refs and call stable setters only.
    function ensureAudio() {
      const a = audio.current;
      if (!a.ctx) {
        try { const AC = window.AudioContext || window.webkitAudioContext; if (AC) a.ctx = new AC(); } catch (e) { a.ctx = null; }
      }
      if (a.ctx) {
        try { if (a.ctx.state !== "running") { const p = a.ctx.resume(); if (p && p.catch) p.catch(noop); } } catch (e) { /* no resume */ }
        setUnlocked(true);
        setSoundLocked(false);
      }
    }
    // WebKit unlocks media elements one by one on a user gesture: this muted play records the click for each element
    // (the bundled clip's and the custom file's); their src comes later.
    function primeElement() {
      try {
        const el = new Audio();
        el.preload = "auto";
        el.muted = true;
        const p = el.play();
        if (p && p.catch) p.catch(noop);
        el.pause();
        el.muted = false;
        return el;
      } catch (e) { return null; }
    }
    function primeClip() {
      const a = audio.current;
      if (!a.builtinClip) a.builtinClip = primeElement();
      if (!a.clip) a.clip = primeElement();
    }
    // The one request of the alert-sound route: the bundled clip with builtin=1, else the file named in alert_sound_file.
    // Resolves to the clip's Blob; rejects on any refusal.
    function fetchClip(builtin) {
      if (!SDK || typeof SDK.authedFetch !== "function") return Promise.reject(new Error("no authenticated fetch"));
      return SDK.authedFetch(API + "/alert-sound" + (builtin ? "?builtin=1" : "")).then(function (res) {
        if (res && typeof res.blob === "function") {
          if (!res.ok) throw new Error(String(res.status));
          return res.blob();
        }
        if (res instanceof Blob) return res;
        throw new Error("not a binary response");
      });
    }
    // Loads one clip into the audio record: the bundled clip (builtinClip, builtinUrl, builtinLoading; builtinState) or
    // the custom file (clip, url, loading; clipState). One request at a time per clip and none while it is loaded; a
    // failure leaves the slot empty, so the next gesture or alert asks again.
    function loadInto(builtin) {
      const a = audio.current;
      const el = builtin ? "builtinClip" : "clip", url = builtin ? "builtinUrl" : "url", busy = builtin ? "builtinLoading" : "loading";
      const setState = builtin ? setBuiltinState : setClipState;
      if (a[busy] || a[url]) return;
      a[busy] = true;
      setState("loading");
      fetchClip(builtin).then(function (blob) {
        a[busy] = false;
        if (!alive.current) return;
        if (a[url]) { try { URL.revokeObjectURL(a[url]); } catch (e) { /* already gone */ } }
        a[url] = URL.createObjectURL(blob);
        if (!a[el]) { try { a[el] = new Audio(); } catch (e) { a[el] = null; } }
        if (a[el]) { a[el].src = a[url]; try { a[el].load(); } catch (e) { /* no load */ } }
        setState("ready");
      }).catch(function () {
        a[busy] = false;
        if (alive.current) setState("failed");
      });
    }
    function loadBuiltin() {
      if (!builtinOkRef.current) return;   // the snapshot says the bundled clip isn't served (missing or altered): no request; the synthesized chime plays instead
      loadInto(true);
    }
    function loadClip() {
      if (!customOkRef.current) return;   // the snapshot says the file isn't served: no request (and no 404 in the console); the built-in clip plays instead
      loadInto(false);
    }
    // True when a sound was started or scheduled; false when the page has had no gesture yet (no audio context), as
    // playAlertSound decides. A clip not loaded yet is asked for here as well, for the next alert.
    function playSound(kind) {
      const a = audio.current;
      try { if (a.ctx && a.ctx.state !== "running") { const p = a.ctx.resume(); if (p && p.catch) p.catch(noop); } } catch (e) { /* no resume */ }
      if (kind === "custom" && !a.url) loadClip();
      if (!a.builtinUrl) loadBuiltin();
      return playAlertSound(a, kind, playChime);
    }
    // The gesture's work and one play of a sound, inside a click: the bell menu's play buttons preview a sound without
    // changing the choice; a pick of a sound ends with the same preview.
    function previewSound(mode) {
      ensureAudio();
      primeClip(); loadBuiltin();
      if (mode === "custom") loadClip();
      playSound(mode);   // the preview, inside the click
    }
    function pickSound(mode) {
      setSoundMode(mode);
      soundRef.current = mode;
      keepSound(mode);
      if (mode === "off") setSoundLocked(false);   // nothing waits for a click any more
      if (mode !== "off") previewSound(mode);
    }
    function dismissMoves() {
      // every alert the state keeps, not only the three on screen: the banner would otherwise refill from the kept ones
      const s = playback.current;
      playback.current = moveAlertDismiss(s, ((s && s.recent) || []).map(function (a) { return a.id; }));
      bannerIds.current = "";
      setMoves([]);
    }

    // The news clock is the snapshot's own built_at_ms (the collector's clock), never the browser's: see moveAlertPlayback.
    // Runs on every resp (the tick effect replaces it once a second): idempotent on the same alerts, and setMoves only
    // when the banner's ids changed, so an unchanged banner re-renders nothing.
    useEffect(function () {
      if (!resp || !resp.deck) return;
      const alerts = [];
      (resp.markets || []).forEach(function (n) {
        ((resp.deck[n] && resp.deck[n].events) || []).forEach(function (e) { if (e && e.type === "move") alerts.push(e); });
      });
      const customOk = !!(resp.alert_sound && resp.alert_sound.valid);
      customOkRef.current = customOk;
      const builtinOk = !!(resp.alert_sound && resp.alert_sound.builtin && resp.alert_sound.builtin.available);
      builtinOkRef.current = builtinOk;
      // the page had its click before a snapshot said a clip is served: ask now
      if (customOk && soundRef.current === "custom" && audio.current.ctx && !audio.current.url) loadClip();
      if (builtinOk && soundRef.current !== "off" && audio.current.ctx && !audio.current.builtinUrl) loadBuiltin();
      const reduced = (function () {
        try { return !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches); } catch (e) { return false; }
      })();
      const r = moveAlertPlayback(playback.current, alerts, Date.now(), { mode: soundRef.current, customOk: customOk, asOfMs: resp.built_at_ms, reducedMotion: reduced });
      playback.current = r.state;
      if (r.sound) setSoundLocked(!playSound(r.sound));
      const ids = r.banner.map(function (a) { return a.id; }).join("|");
      if (ids !== bannerIds.current) { bannerIds.current = ids; setMoves(r.banner); }
      flashUntil.current = r.flash_until_ms || 0;
    }, [resp]);

    // The title prefix "(!) " while a new alert flashes and this window lacks focus, reconciled once a second against
    // whatever title the host has set (added when wanted and missing, stripped when the flash ends, the window gains
    // focus or comes back on screen, or this tab unmounts); no saved string. A window that already has focus is never
    // prefixed: the prefix is for the window the user isn't looking at.
    useEffect(function () {
      function fixTitle(want) {
        try {
          const t = document.title || "";
          const has = t.indexOf("(!) ") === 0;
          if (want && !has) document.title = "(!) " + t;
          else if (!want && has) document.title = t.slice(4);
        } catch (e) { /* no document */ }
      }
      function focused() { try { return !!(document.hasFocus && document.hasFocus()); } catch (e) { return false; } }
      function seen() { flashUntil.current = 0; fixTitle(false); }
      function visible() { try { if (!document.hidden) seen(); } catch (e) { /* no document */ } }
      const id = setInterval(function () { fixTitle(Date.now() < flashUntil.current && !focused()); }, 1000);
      window.addEventListener("focus", seen);
      document.addEventListener("visibilitychange", visible);
      return function () {
        clearInterval(id);
        window.removeEventListener("focus", seen);
        document.removeEventListener("visibilitychange", visible);
        fixTitle(false);
      };
    }, []);

    // Sound needs a user gesture first: the first click or key press anywhere on the page creates the audio context
    // and the clip elements (and asks for the bundled clip, and the custom file when chosen) when a sound is chosen,
    // so a page reloaded with a stored choice unlocks on its first click. On unmount (every Desk <-> Chat page switch
    // remounts this component) the context is closed, the clips unloaded and their object URLs revoked: browsers cap
    // the live audio contexts per tab.
    useEffect(function () {
      function unlock() {
        if (soundRef.current !== "off") {
          ensureAudio();
          primeClip(); loadBuiltin();
          if (soundRef.current === "custom") loadClip();
        }
        document.removeEventListener("click", unlock);
        document.removeEventListener("keydown", unlock);
      }
      document.addEventListener("click", unlock);
      document.addEventListener("keydown", unlock);
      return function () {
        document.removeEventListener("click", unlock);
        document.removeEventListener("keydown", unlock);
        ["clip", "builtinClip"].forEach(function (k) {
          try { const el = audio.current[k]; if (el) { el.pause(); el.removeAttribute("src"); el.load(); } } catch (e) { /* no element */ }
        });
        try { if (audio.current.ctx) audio.current.ctx.close().catch(noop); } catch (e) { /* already closed */ }
        ["url", "builtinUrl"].forEach(function (k) {
          try { if (audio.current[k]) URL.revokeObjectURL(audio.current[k]); } catch (e) { /* already gone */ }
        });
        audio.current = { ctx: null, clip: null, url: null, loading: false, builtinClip: null, builtinUrl: null, builtinLoading: false };
      };
    }, []);

    // The user's choice of market on this tab. With claim, the market already shown is chosen again: the next poll
    // says changed=1 and this tab takes the relay's one full market from another tab (the header's market button and
    // the node feed card's "Open ... in full here" button; a watch row's click only selects).
    function chooseMarket(name, claim) {
      if (name === marketRef.current && !claim) return;
      marketRef.current = name;
      chosen.current = true;
      setMarket(name);
      keepMarket(name);
      poll(true);
    }

    function control(which) {
      setBusy(which);
      SDK.fetchJSON(API + "/collector/" + which, { method: "POST" }).then(function (body) {
        if (alive.current) setAction({ action: which, body: body });
      }).catch(function (e) {
        if (alive.current) setAction({ action: which, error: errText(e) });
      }).then(function () {
        if (!alive.current) return;
        setBusy(null);
        poll(true);
      });
    }

    // Node replay control, only ever on a click: POST node/replay/{cmd} with its optional arg (seek: ms since the
    // epoch; speed: a positive number). The tab never starts a replay by itself.
    function replayCommand(cmd, arg) {
      setReplayBusy(cmd);
      const url = API + "/node/replay/" + encodeURIComponent(cmd) +
        (arg !== undefined && arg !== null ? "?arg=" + encodeURIComponent(String(arg)) : "");
      SDK.fetchJSON(url, { method: "POST" }).then(function (body) {
        if (alive.current) setReplayAct({ cmd: cmd, arg: arg, body: body, at: Date.now() });
      }).catch(function (e) {
        if (alive.current) setReplayAct({ cmd: cmd, arg: arg, error: errText(e), at: Date.now() });
      }).then(function () {
        if (!alive.current) return;
        setReplayBusy(null);
        poll(true);
      });
    }

    // Fetches a wallet's trades (from the drill's snapshot) and its account state. requested_perf records when the
    // tab asked, so the account section ages from then, delivery included (liveAccountState). A failed refresh keeps
    // the earlier answer, which by then is shown as expired.
    function loadWallet(req, refresh) {
      const requestedPerf = performance.now();
      const url = API + "/wallets?market=" + encodeURIComponent(req.market) + "&window_min=" + req.window_min +
        "&address=" + encodeURIComponent(req.address) + "&snapshot_id=" + encodeURIComponent(req.snapshot_id);
      function settle(patch) {
        if (!alive.current) return;
        setDrill(function (cur) {
          return cur && cur.address === req.address && cur.snapshot_id === req.snapshot_id && cur.window_min === req.window_min
            ? Object.assign({}, cur, patch) : cur;
        });
      }
      SDK.fetchJSON(url).then(function (data) {
        if (refresh && data && data.ok === false) {
          settle({ refreshing: false, refresh_error: data.error || "the wallets route said no" });
        } else {
          settle({ loading: false, refreshing: false, refresh_error: null, data: data,
            requested_perf: requestedPerf, received_perf: performance.now() });
        }
      }).catch(function (e) {
        settle(refresh ? { refreshing: false, refresh_error: errText(e) } : { loading: false, error: errText(e) });
      });
    }

    function openWallet(address) {
      if (!resp || !resp.market) return;
      const req = {
        address: address, market: resp.market.market, window_min: parseInt(walletWin, 10),
        snapshot_id: resp.snapshot_id, loading: true
      };
      setDrill(req);
      loadWallet(req, false);
    }

    function refreshWallet() {
      if (!drill || drill.loading || drill.refreshing) return;
      setDrill(Object.assign({}, drill, { refreshing: true, refresh_error: null }));
      loadWallet(drill, true);
    }

    const m = resp ? resp.market : null;
    // The live node view of the chosen market; its replay view goes only to the REPLAY area.
    const nlive = g(m, "node", "live");
    const non = nodeOn(nlive);
    const nstat = resp ? resp.node_status : null;
    const nodeReason = (nlive && !non && nlive.reason) || NO_NODE;
    const showReplay = !!(nstat && (nstat.replay || g(nstat, "configured", "node_replay_file") || g(m, "node", "replay")));
    const pollNote = pollErr && resp && aged ? "Last poll failed at " + localClock(pollErr.at) + " (local): " + pollErr.message +
      "; showing snapshot " + resp.snapshot_id + " (received " + localClock(lastOkAt) + " local)" : null;
    // What "no new snapshot for N s" means, from state the pure blocks don't have: polling pauses while this tab is
    // hidden, so a hidden tab reads AGED_PAUSED, and so does one just back on screen (under two polls) with no snapshot
    // received since it was hidden, unless the route has already answered without a snapshot (gap) or failed (pollErr),
    // which no pause explains; otherwise the plugin is busy or this page's connection to it is interrupted (AGED_BUSY).
    const paused = !!(hidden || (hiddenAtRef.current && lastOkAt < hiddenAtRef.current && !pollErr && !gap && sinceShown < 2 * POLL_MS));
    const agedWhy = aged && aged.indexOf("no new snapshot for ") === 0 ? (paused ? AGED_PAUSED : AGED_BUSY) : null;
    return h("div", { className: "hd-root" },
      h(Banners, { resp: resp, noSnap: noSnap, gap: gap, pollErr: pollErr, lastOkAt: lastOkAt, hidden: hidden,
        moves: moves, onDismissMoves: dismissMoves, soundLocked: soundLocked && soundMode !== "off" }),
      h(Header, {
        resp: resp, noSnap: noSnap, gap: gap, selected: market, onMarket: chooseMarket, view: view, onView: chooseView,
        busy: busy, action: action, onControl: control, aged: aged, agedWhy: agedWhy, pollNote: pollNote,
        soundMode: soundMode, onSound: pickSound, onSoundPreview: previewSound, customOk: !!(resp && resp.alert_sound && resp.alert_sound.valid),
        customReason: (resp && resp.alert_sound && resp.alert_sound.reason) || "no snapshot yet", clipState: clipState, soundUnlocked: unlocked,
        builtinOk: !!(resp && resp.alert_sound && resp.alert_sound.builtin && resp.alert_sound.builtin.available),
        builtinReason: (resp && resp.alert_sound && resp.alert_sound.builtin && resp.alert_sound.builtin.reason) || "no snapshot yet", builtinState: builtinState
      }),
      // ---- Desk: the public reading of the market
      m && view === "desk" ? h(Fragment, null,
        h(Glance, { m: m, resp: resp, onOpen: openWallet }),
        non ? h(NodeBrief, { node: nlive, resp: resp, m: m, open: briefOpen, onToggle: toggleBrief, onNode: function () { chooseView("node"); } }) : null,
        // The market row: the chart on the left, the aggregated ladder beside it (Kevin, Nov 9).
        // A two-column grid (Kevin, Nov 10): the chart and the ladder share the first row and one height; Ask Hermes
        // and the Flow notes sit under the chart, the public Flow panel ("who is aggressive") under the ladder.
        h("div", { className: "hd-row hd-row-m" },
          h(PriceChart, { m: m, node: non ? nlive : null }), h(Ladder, { m: m, nodeOn: non }),
          h(HermesPanel, { resp: resp, m: m }), h(FlowPanel, { m: m, open: flowOpen, onToggle: toggleFlow }),
          h(FlowNotes, { resp: resp, m: m, open: notesOpen, onToggle: toggleNotes })),
        h(WatchStrip, { resp: resp, onMarket: chooseMarket }),
        h(DeckHero, { resp: resp }),
        h(SectionHead, { title: "Alerts", note: non ? "regime changes, bursts, liquidation and move alerts, newest first" : "regime changes, bursts and move alerts, newest first; then the public tape" }),
        h("div", { className: "hd-row hd-row-b" },
          h(DeckPanel, { resp: resp, open: alertsOpen, onToggle: toggleAlerts })),
        // The public tape only without a node feed (Kevin, Nov 10): the node tape supersedes it on the Node page.
        !non ? h("div", { className: "hd-row hd-row-c" }, h(TapePanel, { m: m, nodeOn: non })) : null,
        h(SectionHead, { title: "Wallets", note: "the public addresses behind the volume" }),
        h("div", { className: "hd-row hd-row-d" },
          h(WalletsPanel, { m: m, win: walletWin, onWin: setWalletWin, onOpen: openWallet }))) : null,
      // ---- Node: the engine's order-level products
      m && view === "node" ? h(Fragment, null,
        non ? h(NodeStrip, { ns: nstat, v: nlive, market: m.market, delay: nlive && nlive.delay, aged: aged, agedWhy: agedWhy, pollNote: pollNote,
          onClaim: function (name) { chooseMarket(name, true); } })
          : h(NodeOffBanner, { ns: nstat, reason: nodeReason }),
        // Order (Kevin, Nov 10, one map instead of three tables): order flow, liquidity and stops, the book, the tape, the heatmap.
        h(SectionHead, { title: "Order flow", note: non ? "taker flow from the node's fills, by what each fill did to the taker's position" : "needs node mode" }),
        non ? h("div", { className: "hd-row hd-row-c" }, h(OrderFlowMapPanel, { v: nlive })) : null,
        h(SectionHead, { title: "Liquidity and stops", note: non ? "resting depth and waiting triggers per band, the sharpest thinning, the largest resting orders" : "needs node mode" }),
        non ? h("div", { className: "hd-row hd-row-n3" }, h(StopMapPanel, { v: nlive, market: m.market })) : null,
        non ? h("div", { className: "hd-row hd-row-n2" }, h(WallsPanel, { v: nlive })) : null,
        h(SectionHead, { title: "Book", note: non ? "the node's order-level book, ten levels a side" : "needs node mode" }),
        non ? h("div", { className: "hd-row hd-row-n" }, h(NodeLadderPanel, { v: nlive })) : null,
        h(SectionHead, { title: "Tape", note: non ? "the node's fills with flags, newest first" : "needs node mode" }),
        non ? h("div", { className: "hd-row hd-row-c" }, h(NodeTapePanel, { v: nlive })) : null,
        non ? h("div", { className: "hd-row hd-row-n" }, h(HeatmapPanel, { v: nlive, open: heatOpen, onToggle: toggleHeat })) : null,
        showReplay ? h(Fragment, null,
          h(SectionHead, { title: "Replay", note: "a recording played on its own clock, never current" }),
          h(ReplayArea, {
            ns: nstat, v: g(m, "node", "replay"), market: m.market,
            busy: replayBusy, act: replayAct, onCmd: replayCommand
          })) : null) : null,
      m ? null
        : h("div", { className: "hd-card hd-empty-state" },
          resp ? "The snapshot has no market to show." :
            (noSnap ? h(Fragment, null, h("b", null, "No snapshot yet. "), "Start the data feed with the Start button above, or /hl start in chat.")
              : (pollErr ? "Couldn't reach the plugin's snapshot route: " + pollErr.message : "Loading the first snapshot" + ELLIPSIS))),
      resp && resp.ok === true ? h(ProvRows, { resp: resp, aged: aged, agedWhy: agedWhy, pollNote: pollNote }) : null,
      h(Footer, { nodeOn: non }),
      drill ? h(WalletDrill, { drill: drill, onRefresh: refreshWallet, onClose: function () { setDrill(null); } }) : null);
  }

  // ------------------------------------------------------------------ the Chat page's live strip (slot chat:top)
  //
  // The same snapshot, read every 2 s while the Chat page is open and aged on screen like the tab (ageShown), with an
  // ask button per market that copies the ready question; the user is already on the Chat page, so it only copies.
  // Nothing is computed here and nothing is started.
  const STRIP_POLL_MS = 2000;

  function ChatStrip() {
    const [resp, setResp] = useState(null);
    const [err, setErr] = useState(null);
    const alive = useRef(false);
    useEffect(function () {
      alive.current = true;
      function tick() {
        if (!alive.current || document.hidden) return;
        const requestedPerf = performance.now();
        SDK.fetchJSON(API + "/snapshot").then(function (data) {
          if (!alive.current) return;
          setResp(data && data.ok === true ? ageShown(data, shownAge(data, requestedPerf)) : data);
          setErr(null);
        }).catch(function (e) {
          if (alive.current) setErr(errText(e));
        });
      }
      tick();
      const id = setInterval(tick, STRIP_POLL_MS);
      return function () { alive.current = false; clearInterval(id); };
    }, []);
    const ok = !!(resp && resp.ok === true);
    const deck = ok ? (resp.deck || {}) : {};
    const names = ok ? (resp.markets || []) : [];
    return h("div", { className: "hd-strip", role: "status", "aria-label": "Hyperliquid Desk live strip" },
      h("span", { className: "hd-strip-brand" }, "Hyperliquid Desk", ok ? h(ModeBadge, { mode: resp.mode }) : null),
      !resp ? h("span", { className: "hd-strip-dim" }, err ? "snapshot route: " + err : "loading" + ELLIPSIS)
        : !ok ? h("span", { className: "hd-strip-na" }, "no snapshot: " + (resp.error || "the data feed isn't running"))
        : names.map(function (n) {
          const d = deck[n] || {};
          const card = d.card || {};
          const nums = card.numbers || {};
          const conf = card.confirmed_regime;
          const live = card.live_classification;
          const nf = valueOf(nums.net_flow_usd);
          return h("span", { key: n, className: "hd-strip-mkt" }, h("b", null, n),
            h(V, { m: nums.price, fmt: px, compact: true, title: "last trade in the card's 90 s window" }),
            live ? h(RegimeBadge, { regime: conf ? conf.state : live.state, unconfirmed: !conf,
              title: conf ? "confirmed regime" : "not confirmed yet: this tick's classification" })
              : h("span", { className: "hd-strip-na", title: reasonOf(card.regime) }, "regime unavailable"),
            h("span", { className: "hd-strip-dim" }, "net"),
            h(V, { m: nums.net_flow_usd, fmt: usdSigned, compact: true, className: nf === null ? null : (nf >= 0 ? "hd-bid" : "hd-ask") }),
            h(AskButton, { small: true, open: false, label: "ask", question: askQuestion("market", n, resp.snapshot_id) }));
        }),
      ok ? h("span", { className: "hd-strip-end hd-strip-dim" }, "snapshot " + resp.snapshot_id + " \u00b7 built " + hms(resp.built_at) + " UTC") : null,
      err && resp ? h("span", { className: "hd-strip-na" }, "last poll failed: " + err) : null);
  }

  // The tab mounts behind a root error boundary: a render error shows a card with the message, never a blank page.
  function App(props) { return h(PanelBoundary, { id: "root", root: true }, h(AppInner, props)); }
  REGISTRY.register(PLUGIN, App);
  if (typeof REGISTRY.registerSlot === "function") REGISTRY.registerSlot(PLUGIN, "chat:top", ChatStrip);
})();
