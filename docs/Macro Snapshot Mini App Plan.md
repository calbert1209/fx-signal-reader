# 1M / 3M / 6M Macro Snapshot Chart in Telegram Mini App

## Goal Description
Extend the Telegram Mini App modal (`fx_signal_reader/webapp/` deployed to GitHub Pages) to include an interactive **Macro Snapshot** view alongside **Risk Regimes**, allowing toggling between **Risk** and **Macro** and across **1M**, **3M**, and **6M** windows—updated daily by GitHub Actions with zero extra infrastructure or API keys.

### Locked-In Design Decisions
* **Default View:** Remember the last selected tab (`Risk` or `Macro`) in `localStorage` (defaulting to `Risk`).
* **Chart Series:** Plot **10Y Spread & 2Y Spread** on `<canvas>` and show **USD/JPY Spot** in the touch/hover readout.
* **Bias Swimlane:** Use **momentum-adjusted bias** matching `macro_analyst_node` (`> 2.0%` → `BULLISH_USD`, downgraded to `NEUTRAL` when 5-day spread momentum is `CONTRACTING`).

---

## Task Breakdown & Parallel Execution Plan

```mermaid
flowchart LR
    A["Track A (P11-09): Macro Data Engine"] --> C["Track C (P11-11): Site Builder & Actions"]
    B["Track B (P11-10): Multi-View Canvas UI"] --> C
    A --> D["Track D (P11-12): Test Suite & Verification"]
    B --> D
    C --> D
```

| Task ID | Execution Track | Scope | Files | Depends On |
| :--- | :--- | :--- | :--- | :--- |
| **P11-09** | **Parallel Track A** | Macro Snapshot 1M/3M/6M data engine (`spread_10y`, `spread_2y`, `yield_bias`, `spot`) | `fx_signal_reader/webapp/macro_chart.py` | — |
| **P11-10** | **Parallel Track B** | Add `Risk \| Macro` view switcher + Macro `<canvas>` renderer to Mini App | `fx_signal_reader/webapp/templates/regime_chart.html` | — |
| **P11-11** | **Downstream Track C** | Integrate Macro data into `build_regime_pages_site()` & workflow `requests` dep | `fx_signal_reader/webapp/regime_chart.py`, `.github/workflows/deploy-regime-chart.yml` | P11-09, P11-10 |
| **P11-12** | **Final Track D** | Unit/integration tests for Macro Snapshot engine & multi-view Mini App | `tests/test_webapp_regime_chart.py` | P11-09, P11-10, P11-11 |
