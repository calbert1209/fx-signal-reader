# Other Risk Indicators in Telegram Mini App (Trend Filter & Crude Oil ToT)

## Goal Description
Extend the Telegram Mini App (`fx_signal_reader/webapp/` on GitHub Pages) to chart **Trend Filter & MoF Barrier Zones (`Trend` tab: `JPY=X` vs `EMA-50`, `157.0`/`158.5`/`160.0`)** and **Crude Oil Terms-of-Trade (`Oil` tab: `CL=F` vs `EMA-50`, `SURGING`/`STABLE`/`PLUNGING`)** across **1M**, **3M**, and **6M** windows, updated daily via GitHub Actions.

---

## Task Breakdown & Parallel Execution Plan

```mermaid
flowchart LR
    A["Track A (P11-13): Trend & Oil Data Engine"] --> C["Track C (P11-15): Site Builder Integration"]
    B["Track B (P11-14): Trend & Oil Canvas Views"] --> C
    A --> D["Track D (P11-16): Test Suite & Verification"]
    B --> D
    C --> D
```

| Task ID | Execution Track | Scope | Files | Depends On |
| :--- | :--- | :--- | :--- | :--- |
| **P11-13** | **Parallel Track A** | Compute `JPY=X` vs `EMA-50` & `CL=F` ToT `1m`/`3m`/`6m` windows | `fx_signal_reader/webapp/risk_indicators_chart.py` | — |
| **P11-14** | **Parallel Track B** | Add `Trend` and `Oil` tabs + `<canvas>` renderers to Mini App | `fx_signal_reader/webapp/templates/regime_chart.html` | — |
| **P11-15** | **Downstream Track C** | Wire `trend` and `oil` payloads into `build_regime_pages_site()` | `fx_signal_reader/webapp/regime_chart.py` | P11-13, P11-14 |
| **P11-16** | **Final Track D** | Unit/integration tests & full regression verification | `tests/test_webapp_regime_chart.py` | P11-13, P11-14, P11-15 |
