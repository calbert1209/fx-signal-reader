# P11-09: Macro Snapshot Data Engine (1M / 3M / 6M)

* **Phase:** Phase 11: Asymmetric Regime Risk & Bracket Configuration
* **Execution Track:** Parallel Track A
* **Status:** `DONE`
* **Dependencies:** None
* **Parent Plan:** `docs/Macro Snapshot Mini App Plan.md`

---

## 1. Objective & Scope

Implement `fx_signal_reader/webapp/macro_chart.py` to fetch 1Y daily US 10Y (`^TNX`), US 2Y (`2YY=F`), and USD/JPY (`JPY=X`) via `yfinance` plus JGB 10Y/2Y via public MoF CSV (`jgbcm.csv`), compute momentum-adjusted `yield_bias`, and slice `1m` (30d), `3m` (90d), and `6m` (180d) windows.

## 2. Checklist
- [x] `classify_yield_bias` with 5d `CONTRACTING` momentum adjustment implemented
- [x] `fetch_mof_jgb_history` and `fetch_macro_history` implemented
- [x] `compute_macro_snapshot_for_windows` implemented for `1m`, `3m`, `6m`
