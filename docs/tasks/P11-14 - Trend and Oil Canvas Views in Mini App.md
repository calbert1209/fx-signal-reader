# P11-14: Trend and Oil Canvas Views in Mini App

* **Phase:** Phase 11: Asymmetric Regime Risk & Bracket Configuration
* **Execution Track:** Parallel Track B
* **Status:** `DONE`
* **Dependencies:** None
* **Parent Plan:** `docs/Other Risk Indicators Mini App Plan.md`

---

## 1. Objective & Scope

Extend `fx_signal_reader/webapp/templates/regime_chart.html` to support `Risk | Macro | Trend | Oil` tabs (persisted in `localStorage`) and add `drawTrend()` (`JPY=X` vs `EMA-50` + `157.0`/`158.5`/`160.0` MoF barriers + `CLEAR`/`VETO` swimlane) and `drawOil()` (`CL=F` vs `EMA-50` + `SURGING`/`STABLE`/`PLUNGING` swimlane).

## 2. Checklist
- [x] `Trend` and `Oil` tabs added to view switcher
- [x] `drawTrend()` and `rebuildTrendMeta()` implemented
- [x] `drawOil()` and `rebuildOilMeta()` implemented
- [x] Touch & hover readouts implemented for both new views
