# P11-11: Macro Snapshot Site Builder and GitHub Actions Integration

* **Phase:** Phase 11: Asymmetric Regime Risk & Bracket Configuration
* **Execution Track:** Downstream Track C
* **Status:** `PLANNED`
* **Dependencies:** `P11-09`, `P11-10`
* **Parent Plan:** `docs/Macro Snapshot Mini App Plan.md`

---

## 1. Objective & Scope

Wire `macro` data into `build_regime_pages_site()` (`fx_signal_reader/webapp/regime_chart.py`) and add `requests` to `.github/workflows/deploy-regime-chart.yml` so GitHub Actions builds and deploys both `Risk` and `Macro` views daily.

## 2. Checklist
- [ ] `build_regime_pages_site` outputs `macro` window data in `regime_spans.json` and `index.html`
- [ ] `.github/workflows/deploy-regime-chart.yml` installs `yfinance requests`
