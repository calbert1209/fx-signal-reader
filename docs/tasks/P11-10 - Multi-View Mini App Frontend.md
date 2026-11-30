# P11-10: Multi-View Telegram Mini App Frontend (Risk | Macro)

* **Phase:** Phase 11: Asymmetric Regime Risk & Bracket Configuration
* **Execution Track:** Parallel Track B
* **Status:** `DONE`
* **Dependencies:** None
* **Parent Plan:** `docs/Macro Snapshot Mini App Plan.md`

---

## 1. Objective & Scope

Extend `fx_signal_reader/webapp/templates/regime_chart.html` with a `Risk | Macro` view switcher persisted in `localStorage` (default: `risk`) and a dual-line 10Y/2Y Spread + `2.0%` threshold + Yield Bias swimlane `<canvas>` renderer with touch/hover readout (`Date • Bias • 10Y • 2Y • Spot`).

## 2. Checklist
- [x] `Risk | Macro` segmented switcher with `localStorage` persistence
- [x] Macro `<canvas>` renderer (`10Y Spread`, `2Y Spread`, `2.0%` threshold, `BIAS` swimlane)
- [x] Touch & hover readout including `USD/JPY` Spot
