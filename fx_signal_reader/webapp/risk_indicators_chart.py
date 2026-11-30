"""
1M / 3M / 6M Trend Filter (USD/JPY vs EMA-50) & Crude Oil (CL=F) Terms-of-Trade Engine.
Task P11-13: Trend Filter and Crude Oil ToT Data Engine
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Sequence

import yfinance as yf

WINDOW_DAYS: dict[str, int] = {
    "1m": 30,
    "3m": 90,
    "6m": 180,
}
EMA_PERIOD = 50
OIL_ROC_PERIOD = 5
OIL_ROC_THRESHOLD_PCT = 3.0


def compute_ema_series(values: Sequence[float], period: int = EMA_PERIOD) -> list[float]:
    """Compute exponential moving average series with alpha = 2 / (period + 1)."""
    if not values:
        return []
    alpha = 2.0 / (period + 1.0)
    ema = float(values[0])
    out = [ema]
    for raw in values[1:]:
        val = float(raw)
        ema = alpha * val + (1.0 - alpha) * ema
        out.append(ema)
    return out


def classify_oil_regime(
    price: float,
    roc_5d: float | None,
    ema_50: float,
) -> str:
    """Classify WTI Crude Oil terms-of-trade regime ('SURGING', 'PLUNGING', 'STABLE')."""
    if roc_5d is not None:
        if roc_5d >= OIL_ROC_THRESHOLD_PCT and price > ema_50:
            return "SURGING"
        if roc_5d <= -OIL_ROC_THRESHOLD_PCT and price < ema_50:
            return "PLUNGING"
    return "STABLE"


def compute_trend_for_windows(
    spot_series: Sequence[tuple[str, float]],
    *,
    as_of_date: str | None = None,
) -> dict[str, Any]:
    """Compute EMA-50 and Falling Knife veto status across full series, then slice 1m/3m/6m."""
    sorted_series = sorted(
        ((str(d)[:10], float(v)) for d, v in spot_series),
        key=lambda item: item[0],
    )
    if not sorted_series:
        empty = {"points": [], "counts": {"CLEAR": 0, "VETO": 0}, "summary": {}}
        return {
            "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "as_of_date": as_of_date or "",
            "windows": {k: dict(empty) for k in WINDOW_DAYS},
        }

    closes = [v for _, v in sorted_series]
    emas = compute_ema_series(closes, period=EMA_PERIOD)
    enriched: list[list[Any]] = []
    for (d, spot), ema in zip(sorted_series, emas):
        status = "CLEAR" if spot >= ema else "VETO"
        enriched.append([d, round(spot, 2), round(ema, 2), status])

    anchor_str = as_of_date[:10] if as_of_date else enriched[-1][0]
    anchor_dt = datetime.strptime(anchor_str, "%Y-%m-%d").date()

    windows: dict[str, Any] = {}
    for key, days in WINDOW_DAYS.items():
        cutoff_str = (anchor_dt - timedelta(days=days)).strftime("%Y-%m-%d")
        pts = [p for p in enriched if cutoff_str <= p[0] <= anchor_str]
        counts = {"CLEAR": 0, "VETO": 0}
        for p in pts:
            counts[p[3]] += 1
        summary = (
            {
                "latest_spot": pts[-1][1],
                "latest_ema50": pts[-1][2],
                "latest_status": pts[-1][3],
            }
            if pts
            else {}
        )
        windows[key] = {"points": pts, "counts": counts, "summary": summary}

    return {
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "as_of_date": anchor_str,
        "windows": windows,
    }


def compute_oil_for_windows(
    oil_series: Sequence[tuple[str, float]],
    *,
    as_of_date: str | None = None,
) -> dict[str, Any]:
    """Compute CL=F EMA-50, 5d RoC, and ToT regime across full series, then slice 1m/3m/6m."""
    sorted_series = sorted(
        ((str(d)[:10], float(v)) for d, v in oil_series),
        key=lambda item: item[0],
    )
    if not sorted_series:
        empty = {"points": [], "counts": {"SURGING": 0, "STABLE": 0, "PLUNGING": 0}, "summary": {}}
        return {
            "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "as_of_date": as_of_date or "",
            "windows": {k: dict(empty) for k in WINDOW_DAYS},
        }

    closes = [v for _, v in sorted_series]
    emas = compute_ema_series(closes, period=EMA_PERIOD)
    enriched: list[list[Any]] = []
    for idx, ((d, price), ema) in enumerate(zip(sorted_series, emas)):
        roc_5d: float | None = None
        if idx >= OIL_ROC_PERIOD and closes[idx - OIL_ROC_PERIOD] > 0:
            roc_5d = ((price - closes[idx - OIL_ROC_PERIOD]) / closes[idx - OIL_ROC_PERIOD]) * 100.0
        regime = classify_oil_regime(price, roc_5d, ema)
        enriched.append(
            [
                d,
                round(price, 2),
                round(ema, 2),
                round(roc_5d, 2) if roc_5d is not None else None,
                regime,
            ]
        )

    anchor_str = as_of_date[:10] if as_of_date else enriched[-1][0]
    anchor_dt = datetime.strptime(anchor_str, "%Y-%m-%d").date()

    windows: dict[str, Any] = {}
    for key, days in WINDOW_DAYS.items():
        cutoff_str = (anchor_dt - timedelta(days=days)).strftime("%Y-%m-%d")
        pts = [p for p in enriched if cutoff_str <= p[0] <= anchor_str]
        counts = {"SURGING": 0, "STABLE": 0, "PLUNGING": 0}
        for p in pts:
            counts[p[4]] += 1
        summary = (
            {
                "latest_price": pts[-1][1],
                "latest_ema50": pts[-1][2],
                "latest_roc_5d": pts[-1][3],
                "latest_regime": pts[-1][4],
            }
            if pts
            else {}
        )
        windows[key] = {"points": pts, "counts": counts, "summary": summary}

    return {
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "as_of_date": anchor_str,
        "windows": windows,
    }


def _fetch_yf_series(symbol: str, period: str = "1y") -> list[tuple[str, float]]:
    df = yf.Ticker(symbol).history(period=period, interval="1d", auto_adjust=False)
    if df is None or df.empty:
        return []
    close_series = df["Close"]
    if hasattr(close_series, "columns"):
        close_series = close_series.iloc[:, 0]
    series: list[tuple[str, float]] = []
    for idx, val in close_series.items():
        if val is None or val != val:
            continue
        d = idx.strftime("%Y-%m-%d") if hasattr(idx, "strftime") else str(idx)[:10]
        series.append((d, float(val)))
    return series


def fetch_trend_and_oil_history(
    period: str = "1y",
) -> tuple[list[tuple[str, float]], list[tuple[str, float]]]:
    """Fetch 1Y daily JPY=X and CL=F series for Trend Filter and Oil ToT charts."""
    return _fetch_yf_series("JPY=X", period=period), _fetch_yf_series("CL=F", period=period)
