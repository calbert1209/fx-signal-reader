"""
Firestore-backed `SignalDataProvider` implementation for Cloud Runner.

Reads bounded Rolling Buffers from `FirestoreStore` and computes derived
metrics using the same pure helpers from `core/indicators.py`,
`core/spread_calculator.py`, and `core/gotobi.py` as `mcp/server.py`, so
`macro_analyst_node` and `risk_committee_node` receive identical dict schemas
with zero `mcp` or `sqlite3` imports.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

from fx_signal_reader.cloud_runner.firestore_store import FirestoreStore
from fx_signal_reader.core.gotobi import evaluate_gotobi_session
from fx_signal_reader.core.indicators import (
    DEFAULT_ATR_PERIOD,
    DEFAULT_COMMODITY_ROC_PERIOD,
    DEFAULT_EMA_PERIOD,
    DEFAULT_SMA_PERIOD,
    classify_market_trend,
    classify_spread_momentum,
    compute_commodity_momentum,
    compute_latest_atr,
    compute_latest_ema,
    compute_latest_sma,
    compute_rate_of_change,
)
from fx_signal_reader.core.normalizer import normalize_datetime_utc
from fx_signal_reader.core.spread_calculator import (
    compute_2y_yield_spread,
    compute_spread_bps,
    compute_us_2s10s_slope,
    compute_yield_spread,
)

# Mirrors `MarketTicksCollector.TICKERS` without importing collector/BaseCollector (`sqlite3`).
_CORE_TICKER_SYMBOLS: tuple[str, ...] = (
    "JPY=X",
    "^TNX",
    "^GSPC",
    "^N225",
    "^VIX",
    "GC=F",
    "CL=F",
)
_MAX_QUERY_LIMIT = 1000


def _normalize_as_of_utc(as_of_utc: str | None) -> str | None:
    """Validate and normalize an optional `as_of_utc` boundary to `YYYY-MM-DDTHH:MM:SSZ`."""
    if as_of_utc is None:
        return None
    if isinstance(as_of_utc, bool):
        raise ValueError("as_of_utc must be a valid timestamp string, not bool.")
    return normalize_datetime_utc(as_of_utc, fallback_now=False)


def _parse_utc_str(ts_utc: str) -> datetime:
    """Parse a normalized `YYYY-MM-DDTHH:MM:SSZ` timestamp into an aware UTC datetime."""
    return datetime.strptime(ts_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _validate_non_negative_hours(value: int | float, name: str) -> float:
    """Validate that an hour offset parameter is finite, non-negative, and not a bool."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a non-negative number, got {type(value).__name__}.")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0:
        raise ValueError(f"{name} must be finite and non-negative, got {value!r}.")
    return numeric


def _validate_positive_int(value: Any, name: str) -> int:
    """Validate that an integer parameter is strictly positive and not a boolean."""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer, got {value!r}.")
    return value


def _safe_float(value: Any) -> float | None:
    """Convert a finite non-bool numeric value (or numeric string) to float, else None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    return numeric if math.isfinite(numeric) else None


def _normalize_row_ts(row: Mapping[str, Any], *keys: str) -> str | None:
    """Extract and normalize the first non-empty timestamp field from `row`."""
    for key in keys:
        raw = row.get(key)
        if raw is None:
            continue
        text = str(raw).strip()
        if not text:
            continue
        try:
            return normalize_datetime_utc(text, fallback_now=False)
        except Exception:
            continue
    return None


def _row_price(row: Mapping[str, Any]) -> float | None:
    """Extract close/price from a buffered bar dict (`price` preferred, fallback `close`)."""
    val = _safe_float(row.get("price"))
    if val is not None:
        return val
    return _safe_float(row.get("close"))


def _filter_and_sort_series(
    items: list[dict[str, Any]],
    *,
    ts_keys: tuple[str, ...],
    normalized_as_of: str | None,
) -> list[tuple[str, dict[str, Any]]]:
    """Filter dicts with valid timestamps <= `normalized_as_of` and return ascending by timestamp."""
    out: list[tuple[str, dict[str, Any]]] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        ts = _normalize_row_ts(item, *ts_keys)
        if ts is None:
            continue
        if normalized_as_of is not None and ts > normalized_as_of:
            continue
        out.append((ts, dict(item)))
    out.sort(key=lambda pair: pair[0])
    return out


class FirestoreSignalProvider:
    """Read-only `SignalDataProvider` backed by Firestore Rolling Buffers."""

    def __init__(
        self,
        store: FirestoreStore,
        *,
        default_pair: str = "USD/JPY",
    ) -> None:
        self.store = store
        self.default_pair = (default_pair or "USD/JPY").strip() or "USD/JPY"
        self._news_evaluator: Any | None = None

    def _evaluate_headline(self, title: str) -> dict[str, Any]:
        """Lazily evaluate a headline with `NewsRSSCollector` only when alert is unscored."""
        if self._news_evaluator is None:
            from fx_signal_reader.collectors.news_rss import NewsRSSCollector

            self._news_evaluator = NewsRSSCollector()
        return self._news_evaluator.evaluate_headline(title)

    def _latest_spot_bar(
        self,
        clean_spot_sym: str,
        normalized_as_of: str | None,
    ) -> tuple[str | None, float | None, str | None]:
        """Return `(symbol, price, timestamp_utc)` for the latest tick at or before `as_of_utc`."""
        candidates = [clean_spot_sym]
        if clean_spot_sym == "JPY=X":
            candidates.append("EURUSD=X")

        for sym in candidates:
            series = _filter_and_sort_series(
                self.store.get_ticks(sym),
                ts_keys=("timestamp_utc", "timestamp"),
                normalized_as_of=normalized_as_of,
            )
            for ts, bar in reversed(series):
                price = _row_price(bar)
                if price is not None:
                    resolved_sym = str(bar.get("symbol") or sym).strip() or sym
                    return resolved_sym, price, ts
        return None, None, None

    def get_latest_yield_spread(
        self,
        db_path: str | None = None,
        as_of_utc: str | None = None,
        spot_symbol: str = "JPY=X",
    ) -> dict[str, Any]:
        """Return the latest sovereign yield spread snapshot, momentum, and spot tick."""
        del db_path
        normalized_as_of = _normalize_as_of_utc(as_of_utc)
        clean_spot_sym = (spot_symbol or "").strip() or "JPY=X"

        filtered_points = _filter_and_sort_series(
            self.store.get_yield_history(self.default_pair),
            ts_keys=("timestamp_utc", "date"),
            normalized_as_of=normalized_as_of,
        )
        # Keep the latest 21 chronological observations to match mcp/server.py LIMIT 21.
        recent_points = filtered_points[-21:]

        latest_ts: str | None = None
        spread_row: dict[str, Any] | None = None
        if recent_points:
            latest_ts, spread_row = recent_points[-1]

        us_2y = _safe_float(spread_row.get("us_2y")) if spread_row else None
        jp_2y = _safe_float(spread_row.get("jp_2y")) if spread_row else None
        spread_2y = _safe_float(spread_row.get("spread_2y")) if spread_row else None
        if spread_2y is None and us_2y is not None and jp_2y is not None:
            spread_2y = compute_2y_yield_spread(us_2y, jp_2y)

        us_10y = _safe_float(spread_row.get("us_10y")) if spread_row else None
        jp_10y = _safe_float(spread_row.get("jp_10y")) if spread_row else None
        spread_10y = _safe_float(spread_row.get("spread_10y")) if spread_row else None
        if spread_10y is None and us_10y is not None and jp_10y is not None:
            spread_10y = compute_yield_spread(us_10y, jp_10y)

        chronological_spreads: list[float] = []
        for _, row in recent_points:
            row_spread = _safe_float(row.get("spread_10y"))
            if row_spread is None:
                row_us_10y = _safe_float(row.get("us_10y"))
                row_jp_10y = _safe_float(row.get("jp_10y"))
                if row_us_10y is not None and row_jp_10y is not None:
                    row_spread = compute_yield_spread(row_us_10y, row_jp_10y)
            if row_spread is not None:
                chronological_spreads.append(float(row_spread))

        if spread_row is None or spread_10y is None:
            spread_5d_change = None
            spread_20d_change = None
            momentum = None
        else:
            spread_5d_change = compute_rate_of_change(chronological_spreads, 5)
            spread_20d_change = compute_rate_of_change(chronological_spreads, 20)
            momentum = classify_spread_momentum(spread_5d_change, spread_20d_change)

        spot_sym, spot_price, spot_ts = self._latest_spot_bar(clean_spot_sym, normalized_as_of)

        return {
            "timestamp_utc": latest_ts,
            "us_2y": us_2y,
            "jp_2y": jp_2y,
            "spread_2y": spread_2y,
            "us_10y": us_10y,
            "jp_10y": jp_10y,
            "spread_10y": spread_10y,
            "spread_bps": compute_spread_bps(spread_10y),
            "us_2s10s_slope": compute_us_2s10s_slope(us_10y, us_2y),
            "spread_5d_change": spread_5d_change,
            "spread_20d_change": spread_20d_change,
            "momentum": momentum,
            "source": spread_row.get("source") if spread_row else None,
            "usdjpy_spot": spot_price,
            "usdjpy_timestamp_utc": spot_ts,
            "spot_price": spot_price,
            "spot_symbol": spot_sym,
        }

    def get_upcoming_macro_events(
        self,
        currency: str | None = None,
        impact: str | None = None,
        limit: int = 20,
        db_path: str | None = None,
        as_of_utc: str | None = None,
        past_hours: int = 4,
        future_hours: int = 48,
    ) -> list[dict[str, Any]]:
        """Query scheduled economic calendar events filtered by currency, impact, and time window."""
        del db_path
        normalized_as_of = _normalize_as_of_utc(as_of_utc)
        past_h = _validate_non_negative_hours(past_hours, "past_hours")
        future_h = _validate_non_negative_hours(future_hours, "future_hours")

        effective_limit = min(int(limit), _MAX_QUERY_LIMIT)
        if effective_limit <= 0:
            return []

        currency_filter = currency.strip().upper() if currency and currency.strip() else None
        impact_filter = impact.strip().lower() if impact and impact.strip() else None

        window_start: str | None = None
        window_end: str | None = None
        if normalized_as_of is not None:
            as_of_dt = _parse_utc_str(normalized_as_of)
            window_start = (as_of_dt - timedelta(hours=past_h)).strftime("%Y-%m-%dT%H:%M:%SZ")
            window_end = (as_of_dt + timedelta(hours=future_h)).strftime("%Y-%m-%dT%H:%M:%SZ")

        matched: list[tuple[str, dict[str, Any]]] = []
        for event in self.store.get_calendar():
            if not isinstance(event, Mapping):
                continue
            event_ts = _normalize_row_ts(event, "timestamp_utc", "timestamp")
            if event_ts is None:
                continue

            if currency_filter is not None:
                ev_ccy = str(event.get("currency") or "").strip().upper()
                if ev_ccy != currency_filter:
                    continue

            if impact_filter is not None:
                ev_impact = str(event.get("impact") or "").strip().lower()
                if ev_impact != impact_filter:
                    continue

            if window_start is not None and event_ts < window_start:
                continue
            if window_end is not None and event_ts > window_end:
                continue

            matched.append(
                (
                    event_ts,
                    {
                        "event_hash": event.get("event_hash"),
                        "timestamp_utc": event_ts,
                        "currency": event.get("currency"),
                        "title": event.get("title"),
                        "impact": event.get("impact"),
                        "forecast": event.get("forecast"),
                        "previous": event.get("previous"),
                        "actual": event.get("actual"),
                    },
                )
            )

        matched.sort(key=lambda pair: pair[0])
        return [row for _, row in matched[:effective_limit]]

    def get_recent_mof_alerts(
        self,
        min_tier: int = 1,
        limit: int = 20,
        db_path: str | None = None,
        as_of_utc: str | None = None,
        lookback_hours: int | None = None,
    ) -> list[dict[str, Any]]:
        """Return recent MoF/BoJ verbal intervention alerts matching `tier >= min_tier`, newest first."""
        del db_path
        normalized_as_of = _normalize_as_of_utc(as_of_utc)
        lookback_h = (
            _validate_non_negative_hours(lookback_hours, "lookback_hours")
            if lookback_hours is not None
            else None
        )

        effective_limit = min(int(limit), _MAX_QUERY_LIMIT)
        if effective_limit <= 0:
            return []

        cutoff_utc: str | None = None
        if lookback_h is not None:
            anchor_dt = (
                _parse_utc_str(normalized_as_of)
                if normalized_as_of is not None
                else datetime.now(timezone.utc)
            )
            cutoff_utc = (anchor_dt - timedelta(hours=lookback_h)).strftime("%Y-%m-%dT%H:%M:%SZ")

        window = self.store.get_news_window()
        raw_alerts = window.get("alerts") if isinstance(window, Mapping) else None
        if not isinstance(raw_alerts, list):
            return []

        candidates: list[tuple[str, dict[str, Any]]] = []
        for item in raw_alerts:
            if not isinstance(item, Mapping):
                continue
            matched_keywords = item.get("matched_keywords")
            if matched_keywords is None or not str(matched_keywords).strip():
                continue

            pub_ts = _normalize_row_ts(item, "published_utc", "timestamp_utc")
            if pub_ts is None:
                continue
            if normalized_as_of is not None and pub_ts > normalized_as_of:
                continue
            if cutoff_utc is not None and pub_ts < cutoff_utc:
                continue

            candidates.append((pub_ts, dict(item)))

        candidates.sort(key=lambda pair: pair[0], reverse=True)

        alerts: list[dict[str, Any]] = []
        for pub_ts, item in candidates:
            title = str(item.get("title") or "")
            raw_tier = item.get("tier")
            if isinstance(raw_tier, (int, float)) and not isinstance(raw_tier, bool):
                tier = int(raw_tier)
                tier_name = item.get("tier_name")
                severity = item.get("severity")
                matched_entities = item.get("matched_entities")
                matched_tier_keywords = item.get("matched_tier_keywords")
            else:
                evaluation = self._evaluate_headline(title)
                tier = int(evaluation["highest_tier_level"])
                tier_name = evaluation["highest_tier_name"]
                severity = evaluation["severity"]
                matched_entities = evaluation["matched_entities"]
                matched_tier_keywords = evaluation["matched_tier_keywords"]

            if tier < min_tier:
                continue

            alerts.append(
                {
                    "url_hash": item.get("url_hash"),
                    "published_utc": pub_ts,
                    "source": item.get("source"),
                    "title": title,
                    "url": item.get("url"),
                    "matched_keywords": item.get("matched_keywords"),
                    "tier": tier,
                    "tier_name": tier_name,
                    "severity": severity,
                    "matched_entities": matched_entities,
                    "matched_tier_keywords": matched_tier_keywords,
                }
            )
            if len(alerts) >= effective_limit:
                break

        return alerts

    def get_market_ticks_summary(
        self,
        symbols: list[str] | None = None,
        db_path: str | None = None,
        as_of_utc: str | None = None,
    ) -> dict[str, Any]:
        """Return latest OHLCV snapshot, bar-over-bar change, and Gotobi session metadata."""
        del db_path
        normalized_as_of = _normalize_as_of_utc(as_of_utc)

        if symbols is None:
            target_symbols = list(_CORE_TICKER_SYMBOLS)
        else:
            target_symbols = list(
                dict.fromkeys(sym.strip() for sym in symbols if sym and sym.strip())
            )

        ticks_by_symbol: dict[str, dict[str, Any]] = {}
        missing_symbols: list[str] = []
        latest_overall_ts: str | None = None

        for symbol in target_symbols:
            series = _filter_and_sort_series(
                self.store.get_ticks(symbol),
                ts_keys=("timestamp_utc", "timestamp"),
                normalized_as_of=normalized_as_of,
            )
            valid_bars: list[tuple[str, dict[str, Any], float]] = []
            for ts, bar in series:
                price = _row_price(bar)
                if price is not None:
                    valid_bars.append((ts, bar, price))

            if not valid_bars:
                missing_symbols.append(symbol)
                continue

            ts, latest, close_val = valid_bars[-1]
            open_val = _safe_float(latest.get("open"))
            prev_close = valid_bars[-2][2] if len(valid_bars) > 1 else None

            baseline = prev_close if prev_close is not None else open_val
            if baseline is not None:
                bar_change: float | None = round(close_val - baseline, 6)
                bar_change_pct: float | None = (
                    round((bar_change / baseline) * 100.0, 4) if baseline != 0 else None
                )
            else:
                bar_change = None
                bar_change_pct = None

            if latest_overall_ts is None or ts > latest_overall_ts:
                latest_overall_ts = ts

            ticks_by_symbol[symbol] = {
                "symbol": symbol,
                "timestamp_utc": ts,
                "close": close_val,
                "open": open_val,
                "high": _safe_float(latest.get("high")),
                "low": _safe_float(latest.get("low")),
                "volume": _safe_float(latest.get("volume")),
                "prev_close": prev_close,
                "bar_change": bar_change,
                "bar_change_pct": bar_change_pct,
            }

        gotobi_reference_ts = (
            normalized_as_of if normalized_as_of is not None else latest_overall_ts
        )
        gotobi_session = evaluate_gotobi_session(gotobi_reference_ts).to_dict()

        return {
            "as_of_utc": latest_overall_ts,
            "requested_symbols": target_symbols,
            "symbol_count": len(ticks_by_symbol),
            "symbols": ticks_by_symbol,
            "missing_symbols": missing_symbols,
            "gotobi_session": gotobi_session,
        }

    def get_market_trend_summary(
        self,
        symbol: str = "JPY=X",
        db_path: str | None = None,
        as_of_utc: str | None = None,
        ema_period: int = DEFAULT_EMA_PERIOD,
        sma_period: int = DEFAULT_SMA_PERIOD,
    ) -> dict[str, Any]:
        """Compute rolling EMA, SMA, ATR-14, and trend classification for `symbol` up to `as_of_utc`."""
        del db_path
        normalized_as_of = _normalize_as_of_utc(as_of_utc)
        validated_ema = _validate_positive_int(ema_period, "ema_period")
        validated_sma = _validate_positive_int(sma_period, "sma_period")
        clean_symbol = (symbol or "").strip() or "JPY=X"
        fetch_limit = max(validated_ema * 5, validated_sma, 250)

        series = _filter_and_sort_series(
            self.store.get_ticks(clean_symbol),
            ts_keys=("timestamp_utc", "timestamp"),
            normalized_as_of=normalized_as_of,
        )

        valid_bars: list[tuple[str, dict[str, Any], float]] = []
        for ts, bar in series:
            price = _row_price(bar)
            if price is not None:
                valid_bars.append((ts, bar, price))
        valid_bars = valid_bars[-fetch_limit:]

        prices = [price for _, _, price in valid_bars]
        highs: list[float] = []
        lows: list[float] = []
        for _, bar, price in valid_bars:
            high_val = _safe_float(bar.get("high"))
            low_val = _safe_float(bar.get("low"))
            highs.append(high_val if (high_val is not None and high_val >= price) else price)
            lows.append(low_val if (low_val is not None and low_val <= price) else price)

        spot_price = prices[-1] if prices else None
        latest_ts = valid_bars[-1][0] if valid_bars else None
        ema_50 = compute_latest_ema(prices, validated_ema)
        sma_200 = compute_latest_sma(prices, validated_sma)
        atr_14 = (
            compute_latest_atr(highs, lows, prices, period=DEFAULT_ATR_PERIOD) if prices else None
        )
        trend = classify_market_trend(spot_price, ema_50, sma_200) if spot_price is not None else None

        return {
            "symbol": clean_symbol,
            "timestamp_utc": latest_ts,
            "as_of_utc": normalized_as_of if normalized_as_of is not None else latest_ts,
            "spot_price": spot_price,
            "ema_50": ema_50,
            "sma_200": sma_200,
            "atr_14": atr_14,
            "trend": trend,
            "bars_count": len(prices),
        }

    def get_commodity_momentum_summary(
        self,
        symbol: str = "CL=F",
        db_path: str | None = None,
        as_of_utc: str | None = None,
        period: int = DEFAULT_COMMODITY_ROC_PERIOD,
    ) -> dict[str, Any]:
        """Compute rolling commodity momentum and terms-of-trade regime for `symbol` (default `CL=F`)."""
        del db_path
        normalized_as_of = _normalize_as_of_utc(as_of_utc)
        clean_sym = (symbol or "").strip() or "CL=F"
        validated_period = _validate_positive_int(period, "period")
        fetch_limit = 250

        series = _filter_and_sort_series(
            self.store.get_ticks(clean_sym),
            ts_keys=("timestamp_utc", "timestamp"),
            normalized_as_of=normalized_as_of,
        )

        valid_bars: list[tuple[str, float]] = []
        for ts, bar in series:
            price = _row_price(bar)
            if price is not None:
                valid_bars.append((ts, price))
        valid_bars = valid_bars[-fetch_limit:]

        prices = [price for _, price in valid_bars]
        mom = compute_commodity_momentum(prices, period=validated_period)

        return {
            "symbol": clean_sym,
            "as_of_utc": (
                normalized_as_of
                if normalized_as_of is not None
                else (valid_bars[-1][0] if valid_bars else None)
            ),
            "current_price": mom["current_price"],
            "price": mom["current_price"],
            "roc_5d": mom["roc_5d"],
            "roc_5d_pct": mom["roc_5d_pct"],
            "roc_20d": mom["roc_20d"],
            "roc_20d_pct": mom["roc_20d_pct"],
            "ema_50": mom["ema_50"],
            "regime": mom["regime"],
            "bars_count": len(prices),
        }


__all__ = ["FirestoreSignalProvider"]
