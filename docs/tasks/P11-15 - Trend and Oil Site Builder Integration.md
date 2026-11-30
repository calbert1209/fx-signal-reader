# P11-15: Trend and Oil Site Builder Integration

* **Phase:** Phase 11: Asymmetric Regime Risk & Bracket Configuration
* **Execution Track:** Downstream Track C
* **Status:** `PLANNED`
* **Dependencies:** `P11-13`, `P11-14`
* **Parent Plan:** `docs/Other Risk Indicators Mini App Plan.md`

---

## 1. Objective & Scope

Update `build_regime_pages_site()` in `fx_signal_reader/webapp/regime_chart.py` to compute and include `"trend"` and `"oil"` payloads in `regime_spans.json` and `window.__INITIAL_DATA__`.

## 2. Checklist
- [ ] `build_regime_pages_site()` populates `"trend"` and `"oil"` payloads
- [ ] Optional `trend_series` and `oil_series` parameters supported for offline unit tests
