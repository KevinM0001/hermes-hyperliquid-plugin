"""The README is the catalog page (the split of Dec 2, release 1.1.0): short, carrying the rule-13 sentences that must stay
on the page a reviewer reads first, its images in the tree at their sizes, and docs/REFERENCE.md holding the long form."""

from __future__ import annotations

import json
import re
import struct
from pathlib import Path

from hl_desk.config import DEFAULT_MARKETS

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
REFERENCE = (ROOT / "docs" / "REFERENCE.md").read_text(encoding="utf-8")


def _png_size(path: Path) -> tuple[int, int]:
    """Width and height from the PNG signature and its IHDR chunk (no image library needed)."""
    head = path.read_bytes()[:24]
    assert head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR", path
    return struct.unpack(">II", head[16:24])


def _relative_links(text: str) -> list[str]:
    """The targets of every Markdown link and image that is a path in the tree (web links and anchors left out)."""
    return [t for t in re.findall(r"\]\(([^)\s]+)\)", text) if not t.startswith(("http://", "https://", "#"))]


def test_the_readme_is_the_short_page():
    assert len(README.split()) < 1400
    assert sum(1 for l in README.splitlines() if l.startswith("## ")) <= 7
    assert README.isascii()
    assert README.splitlines()[0] == "# Hyperliquid Desk for Hermes"
    # the catalog's install line comes first, with the enable line, before the first screenshot of the tab
    install = README.index("hermes plugins install hyperliquid-desk")
    assert install < README.index("hermes plugins enable hyperliquid-desk") < README.index("docs/screenshots/07-stop-clusters.png")
    assert README.count("through Hermes's package manager, with no prompt") == 2
    assert "Hermes >= 0.23.0 (tested on v0.23.0, v0.23.4 and v0.23.5)" in README
    for s in ("Twelve agent tools", "`hl_market`, `hl_flow`, `hl_context`, `hl_status`, `hl_alerts`, `hl_wallets`, `hl_candles`, `hl_structure`, "
              "`hl_watch`, `node_status`, `node_book`, `node_stops`", "`hyperliquid-desk:hyperliquid-commentary`", "`/hl`"):
        assert s in README, s


def test_the_readme_keeps_the_rule_13_sentences():
    # the hosted relay: on by default, its host, what it receives and when, the trust statement, how to switch it off, what
    # happens when it is down; the relay's logging statement is in the long form, where the sentence points
    for s in ("| `node_feed` | `hosted` |",
              "By default also a third-party call to the plugin author's relay, `wss://relay.perpdepth.com/v1/feed`, only while a node panel is on screen "
              "(and 60 s after), a node tool answers, or `node_alerts` is on.",
              "It sends a handshake (the open market, the markets whose executions it wants) and view switches, nothing else; the relay sees your IP "
              "address, and you trust its operator for data integrity (what its server logs: [docs/REFERENCE.md](docs/REFERENCE.md), under the hosted relay).",
              "`node_feed: off`, or your own socket or relay, stops it; when it is down, full or switched off, the node panels say which and public mode "
              "keeps working.",
              "The node, engine and relay are the plugin author's; without them the public path still works.",
              # the public endpoints, no telemetry, Ask Hermes local only
              "Hyperliquid's public API, `api.hyperliquid.xyz` (every request: [docs/ENDPOINTS.md](docs/ENDPOINTS.md)); no telemetry, no remote code or "
              "fonts; Ask Hermes talks only to your local Hermes.",
              # read-only, no keys; independent
              "No order code, exchange endpoint, signing, trading or wallet key. Not affiliated with, endorsed by or connected to Hyperliquid.",
              "Nothing here trades or signs.",
              "None stored; the optional `node_key` secret goes only to a relay WebSocket URL as a bearer header, never after a redirect; the hosted relay "
              "doesn't use it.",
              # the worker and the storage
              "started only by `/hl start` or the tab's Start, never by install.",
              "`<HERMES_HOME>/plugin-data/hyperliquid-desk/` (a lock file and a 0600 Unix socket, same OS user only, no network listener",
              "snapshots stay in memory; browser local and session storage only, no cookies.",
              # the reads outside the plugin's data: the clock bound's two reads, the replay file, the sound file; no shell command
              "**Shell commands, reads outside its data.** None, beyond a read-only `adjtimex` call and `/proc/version` once, for the clock bound. "
              "Besides that, the two files it reads outside its data are a recording you name in `node_replay_file`, only when you start a replay, and "
              "the sound file you name in `alert_sound_file`, only when the tab asks for it through the read-only `alert-sound` route."):
        assert s in README, s
    assert "**What the server logs** (the relay's own statement)" in REFERENCE
    # the honesty rule, in the words of 1.1.0: a delayed value is shown with its label, a stopped feed withholds with the reason, never zero
    assert "a delayed value stays shown with its label, a stale one is withheld with the reason, never shown as zero" in README
    assert "Since 1.1.0 a delayed or clock-unverified value stays shown, labelled with its status" in README


def test_the_readme_images_are_in_the_tree_at_their_sizes():
    shots = ROOT / "docs" / "screenshots"
    for name, size in (("hero-stop-map.png", (1480, 932)), ("data-flow.png", (2240, 1560)), ("card.png", (2400, 1200)),
                       ("07-stop-clusters.png", (2044, 1058)), ("08-who-is-aggressive.png", (860, 1154)), ("09-order-flow.png", (1370, 375)),
                       ("06-ask-hermes.png", (1378, 880))):
        assert _png_size(shots / name) == size, name
    images = re.findall(r"^!\[[^\]]*\]\(([^)\s]+)\)$", README, flags=re.M)
    assert images[:1] == ["docs/screenshots/hero-stop-map.png"] and "docs/screenshots/data-flow.png" in images
    assert len(images) == 6
    for rel in images:
        assert (ROOT / rel).is_file() and rel.startswith("docs/screenshots/") and rel.endswith(".png"), rel
    # the catalog entry's card and gallery files are in the tree too
    for line in (ROOT / "catalog" / "hyperliquid-desk.yaml").read_text(encoding="utf-8").splitlines():
        m = re.search(r"/<SHA>/(docs/screenshots/[\w.-]+\.png)", line)
        if m:
            assert (ROOT / m.group(1)).is_file(), m.group(1)


def test_every_relative_link_resolves_and_the_long_form_holds_the_moved_sections():
    for rel, text in (("README.md", README), ("docs/REFERENCE.md", REFERENCE)):
        base = (ROOT / rel).parent
        for target in _relative_links(text):
            assert (base / target).is_file(), (rel, target)
    assert "](docs/REFERENCE.md)" in README and "](../README.md)" in REFERENCE and "](docs/" not in REFERENCE
    assert REFERENCE.splitlines()[0] == "# Hyperliquid Desk: reference"
    for h in ("## The tools", "## Markets and requirements", "## First run in detail", "## Install from a clone, platforms and the clock bound",
              "## How the numbers are kept honest", "## What is sampled, unverified or unavailable", "## Node mode", "### The hosted relay (the default)",
              "## Disclosures in full", "## Settings", "### Burst thresholds in node mode", "## Development"):
        assert ("\n" + h + "\n") in REFERENCE, h
    # the thirteen-row disclosure table (header and rule included), the clone install block, the twelve tool definitions
    assert sum(1 for l in REFERENCE.splitlines() if l.startswith("| ")) == 15
    assert "git clone https://github.com/KevinM0001/hermes-hyperliquid-plugin ~/.hermes/plugins/hyperliquid-desk" in REFERENCE
    assert "- **Twelve agent tools**: nine for the market, `hl_market`" in REFERENCE
    assert "Markets: `BTC`, `ETH`, `SOL`, `HYPE`, `xyz:SP500`, `xyz:XYZ100`" in REFERENCE


def test_the_manifest_default_markets_are_the_codes():
    lines = (ROOT / "plugin.yaml").read_text(encoding="utf-8").splitlines()
    i = lines.index("  markets:")
    block = dict(l.strip().partition(": ")[::2] for l in lines[i + 1:i + 5])
    assert block["type"] == "list"
    assert json.loads(block["default"]) == DEFAULT_MARKETS == ["BTC", "ETH", "SOL", "HYPE", "xyz:SP500", "xyz:XYZ100"]
    assert "| `markets` | BTC, ETH, SOL, HYPE, xyz:SP500, xyz:XYZ100 |" in README
    assert "The default markets are BTC, ETH, SOL, HYPE, xyz:SP500 and xyz:XYZ100" in REFERENCE
