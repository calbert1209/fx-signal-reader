# P11-05: Telegram Mini App Regime Chart Frontend

* **Phase:** Phase 11: Asymmetric Regime Risk & Bracket Configuration
* **Execution Track:** Parallel Track B
* **Status:** `DONE`
* **Dependencies:** None
* **Parent Plan:** `docs/Telegram Mini App Regime Chart Plan.md`

---

## 1. Objective & Scope

Create the mobile-first HTML5 `<canvas>` template (`fx_signal_reader/webapp/templates/regime_chart.html`) adapted from `regime_spans_5y.html` to run inside a Telegram Mini App modal overlay.

---

## 2. Deliverables & Acceptance Criteria

1. Integrate `https://telegram.org/js/telegram-web-app.js` (`WebApp.ready()`, `WebApp.expand()`, and `themeParams` light/dark styling).
2. Add `1M` / `3M` / `6M` segmented tab controls that switch windows dynamically from `regime_spans.json`.
3. Add mobile touch scrubbing (`touchstart`, `touchmove`, `touchend`) alongside desktop `mousemove`.
4. Render month/day X-axis ticks suited for 1M/3M/6M horizons and display the last-updated timestamp.

## 3. Checklist
- [x] Telegram WebApp SDK + `themeParams` integrated
- [x] `1M` / `3M` / `6M` window switcher implemented
- [x] Touch scrubbing and responsive `<canvas>` rendering verified
