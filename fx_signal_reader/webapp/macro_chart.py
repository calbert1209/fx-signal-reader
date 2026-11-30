"""
1M / 3M / 6M Macro Snapshot Data Engine for Telegram Mini App.
Task P11-09: Macro Snapshot Data Engine (1M / 3M / 6M)
"""

from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
from io import StringIO
import re
from typing import Any, Sequence

import requests
import yfinance as yf

MOF_JGB_CURRENT_URL = "https://www.mof.go.jp/jgbs/reference/interest_rate/jgbcm.csv"
MOF_JGB_ALL_URL = "https://www.mof.go.jp/jgbs/reference/interest_rate/data/jgbcm_all.csv"

WINDOW_DAYS: dict[str, int] = {
    "1m": 30,
    "3m": 90,
    "6m": 180,
}

_ERA_RE = re.compile(r"^([RHSrhs])(\d+)\.(\d{1,2})\.(\d{1,2})$")
_ERA_OFFSETS = {"R": 2018, "H": 1988, "S": 1925}
_CONTRACTING_THRESHOLD = -0.05


def classify_yield_bias(
    spread_10y: float,
    spread_5d_change: float | None = None,
) -> str:
    """
    Classify USD/JPY yield bias matching macro_analyst_node:
      - spread_10y > 2.0% -> BULLISH_USD (downgraded to NEUTRAL if 5d momentum is CONTRACTING)
      - 1.0% <= spread_10y <= 2.0% -> NEUTRAL
      - spread_10y < 1.0% -> BEARISH_USD
    """
    if spread_10y > 2.0:
        if spread_5d_change is not None and spread_5d_change < _CONTRACTING_THRESHOLD:
            return "NEUTRAL"
        return "BULLISH_USD"
    if spread_10y < 1.0:
        return "BEARISH_USD"
    return "NEUTRAL"


def _parse_mof_date(raw: str) -> str | None:
    text = (raw or "").strip()
    if not text:
        return None
    m = _ERA_RE.match(text)
    if m:
        era, yr, mo, dy = m.group(1).upper(), int(m.group(2)), int(m.group(3)), int(m.group(4))
        year = _ERA_OFFSETS[era] + yr
        return f"{year:04d}-{mo:02d}-{dy:02d}"
    for fmt in ("%Y/%m/%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def _parse_float(raw: str) -> float | None:
    text = (raw or "").strip()
    if not text or text in {"-", "—", "N/A", "na", "*"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def parse_mof_csv_rows(csv_content: str) -> dict[str, tuple[float | None, float | None]]:
    """Parse MoF JGB CSV content into {YYYY-MM-DD: (jp_10y, jp_2y)}."""
    result: dict[str, tuple[float | None, float | None]] = {}
    reader = csv.reader(StringIO(csv_content.lstrip("\ufeff")))
    idx_10y: int | None = None
    idx_2y: int | None = None

    for row in reader:
        if not row:
            continue
        first = row[0].strip()
        if "基準日" in first:
            header = [col.strip() for col in row]
            idx_10y = header.index("10年") if "10年" in header else None
            idx_2y = header.index("2年") if "2年" in header else None
            continue
        if idx_10y is None and idx_2y is None:
            continue
        iso_date = _parse_mof_date(first)
        if not iso_date:
            continue
        val_10y = _parse_float(row[idx_10y]) if idx_10y is not None and idx_10y < len(row) else None
        val_2y = _parse_float(row[idx_2y]) if idx_2y is not None and idx_2y < len(row) else None
        if val_10y is not None or val_2y is not None:
            result[iso_date] = (val_10y, val_2y)
    return result


def fetch_mof_jgb_history(timeout_sec: float = 15.0) -> dict[str, tuple[float | None, float | None]]:
    """Fetch public JGB 10Y and 2Y yields from Japan Ministry of Finance CSVs."""
    merged: dict[str, tuple[float | None, float | None]] = {}
    for url in (MOF_JGB_ALL_URL, MOF_JGB_CURRENT_URL):
        try:
            resp = requests.get(url, timeout=timeout_sec)
            resp.raise_for_status()
            text = resp.content.decode("cp932", errors="replace")
            merged.update(parse_mof_csv_rows(text))
        except Exception:
            continue
    return merged


def _fetch_yf_close_map(symbol: str, period: str = "1y") -> dict[str, float]:
    df = yf.Ticker(symbol).history(period=period, interval="1d", auto_adjust=False)
    if df is None or df.empty:
        return {}
    close_series = df["Close"]
    if hasattr(close_series, "columns"):
        close_series = close_series.iloc[:, 0]
    out: dict[str, float] = {}
    for idx, val in close_series.items():
        if val is None or val != val:
            continue
        d = idx.strftime("%Y-%m-%d") if hasattr(idx, "strftime") else str(idx)[:10]
        out[d] = float(val)
    return out


def fetch_macro_history(period: str = "1y") -> list[dict[str, Any]]:
    """Fetch daily US 10Y/2Y, JGB 10Y/2Y, and USD/JPY spot history."""
    us10_map = _fetch_yf_close_map("^TNX", period=period)
    us2_map = _fetch_yf_close_map("2YY=F", period=period)
    spot_map = _fetch_yf_close_map("JPY=X", period=period)
    jgb_map = fetch_mof_jgb_history()

    if not us10_map or not jgb_map:
        return []

    jgb_dates = sorted(jgb_map.keys())
    last_jp10: float | None = None
    last_jp2: float | None = None
    jgb_ptr = 0

    rows: list[dict[str, Any]] = []
    for d in sorted(us10_map.keys()):
        while jgb_ptr < len(jgb_dates) and jgb_dates[jgb_ptr] <= d:
            cand10, cand2 = jgb_map[jgb_dates[jgb_ptr]]
            if cand10 is not None:
                last_jp10 = cand10
            if cand2 is not None:
                last_jp2 = cand2
            jgb_ptr += 1

        if last_jp10 is None:
            continue
        us10 = us10_map[d]
        sp10 = round(us10 - last_jp10, 3)
        us2 = us2_map.get(d)
        sp2 = round(us2 - last_jp2, 3) if (us2 is not None and last_jp2 is not None) else None
        spot = round(spot_map[d], 2) if d in spot_map else None
        rows.append(
            {
                "d": d,
                "us10": round(us10, 3),
                "jp10": round(last_jp10, 3),
                "sp10": sp10,
                "sp2": sp2,
                "spot": spot,
            }
        )
    return rows


def compute_macro_snapshot_for_windows(
    macro_series: Sequence[dict[str, Any]],
    *,
    as_of_date: str | None = None,
) -> dict[str, Any]:
    """Compute momentum-adjusted yield bias and slice macro series into 1m, 3m, and 6m windows."""
    sorted_rows = sorted(
        (dict(r) for r in macro_series if r.get("d") and r.get("sp10") is not None),
        key=lambda item: str(item["d"])[:10],
    )
    if not sorted_rows:
        empty_win = {
            "points": [],
            "bias_counts": {"BULLISH_USD": 0, "NEUTRAL": 0, "BEARISH_USD": 0},
            "summary": {},
        }
        return {
            "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "as_of_date": as_of_date or "",
            "windows": {k: dict(empty_win) for k in WINDOW_DAYS},
        }

    # Compute 5-trading-day spread momentum across full series before window slicing
    enriched: list[list[Any]] = []
    for idx, row in enumerate(sorted_rows):
        d = str(row["d"])[:10]
        sp10 = round(float(row["sp10"]), 3)
        sp2 = round(float(row["sp2"]), 3) if row.get("sp2") is not None else None
        spot = round(float(row["spot"]), 2) if row.get("spot") is not None else None
        sp5d = (sp10 - float(sorted_rows[idx - 5]["sp10"])) if idx >= 5 else None
        bias = classify_yield_bias(sp10, sp5d)
        enriched.append([d, sp10, sp2, spot, bias])

    anchor_str = as_of_date[:10] if as_of_date else enriched[-1][0]
    anchor_dt = datetime.strptime(anchor_str, "%Y-%m-%d").date()

    windows: dict[str, Any] = {}
    for key, days in WINDOW_DAYS.items():
        cutoff_str = (anchor_dt - timedelta(days=days)).strftime("%Y-%m-%d")
        pts = [p for p in enriched if cutoff_str <= p[0] <= anchor_str]
        counts = {"BULLISH_USD": 0, "NEUTRAL": 0, "BEARISH_USD": 0}
        for p in pts:
            counts[p[4]] += 1
        summary = (
            {
                "latest_sp10": pts[-1][1],
                "latest_sp2": pts[-1][2],
                "latest_spot": pts[-1][3],
                "latest_bias": pts[-1][4],
            }
            if pts
            else {}
        )
        windows[key] = {
            "points": pts,
            "bias_counts": counts,
            "summary": summary,
        }

    return {
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "as_of_date": anchor_str,
        "windows": windows,
    }
