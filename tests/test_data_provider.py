"""Unit and parity tests for `SignalDataProvider`, `SqliteSignalProvider`, and `FirestoreSignalProvider`."""

from __future__ import annotations

import math
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from fx_signal_reader.agent.graph import ExecutionReceipt, build_signal_graph
from fx_signal_reader.agent.state import (
    ApprovalStatus,
    RiskRegime,
    TradeAction,
    TradeProposal,
    YieldBias,
)
from fx_signal_reader.cloud_runner.firestore_provider import FirestoreSignalProvider
from fx_signal_reader.cloud_runner.firestore_store import FirestoreStore
from fx_signal_reader.core import DEFAULT_SCHEMA_PATH
from fx_signal_reader.core.data_provider import SignalDataProvider, SqliteSignalProvider
from fx_signal_reader.core.normalizer import normalize_datetime_utc


# ---------------------------------------------------------------------------
# Minimal in-memory Firestore fake (no GCP credentials, no network)
# ---------------------------------------------------------------------------


class _FakeSnapshot:
    def __init__(self, data: dict[str, Any] | None) -> None:
        self._data = dict(data) if data is not None else None

    @property
    def exists(self) -> bool:
        return self._data is not None

    def to_dict(self) -> dict[str, Any] | None:
        return dict(self._data) if self._data is not None else None


class _FakeDocRef:
    def __init__(self, collection: dict[str, dict[str, Any]], doc_id: str) -> None:
        self._collection = collection
        self._doc_id = doc_id

    def get(self) -> _FakeSnapshot:
        return _FakeSnapshot(self._collection.get(self._doc_id))

    def set(self, data: dict[str, Any]) -> None:
        self._collection[self._doc_id] = dict(data)


class _FakeCollection:
    def __init__(self, storage: dict[str, dict[str, Any]]) -> None:
        self._storage = storage

    def document(self, doc_id: str) -> _FakeDocRef:
        return _FakeDocRef(self._storage, doc_id)

    def stream(self) -> list[_FakeSnapshot]:
        return [_FakeSnapshot(v) for v in self._storage.values()]

    def get(self) -> list[_FakeSnapshot]:
        return self.stream()


class _FakeFirestoreClient:
    def __init__(self) -> None:
        self._collections: dict[str, dict[str, dict[str, Any]]] = {}

    def collection(self, name: str) -> _FakeCollection:
        return _FakeCollection(self._collections.setdefault(name, {}))


def _make_store() -> FirestoreStore:
    return FirestoreStore(client=_FakeFirestoreClient())


# ---------------------------------------------------------------------------
# Shared seed dataset builders
# ---------------------------------------------------------------------------

_AS_OF_UTC = "2026-12-15T00:50:00Z"  # Dec 15 Gotobi, 09:50 JST (PRE_FIX window)
_FUTURE_TS = "2026-12-20T12:00:00Z"


def _build_seed_data() -> dict[str, Any]:
    base_dt = datetime(2026, 10, 17, 12, 0, 0, tzinfo=timezone.utc)

    # 25 daily yield spread points ending at 2026-12-14T12:00:00Z + 1 future point
    yield_points: list[dict[str, Any]] = []
    for i in range(25):
        ts = (base_dt + timedelta(days=i + 34)).strftime("%Y-%m-%dT%H:%M:%SZ")
        us_10y = round(4.05 + i * 0.02, 4)
        jp_10y = round(1.00 + i * 0.005, 4)
        us_2y = round(4.30 + i * 0.015, 4)
        jp_2y = round(0.55 + i * 0.004, 4)
        yield_points.append(
            {
                "timestamp_utc": ts,
                "us_2y": us_2y,
                "jp_2y": jp_2y,
                "spread_2y": round(us_2y - jp_2y, 4),
                "us_10y": us_10y,
                "jp_10y": jp_10y,
                "spread_10y": round(us_10y - jp_10y, 4),
                "source": "FRED+MoF",
            }
        )
    # Future yield spread point (must be excluded when as_of_utc == _AS_OF_UTC)
    yield_points.append(
        {
            "timestamp_utc": _FUTURE_TS,
            "us_2y": 5.50,
            "jp_2y": 0.20,
            "spread_2y": 5.30,
            "us_10y": 5.80,
            "jp_10y": 0.30,
            "spread_10y": 5.50,
            "source": "FUTURE",
        }
    )

    ticks_by_symbol: dict[str, list[dict[str, Any]]] = {}

    # 59 bars for JPY=X ending 2026-12-14T12:00:00Z + 1 future bar
    jpy_bars: list[dict[str, Any]] = []
    for i in range(59):
        ts = (base_dt + timedelta(days=i)).strftime("%Y-%m-%dT%H:%M:%SZ")
        close = round(149.0 + i * 0.12 + ((i % 3) - 1) * 0.05, 4)
        jpy_bars.append(
            {
                "symbol": "JPY=X",
                "timestamp_utc": ts,
                "price": close,
                "open": round(close - 0.10, 4),
                "high": round(close + 0.35, 4),
                "low": round(close - 0.30, 4),
                "volume": 1000.0 + i * 10,
            }
        )
    jpy_bars.append(
        {
            "symbol": "JPY=X",
            "timestamp_utc": _FUTURE_TS,
            "price": 175.00,
            "open": 174.00,
            "high": 176.00,
            "low": 173.50,
            "volume": 9999.0,
        }
    )
    ticks_by_symbol["JPY=X"] = jpy_bars

    # 59 bars for CL=F (surging oil momentum) + 1 future bar
    cl_bars: list[dict[str, Any]] = []
    for i in range(59):
        ts = (base_dt + timedelta(days=i)).strftime("%Y-%m-%dT%H:%M:%SZ")
        close = round(68.0 + i * 0.28, 4)
        cl_bars.append(
            {
                "symbol": "CL=F",
                "timestamp_utc": ts,
                "price": close,
                "open": round(close - 0.20, 4),
                "high": round(close + 0.50, 4),
                "low": round(close - 0.40, 4),
                "volume": 5000.0 + i * 20,
            }
        )
    cl_bars.append(
        {
            "symbol": "CL=F",
            "timestamp_utc": _FUTURE_TS,
            "price": 120.00,
            "open": 119.00,
            "high": 121.00,
            "low": 118.00,
            "volume": 9999.0,
        }
    )
    ticks_by_symbol["CL=F"] = cl_bars

    # Other core symbols (3 historical bars each + 1 future bar for ^VIX)
    other_specs = {
        "^TNX": [4.25, 4.30, 4.35],
        "^GSPC": [5950.0, 5980.0, 6010.0],
        "^N225": [38900.0, 39100.0, 39350.0],
        "^VIX": [15.5, 16.0, 15.8],
        "GC=F": [2620.0, 2635.0, 2642.0],
    }
    for sym, closes in other_specs.items():
        bars: list[dict[str, Any]] = []
        for idx, close in enumerate(closes):
            ts = (datetime(2026, 12, 12 + idx, 12, 0, 0, tzinfo=timezone.utc)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
            bars.append(
                {
                    "symbol": sym,
                    "timestamp_utc": ts,
                    "price": close,
                    "open": close - 0.5,
                    "high": close + 1.0,
                    "low": close - 1.0,
                    "volume": 2000.0 + idx * 100,
                }
            )
        if sym == "^VIX":
            bars.append(
                {
                    "symbol": sym,
                    "timestamp_utc": _FUTURE_TS,
                    "price": 45.0,
                    "open": 40.0,
                    "high": 46.0,
                    "low": 39.0,
                    "volume": 50000.0,
                }
            )
        ticks_by_symbol[sym] = bars

    macro_events = [
        {
            "event_hash": "ev_past_outside",
            "timestamp_utc": "2026-12-14T10:00:00Z",
            "currency": "USD",
            "title": "Old Retail Sales",
            "impact": "High",
            "forecast": "0.3%",
            "previous": "0.2%",
            "actual": "0.4%",
        },
        {
            "event_hash": "ev_in_window_usd_high",
            "timestamp_utc": "2026-12-15T13:30:00Z",
            "currency": "USD",
            "title": "US CPI MoM",
            "impact": "High",
            "forecast": "0.2%",
            "previous": "0.3%",
            "actual": None,
        },
        {
            "event_hash": "ev_in_window_jpy_med",
            "timestamp_utc": "2026-12-15T23:50:00Z",
            "currency": "JPY",
            "title": "Japan Trade Balance",
            "impact": "Medium",
            "forecast": "-100B",
            "previous": "-200B",
            "actual": None,
        },
        {
            "event_hash": "ev_future_outside",
            "timestamp_utc": "2026-12-19T15:00:00Z",
            "currency": "USD",
            "title": "Future FOMC",
            "impact": "High",
            "forecast": "4.50%",
            "previous": "4.50%",
            "actual": None,
        },
    ]

    news_headlines = [
        {
            "url_hash": "n_old_alert",
            "published_utc": "2026-12-12T06:00:00Z",
            "source": "Reuters",
            "title": "BoJ watching FX moves closely, says official",
            "url": "https://example.com/old",
            "matched_keywords": "watching",
        },
        {
            "url_hash": "n_recent_tier_low",
            "published_utc": "2026-12-14T20:00:00Z",
            "source": "Nikkei",
            "title": "MoF official says authorities are monitoring yen fluctuations",
            "url": "https://example.com/monitor",
            "matched_keywords": "monitoring",
        },
        {
            "url_hash": "n_recent_tier_high",
            "published_utc": "2026-12-14T23:30:00Z",
            "source": "Bloomberg",
            "title": "Japan finance minister warns of decisive action against excessive yen moves",
            "url": "https://example.com/decisive",
            "matched_keywords": "decisive action,excessive",
        },
        {
            "url_hash": "n_unmatched",
            "published_utc": "2026-12-15T00:00:00Z",
            "source": "CNBC",
            "title": "Tech stocks rally ahead of earnings",
            "url": "https://example.com/tech",
            "matched_keywords": "",
        },
        {
            "url_hash": "n_future_alert",
            "published_utc": _FUTURE_TS,
            "source": "Reuters",
            "title": "BoJ executes emergency rate check and intervenes in yen market",
            "url": "https://example.com/future",
            "matched_keywords": "rate check,intervenes",
        },
    ]

    return {
        "yield_points": yield_points,
        "ticks_by_symbol": ticks_by_symbol,
        "macro_events": macro_events,
        "news_headlines": news_headlines,
    }


def _seed_sqlite(db_path: Path, data: dict[str, Any]) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(DEFAULT_SCHEMA_PATH.read_text(encoding="utf-8"))
        conn.executemany(
            """
            INSERT INTO yield_spreads (
                timestamp_utc, us_2y, jp_2y, spread_2y, us_10y, jp_10y, spread_10y, source
            ) VALUES (
                :timestamp_utc, :us_2y, :jp_2y, :spread_2y, :us_10y, :jp_10y, :spread_10y, :source
            )
            """,
            data["yield_points"],
        )
        for bars in data["ticks_by_symbol"].values():
            conn.executemany(
                """
                INSERT INTO market_ticks (symbol, timestamp_utc, price, open, high, low, volume)
                VALUES (:symbol, :timestamp_utc, :price, :open, :high, :low, :volume)
                """,
                bars,
            )
        conn.executemany(
            """
            INSERT INTO macro_events (
                event_hash, timestamp_utc, currency, title, impact, forecast, previous, actual
            ) VALUES (
                :event_hash, :timestamp_utc, :currency, :title, :impact, :forecast, :previous, :actual
            )
            """,
            data["macro_events"],
        )
        conn.executemany(
            """
            INSERT INTO news_headlines (
                url_hash, published_utc, source, title, url, matched_keywords
            ) VALUES (
                :url_hash, :published_utc, :source, :title, :url, :matched_keywords
            )
            """,
            data["news_headlines"],
        )
        conn.commit()
    finally:
        conn.close()


def _seed_firestore(store: FirestoreStore, data: dict[str, Any]) -> None:
    store.upsert_yield_points("USD/JPY", data["yield_points"], max_points=300)
    for symbol, bars in data["ticks_by_symbol"].items():
        store.upsert_ticks(symbol, bars, max_bars=250)
    store.replace_calendar(data["macro_events"], source_used="test_seed")
    store.merge_news_items(data["news_headlines"], max_hashes=500, max_alerts=50)


def _assert_equivalent(sqlite_val: Any, fs_val: Any, path: str = "root") -> None:
    """Recursively assert matching dict key sets and equivalent values with float tolerance."""
    if isinstance(sqlite_val, dict):
        assert isinstance(fs_val, dict), f"{path}: expected dict, got {type(fs_val).__name__}"
        assert set(sqlite_val.keys()) == set(fs_val.keys()), (
            f"{path}: key mismatch sqlite={sorted(sqlite_val.keys())} vs firestore={sorted(fs_val.keys())}"
        )
        for key in sqlite_val:
            _assert_equivalent(sqlite_val[key], fs_val[key], path=f"{path}.{key}")
    elif isinstance(sqlite_val, list):
        assert isinstance(fs_val, list), f"{path}: expected list, got {type(fs_val).__name__}"
        assert len(sqlite_val) == len(fs_val), (
            f"{path}: length mismatch sqlite={len(sqlite_val)} vs firestore={len(fs_val)}"
        )
        for idx, (s_item, f_item) in enumerate(zip(sqlite_val, fs_val)):
            _assert_equivalent(s_item, f_item, path=f"{path}[{idx}]")
    elif isinstance(sqlite_val, float) and isinstance(fs_val, float):
        assert math.isclose(sqlite_val, fs_val, rel_tol=1e-9, abs_tol=1e-9), (
            f"{path}: float mismatch sqlite={sqlite_val} vs firestore={fs_val}"
        )
    else:
        assert sqlite_val == fs_val, f"{path}: value mismatch sqlite={sqlite_val!r} vs firestore={fs_val!r}"


# ---------------------------------------------------------------------------
# 1. Protocol conformance
# ---------------------------------------------------------------------------


def test_protocol_conformance() -> None:
    store = _make_store()
    sqlite_provider = SqliteSignalProvider()
    firestore_provider = FirestoreSignalProvider(store)

    assert isinstance(sqlite_provider, SignalDataProvider)
    assert isinstance(firestore_provider, SignalDataProvider)


# ---------------------------------------------------------------------------
# 2. Parity test across all 6 SignalDataProvider methods
# ---------------------------------------------------------------------------


def test_sqlite_firestore_parity_all_methods(tmp_path: Path) -> None:
    data = _build_seed_data()
    db_path = tmp_path / "parity.db"
    _seed_sqlite(db_path, data)

    store = _make_store()
    _seed_firestore(store, data)

    sq = SqliteSignalProvider(db_path=str(db_path))
    fs = FirestoreSignalProvider(store)

    # 1. get_latest_yield_spread
    _assert_equivalent(
        sq.get_latest_yield_spread(as_of_utc=_AS_OF_UTC),
        fs.get_latest_yield_spread(as_of_utc=_AS_OF_UTC),
        path="get_latest_yield_spread",
    )

    # 2. get_upcoming_macro_events (unfiltered and filtered)
    _assert_equivalent(
        sq.get_upcoming_macro_events(as_of_utc=_AS_OF_UTC),
        fs.get_upcoming_macro_events(as_of_utc=_AS_OF_UTC),
        path="get_upcoming_macro_events(all)",
    )
    _assert_equivalent(
        sq.get_upcoming_macro_events(currency="USD", impact="High", as_of_utc=_AS_OF_UTC),
        fs.get_upcoming_macro_events(currency="USD", impact="High", as_of_utc=_AS_OF_UTC),
        path="get_upcoming_macro_events(usd_high)",
    )

    # 3. get_recent_mof_alerts (default, lookback_hours, min_tier)
    _assert_equivalent(
        sq.get_recent_mof_alerts(min_tier=1, as_of_utc=_AS_OF_UTC),
        fs.get_recent_mof_alerts(min_tier=1, as_of_utc=_AS_OF_UTC),
        path="get_recent_mof_alerts(min_tier=1)",
    )
    _assert_equivalent(
        sq.get_recent_mof_alerts(min_tier=2, lookback_hours=24, as_of_utc=_AS_OF_UTC),
        fs.get_recent_mof_alerts(min_tier=2, lookback_hours=24, as_of_utc=_AS_OF_UTC),
        path="get_recent_mof_alerts(min_tier=2,lookback=24)",
    )

    # 4. get_market_ticks_summary (default core symbols + custom with missing symbol)
    _assert_equivalent(
        sq.get_market_ticks_summary(as_of_utc=_AS_OF_UTC),
        fs.get_market_ticks_summary(as_of_utc=_AS_OF_UTC),
        path="get_market_ticks_summary(core)",
    )
    _assert_equivalent(
        sq.get_market_ticks_summary(symbols=["JPY=X", "CL=F", "MISSING=X"], as_of_utc=_AS_OF_UTC),
        fs.get_market_ticks_summary(symbols=["JPY=X", "CL=F", "MISSING=X"], as_of_utc=_AS_OF_UTC),
        path="get_market_ticks_summary(custom)",
    )

    # 5. get_market_trend_summary
    _assert_equivalent(
        sq.get_market_trend_summary(symbol="JPY=X", as_of_utc=_AS_OF_UTC),
        fs.get_market_trend_summary(symbol="JPY=X", as_of_utc=_AS_OF_UTC),
        path="get_market_trend_summary(JPY=X)",
    )

    # 6. get_commodity_momentum_summary
    _assert_equivalent(
        sq.get_commodity_momentum_summary(symbol="CL=F", as_of_utc=_AS_OF_UTC),
        fs.get_commodity_momentum_summary(symbol="CL=F", as_of_utc=_AS_OF_UTC),
        path="get_commodity_momentum_summary(CL=F)",
    )


# ---------------------------------------------------------------------------
# 3. Empty buffer handling
# ---------------------------------------------------------------------------


def test_firestore_provider_empty_buffers() -> None:
    fs = FirestoreSignalProvider(_make_store())

    spread = fs.get_latest_yield_spread()
    assert spread["timestamp_utc"] is None
    assert spread["spread_10y"] is None
    assert spread["spread_2y"] is None
    assert spread["spot_price"] is None
    assert spread["momentum"] is None

    events = fs.get_upcoming_macro_events()
    assert events == []

    alerts = fs.get_recent_mof_alerts()
    assert alerts == []

    ticks = fs.get_market_ticks_summary()
    assert ticks["as_of_utc"] is None
    assert ticks["symbol_count"] == 0
    assert ticks["symbols"] == {}
    assert len(ticks["missing_symbols"]) == len(ticks["requested_symbols"])
    assert isinstance(ticks["gotobi_session"], dict)

    trend = fs.get_market_trend_summary(symbol="JPY=X")
    assert trend["symbol"] == "JPY=X"
    assert trend["spot_price"] is None
    assert trend["ema_50"] is None
    assert trend["sma_200"] is None
    assert trend["atr_14"] is None
    assert trend["trend"] is None
    assert trend["bars_count"] == 0

    commodity = fs.get_commodity_momentum_summary(symbol="CL=F")
    assert commodity["symbol"] == "CL=F"
    assert commodity["current_price"] is None
    assert commodity["roc_5d"] is None
    assert commodity["roc_20d"] is None
    assert commodity["ema_50"] is None
    assert commodity["bars_count"] == 0


# ---------------------------------------------------------------------------
# 4. Strict as_of_utc filtering (no look-ahead leakage)
# ---------------------------------------------------------------------------


def test_firestore_provider_as_of_utc_excludes_future_data() -> None:
    data = _build_seed_data()
    store = _make_store()
    _seed_firestore(store, data)
    fs = FirestoreSignalProvider(store)

    spread = fs.get_latest_yield_spread(as_of_utc=_AS_OF_UTC)
    assert spread["timestamp_utc"] is not None
    assert spread["timestamp_utc"] <= _AS_OF_UTC
    assert spread["source"] != "FUTURE"
    assert spread["usdjpy_spot"] < 170.0

    events = fs.get_upcoming_macro_events(as_of_utc=_AS_OF_UTC, past_hours=4, future_hours=48)
    event_hashes = {ev["event_hash"] for ev in events}
    assert event_hashes == {"ev_in_window_usd_high", "ev_in_window_jpy_med"}

    alerts = fs.get_recent_mof_alerts(min_tier=1, as_of_utc=_AS_OF_UTC)
    alert_hashes = {a["url_hash"] for a in alerts}
    assert "n_future_alert" not in alert_hashes
    assert "n_unmatched" not in alert_hashes
    assert all(a["published_utc"] <= _AS_OF_UTC for a in alerts)

    ticks = fs.get_market_ticks_summary(symbols=["JPY=X", "^VIX", "CL=F"], as_of_utc=_AS_OF_UTC)
    assert ticks["symbols"]["JPY=X"]["close"] < 170.0
    assert ticks["symbols"]["^VIX"]["close"] < 20.0
    assert ticks["symbols"]["CL=F"]["close"] < 100.0
    assert all(bar["timestamp_utc"] <= _AS_OF_UTC for bar in ticks["symbols"].values())

    trend = fs.get_market_trend_summary(symbol="JPY=X", as_of_utc=_AS_OF_UTC)
    assert trend["timestamp_utc"] is not None
    assert trend["timestamp_utc"] <= _AS_OF_UTC
    assert trend["spot_price"] < 170.0
    assert trend["bars_count"] == 59

    commodity = fs.get_commodity_momentum_summary(symbol="CL=F", as_of_utc=_AS_OF_UTC)
    assert commodity["current_price"] < 100.0
    assert commodity["bars_count"] == 59


# ---------------------------------------------------------------------------
# 5. LangGraph integration with FirestoreSignalProvider & ledger_writer
# ---------------------------------------------------------------------------


def test_langgraph_runs_with_firestore_provider_without_sqlite_or_jsonl(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def _forbid_sqlite_connect(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("sqlite3.connect must not be called when using FirestoreSignalProvider")

    monkeypatch.setattr(sqlite3, "connect", _forbid_sqlite_connect)

    data = _build_seed_data()
    store = _make_store()
    _seed_firestore(store, data)

    captured: list[ExecutionReceipt] = []
    ledger_path = tmp_path / "should_not_exist_paper_trades.jsonl"

    graph = build_signal_graph(
        data_provider=FirestoreSignalProvider(store),
        ledger_path=ledger_path,
        ledger_writer=captured.append,
        interrupt_on_actionable=False,
        point_in_time=True,
    )

    result = graph.invoke(
        {
            "run_id": "test-fs-graph-001",
            "timestamp_utc": _AS_OF_UTC,
            "pair": "USD/JPY",
            "audit_log": [],
        },
        config={"configurable": {"thread_id": "fs-thread-001"}},
    )

    audit_entries = result.get("audit_log", [])
    assert any("macro_analyst" in entry for entry in audit_entries)
    assert any("risk_committee" in entry for entry in audit_entries)
    assert any("human_approval_gate" in entry for entry in audit_entries)
    assert result.get("macro_assessment") is not None
    assert result.get("risk_assessment") is not None
    assert result.get("trade_proposal") is not None
    assert result.get("execution_receipt") is not None
    assert not ledger_path.exists()

    # Also verify ledger_writer captures ExecutionReceipt when paper_execution approves an order.
    from fx_signal_reader.agent.graph import paper_execution_node

    proposal = TradeProposal(
        proposal_id="PROP-FS-TEST",
        timestamp_utc=normalize_datetime_utc(_AS_OF_UTC, fallback_now=False),
        pair="USD/JPY",
        action=TradeAction.BUY,
        entry_price=155.50,
        stop_loss=154.50,
        take_profit=157.50,
        position_size_units=10000,
        rationale="Unit test approved execution",
        macro_bias=YieldBias.BULLISH,
        risk_regime=RiskRegime.RISK_ON,
        intervention_risk_score=15.0,
    )
    exec_result = paper_execution_node(
        {
            "run_id": "test-fs-graph-002",
            "spot_price": 155.50,
            "approval_status": ApprovalStatus.APPROVED.value,
            "trade_proposal": proposal.model_dump(mode="json"),
        },
        ledger_path=ledger_path,
        write_ledger=True,
        data_provider=FirestoreSignalProvider(store),
        ledger_writer=captured.append,
    )
    assert len(captured) == 1
    assert isinstance(captured[0], ExecutionReceipt)
    assert captured[0].status == "EXECUTED"
    assert exec_result["execution_receipt"]["order_id"] == captured[0].order_id
    assert not ledger_path.exists()
