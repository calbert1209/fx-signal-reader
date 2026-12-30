# Serverless GCP Architecture for `fx-schedule` — Design Document

This document captures the finalized design decisions for moving the live `fx-schedule` workflow of `fx-signal-reader` off the user's local PC onto a **\$0.00/month** serverless Google Cloud Platform (GCP) stack using Cloud Run, Cloud Scheduler, and Firestore (Native mode), with no Compute Engine VM. Backtesting (`fx-backtest`), local CLI tools, and the stdio MCP server remain strictly local on SQLite WAL.

## Terms

- **Cloud Runner:** The FastAPI/Starlette HTTP wrapper deployed to Cloud Run that replaces the local `fx-schedule` daemon loop with `/tick`, `/webhook`, and `/admin/bootstrap` endpoints. *(Avoid: daemon, worker VM, Compute Engine job.)*
- **Rolling Buffer:** A bounded Firestore document holding a fixed-size array of the latest bars, spreads, events, or news hashes so daily read/write quotas stay well under the Always Free limits. *(Avoid: row-per-document table, SQLite mirror.)*
- **SignalDataProvider:** The read-only protocol consumed by `macro_analyst_node` and `risk_committee_node` so the exact same LangGraph logic runs on either `SqliteSignalProvider` (local/backtest) or `FirestoreSignalProvider` (Cloud Runner). *(Avoid: MCP wrapper, ORM layer.)*

## Why

The user wants to eliminate the need to keep a local PC running 24/7 for live `fx-schedule` polling, signal evaluation, and Telegram notifications/commands—without provisioning or maintaining a Compute Engine VM (which would also consume the billing account's single `e2-micro` slot and incur ~\$3.65/month for an external IPv4 address).

## Locked decisions

### 1. Approval mode: Auto-approve only (Q1)
Cloud Runner executes actionable `BUY`/`SELL` proposals automatically using configured `regime_overrides` (matching `config/schedule_usdjpy.yaml`: `RISK_ON` and `TRANSITIONAL`) and sends immediate Telegram execution alerts via `send_execution_alert`.

| Option | UX | Correct | Risk | Cost |
| :--- | :---: | :---: | :---: | :---: |
| **A: Auto-approve only (with regime overrides and Telegram execution alerts)** | good | good | mixed | good |
| B: Interactive 2-step Telegram webhook approval only (300s expiry) | mixed | good | good | mixed |
| C: Support both modes via config, defaulting to auto-approve | good | mixed | good | mixed |

- **Why A won:** Production config already runs `auto_approve: true` for paper trading. Dropping interactive pause/resume eliminates the `proposals/{id}` collection, expiration sweeping in `/tick`, and LangGraph checkpoint serialization from v1. Its weakest axis is `risk`: there is no manual human-in-the-loop gate before a trade is logged, which matters if the system later switches from paper trading to live execution.
- **Why B and C lost:** Both add stateful async callback handling, expiry management, and extra Firestore writes/complexity for a gate not currently enabled in production config.

### 2. Repository layout: Inside this repo (Q2)
Add `fx_signal_reader/cloud_runner/` and a slim `Dockerfile.cloud` directly inside the `fx-signal-reader` repository.

| Option | UX | Correct | Risk | Cost |
| :--- | :---: | :---: | :---: | :---: |
| **A: Inside this repo (`fx_signal_reader/cloud_runner/` + `Dockerfile.cloud`)** | good | good | good | good |
| B: Separate repo (`fx-cloud-scheduler`) pulling `fx-signal-reader` via Git dependency | mixed | mixed | mixed | good |

- **Why A won:** Best or tied on every axis with zero extra runtime cost. Imports `core`, `collectors`, `agent`, and `notifications` directly, preventing strategy drift and eliminating cross-repo tag bumps.
- **Why B lost:** Introduces a second repository, pinned Git dependency management, and higher risk of drift between backtests and live cloud execution.

### 3. Decoupling agent nodes from SQLite: `SignalDataProvider` protocol (Q4)
Introduce a `SignalDataProvider` protocol implemented by `SqliteSignalProvider` (default, delegating to existing `fx_signal_reader/mcp/server.py` functions) and `FirestoreSignalProvider` (reading Firestore Rolling Buffers), injected optionally into `make_macro_analyst_node`, `make_risk_committee_node`, and `build_signal_graph`.

| Option | UX | Correct | Risk | Cost |
| :--- | :---: | :---: | :---: | :---: |
| **A: `SignalDataProvider` protocol (`SqliteSignalProvider` default + `FirestoreSignalProvider`)** | good | good | good | good |
| B: Duplicate simplified query/indicator logic inside `cloud_runner/` | good | poor | poor | good |
| C: Add Firestore conditional branches inside `fx_signal_reader/mcp/server.py` | good | mixed | mixed | good |

- **Why A won:** Best or tied on every axis. Preserves existing SQLite callers and all unit tests unchanged, keeps Firestore SDK imports out of `core` and `mcp`, and provides a single source of truth for macro and risk nodes.
- **Why B lost:** Duplicating query/indicator logic creates high drift risk and maintenance burden.
- **Why C lost:** Pollutes the local stdio MCP server with cloud database dependencies and conditional branching.

### 4. Endpoint authentication: OIDC + Telegram secret token (Q5)
Deploy a single Cloud Run service with `--allow-unauthenticated` HTTPS ingress (required because Telegram webhooks cannot send GCP IAM OIDC tokens), authenticating routes in application middleware:
- `POST /tick` and `POST /admin/bootstrap`: verify Google-signed OIDC bearer token against expected audience and invoker service account email.
- `POST /webhook`: verify `X-Telegram-Bot-Api-Secret-Token` header and enforce `is_authorized_chat` allowlist.

| Option | UX | Correct | Risk | Cost |
| :--- | :---: | :---: | :---: | :---: |
| **A: OIDC on `/tick` and `/admin/bootstrap`; Telegram secret token + chat ID allowlist on `/webhook`** | mixed | good | good | good |
| B: OIDC or optional `X-Cron-Secret` on `/tick` and `/admin/bootstrap`; Telegram secret token on `/webhook` | good | good | mixed | good |
| C: Two separate Cloud Run services (IAM-private cron + public webhook) | mixed | good | good | mixed |

- **Why A won:** Uses Cloud Scheduler's native service-account identity with zero long-lived cron secrets to store, rotate, or leak. Its weakest axis is `ux`: triggering `/tick` from outside GCP requires minting an OIDC identity token via `gcloud` rather than sending a static header.
- **Why B lost:** Introduces a long-lived static secret for `/tick` that expands the attack surface.
- **Why C lost:** Doubles service deployments and image/config maintenance for no additional free-tier benefit.

### 5. Secrets management: Secret Manager for sensitive tokens (Q7)
Store `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`, and (if used) `FRED_API_KEY` in GCP Secret Manager (2–3 active versions, pruning old versions on rotation to stay under the 6-version Always Free cap). Pass non-sensitive config (`TELEGRAM_CHAT_ID`, `FX_PAIR`, `TICK_OIDC_AUDIENCE`, `TICK_ALLOWED_SA_EMAIL`, `AUTO_APPROVE`, `REGIME_OVERRIDES`) as Cloud Run environment variables.

| Option | UX | Correct | Risk | Cost |
| :--- | :---: | :---: | :---: | :---: |
| **A: Secret Manager for sensitive tokens (2–3 secrets, prune on rotation); env vars for non-sensitive config** | good | good | good | good |
| B: Cloud Run environment variables only | good | mixed | mixed | good |

- **Why A won:** Best or tied on every axis, staying safely inside the 6 active versions/billing account Always Free cap while keeping sensitive tokens out of revision metadata and deployment YAML.
- **Why B lost:** Exposes bot and webhook tokens in plain Cloud Run service configuration.

### 6. Collector write seam: Expose pure fetch-and-parse methods (Q9)
Expose/add database-free fetch-and-parse entrypoints on `NewsRSSCollector`, `MarketTicksCollector`, and `CalendarCollector` so SQLite (`collect()`) and Cloud Runner (`FirestoreStore`) share 100% of RSS deduplication, MoF/BoJ verbal intervention tiering, Forex Factory parsing, and 2Y/10Y yield spread math.

| Option | UX | Correct | Risk | Cost |
| :--- | :---: | :---: | :---: | :---: |
| **A: Expose pure fetch-and-parse methods on existing collectors; `cloud_runner` persists to Firestore** | good | good | good | good |
| B: Write separate Firestore-only collector implementations inside `cloud_runner/` | good | poor | poor | good |

- **Why A won:** Best or tied on every axis; eliminates ingestion logic drift between local and cloud pipelines.
- **Why B lost:** Duplicates fragile feed parsing, regex scoring, and yield fallback logic.

## Routine choices

- **Tokyo Fix polling granularity (Q3):** Single Cloud Scheduler job (`*/5 * * * 1-5`) running 5-minute cadence everywhere, leaving 2 of the 3 Always Free Cloud Scheduler slots untouched.
- **Currency pair scope (Q6):** `USD/JPY` only for v1, parameterized via `FX_PAIR` env var so `EUR/USD` can be added later without code changes.
- **Initial buffer seeding (Q8):** Self-contained `POST /admin/bootstrap` endpoint fetching 250 daily OHLCV bars and 30+ days of yield history from upstream feeds so setup and recovery require no local SQLite upload.

## Verified facts

- `config/schedule_usdjpy.yaml` already runs `pair: USD/JPY`, `run_pipeline: true`, `auto_approve: true`, `telegram: true`, `summary_time_jst: "09:00"`, and `regime_overrides` for `RISK_ON` (`risk_pct: 1.0`, `sl_pips: 80`, `tp_pips: 160`) and `TRANSITIONAL` (`risk_pct: 4.0`, `sl_pips: 120`, `tp_pips: 240`).
- `fx_signal_reader/agent/nodes.py` imports exactly 6 query functions from `fx_signal_reader/mcp/server.py`: `get_commodity_momentum_summary`, `get_latest_yield_spread`, `get_market_ticks_summary`, `get_market_trend_summary`, `get_recent_mof_alerts`, and `get_upcoming_macro_events`.
- `fx_signal_reader/collectors/base.py` is the only collector module importing `sqlite3`; `NewsRSSCollector` already exposes `fetch_feed()`, `evaluate_headline()`, and `generate_url_hash()`; `MarketTicksCollector` already exposes `fetch_ticker_data()`, `fetch_jgb_10y_from_mof()`, `fetch_us_2y()`, and `fetch_fred_latest()`; `CalendarCollector` already exposes `fetch_feed_data()`, `parse_json_timestamp()`, `parse_xml_timestamp()`, and `generate_event_hash()`.
- `fx_signal_reader/agent/graph.py` appends `ExecutionReceipt` lines to `DEFAULT_LEDGER_PATH` (`data/paper_trades.jsonl`) when `write_ledger=True`.
- `fx_signal_reader/notifications/settings.py` persists `TelegramSettings` (`daily_summary_enabled`, `daily_summary_time_jst`, `last_update_id`, `last_summary_sent_jst_date`) to `data/telegram_settings.json`.

## Risks

- **Artifact Registry `0.5 GB` cap:** Old container layers bill `\$0.10/GB-mo`. Mitigate with an Artifact Registry Cleanup Policy keeping only the latest 1–2 images.
- **Secret Manager `6` active versions/account cap:** Shared across the billing account. Mitigate by destroying old versions on rotation; fall back to env vars if other projects consume the quota.
- **Firestore write quota (`20,000/day`):** Writing `news/rolling_window` on every 5-minute poll even when no new items arrive wastes writes. Mitigate by writing only when a new `url_hash` is detected.
- **yfinance rate limiting / transient failures:** Mitigate with bounded retries and error isolation per collector job in `/tick` so one upstream failure does not abort other jobs or daily summaries.
- **Cold-start latency on Cloud Run (`min-instances=0`):** First request after idle may take several seconds; acceptable for a 5-minute cron and Telegram bot commands (Telegram retries webhooks on timeout, so `/webhook` must remain fast and idempotent).

## Deferred

- **Interactive 2-step Telegram button approval (`approve:<id>` / `reject:<id>`):** Reopen if transitioning from paper trading to live execution or if manual pre-trade review is desired.
- **1-minute Tokyo Fix Cloud Scheduler job (`* 0-1 * * 1-5`):** Reopen if 5-minute resolution during 09:45–10:05 JST proves insufficient; `/tick` already respects `state/runtime` timestamps so no code change is needed.
- **Multi-pair (`EUR/USD`) deployment:** Reopen after `USD/JPY` runs stably on Cloud Run.

## Open threads

- **External `/tick` calls (Q3 thread):** Resolved — `/tick` is a standard HTTPS POST endpoint and idempotently checks `state/runtime` timestamps, so external callers work if they present a valid GCP OIDC identity token matching the configured audience/service account (per Q5).
