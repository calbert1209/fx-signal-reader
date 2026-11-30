# Telegram Mini App Modal for 1M / 3M / 6M Regime Charts (GitHub Actions + GitHub Pages)

## Goal Description
Display an interactive VIX regime-span chart (matching `regime_spans_5y.html`) for **1M**, **3M**, and **6M** windows—updated daily—inside a **Telegram Mini App (Web App)** modal hovering one layer above the chat UI, without posting chart messages into the chat history.

A scheduled **GitHub Actions** workflow fetches daily `^VIX` closes via `yfinance` and deploys a static site directly to **GitHub Pages** (`https://calbert1209.github.io/fx-signal-reader/`) via `actions/deploy-pages`—requiring **zero local servers, zero tunnels, zero database migrations, and zero daily git commits**.

```mermaid
flowchart LR
    GHA["GitHub Actions (Daily 22:00 UTC / 07:00 JST)"] -- "yfinance ^VIX -> build index.html + regime_spans.json" --> Pages["GitHub Pages (https://calbert1209.github.io/fx-signal-reader/)"]
    Bot["fx-schedule --telegram"] -- "setChatMenuButton(web_app)" --> TG["Telegram Client (Modal Layer)"]
    TG -- "Tap '📊 Regimes' Menu Button or Inline web_app Button" --> Modal["Mini App Overlay (1M / 3M / 6M)"]
    Modal -- "HTTPS GET" --> Pages
```

---

## Task Breakdown & Parallel Execution Plan

Tracks **A**, **B**, and **C** have zero overlapping file edits or runtime dependencies and can be executed **in parallel**. Track **D** (GitHub Actions workflow) and Track **E** (integration tests & verification) run **downstream** once Tracks A–C are complete.

```mermaid
flowchart LR
    A["Track A (P11-04): Regime Data & Site Builder"] --> D["Track D (P11-07): GitHub Actions Pages Workflow"]
    B["Track B (P11-05): Mini App HTML/Canvas UI"] --> D
    A --> E["Track E (P11-08): Test Suite & Verification"]
    B --> E
    C["Track C (P11-06): Telegram Menu Button & /chart"] --> E
```

| Task ID | Execution Track | Scope | Files | Depends On |
| :--- | :--- | :--- | :--- | :--- |
| **P11-04** | **Parallel Track A** | VIX regime-span computation (`1M`/`3M`/`6M`) & static site builder | `fx_signal_reader/webapp/__init__.py`, `regime_chart.py` | — |
| **P11-05** | **Parallel Track B** | Mobile-first Telegram Mini App `<canvas>` chart template | `fx_signal_reader/webapp/templates/regime_chart.html` | — |
| **P11-06** | **Parallel Track C** | `TELEGRAM_WEBAPP_URL`, `setChatMenuButton`, `/chart` & summary button | `fx_signal_reader/notifications/{settings,client,telegram}.py`, `.env.example` | — |
| **P11-07** | **Downstream Track D** | Daily `cron` + `actions/deploy-pages` workflow | `.github/workflows/deploy-regime-chart.yml` | P11-04, P11-05 |
| **P11-08** | **Final Track E** | Unit/integration tests & full regression verification | `tests/test_webapp_regime_chart.py` | P11-04, P11-05, P11-06 |

---

## Detailed Component Specifications

### 1. [P11-04 / Parallel Track A] Static Regime Chart Generator (`fx_signal_reader/webapp/`)
* `fx_signal_reader/webapp/__init__.py`: Package exports.
* `fx_signal_reader/webapp/regime_chart.py`:
  * `compute_regime_spans_for_windows(vix_series)`: Classifies daily `^VIX` closes (`<18` `RISK_ON`, `18–25` `TRANSITIONAL`, `>=25` `RISK_OFF`) and slices `1m` (30d), `3m` (90d), and `6m` (180d) windows with counts, spans, transitions, and longest spans.
  * `fetch_vix_history(period="1y")`: Fetches daily `^VIX` closes via `yfinance`.
  * `build_regime_pages_site(output_dir)`: Emits `regime_spans.json` and `index.html` into `output_dir`, with CLI `python -m fx_signal_reader.webapp.regime_chart --out _site`.

### 2. [P11-05 / Parallel Track B] Telegram Mini App HTML/Canvas Frontend
* `fx_signal_reader/webapp/templates/regime_chart.html`:
  * Telegram WebApp SDK (`https://telegram.org/js/telegram-web-app.js`), `WebApp.ready()`, `WebApp.expand()`, and `themeParams` auto-theming.
  * `1M` / `3M` / `6M` segmented tabs, touch + mouse scrubbing, and month/day X-axis labels.

### 3. [P11-07 / Downstream Track D] Daily GitHub Actions Deployment Workflow
* `.github/workflows/deploy-regime-chart.yml`:
  * Scheduled daily at `0 22 * * 1-5` UTC (07:00 JST Tue–Sat after US close), plus `workflow_dispatch` and `push` to `main`.
  * Builds `_site` and deploys via `actions/upload-pages-artifact@v3` + `actions/deploy-pages@v4`.

### 4. [P11-06 / Parallel Track C] Telegram Bot Client & Notifier Integration
* `fx_signal_reader/notifications/settings.py`: Add `webapp_url` from `TELEGRAM_WEBAPP_URL`.
* `fx_signal_reader/notifications/client.py`: Add `set_chat_menu_button(...)`.
* `fx_signal_reader/notifications/telegram.py`: Register `📊 Regimes` menu button on startup and handle `/chart` + optional inline `web_app` button on daily summaries.
* `.env.example`: Document `TELEGRAM_WEBAPP_URL`.

### 5. [P11-08 / Final Track E] Verification Plan
* `tests/test_webapp_regime_chart.py`: Unit/integration tests for span calculation, static site generation, `setChatMenuButton`, and `/chart` `web_app` keyboard markup.
* Full regression test suite (`python -m unittest discover -s tests -q`).
