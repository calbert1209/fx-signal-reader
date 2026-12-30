"""Starlette HTTP service for the serverless GCP Cloud Runner.

Replaces the local ``fx-schedule`` daemon loop with stateless HTTP endpoints:
- ``GET  /healthz``          — Liveness probe (no auth, no Firestore reads)
- ``POST /tick``             — OIDC-authenticated polling, pipeline execution, and daily summary trigger
- ``POST /webhook``          — Secret-verified Telegram webhook for ``/summary`` (and ``/chart``) commands
- ``POST /admin/bootstrap``  — OIDC-authenticated initial rolling-buffer seeder
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from fx_signal_reader.agent.graph import build_signal_graph, resume_with_decision
from fx_signal_reader.agent.state import create_initial_state
from fx_signal_reader.cloud_runner.auth import (
    AuthError,
    is_authorized_chat,
    verify_oidc_token,
    verify_telegram_secret,
)
from fx_signal_reader.cloud_runner.config import CloudRunnerConfig
from fx_signal_reader.cloud_runner.firestore_store import FirestoreStore
from fx_signal_reader.collectors.calendar import CalendarCollector
from fx_signal_reader.collectors.market_ticks import MarketTicksCollector
from fx_signal_reader.collectors.news_rss import NewsRSSCollector
from fx_signal_reader.core.gotobi import JST
from fx_signal_reader.core.pair_profile import DEFAULT_PAIR, get_pair_profile
from fx_signal_reader.core.spread_calculator import (
    compute_2y_yield_spread,
    compute_pair_spread,
)
from fx_signal_reader.notifications.client import TelegramBotClient
from fx_signal_reader.notifications.formatters import (
    format_daily_summary,
    format_execution_alert,
    format_summary_settings_block,
)
from fx_signal_reader.notifications.settings import (
    DEFAULT_SUMMARY_TIME_JST,
    TelegramConfig,
    TelegramSettings,
    parse_jst_time,
)
from fx_signal_reader.notifications.telegram import TelegramNotifier

logger = logging.getLogger("CloudRunner")


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_iso_utc(raw: Any) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    try:
        parsed = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _hhmm_reached(dt: datetime, hhmm: str) -> bool:
    """Return True when ``dt``'s wall-clock hour:minute is >= ``hhmm``."""
    try:
        normalized = parse_jst_time(hhmm)
    except ValueError:
        normalized = hhmm
    target_h, target_m = (int(part) for part in normalized.split(":", 1))
    return (dt.hour, dt.minute) >= (target_h, target_m)


def _webapp_reply_markup(webapp_url: str | None) -> dict[str, Any] | None:
    if not webapp_url:
        return None
    return {
        "inline_keyboard": [
            [{"text": "📊 Open 1M / 3M / 6M Charts", "web_app": {"url": webapp_url}}]
        ]
    }


def _build_firestore_provider(store: FirestoreStore, pair: str) -> Any:
    from fx_signal_reader.cloud_runner.firestore_provider import FirestoreSignalProvider

    return FirestoreSignalProvider(store, default_pair=pair)


def _evaluate_readonly_state(store: FirestoreStore, config: CloudRunnerConfig) -> dict[str, Any]:
    """Run macro + risk evaluation against Firestore without writing paper trades."""
    provider = _build_firestore_provider(store, config.fx_pair)
    graph = build_signal_graph(
        data_provider=provider,
        interrupt_on_actionable=True,
        write_ledger=False,
    )
    initial_state = create_initial_state(
        pair=config.fx_pair,
        regime_overrides=config.regime_overrides,
    )
    graph_config = {"configurable": {"thread_id": f"summary-{initial_state['run_id']}"}}
    result = graph.invoke(initial_state, config=graph_config)
    return dict(result) if isinstance(result, Mapping) else {}


def _run_pipeline_with_auto_approve(
    store: FirestoreStore,
    config: CloudRunnerConfig,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run the LangGraph signal pipeline backed by Firestore and return ``(state, receipt)``."""
    provider = _build_firestore_provider(store, config.fx_pair)
    graph = build_signal_graph(
        data_provider=provider,
        ledger_writer=store.record_paper_trade,
        interrupt_on_actionable=True,
        write_ledger=True,
    )
    initial_state = create_initial_state(
        pair=config.fx_pair,
        regime_overrides=config.regime_overrides,
    )
    graph_config = {"configurable": {"thread_id": initial_state["run_id"]}}
    final_state = graph.invoke(initial_state, config=graph_config)

    # Auto-approve if paused at the paper_execution interrupt gate.
    state_snapshot = graph.get_state(graph_config)
    next_nodes = getattr(state_snapshot, "next", ()) or ()
    if "paper_execution" in next_nodes and config.auto_approve:
        final_state = resume_with_decision(
            graph,
            graph_config,
            approved=True,
            reviewer_notes="Auto-approved via Cloud Runner",
        )

    state_dict = dict(final_state) if isinstance(final_state, Mapping) else {}
    raw_receipt = state_dict.get("execution_receipt")
    receipt_dict = dict(raw_receipt) if isinstance(raw_receipt, Mapping) else {}
    return state_dict, receipt_dict


def _send_execution_alert(
    notifier: Any,
    state: dict[str, Any],
    receipt: dict[str, Any],
) -> None:
    if hasattr(notifier, "send_execution_alert") and callable(notifier.send_execution_alert):
        notifier.send_execution_alert(state, receipt)
        return
    if hasattr(notifier, "client") and hasattr(notifier.client, "send_message"):
        notifier.client.send_message(format_execution_alert(state, receipt))


def _send_text_message(
    notifier: Any,
    text: str,
    *,
    reply_markup: dict[str, Any] | None = None,
) -> None:
    client = getattr(notifier, "client", None)
    if client is not None and hasattr(client, "send_message"):
        if reply_markup is not None:
            client.send_message(text, reply_markup=reply_markup)
        else:
            client.send_message(text)


def _df_to_bars(symbol: str, df: Any) -> list[dict[str, Any]]:
    """Convert a yfinance OHLCV DataFrame into normalized bar dicts."""
    bars: list[dict[str, Any]] = []
    if df is None or getattr(df, "empty", True):
        return bars

    for idx, row in df.iterrows():
        try:
            ts = idx.to_pydatetime() if hasattr(idx, "to_pydatetime") else idx
            if isinstance(ts, datetime):
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                ts_utc = ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            else:
                ts_utc = str(ts)

            close_val = row["Close"]
            open_val = row["Open"]
            high_val = row["High"]
            low_val = row["Low"]
            vol_val = row["Volume"]

            # Handle MultiIndex columns if yfinance returns single-column frames.
            if hasattr(close_val, "iloc"):
                close_val = close_val.iloc[0]
            if hasattr(open_val, "iloc"):
                open_val = open_val.iloc[0]
            if hasattr(high_val, "iloc"):
                high_val = high_val.iloc[0]
            if hasattr(low_val, "iloc"):
                low_val = low_val.iloc[0]
            if hasattr(vol_val, "iloc"):
                vol_val = vol_val.iloc[0]

            price = float(close_val)
            bars.append(
                {
                    "symbol": symbol,
                    "timestamp_utc": ts_utc,
                    "price": round(price, 6),
                    "open": round(float(open_val), 6),
                    "high": round(float(high_val), 6),
                    "low": round(float(low_val), 6),
                    "volume": float(vol_val) if vol_val == vol_val else 0.0,
                }
            )
        except Exception:
            continue
    return bars


def _default_bootstrap(
    store: FirestoreStore,
    config: CloudRunnerConfig,
    ticks_collector: Any,
    calendar_collector: Any,
) -> dict[str, Any]:
    """Seed Firestore rolling buffers with 1y daily bars, 30d+ yield history, and active calendar."""
    import yfinance as yf

    profile = get_pair_profile(config.fx_pair)
    is_jpy_pair = profile.pair == DEFAULT_PAIR
    tickers = (
        list(MarketTicksCollector.TICKERS)
        if is_jpy_pair
        else list(MarketTicksCollector.EURUSD_TICKERS)
    )
    if is_jpy_pair and "2YY=F" not in tickers:
        tickers.append("2YY=F")

    seeded_symbols: dict[str, int] = {}
    errors: dict[str, str] = {}
    tnx_bars: list[dict[str, Any]] = []
    us2y_bars: list[dict[str, Any]] = []

    for sym in tickers:
        try:
            df = yf.Ticker(sym).history(period="1y", interval="1d")
            bars = _df_to_bars(sym, df)
            if bars:
                merged = store.upsert_ticks(sym, bars, max_bars=250)
                seeded_symbols[sym] = len(merged)
                if sym == "^TNX":
                    tnx_bars = merged
                elif sym == "2YY=F":
                    us2y_bars = merged
            else:
                seeded_symbols[sym] = 0
        except Exception as exc:
            logger.warning("Bootstrap tick fetch failed for %s: %s", sym, exc)
            errors[f"ticks:{sym}"] = str(exc)

    # Fetch latest foreign sovereign yield(s) for spread computation over 1y history.
    foreign_10y: float | None = None
    jp_2y: float | None = None
    foreign_source: str | None = None
    try:
        if is_jpy_pair:
            mof_info = ticks_collector.fetch_jgb_10y_from_mof()
            foreign_10y = mof_info.get("rate_10y")
            jp_2y = mof_info.get("rate_2y")
            foreign_source = "mof_japan"
        else:
            de_info = ticks_collector.fetch_de_10y_bund()
            foreign_10y = de_info.get("rate_10y")
            foreign_source = de_info.get("source") or "bundesbank_de10y"
    except Exception as exc:
        logger.warning("Bootstrap foreign yield fetch failed: %s", exc)
        errors["foreign_yield"] = str(exc)

    us2y_by_date: dict[str, float] = {
        str(bar.get("timestamp_utc", ""))[:10]: float(bar["price"])
        for bar in us2y_bars
        if bar.get("timestamp_utc") and bar.get("price") is not None
    }

    yield_points: list[dict[str, Any]] = []
    for bar in tnx_bars:
        ts_utc = str(bar.get("timestamp_utc") or "")
        if not ts_utc:
            continue
        date_key = ts_utc[:10]
        us_10y = float(bar["price"])
        us_2y = us2y_by_date.get(date_key)

        spread_10y: float | None = None
        if foreign_10y is not None:
            if profile.is_base_usd:
                spread_10y = compute_pair_spread(us_10y, foreign_10y)
            else:
                spread_10y = compute_pair_spread(foreign_10y, us_10y)

        spread_2y: float | None = None
        if is_jpy_pair and us_2y is not None and jp_2y is not None:
            spread_2y = compute_2y_yield_spread(us_2y, jp_2y)

        yield_points.append(
            {
                "timestamp_utc": ts_utc,
                "date": date_key,
                "base_10y": us_10y if profile.is_base_usd else foreign_10y,
                "quote_10y": foreign_10y if profile.is_base_usd else us_10y,
                "spread_10y": spread_10y,
                "base_2y": us_2y if (is_jpy_pair and profile.is_base_usd) else None,
                "quote_2y": jp_2y if is_jpy_pair else None,
                "spread_2y": spread_2y,
                "us_10y": us_10y,
                "foreign_10y": foreign_10y,
                "us_2y": us_2y,
                "jp_2y": jp_2y,
                "foreign_source": foreign_source,
                "source": f"bootstrap+{foreign_source or 'unknown'}",
            }
        )

    yield_points_seeded = 0
    if yield_points:
        try:
            merged_points = store.upsert_yield_points(config.fx_pair, yield_points, max_points=300)
            yield_points_seeded = len(merged_points)
        except Exception as exc:
            logger.warning("Bootstrap yield upsert failed: %s", exc)
            errors["yield_history"] = str(exc)

    calendar_events_seeded = 0
    calendar_source: str | None = None
    try:
        cal_payload = calendar_collector.fetch_events()
        events = list(cal_payload.get("events") or [])
        calendar_source = cal_payload.get("source_used")
        store.replace_calendar(
            events,
            source_used=calendar_source,
            updated_at_utc=_iso_utc(_now_utc()),
        )
        calendar_events_seeded = len(events)
    except Exception as exc:
        logger.warning("Bootstrap calendar fetch failed: %s", exc)
        errors["calendar"] = str(exc)

    return {
        "ok": True,
        "pair": config.fx_pair,
        "seeded_symbols": seeded_symbols,
        "yield_points_seeded": yield_points_seeded,
        "calendar_events_seeded": calendar_events_seeded,
        "calendar_source": calendar_source,
        "errors": errors,
    }


def _http_exception_handler(_request: Request, exc: HTTPException) -> JSONResponse:
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


def create_app(
    store: FirestoreStore | None = None,
    config: CloudRunnerConfig | None = None,
    *,
    oidc_verifier: Callable[[str, str], dict[str, Any]] | None = None,
    telegram_notifier: Any | None = None,
    collectors: dict[str, Any] | None = None,
    clock: Callable[[], datetime] | None = None,
) -> Starlette:
    """Create and configure the Cloud Runner Starlette ASGI application.

    All external clients (Firestore, Telegram, collectors) are resolved lazily so
    importing this module or calling ``create_app()`` without credentials never
    performs network or database I/O.
    """
    cfg = config if config is not None else CloudRunnerConfig.from_env()
    injected_collectors = dict(collectors or {})
    now_fn = clock if clock is not None else _now_utc

    state_holder: dict[str, Any] = {
        "store": store,
        "notifier": telegram_notifier,
        "collectors": injected_collectors,
    }

    def get_store() -> FirestoreStore:
        current = state_holder["store"]
        if current is None:
            current = FirestoreStore(
                project_id=cfg.gcp_project_id,
                database=cfg.firestore_database,
            )
            state_holder["store"] = current
        return current

    def get_notifier() -> Any | None:
        if state_holder["notifier"] is not None:
            return state_holder["notifier"]
        if not cfg.telegram_bot_token or not cfg.telegram_chat_id:
            return None
        tg_config = TelegramConfig(
            bot_token=cfg.telegram_bot_token,
            chat_id=cfg.telegram_chat_id,
            summary_time_jst=cfg.summary_time_jst,
            # Avoid eager setChatMenuButton HTTP call during lazy construction.
            webapp_url=None,
        )
        client = TelegramBotClient(
            bot_token=tg_config.bot_token,
            chat_id=tg_config.chat_id,
        )
        settings = TelegramSettings(
            daily_summary_enabled=True,
            daily_summary_time_jst=cfg.summary_time_jst,
        )
        notifier = TelegramNotifier(
            config=tg_config,
            client=client,
            settings=settings,
        )
        state_holder["notifier"] = notifier
        return notifier

    def get_news_collector() -> Any:
        col = state_holder["collectors"].get("news")
        if col is None:
            col = NewsRSSCollector(pair=cfg.fx_pair)
            state_holder["collectors"]["news"] = col
        return col

    def get_ticks_collector() -> Any:
        col = state_holder["collectors"].get("ticks")
        if col is None:
            col = MarketTicksCollector(pair=cfg.fx_pair)
            state_holder["collectors"]["ticks"] = col
        return col

    def get_calendar_collector() -> Any:
        col = state_holder["collectors"].get("calendar")
        if col is None:
            col = CalendarCollector(pair=cfg.fx_pair)
            state_holder["collectors"]["calendar"] = col
        return col

    def require_oidc(request: Request) -> dict[str, Any]:
        try:
            return verify_oidc_token(
                request.headers.get("authorization"),
                cfg.tick_oidc_audience or "",
                cfg.tick_allowed_sa_email,
                token_verifier=oidc_verifier,
            )
        except AuthError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    async def healthz(_request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    async def tick(request: Request) -> JSONResponse:
        require_oidc(request)

        active_store = get_store()
        now_utc = now_fn().astimezone(timezone.utc)
        now_utc_iso = _iso_utc(now_utc)
        now_jst = now_utc.astimezone(JST)
        today_utc = now_utc.strftime("%Y-%m-%d")
        today_jst = now_jst.strftime("%Y-%m-%d")

        runtime = active_store.load_runtime_state()
        runtime_patch: dict[str, Any] = {}
        errors: dict[str, str] = {}
        response_payload: dict[str, Any] = {
            "ok": True,
            "pair": cfg.fx_pair,
            "timestamp_utc": now_utc_iso,
            "news": {},
            "ticks": {},
            "calendar": {},
            "summary": {},
            "errors": errors,
        }

        # Step 1: News RSS polling & deduplicated rolling-window merge
        try:
            news_result = get_news_collector().fetch_all_items()
            news_items = list(news_result.get("items") or [])
            news_written = bool(active_store.merge_news_items(news_items))
            runtime_patch["last_news_run_utc"] = now_utc_iso
            response_payload["news"] = {
                "ran": True,
                "news_written": news_written,
                "items_fetched": len(news_items),
            }
        except Exception as exc:
            logger.exception("Error in /tick news step: %s", exc)
            errors["news"] = str(exc)
            response_payload["news"] = {"ran": True, "error": str(exc)}

        # Step 2: Market ticks + LangGraph signal pipeline (interval gated)
        last_ticks_dt = _parse_iso_utc(runtime.get("last_ticks_run_utc"))
        ticks_due = (
            last_ticks_dt is None
            or (now_utc - last_ticks_dt).total_seconds() >= cfg.interval_ticks_sec
        )
        if ticks_due:
            try:
                snapshot = get_ticks_collector().fetch_snapshot()
                bars_map = snapshot.get("bars") or {}
                symbols_upserted: list[str] = []
                for sym, bars in bars_map.items():
                    if bars:
                        active_store.upsert_ticks(sym, list(bars))
                        symbols_upserted.append(sym)

                yield_point = snapshot.get("yield_spread")
                if isinstance(yield_point, Mapping):
                    active_store.upsert_yield_point(cfg.fx_pair, dict(yield_point))

                final_state, receipt = _run_pipeline_with_auto_approve(active_store, cfg)
                alert_sent = False
                if receipt.get("status") == "EXECUTED":
                    notifier = get_notifier()
                    if notifier is not None:
                        try:
                            _send_execution_alert(notifier, final_state, receipt)
                            alert_sent = True
                        except Exception as alert_exc:
                            logger.warning("Failed to send execution alert: %s", alert_exc)
                            errors["execution_alert"] = str(alert_exc)

                runtime_patch["last_ticks_run_utc"] = now_utc_iso
                response_payload["ticks"] = {
                    "ran": True,
                    "symbols_upserted": symbols_upserted,
                    "yield_point_upserted": isinstance(yield_point, Mapping),
                    "receipt_status": receipt.get("status"),
                    "action": receipt.get("action"),
                    "order_id": receipt.get("order_id"),
                    "alert_sent": alert_sent,
                }
            except Exception as exc:
                logger.exception("Error in /tick ticks/pipeline step: %s", exc)
                errors["ticks"] = str(exc)
                response_payload["ticks"] = {"ran": True, "error": str(exc)}
        else:
            response_payload["ticks"] = {"ran": False, "skipped": "interval_not_elapsed"}

        # Step 3: Economic calendar (once daily at/after calendar_time_utc)
        calendar_due = (
            _hhmm_reached(now_utc, cfg.calendar_time_utc)
            and runtime.get("last_calendar_date_utc") != today_utc
        )
        if calendar_due:
            try:
                cal_result = get_calendar_collector().fetch_events()
                events = list(cal_result.get("events") or [])
                source_used = cal_result.get("source_used")
                active_store.replace_calendar(
                    events,
                    source_used=source_used,
                    updated_at_utc=now_utc_iso,
                )
                runtime_patch["last_calendar_date_utc"] = today_utc
                response_payload["calendar"] = {
                    "ran": True,
                    "events_count": len(events),
                    "source_used": source_used,
                }
            except Exception as exc:
                logger.exception("Error in /tick calendar step: %s", exc)
                errors["calendar"] = str(exc)
                response_payload["calendar"] = {"ran": True, "error": str(exc)}
        else:
            response_payload["calendar"] = {"ran": False, "skipped": "not_due"}

        # Step 4: Scheduled daily Telegram summary (once daily at/after daily_summary_time_jst)
        summary_enabled = bool(runtime.get("daily_summary_enabled", True))
        summary_time_jst = str(runtime.get("daily_summary_time_jst") or cfg.summary_time_jst)
        summary_due = (
            summary_enabled
            and _hhmm_reached(now_jst, summary_time_jst)
            and runtime.get("last_summary_sent_jst_date") != today_jst
        )
        if summary_due:
            notifier = get_notifier()
            if notifier is not None:
                try:
                    summary_state = _evaluate_readonly_state(active_store, cfg)
                    summary_text = format_daily_summary(
                        summary_state,
                        recent_trades=active_store.list_recent_paper_trades(),
                        settings=runtime,
                    )
                    _send_text_message(
                        notifier,
                        summary_text,
                        reply_markup=_webapp_reply_markup(cfg.telegram_webapp_url),
                    )
                    runtime_patch["last_summary_sent_jst_date"] = today_jst
                    response_payload["summary"] = {
                        "ran": True,
                        "sent": True,
                        "jst_date": today_jst,
                    }
                except Exception as exc:
                    logger.exception("Error in /tick daily summary step: %s", exc)
                    errors["summary"] = str(exc)
                    response_payload["summary"] = {"ran": True, "sent": False, "error": str(exc)}
            else:
                response_payload["summary"] = {"ran": False, "skipped": "notifier_unconfigured"}
        else:
            reason = "disabled" if not summary_enabled else "not_due"
            response_payload["summary"] = {"ran": False, "skipped": reason}

        if runtime_patch:
            active_store.save_runtime_state(runtime_patch)

        return JSONResponse(response_payload)

    async def webhook(request: Request) -> JSONResponse:
        secret_header = request.headers.get("x-telegram-bot-api-secret-token")
        if not verify_telegram_secret(secret_header, cfg.telegram_webhook_secret or ""):
            raise HTTPException(status_code=403, detail="Invalid Telegram webhook secret.")

        try:
            payload = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid JSON payload: {exc}") from exc

        if not isinstance(payload, Mapping):
            return JSONResponse({"ok": True, "handled": False, "ignored": "invalid_payload"})

        msg = payload.get("message") or payload.get("edited_message")
        if not isinstance(msg, Mapping):
            return JSONResponse({"ok": True, "handled": False, "ignored": "no_message"})

        chat = msg.get("chat")
        chat_id = chat.get("id") if isinstance(chat, Mapping) else None
        if not is_authorized_chat(chat_id, cfg.telegram_chat_id):
            logger.warning("Ignoring Telegram webhook from unauthorized chat_id=%s", chat_id)
            return JSONResponse({"ok": True, "ignored": "unauthorized_chat"})

        text = msg.get("text")
        if not isinstance(text, str) or not text.strip():
            return JSONResponse({"ok": True, "handled": False, "ignored": "no_text"})

        cleaned = text.strip()
        parts = cleaned.split()
        cmd_token = parts[0].lower()
        if "@" in cmd_token:
            cmd_token = cmd_token.split("@", 1)[0]

        notifier = get_notifier()
        active_store = get_store()

        if cmd_token == "/chart":
            if cfg.telegram_webapp_url:
                if notifier is not None:
                    _send_text_message(
                        notifier,
                        "📊 Tap below to open the interactive 1M / 3M / 6M Charts:",
                        reply_markup=_webapp_reply_markup(cfg.telegram_webapp_url),
                    )
                return JSONResponse(
                    {
                        "ok": True,
                        "handled": True,
                        "command": "chart",
                        "configured": True,
                    }
                )
            if notifier is not None:
                _send_text_message(
                    notifier,
                    "ℹ️ Regime Chart Mini App is not configured yet. Set TELEGRAM_WEBAPP_URL.",
                )
            return JSONResponse(
                {
                    "ok": True,
                    "handled": True,
                    "command": "chart",
                    "configured": False,
                }
            )

        if cmd_token != "/summary":
            return JSONResponse({"ok": True, "handled": False, "ignored": "unrecognized_command"})

        args = parts[1:]

        # `/summary` or `/summary now`
        if not args or (len(args) == 1 and args[0].lower() == "now"):
            runtime = active_store.load_runtime_state()
            summary_state = _evaluate_readonly_state(active_store, cfg)
            summary_text = format_daily_summary(
                summary_state,
                recent_trades=active_store.list_recent_paper_trades(),
                settings=runtime,
            )
            if notifier is not None:
                _send_text_message(
                    notifier,
                    summary_text,
                    reply_markup=_webapp_reply_markup(cfg.telegram_webapp_url),
                )
            return JSONResponse(
                {
                    "ok": True,
                    "handled": True,
                    "command": "summary_now",
                    "enabled": bool(runtime.get("daily_summary_enabled", True)),
                    "time_jst": str(runtime.get("daily_summary_time_jst") or cfg.summary_time_jst),
                }
            )

        subcmd = args[0].lower()

        if subcmd == "off" and len(args) == 1:
            updated = active_store.save_runtime_state({"daily_summary_enabled": False})
            reply = (
                "🔕 Daily summary disabled.\n"
                "Send '/summary on [HH:MM]' to re-enable or '/summary now' for an on-demand summary.\n\n"
                + format_summary_settings_block(updated)
            )
            if notifier is not None:
                _send_text_message(notifier, reply)
            return JSONResponse(
                {
                    "ok": True,
                    "handled": True,
                    "command": "summary_off",
                    "enabled": False,
                    "time_jst": str(updated.get("daily_summary_time_jst") or cfg.summary_time_jst),
                }
            )

        if subcmd == "on":
            if len(args) == 1:
                target_time = DEFAULT_SUMMARY_TIME_JST
            elif len(args) == 2:
                raw_time = args[1].strip()
                try:
                    target_time = parse_jst_time(raw_time)
                except ValueError as exc:
                    err_reply = (
                        f"⚠️ Invalid 24-hour time '{raw_time}'.\n"
                        "Please provide a valid 24-hour JST time in H:MM or HH:MM format "
                        "(e.g., '/summary on 7:30' or '/summary on 14:30')."
                    )
                    if notifier is not None:
                        _send_text_message(notifier, err_reply)
                    runtime = active_store.load_runtime_state()
                    return JSONResponse(
                        {
                            "ok": True,
                            "handled": True,
                            "command": "summary_invalid_time",
                            "error": str(exc),
                            "enabled": bool(runtime.get("daily_summary_enabled", True)),
                            "time_jst": str(runtime.get("daily_summary_time_jst") or cfg.summary_time_jst),
                        }
                    )
            else:
                usage_reply = (
                    "⚠️ Too many arguments for '/summary on'.\n"
                    "Usage: '/summary on' (defaults to 09:00 JST) or '/summary on HH:MM' (e.g. '/summary on 7:30')."
                )
                if notifier is not None:
                    _send_text_message(notifier, usage_reply)
                runtime = active_store.load_runtime_state()
                return JSONResponse(
                    {
                        "ok": True,
                        "handled": True,
                        "command": "summary_invalid_time",
                        "error": "Too many arguments",
                        "enabled": bool(runtime.get("daily_summary_enabled", True)),
                        "time_jst": str(runtime.get("daily_summary_time_jst") or cfg.summary_time_jst),
                    }
                )

            updated = active_store.save_runtime_state(
                {
                    "daily_summary_enabled": True,
                    "daily_summary_time_jst": target_time,
                }
            )
            reply = (
                f"✅ Daily summary enabled and scheduled for {target_time} JST.\n\n"
                + format_summary_settings_block(updated)
            )
            if notifier is not None:
                _send_text_message(notifier, reply)
            return JSONResponse(
                {
                    "ok": True,
                    "handled": True,
                    "command": "summary_on",
                    "enabled": True,
                    "time_jst": target_time,
                }
            )

        help_reply = (
            "ℹ️ Unknown /summary command.\n"
            "Available commands:\n"
            "• /summary on — Enable daily summary at 09:00 JST (9:00 AM JST)\n"
            "• /summary on HH:MM — Enable daily summary at custom 24h JST time (e.g. /summary on 7:30 or /summary on 14:30)\n"
            "• /summary off — Disable daily scheduled summary\n"
            "• /summary now — Request an immediate summary at any time"
        )
        if notifier is not None:
            _send_text_message(notifier, help_reply)
        runtime = active_store.load_runtime_state()
        return JSONResponse(
            {
                "ok": True,
                "handled": True,
                "command": "summary_help",
                "enabled": bool(runtime.get("daily_summary_enabled", True)),
                "time_jst": str(runtime.get("daily_summary_time_jst") or cfg.summary_time_jst),
            }
        )

    async def admin_bootstrap(request: Request) -> JSONResponse:
        require_oidc(request)
        active_store = get_store()

        bootstrapper = state_holder["collectors"].get("bootstrapper")
        if callable(bootstrapper):
            result = bootstrapper(active_store, cfg)
            return JSONResponse(dict(result) if isinstance(result, Mapping) else {"ok": True})

        result = _default_bootstrap(
            active_store,
            cfg,
            get_ticks_collector(),
            get_calendar_collector(),
        )
        return JSONResponse(result)

    routes = [
        Route("/healthz", healthz, methods=["GET"]),
        Route("/tick", tick, methods=["POST"]),
        Route("/webhook", webhook, methods=["POST"]),
        Route("/admin/bootstrap", admin_bootstrap, methods=["POST"]),
    ]

    return Starlette(
        routes=routes,
        exception_handlers={HTTPException: _http_exception_handler},
    )


app = create_app()

__all__ = ["app", "create_app"]
