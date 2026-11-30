# P11-13: Trend Filter and Crude Oil ToT Data Engine

* **Phase:** Phase 11: Asymmetric Regime Risk & Bracket Configuration
* **Execution Track:** Parallel Track A
* **Status:** `DONE`
* **Dependencies:** None
* **Parent Plan:** `docs/Other Risk Indicators Mini App Plan.md`

---

## 1. Objective & Scope

Implement `fx_signal_reader/webapp/risk_indicators_chart.py` to compute 50-day EMA (`EMA-50`) and 5-day RoC across 1Y daily `JPY=X` and `CL=F` data, classifying each day into `CLEAR`/`VETO` (Falling Knife trend filter) and `SURGING`/`PLUNGING`/`STABLE` (Oil Terms-of-Trade), and slicing into `1m`, `3m`, and `6m` windows.

## 2. Checklist
- [x] `compute_ema_series` implemented (50-day EMA)
- [x] `compute_trend_for_windows` (`1m`, `3m`, `6m`) implemented
- [x] `compute_oil_for_windows` (`1m`, `3m`, `6m`) implemented
- [x] `fetch_trend_and_oil_history` implemented with `yfinance`
