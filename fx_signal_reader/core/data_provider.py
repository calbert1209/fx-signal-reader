"""
Read-only data provider protocol and default SQLite implementation for the
FX Signal Reader specialist agent nodes.

Decouples `agent/nodes.py` from `mcp/server.py` so the exact same LangGraph
nodes can execute against either the local SQLite database (`SqliteSignalProvider`)
or an alternate backend such as Firestore (`FirestoreSignalProvider`).

Importing this module does NOT eagerly import `mcp` or `sqlite3`.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from fx_signal_reader.core.indicators import (
    DEFAULT_COMMODITY_ROC_PERIOD,
    DEFAULT_EMA_PERIOD,
    DEFAULT_SMA_PERIOD,
)


@runtime_checkable
class SignalDataProvider(Protocol):
    """Read-only query protocol consumed by `macro_analyst_node` and `risk_committee_node`."""

    def get_latest_yield_spread(
        self,
        db_path: str | None = None,
        as_of_utc: str | None = None,
        spot_symbol: str = "JPY=X",
    ) -> dict[str, Any]: ...

    def get_upcoming_macro_events(
        self,
        currency: str | None = None,
        impact: str | None = None,
        limit: int = 20,
        db_path: str | None = None,
        as_of_utc: str | None = None,
        past_hours: int = 4,
        future_hours: int = 48,
    ) -> list[dict[str, Any]]: ...

    def get_recent_mof_alerts(
        self,
        min_tier: int = 1,
        limit: int = 20,
        db_path: str | None = None,
        as_of_utc: str | None = None,
        lookback_hours: int | None = None,
    ) -> list[dict[str, Any]]: ...

    def get_market_ticks_summary(
        self,
        symbols: list[str] | None = None,
        db_path: str | None = None,
        as_of_utc: str | None = None,
    ) -> dict[str, Any]: ...

    def get_market_trend_summary(
        self,
        symbol: str = "JPY=X",
        db_path: str | None = None,
        as_of_utc: str | None = None,
        ema_period: int = DEFAULT_EMA_PERIOD,
        sma_period: int = DEFAULT_SMA_PERIOD,
    ) -> dict[str, Any]: ...

    def get_commodity_momentum_summary(
        self,
        symbol: str = "CL=F",
        db_path: str | None = None,
        as_of_utc: str | None = None,
        period: int = DEFAULT_COMMODITY_ROC_PERIOD,
    ) -> dict[str, Any]: ...


class SqliteSignalProvider:
    """Default `SignalDataProvider` delegating lazily to `fx_signal_reader.mcp.server`."""

    def __init__(self, db_path: str | None = None) -> None:
        self.db_path = db_path

    def get_latest_yield_spread(
        self,
        db_path: str | None = None,
        as_of_utc: str | None = None,
        spot_symbol: str = "JPY=X",
    ) -> dict[str, Any]:
        from fx_signal_reader.mcp.server import get_latest_yield_spread

        return get_latest_yield_spread(
            db_path=db_path if db_path is not None else self.db_path,
            as_of_utc=as_of_utc,
            spot_symbol=spot_symbol,
        )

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
        from fx_signal_reader.mcp.server import get_upcoming_macro_events

        return get_upcoming_macro_events(
            currency=currency,
            impact=impact,
            limit=limit,
            db_path=db_path if db_path is not None else self.db_path,
            as_of_utc=as_of_utc,
            past_hours=past_hours,
            future_hours=future_hours,
        )

    def get_recent_mof_alerts(
        self,
        min_tier: int = 1,
        limit: int = 20,
        db_path: str | None = None,
        as_of_utc: str | None = None,
        lookback_hours: int | None = None,
    ) -> list[dict[str, Any]]:
        from fx_signal_reader.mcp.server import get_recent_mof_alerts

        return get_recent_mof_alerts(
            min_tier=min_tier,
            limit=limit,
            db_path=db_path if db_path is not None else self.db_path,
            as_of_utc=as_of_utc,
            lookback_hours=lookback_hours,
        )

    def get_market_ticks_summary(
        self,
        symbols: list[str] | None = None,
        db_path: str | None = None,
        as_of_utc: str | None = None,
    ) -> dict[str, Any]:
        from fx_signal_reader.mcp.server import get_market_ticks_summary

        return get_market_ticks_summary(
            symbols=symbols,
            db_path=db_path if db_path is not None else self.db_path,
            as_of_utc=as_of_utc,
        )

    def get_market_trend_summary(
        self,
        symbol: str = "JPY=X",
        db_path: str | None = None,
        as_of_utc: str | None = None,
        ema_period: int = DEFAULT_EMA_PERIOD,
        sma_period: int = DEFAULT_SMA_PERIOD,
    ) -> dict[str, Any]:
        from fx_signal_reader.mcp.server import get_market_trend_summary

        return get_market_trend_summary(
            symbol=symbol,
            db_path=db_path if db_path is not None else self.db_path,
            as_of_utc=as_of_utc,
            ema_period=ema_period,
            sma_period=sma_period,
        )

    def get_commodity_momentum_summary(
        self,
        symbol: str = "CL=F",
        db_path: str | None = None,
        as_of_utc: str | None = None,
        period: int = DEFAULT_COMMODITY_ROC_PERIOD,
    ) -> dict[str, Any]:
        from fx_signal_reader.mcp.server import get_commodity_momentum_summary

        return get_commodity_momentum_summary(
            symbol=symbol,
            db_path=db_path if db_path is not None else self.db_path,
            as_of_utc=as_of_utc,
            period=period,
        )


__all__ = [
    "SignalDataProvider",
    "SqliteSignalProvider",
]
