# P11-04: Static Regime Data Engine and Page Builder

* **Phase:** Phase 11: Asymmetric Regime Risk & Bracket Configuration
* **Execution Track:** Parallel Track A
* **Status:** `DONE`
* **Dependencies:** None
* **Parent Plan:** `docs/Telegram Mini App Regime Chart Plan.md`

---

## 1. Objective & Scope

Build the Python module (`fx_signal_reader/webapp/regime_chart.py`) that fetches daily `^VIX` history, classifies trading days into `RISK_ON` (`<18`), `TRANSITIONAL` (`18–25`), and `RISK_OFF` (`>=25`), computes `1m` (30d), `3m` (90d), and `6m` (180d) regime spans, and renders a static GitHub Pages output directory (`index.html` + `regime_spans.json`).

---

## 2. Deliverables & Acceptance Criteria

1. Create `fx_signal_reader/webapp/__init__.py`.
2. Create `fx_signal_reader/webapp/regime_chart.py` with:
   - `compute_regime_spans_for_windows(vix_series)`
   - `fetch_vix_history(period="1y")`
   - `build_regime_pages_site(output_dir)`
   - CLI entrypoint `python -m fx_signal_reader.webapp.regime_chart --out _site`

## 3. Checklist
- [x] `compute_regime_spans_for_windows` implemented for `1m`, `3m`, `6m`
- [x] `fetch_vix_history` implemented with `yfinance`
- [x] `build_regime_pages_site` generates `index.html` and `regime_spans.json`
