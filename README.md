# Hyperliquid Desk for Hermes

Where the stops are and who is behind the flow: a live Hyperliquid desk inside Hermes, read-only, on public data plus a node's full order book.

![Stop and liquidity map](docs/screenshots/hero-stop-map.png)

- **Stop liquidity levels from a node's live book.** The public API's book gives at most 20 aggregated levels per side and none of the waiting trigger orders. The node panels show the whole book and the waiting stop and take-profit orders in 0.5% bands out to 10%, each beside the liquidity its orders would consume once they fire. These are resting orders the engine holds, not liquidation levels, and a band's size is a lower bound where its orders carry none.
- **Detailed order flow.** Every public trade with the wallets behind it; from the node, each fill by its effect on the taker's position (new long, cover, new short, exit, flip).
- **Honest freshness labels.** Every number carries its source, snapshot ID and freshness; a delayed value stays shown with its label, a stale one is withheld with the reason, never shown as zero. Nothing here trades or signs.

## Quick start

1. Install the plugin from the Hermes catalog, then enable it; enabling it installs its single dependency (`websockets`) through Hermes's package manager, with no prompt.

   ```bash
   hermes plugins install hyperliquid-desk    # asks y/N to enable it and to prepare the dependency; declined, it stays installed but off
   hermes plugins enable hyperliquid-desk     # installs its one dependency (websockets>=13.0,<16) through Hermes's package manager, with no prompt
   ```

   Run the second line when you declined, or when a Hermes update left the plugin installed but turned off.

2. Open `hermes dashboard`, pick the **Hyperliquid Desk** tab, press **Start**. The header fills in seconds from the public API, the node panels in about a minute from the hosted relay, no key needed. Can't see the tab? Scroll the dashboard's sidebar.

3. In a chat, ask "What is BTC doing? Use the hyperliquid commentary skill".

Hermes >= 0.23.0 (tested on v0.23.0, v0.23.4 and v0.23.5), Linux, macOS or WSL2; not native Windows (the collector needs fcntl locks and a Unix socket). The Hermes Desktop app never shows dashboard-tab plugins: the tab needs `hermes dashboard` in a browser (the tools and `/hl` work in Desktop).

## What you get

![The Desk page with the Stop clusters layer on](docs/screenshots/07-stop-clusters.png)

The Desk page with the Stop clusters layer on: the node's waiting stops drawn beside the candles, see what the tape does not show. Resting depth and taker flow are the other layers; the ladder, the tape and depth sit beside the chart.

![Who is aggressive: the window's takers and the large prints](docs/screenshots/08-who-is-aggressive.png)

Who is aggressive: every public trade with the wallets behind it, the window's net flow and its cumulative line, and the large prints as they land.

![The Flow Deck card with the node's fills by position effect](docs/screenshots/09-order-flow.png)

Is price moving because longs are exiting and shorts covering, or because new longs and shorts are entering? Know the difference: from the node, every fill by its effect on the taker's position, summed per side.

![Ask Hermes](docs/screenshots/06-ask-hermes.png)

Ask Hermes: the commentary skill answers bottom line first, every number with its window and source; it describes, never forecasts.

**Twelve agent tools**, read-only: `hl_market`, `hl_flow`, `hl_context`, `hl_status`, `hl_alerts`, `hl_wallets`, `hl_candles`, `hl_structure`, `hl_watch`, `node_status`, `node_book`, `node_stops`; the `hyperliquid-desk:hyperliquid-commentary` skill; `/hl` for status, start, stop and restart; and a one-line price strip at the top of the Chat page.

## How the data flows

![Where the data comes from](docs/screenshots/data-flow.png)

Two paths feed one collector on your machine. Public, for everyone: Hyperliquid's public API (prices, trades, book levels, candles). Node, on by default and switchable off: the Hyperliquid network, a non-validating node, its engine (the full book, the waiting stops, every fill) and a hosted relay that sends the feed only while a node panel is on screen or a node tool is answering. The collector builds one snapshot a second; the tab and the agent's tools read the same snapshot by its ID, so chat and screen can't disagree. The node, engine and relay are the plugin author's; without them the public path still works.

A value is fresh only when its feed is advancing and its source time is recent against the local clock within a known error bound; every result carries its provenance (LIVE, REPLAY or SYNTHETIC). Since 1.1.0 a delayed or clock-unverified value stays shown, labelled with its status; only a feed that has stopped (stale, quiet, disconnected, stopped) withholds its values, with the reason, never as zero. Late node data is shown the same way, with how far behind it is.

## Disclosures

- **Network.** Hyperliquid's public API, `api.hyperliquid.xyz` (every request: [docs/ENDPOINTS.md](docs/ENDPOINTS.md)); no telemetry, no remote code or fonts; Ask Hermes talks only to your local Hermes. By default also a third-party call to the plugin author's relay, `wss://relay.perpdepth.com/v1/feed`, only while a node panel is on screen (and 60 s after), a node tool answers, or `node_alerts` is on. It sends a handshake (the open market, the markets whose executions it wants) and view switches, nothing else; the relay sees your IP address, and you trust its operator for data integrity (what its server logs: [docs/REFERENCE.md](docs/REFERENCE.md), under the hosted relay). `node_feed: off`, or your own socket or relay, stops it; when it is down, full or switched off, the node panels say which and public mode keeps working.
- **Read-only, independent.** No order code, exchange endpoint, signing, trading or wallet key. Not affiliated with, endorsed by or connected to Hyperliquid.
- **Background worker.** One thread: a Hyperliquid websocket, the node feed, a 5 s info poll per market, a snapshot a second, bounded memory; started only by `/hl start` or the tab's Start, never by install.
- **Storage.** `<HERMES_HOME>/plugin-data/hyperliquid-desk/` (a lock file and a 0600 Unix socket, same OS user only, no network listener; when that path is too long for a socket, the socket goes in a private 0700 directory under `$XDG_RUNTIME_DIR` or the temp folder instead); snapshots stay in memory; browser local and session storage only, no cookies.
- **Credentials.** None stored; the optional `node_key` secret goes only to a relay WebSocket URL as a bearer header, never after a redirect; the hosted relay doesn't use it.
- **Shell commands, reads outside its data.** None, beyond a read-only `adjtimex` call and `/proc/version` once, for the clock bound. Besides that, the two files it reads outside its data are a recording you name in `node_replay_file`, only when you start a replay, and the sound file you name in `alert_sound_file`, only when the tab asks for it through the read-only `alert-sound` route.

## Settings

| Setting | Default | What it does |
| --- | --- | --- |
| `node_feed` | `hosted` | The hosted relay, `off`, or your own engine socket or `wss://` relay. |
| `node_alerts` | off | Keep executions flowing in the background, so node alerts run with no panel on screen. |
| `markets` | BTC, ETH, SOL, HYPE, xyz:SP500, xyz:XYZ100 | Markets to follow, each checked against the venue's metadata. |
| `move_alert_5m_pct`, `move_alert_1h_pct`, `move_alert_cooldown_s` | per market; 30 min | Move alert thresholds in percent (0 is off) and the cooldown per market, window and direction. |
| `alert_sound_file` | none | Your own sound for move alerts instead of the built-in sound, a bundled throwback two-note uh-oh clip of the plugin's own; the bell at the top right of the tab picks off, chime or your file. |
| `clock_error_bound_ms` | from the OS | The clock error bound for freshness: the kernel's on NTP-synchronized Linux, else assumed and said so (macOS 250 ms, WSL 500 ms, other unsynchronized Linux 1000 ms); set it on a Mac without network time. |

In `config.yaml` under `plugins.entries.hyperliquid-desk.settings`, read at collector start (`/hl restart`); the rest in [docs/REFERENCE.md](docs/REFERENCE.md).

## Links

- [docs/REFERENCE.md](docs/REFERENCE.md): every rule in full, the complete disclosure table, every setting and tool, development. [docs/SNAPSHOT.md](docs/SNAPSHOT.md): the snapshot contract. [docs/ENDPOINTS.md](docs/ENDPOINTS.md): every endpoint called. `schema/metrics.v1.json` (v1.6.0): every metric's formula, units, window and threshold.
- [skills/hyperliquid-commentary/SKILL.md](skills/hyperliquid-commentary/SKILL.md): how the agent answers from the tools.
- License: MIT (`LICENSE`), the bundled alert clip included; Lightweight Charts keeps its Apache-2.0 license ([THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)).
