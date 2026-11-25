# Third-party notices

The MIT license in `LICENSE` covers the plugin's own code. The bundled TradingView Lightweight Charts library keeps its own Apache License 2.0, described below and kept in `dashboard/vendor/lightweight-charts/`. The bundled alert sound clip is a third-party recording under its own terms, described at the end.

## TradingView Lightweight Charts™ 5.2.1 (bundled)

```
TradingView Lightweight Charts™
Copyright (с) 2025 TradingView, Inc. https://www.tradingview.com/
```

- License: Apache License 2.0. The full text is in `dashboard/vendor/lightweight-charts/LICENSE`, and the NOTICE is in `dashboard/vendor/lightweight-charts/NOTICE`.
- What is bundled: `dist/lightweight-charts.standalone.development.js` from the npm package `lightweight-charts@5.2.1` (https://registry.npmjs.org/lightweight-charts/-/lightweight-charts-5.2.1.tgz, integrity `sha512-IVwoK1RLFiLPubaKIjNbtjWLnpPMqiABSrTay6whmNa8L1+19292VtHJ+BWyPUuLCwF0tcQlhEWd1CLB2a1nsQ==`). It is copied verbatim, readable and unminified, with its `@license` header, at the top of `dashboard/dist/index.js`.
- The upstream package says it "incorporates several parts of tslib (https://github.com/Microsoft/tslib, (c) Microsoft Corporation) that are covered by BSD Zero Clause License."
- Attribution: the price chart keeps the library's on-chart TradingView attribution logo (`layout.attributionLogo: true`), which links to https://www.tradingview.com/. A text line under the chart repeats the attribution notice and the link, as the upstream README asks.

No other third-party code is bundled; the alert sound clip below is data, not code. The Python runtime dependency `websockets` (BSD-3-Clause) is installed by Hermes from PyPI, not vendored.

## Bundled alert sound clip

`hl_desk/assets/alert.wav` (16-bit PCM mono WAV, about 20 KB, under half a second) is the dashboard tab's built-in move-alert sound, a short throwback two-note notification clip.

- It is NOT covered by the plugin's MIT license. It is a third-party recording, included under a license the maintainer is obtaining from its rights holder; the plugin's own license grants nothing over it.
- The plugin serves it only to the dashboard tab of the user's own Hermes instance, through its read-only `alert-sound` route (`builtin=1`), after checking the file's size and sha256 against the values pinned in `hl_desk/alert_sound.py`; a file the user names in `alert_sound_file` replaces it, and a chime synthesized in the browser plays when no clip can.
- Nothing else in the plugin reads or uses it.
