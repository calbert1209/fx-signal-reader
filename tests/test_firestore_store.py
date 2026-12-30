"""Unit tests for FirestoreStore and CloudRunnerConfig using an in-memory fake client."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from fx_signal_reader.agent.graph import ExecutionReceipt
from fx_signal_reader.agent.state import ApprovalStatus, TradeAction
from fx_signal_reader.cloud_runner.config import CloudRunnerConfig, default_regime_overrides
from fx_signal_reader.cloud_runner.firestore_store import (
    DEFAULT_RUNTIME_STATE,
    FirestoreStore,
)


class _FakeSnapshot:
    def __init__(self, doc_id: str, data: dict[str, Any] | None) -> None:
        self.id = doc_id
        self._data = None if data is None else dict(data)
        self.exists = data is not None

    def to_dict(self) -> dict[str, Any] | None:
        return None if self._data is None else dict(self._data)


class _FakeDocumentRef:
    def __init__(self, client: _FakeFirestoreClient, collection: str, doc_id: str) -> None:
        self._client = client
        self._collection = collection
        self.id = doc_id

    def get(self) -> _FakeSnapshot:
        data = self._client.docs.get(self._collection, {}).get(self.id)
        return _FakeSnapshot(self.id, data)

    def set(self, data: dict[str, Any], merge: bool = False) -> None:
        self._client.set_calls += 1
        col_store = self._client.docs.setdefault(self._collection, {})
        if merge and self.id in col_store:
            merged = dict(col_store[self.id])
            merged.update(dict(data))
            col_store[self.id] = merged
        else:
            col_store[self.id] = dict(data)

    def update(self, data: dict[str, Any]) -> None:
        self._client.update_calls += 1
        col_store = self._client.docs.setdefault(self._collection, {})
        if self.id not in col_store:
            raise KeyError(f"Document {self._collection}/{self.id} does not exist")
        updated = dict(col_store[self.id])
        updated.update(dict(data))
        col_store[self.id] = updated


class _FakeQuery:
    def __init__(
        self,
        snapshots: list[_FakeSnapshot],
        field: str,
        descending: bool = False,
        limit_n: int | None = None,
    ) -> None:
        self._snapshots = snapshots
        self._field = field
        self._descending = descending
        self._limit_n = limit_n

    def limit(self, n: int) -> _FakeQuery:
        return _FakeQuery(self._snapshots, self._field, self._descending, limit_n=n)

    def stream(self) -> list[_FakeSnapshot]:
        ordered = sorted(
            self._snapshots,
            key=lambda s: str((s.to_dict() or {}).get(self._field) or ""),
            reverse=self._descending,
        )
        if self._limit_n is not None:
            ordered = ordered[: self._limit_n]
        return ordered


class _FakeCollectionRef:
    def __init__(self, client: _FakeFirestoreClient, name: str) -> None:
        self._client = client
        self._name = name

    def document(self, doc_id: str) -> _FakeDocumentRef:
        return _FakeDocumentRef(self._client, self._name, doc_id)

    def stream(self) -> list[_FakeSnapshot]:
        col_store = self._client.docs.get(self._name, {})
        return [_FakeSnapshot(doc_id, data) for doc_id, data in col_store.items()]

    def order_by(self, field: str, direction: str = "ASCENDING") -> _FakeQuery:
        descending = str(direction).upper() == "DESCENDING"
        return _FakeQuery(self.stream(), field=field, descending=descending)


class _FakeFirestoreClient:
    def __init__(self) -> None:
        self.docs: dict[str, dict[str, dict[str, Any]]] = {}
        self.set_calls = 0
        self.update_calls = 0

    @property
    def write_count(self) -> int:
        return self.set_calls + self.update_calls

    def reset_counts(self) -> None:
        self.set_calls = 0
        self.update_calls = 0

    def collection(self, name: str) -> _FakeCollectionRef:
        return _FakeCollectionRef(self, name)


@pytest.fixture()
def fake_client() -> _FakeFirestoreClient:
    return _FakeFirestoreClient()


@pytest.fixture()
def store(fake_client: _FakeFirestoreClient) -> FirestoreStore:
    return FirestoreStore(client=fake_client)


class TestUpsertTicks:
    def test_deduplicates_sorts_ascending_and_sanitizes_doc_id(
        self, store: FirestoreStore, fake_client: _FakeFirestoreClient
    ) -> None:
        bars = [
            {"timestamp_utc": "2026-12-30T10:02:00Z", "close": 155.20},
            {"timestamp_utc": "2026-12-30T10:00:00Z", "close": 155.00},
            {"timestamp_utc": "2026-12-30T10:01:00Z", "close": 155.10},
        ]
        result = store.upsert_ticks("USD/JPY", bars)

        assert [b["timestamp_utc"] for b in result] == [
            "2026-12-30T10:00:00Z",
            "2026-12-30T10:01:00Z",
            "2026-12-30T10:02:00Z",
        ]
        assert fake_client.write_count == 1
        assert "USD_JPY" in fake_client.docs["live_ticks"]
        assert "USD/JPY" not in fake_client.docs["live_ticks"]
        assert fake_client.docs["live_ticks"]["USD_JPY"]["symbol"] == "USD/JPY"

        # Deduplicate existing timestamp with updated close
        updated = store.upsert_ticks(
            "USD/JPY",
            [
                {"timestamp_utc": "2026-12-30T10:01:00Z", "close": 155.99},
                {"timestamp_utc": "2026-12-30T10:03:00Z", "close": 155.30},
            ],
        )
        assert len(updated) == 4
        assert updated[1]["close"] == 155.99
        assert updated[-1]["timestamp_utc"] == "2026-12-30T10:03:00Z"
        assert store.get_ticks("USD/JPY") == updated

    def test_trims_tail_to_max_bars_250(self, store: FirestoreStore) -> None:
        bars = [
            {"timestamp_utc": f"2026-12-30T{i // 60:02d}:{i % 60:02d}:00Z", "close": float(i)}
            for i in range(280)
        ]
        result = store.upsert_ticks("USD/JPY", bars)

        assert len(result) == 250
        assert result[0]["close"] == 30.0
        assert result[-1]["close"] == 279.0

    def test_empty_bars_performs_zero_writes(
        self, store: FirestoreStore, fake_client: _FakeFirestoreClient
    ) -> None:
        assert store.upsert_ticks("USD/JPY", []) == []
        assert fake_client.write_count == 0


class TestUpsertYieldHistory:
    def test_deduplicates_sorts_and_sanitizes_pair_doc_id(
        self, store: FirestoreStore, fake_client: _FakeFirestoreClient
    ) -> None:
        points = [
            {"date": "2026-12-28", "spread_10y": 3.10},
            {"date": "2026-12-26", "spread_10y": 3.00},
            {"date": "2026-12-27", "spread_10y": 3.05},
        ]
        result = store.upsert_yield_points("USD/JPY", points)

        assert [p["date"] for p in result] == ["2026-12-26", "2026-12-27", "2026-12-28"]
        assert "USD_JPY" in fake_client.docs["yield_history"]
        assert "USD/JPY" not in fake_client.docs["yield_history"]
        assert fake_client.write_count == 1

        # upsert_yield_point updates existing key cleanly
        after_single = store.upsert_yield_point("USD/JPY", {"date": "2026-12-27", "spread_10y": 3.25})
        assert len(after_single) == 3
        assert after_single[1]["spread_10y"] == 3.25
        assert store.get_yield_history("USD/JPY") == after_single

    def test_trims_tail_to_max_points_300(self, store: FirestoreStore) -> None:
        points = [
            {"timestamp_utc": f"2026-01-01T{i // 60:02d}:{i % 60:02d}:00Z", "spread_10y": float(i)}
            for i in range(340)
        ]
        result = store.upsert_yield_points("USD/JPY", points)

        assert len(result) == 300
        assert result[0]["spread_10y"] == 40.0
        assert result[-1]["spread_10y"] == 339.0

    def test_empty_points_performs_zero_writes(
        self, store: FirestoreStore, fake_client: _FakeFirestoreClient
    ) -> None:
        assert store.upsert_yield_points("USD/JPY", []) == []
        assert fake_client.write_count == 0


class TestMergeNewsItems:
    def test_writes_first_unseen_batch_then_skips_duplicates_with_zero_writes(
        self, store: FirestoreStore, fake_client: _FakeFirestoreClient
    ) -> None:
        batch = [
            {"url_hash": "hash-1", "title": "BOJ holds rates", "is_intervention_alert": True, "tier": 2},
            {"url_hash": "hash-2", "title": "Fed comments on yields", "is_intervention_alert": False},
        ]

        assert store.merge_news_items(batch) is True
        assert fake_client.write_count == 1

        fake_client.reset_counts()
        assert store.merge_news_items(batch) is False
        assert fake_client.write_count == 0

        assert store.merge_news_items([]) is False
        assert fake_client.write_count == 0

        assert store.merge_news_items([{"title": "missing hash"}]) is False
        assert fake_client.write_count == 0

        # New hash triggers a write; only flagged items enter alerts
        assert store.merge_news_items(
            batch + [{"url_hash": "hash-3", "title": "MoF warns", "matched_keywords": "intervention"}]
        ) is True
        assert fake_client.write_count == 1
        window = store.get_news_window()
        assert window["seen_hashes"] == ["hash-1", "hash-2", "hash-3"]
        assert [a["url_hash"] for a in window["alerts"]] == ["hash-1", "hash-3"]

    def test_trims_seen_hashes_to_500_and_alerts_to_50(self, store: FirestoreStore) -> None:
        items = [
            {"url_hash": f"h-{i:04d}", "title": f"News {i}", "is_intervention_alert": True}
            for i in range(560)
        ]

        assert store.merge_news_items(items) is True
        window = store.get_news_window()

        assert len(window["seen_hashes"]) == 500
        assert window["seen_hashes"][0] == "h-0060"
        assert window["seen_hashes"][-1] == "h-0559"

        assert len(window["alerts"]) == 50
        assert window["alerts"][0]["url_hash"] == "h-0510"
        assert window["alerts"][-1]["url_hash"] == "h-0559"


class TestCalendar:
    def test_get_calendar_empty_then_replace_stores_events_and_metadata(
        self, store: FirestoreStore, fake_client: _FakeFirestoreClient
    ) -> None:
        assert store.get_calendar() == []

        events = [
            {"event_id": "nfp", "currency": "USD", "impact": "HIGH"},
            {"event_id": "boj", "currency": "JPY", "impact": "HIGH"},
        ]
        store.replace_calendar(
            events,
            source_used="forexfactory",
            updated_at_utc="2026-12-30T00:05:00Z",
        )

        assert store.get_calendar() == events
        raw_doc = fake_client.docs["calendar"]["active_week"]
        assert raw_doc["source_used"] == "forexfactory"
        assert raw_doc["updated_at_utc"] == "2026-12-30T00:05:00Z"


class TestRuntimeState:
    def test_defaults_when_empty_and_partial_patch_merge(self, store: FirestoreStore) -> None:
        initial = store.load_runtime_state()
        assert initial == DEFAULT_RUNTIME_STATE
        assert initial is not DEFAULT_RUNTIME_STATE

        after_first = store.save_runtime_state({"daily_summary_time_jst": "08:30"})
        assert after_first["daily_summary_time_jst"] == "08:30"
        assert after_first["daily_summary_enabled"] is True
        assert after_first["last_ticks_run_utc"] is None

        after_second = store.save_runtime_state({"last_ticks_run_utc": "2026-12-30T10:15:00Z"})
        assert after_second["daily_summary_time_jst"] == "08:30"
        assert after_second["last_ticks_run_utc"] == "2026-12-30T10:15:00Z"
        assert store.load_runtime_state() == after_second


class TestPaperTrades:
    def test_accepts_dict_and_execution_receipt_returns_newest_first_limited(
        self, store: FirestoreStore, fake_client: _FakeFirestoreClient
    ) -> None:
        receipt_dict = {
            "order_id": "ord/001",
            "proposal_id": "prop-1",
            "run_id": "run-1",
            "executed_at_utc": "2026-12-30T09:00:00Z",
            "status": "EXECUTED",
            "pair": "USD/JPY",
            "action": "BUY",
            "fill_price": 155.10,
            "stop_loss": 154.30,
            "take_profit": 156.70,
            "position_size_units": 10000,
            "approval_status": "APPROVED",
            "notes": "dict receipt",
        }
        receipt_model = ExecutionReceipt(
            order_id="ord-002",
            proposal_id="prop-2",
            run_id="run-2",
            executed_at_utc="2026-12-30T10:30:00Z",
            status="EXECUTED",
            pair="USD/JPY",
            action=TradeAction.SELL,
            fill_price=155.50,
            stop_loss=156.30,
            take_profit=153.90,
            position_size_units=15000,
            approval_status=ApprovalStatus.APPROVED,
            notes="model receipt",
        )
        receipt_middle = {
            **receipt_dict,
            "order_id": "ord-003",
            "executed_at_utc": "2026-12-30T09:45:00Z",
        }

        store.record_paper_trade(receipt_dict)
        store.record_paper_trade(receipt_model)
        store.record_paper_trade(receipt_middle)

        assert "ord_001" in fake_client.docs["paper_trades"]
        assert "ord/001" not in fake_client.docs["paper_trades"]

        recent = store.list_recent_paper_trades(limit=2)
        assert [row["order_id"] for row in recent] == ["ord-002", "ord-003"]
        assert store.list_recent_paper_trades(limit=0) == []

    def test_rejects_invalid_receipt_or_missing_order_id(self, store: FirestoreStore) -> None:
        with pytest.raises(ValueError):
            store.record_paper_trade({"order_id": "   ", "executed_at_utc": "2026-12-30T10:00:00Z"})

        with pytest.raises(TypeError):
            store.record_paper_trade(object())


class TestCloudRunnerConfig:
    def test_defaults_match_schedule_usdjpy_yaml(self) -> None:
        yaml_path = Path(__file__).resolve().parent.parent / "config" / "schedule_usdjpy.yaml"
        schedule_cfg = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))

        cfg = CloudRunnerConfig.from_env({})

        assert cfg.fx_pair == schedule_cfg["pair"]
        assert cfg.auto_approve is schedule_cfg["auto_approve"]
        assert cfg.summary_time_jst == schedule_cfg["summary_time_jst"]
        assert cfg.interval_ticks_sec == schedule_cfg["interval_ticks"]
        assert cfg.calendar_time_utc == schedule_cfg["calendar_time_utc"]
        assert cfg.regime_overrides == schedule_cfg["regime_overrides"]
        assert cfg.regime_overrides == default_regime_overrides()
        assert cfg.firestore_database == "(default)"

    def test_from_env_parses_overrides_cleanly(self) -> None:
        custom_overrides = {
            "RISK_ON": {"risk_pct": 1.5, "sl_pips": 60, "tp_pips": 120},
            "RISK_OFF": {"risk_pct": 0.5, "sl_pips": 100, "tp_pips": 200},
        }
        cfg = CloudRunnerConfig.from_env(
            {
                "FX_PAIR": "EUR/USD",
                "AUTO_APPROVE": "false",
                "REGIME_OVERRIDES_JSON": json.dumps(custom_overrides),
                "TELEGRAM_BOT_TOKEN": "tok-123",
                "TELEGRAM_CHAT_ID": "99999",
                "TELEGRAM_WEBHOOK_SECRET": "sec-abc",
                "TELEGRAM_WEBAPP_URL": "https://example.com/app",
                "TELEGRAM_SUMMARY_TIME_JST": "07:30",
                "TICK_OIDC_AUDIENCE": "https://runner.example.com",
                "TICK_ALLOWED_SA_EMAIL": "scheduler@proj.iam.gserviceaccount.com",
                "GCP_PROJECT_ID": "fx-proj-1",
                "FIRESTORE_DATABASE": "fx-db",
                "INTERVAL_TICKS": "300",
                "CALENDAR_TIME_UTC": "01:15",
            }
        )

        assert cfg.fx_pair == "EUR/USD"
        assert cfg.auto_approve is False
        assert cfg.regime_overrides == {
            "RISK_ON": {"risk_fraction": 0.015, "sl_pips": 60.0, "tp_pips": 120.0},
            "RISK_OFF": {"risk_fraction": 0.005, "sl_pips": 100.0, "tp_pips": 200.0},
        }
        assert cfg.telegram_bot_token == "tok-123"
        assert cfg.telegram_chat_id == "99999"
        assert cfg.telegram_webhook_secret == "sec-abc"
        assert cfg.telegram_webapp_url == "https://example.com/app"
        assert cfg.summary_time_jst == "07:30"
        assert cfg.tick_oidc_audience == "https://runner.example.com"
        assert cfg.tick_allowed_sa_email == "scheduler@proj.iam.gserviceaccount.com"
        assert cfg.gcp_project_id == "fx-proj-1"
        assert cfg.firestore_database == "fx-db"
        assert cfg.interval_ticks_sec == 300
        assert cfg.calendar_time_utc == "01:15"

    def test_from_env_invalid_bool_and_int_raise(self) -> None:
        with pytest.raises(ValueError, match="AUTO_APPROVE"):
            CloudRunnerConfig.from_env({"AUTO_APPROVE": "maybe"})

        with pytest.raises(ValueError, match="INTERVAL_TICKS"):
            CloudRunnerConfig.from_env({"INTERVAL_TICKS": "not-an-int"})
