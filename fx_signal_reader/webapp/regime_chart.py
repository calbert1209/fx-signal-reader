"""
Static 1M / 3M / 6M VIX Regime Span Data Engine & GitHub Pages Builder.
Task P11-04: Static Regime Data Engine and Page Builder
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any, Sequence

import yfinance as yf

from fx_signal_reader.webapp.macro_chart import (
    compute_macro_snapshot_for_windows,
    fetch_macro_history,
)
from fx_signal_reader.webapp.risk_indicators_chart import (
    compute_oil_for_windows,
    compute_trend_for_windows,
    fetch_trend_and_oil_history,
)

TEMPLATE_PATH = Path(__file__).resolve().parent / "templates" / "regime_chart.html"

WINDOW_DAYS: dict[str, int] = {
    "1m": 30,
    "3m": 90,
    "6m": 180,
}


def classify_vix_regime(vix: float) -> str:
    """Classify VIX close using project RiskRegime thresholds (<18 RISK_ON, 18-25 TRANSITIONAL, >=25 RISK_OFF)."""
    if vix < 18.0:
        return "RISK_ON"
    if vix < 25.0:
        return "TRANSITIONAL"
    return "RISK_OFF"


def compute_regime_spans(vix_series: Sequence[tuple[str, float]]) -> dict[str, Any]:
    """Compute regime counts, contiguous spans, transition count, and longest spans for sorted (date, vix) points."""
    counts: dict[str, int] = {"RISK_ON": 0, "TRANSITIONAL": 0, "RISK_OFF": 0}
    spans: list[list[Any]] = []
    points: list[list[Any]] = []
    longest: dict[str, int] = {"RISK_ON": 0, "TRANSITIONAL": 0, "RISK_OFF": 0}

    for date_str, raw_vix in vix_series:
        vix = round(float(raw_vix), 2)
        regime = classify_vix_regime(vix)
        counts[regime] += 1
        points.append([date_str, vix, regime])

        if spans and spans[-1][0] == regime:
            spans[-1][2] = date_str
            spans[-1][3] += 1
        else:
            spans.append([regime, date_str, date_str, 1])

        if spans[-1][3] > longest[regime]:
            longest[regime] = spans[-1][3]

    transitions = max(0, len(spans) - 1)
    return {
        "counts": counts,
        "spans": spans,
        "points": points,
        "transitions": transitions,
        "longest": longest,
    }


def compute_regime_spans_for_windows(
    vix_series: Sequence[tuple[str, float]],
    *,
    as_of_date: str | None = None,
) -> dict[str, Any]:
    """Slice sorted (YYYY-MM-DD, vix) data into 1m, 3m, and 6m windows and compute regime spans for each."""
    sorted_series = sorted(
        ((str(d)[:10], float(v)) for d, v in vix_series),
        key=lambda item: item[0],
    )
    if not sorted_series:
        empty = compute_regime_spans([])
        return {
            "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "as_of_date": as_of_date or "",
            "windows": {key: empty for key in WINDOW_DAYS},
        }

    anchor_str = as_of_date[:10] if as_of_date else sorted_series[-1][0]
    anchor_dt = datetime.strptime(anchor_str, "%Y-%m-%d").date()

    windows: dict[str, Any] = {}
    for key, days in WINDOW_DAYS.items():
        cutoff_str = (anchor_dt - timedelta(days=days)).strftime("%Y-%m-%d")
        sliced = [(d, v) for d, v in sorted_series if cutoff_str <= d <= anchor_str]
        windows[key] = compute_regime_spans(sliced)

    return {
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "as_of_date": anchor_str,
        "windows": windows,
    }


def fetch_vix_history(period: str = "1y") -> list[tuple[str, float]]:
    """Fetch daily ^VIX closing prices from Yahoo Finance."""
    ticker = yf.Ticker("^VIX")
    df = ticker.history(period=period, interval="1d", auto_adjust=False)
    if df is None or df.empty:
        return []

    close_series = df["Close"]
    if hasattr(close_series, "columns"):
        close_series = close_series.iloc[:, 0]

    series: list[tuple[str, float]] = []
    for idx, val in close_series.items():
        if val is None or val != val:  # NaN check
            continue
        date_str = idx.strftime("%Y-%m-%d") if hasattr(idx, "strftime") else str(idx)[:10]
        series.append((date_str, float(val)))
    return series


def build_regime_pages_site(
    output_dir: str | Path,
    *,
    vix_series: Sequence[tuple[str, float]] | None = None,
    macro_series: Sequence[dict[str, Any]] | None = None,
    trend_series: Sequence[tuple[str, float]] | None = None,
    oil_series: Sequence[tuple[str, float]] | None = None,
    period: str = "1y",
    template_path: str | Path = TEMPLATE_PATH,
) -> Path:
    """Build static GitHub Pages output directory containing `index.html` and `regime_spans.json`."""
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    data_series = list(vix_series) if vix_series is not None else fetch_vix_history(period=period)
    payload = compute_regime_spans_for_windows(data_series)

    if macro_series is not None:
        macro_data = list(macro_series)
    elif vix_series is None:
        try:
            macro_data = fetch_macro_history(period=period)
        except Exception:
            macro_data = []
    else:
        macro_data = []
    payload["macro"] = compute_macro_snapshot_for_windows(macro_data)

    if trend_series is not None or oil_series is not None:
        t_data = list(trend_series) if trend_series is not None else []
        o_data = list(oil_series) if oil_series is not None else []
    elif vix_series is None:
        try:
            t_data, o_data = fetch_trend_and_oil_history(period=period)
        except Exception:
            t_data, o_data = [], []
    else:
        t_data, o_data = [], []

    payload["trend"] = compute_trend_for_windows(t_data)
    payload["oil"] = compute_oil_for_windows(o_data)

    json_path = out_path / "regime_spans.json"
    json_path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")

    template_html = Path(template_path).read_text(encoding="utf-8")
    inline_script = f"<script>window.__INITIAL_DATA__ = {json.dumps(payload, separators=(',', ':'))};</script>"
    rendered_html = template_html.replace("<!-- __INITIAL_DATA__ -->", inline_script)

    index_path = out_path / "index.html"
    index_path.write_text(rendered_html, encoding="utf-8")
    return out_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build static 1M/3M/6M VIX regime span pages for Telegram Mini App."
    )
    parser.add_argument(
        "--out",
        type=str,
        default="_site",
        help="Output directory for index.html and regime_spans.json (default: _site)",
    )
    parser.add_argument(
        "--period",
        type=str,
        default="1y",
        help="yfinance history period to fetch (default: 1y)",
    )
    args = parser.parse_args(argv)
    out = build_regime_pages_site(args.out, period=args.period)
    print(f"Built Telegram Mini App regime chart site in {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
