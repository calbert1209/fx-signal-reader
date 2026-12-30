"""Offline unit and integration tests for ``fx_signal_reader.cloud_runner.app``."""

from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
from typing import Any

from starlette.testclient import TestClient

from fx_signal_reader.cloud_runner.app import create_app
from fx_signal_reader.cloud_runner.config import CloudRunnerConfig
from fx_signal_reader.cloud_runner.firestore_store import FirestoreStore

_AUDIENCE = "https://cloud-runner.example.com"
_ALLOWED_EMAIL = "scheduler@fx-signal.iam.gserviceaccount.com"
_WEBHOOK_SECRET = "super-secret-webhook-token"
_CHAT_ID = "123456789"


class _FakeSnapshot:
    def __init__(self, data: dict[str, Any] | None) -> None:
        self._data = copy.deepcopy(data) if data is not None else None
        self.exists = self._data is not None

    def to_dict(self) -> dict[str, Any] | None:
        return copy.deepcopy(self._data) if self._data is not None else None


class _FakeDocRef:
    def __init__(self, client: _FakeFirestoreClient, collection: str, doc_id: str) -> None:
        self._client = client
        self._collection = collection
        self._doc_id = doc_id

    def get(self) -> _FakeSnapshot:
        self._client.reads += 1
        return _FakeSnapshot(self._client.docs.get((self._collection, self._doc_id)))

    def set(self, data: dict[str, Any]) -> None:
        self._client.writes += 1
        self._client.write_log.append((self._collection, self._doc_id))
        self._client.docs[(self._collection, self._doc_id)] = copy.deepcopy(data)


class _FakeCollection:
    def __init__(self, client: _FakeFirestoreClient, name: str) -> None:
        self._client = client
        self._name = name

    def document(self, doc_id: str) -> _FakeDocRef:
        return _FakeDocRef(self._client, self._name, doc_id)

    def stream(self) -> list[_FakeSnapshot]:
        self._client.reads += 1
        return [
            _FakeSnapshot(data)
            for (col, _doc_id), data in self._client.docs.items()
            if col == self._name
        ]

    def get(self) -> list[_FakeSnapshot]:
        return self.stream()


class _FakeFirestoreClient:
    def __init__(self) -> None:
        self.docs: dict[tuple[str, str], dict[str, Any]] = {}
        self.reads = 0
        self.writes = 0
        self.write_log: list[tuple[str, str]] = []

    def collection(self, name: str) -> _FakeCollection:
        return _FakeCollection(self, name)


class _FakeTelegramClient:
    def __init__(self) -> None:
        self.messages: list[tuple[str, dict[str, Any] | None]] = []

    def send_message(self, text: str, reply_markup: dict[str, Any] | None = None) -> dict[str, Any]:
        self.messages.append((text, reply_markup))
        return {"ok": True, "result": {"message_id": len(self.messages)}}


class _FakeTelegramNotifier:
    def __init__(self) -> None:
        self.client = _FakeTelegramClient()
        self.execution_alerts: list[tuple[dict[str, Any], dict[str, Any]]] = []

    def send_execution_alert(self, state: dict[str, Any], receipt: dict[str, Any]) -> None:
        self.execution_alerts.append((dict(state), dict(receipt)))


class _FakeNewsCollector:
    def __init__(self, items: list[dict[str, Any]] | None = None, error: Exception | None = None) -> None:
        self.items = list(items or [])
        self.error = error
        self.calls = 0

    def fetch_all_items(self) -> dict[str, Any]:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return {"items": list(self.items)}


class _FakeTicksCollector:
    def __init__(self, snapshot: dict[str, Any] | None = None, error: Exception | None = None) -> None:
        self.snapshot = snapshot or {"bars": {}, "yield_spread": None}
        self.error = error
        self.calls = 0

    def fetch_snapshot(self) -> dict[str, Any]:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return copy.deepcopy(self.snapshot)


class _FakeCalendarCollector:
    def __init__(self, events: list[dict[str, Any]] | None = None, source_used: str = "fake_cal") -> None:
        self.events = list(events or [])
        self.source_used = source_used
        self.calls = 0

    def fetch_events(self) -> dict[str, Any]:
        self.calls += 1
        return {"events": list(self.events), "source_used": self.source_used}


class _FakeClock:
    def __init__(self, start_utc: datetime) -> None:
        self.current = start_utc.astimezone(timezone.utc)

    def __call__(self) -> datetime:
        return self.current

    def advance(self, **kwargs: Any) -> None:
        self.current = self.current + timedelta(**kwargs)


def _valid_oidc_verifier(token: str, audience: str) -> dict[str, Any]:
    if token == "valid-token":
        return {"aud": audience, "email": _ALLOWED_EMAIL, "email_verified": True}
    if token == "wrong-email-token":
        return {"aud": audience, "email": "intruder@example.com", "email_verified": True}
    raise ValueError("signature verification failed")


def _make_config() -> CloudRunnerConfig:
    return CloudRunnerConfig(
        fx_pair="USD/JPY",
        auto_approve=True,
        telegram_bot_token="fake-token",
        telegram_chat_id=_CHAT_ID,
        telegram_webhook_secret=_WEBHOOK_SECRET,
        telegram_webapp_url="https://webapp.example.com",
        summary_time_jst="09:00",
        tick_oidc_audience=_AUDIENCE,
        tick_allowed_sa_email=_ALLOWED_EMAIL,
        gcp_project_id="test-project",
        interval_ticks_sec=900,
        calendar_time_utc="00:05",
    )


def _build_bullish_snapshot(as_of_utc: datetime) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    """Build deterministic bullish USD/JPY bars + widening yield spread points."""
    bars_map: dict[str, list[dict[str, Any]]] = {
        "JPY=X": [],
        "^TNX": [],
        "^GSPC": [],
        "^N225": [],
        "^VIX": [],
        "GC=F": [],
        "CL=F": [],
    }
    yield_points: list[dict[str, Any]] = []

    for i in range(60):
        day = as_of_utc - timedelta(days=59 - i)
        ts = day.strftime("%Y-%m-%dT%H:%M:%SZ")
        jpy_price = 148.0 + i * 0.15
        bars_map["JPY=X"].append(
            {
                "symbol": "JPY=X",
                "timestamp_utc": ts,
                "price": round(jpy_price, 4),
                "open": round(jpy_price - 0.1, 4),
                "high": round(jpy_price + 0.3, 4),
                "low": round(jpy_price - 0.25, 4),
                "volume": 1000.0,
            }
        )
        bars_map["^TNX"].append(
            {"symbol": "^TNX", "timestamp_utc": ts, "price": round(4.1 + i * 0.01, 4), "open": 4.1, "high": 4.8, "low": 4.0, "volume": 0.0}
        )
        bars_map["^GSPC"].append(
            {"symbol": "^GSPC", "timestamp_utc": ts, "price": round(5200.0 + i * 5.0, 2), "open": 5200.0, "high": 5550.0, "low": 5190.0, "volume": 100.0}
        )
        bars_map["^N225"].append(
            {"symbol": "^N225", "timestamp_utc": ts, "price": round(38000.0 + i * 20.0, 2), "open": 38000.0, "high": 39500.0, "low": 37900.0, "volume": 100.0}
        )
        bars_map["^VIX"].append(
            {"symbol": "^VIX", "timestamp_utc": ts, "price": 14.5, "open": 14.8, "high": 15.0, "low": 14.0, "volume": 0.0}
        )
        bars_map["GC=F"].append(
            {"symbol": "GC=F", "timestamp_utc": ts, "price": 2300.0, "open": 2295.0, "high": 2310.0, "low": 2290.0, "volume": 50.0}
        )
        bars_map["CL=F"].append(
            {"symbol": "CL=F", "timestamp_utc": ts, "price": round(75.0 + i * 0.25, 2), "open": 75.0, "high": 92.0, "low": 74.0, "volume": 50.0}
        )

    for i in range(25):
        day = as_of_utc - timedelta(days=24 - i)
        ts = day.strftime("%Y-%m-%dT%H:%M:%SZ")
        us_10y = round(4.10 + i * 0.025, 4)
        jp_10y = 0.85
        us_2y = round(4.30 + i * 0.02, 4)
        jp_2y = 0.30
        yield_points.append(
            {
                "timestamp_utc": ts,
                "date": day.strftime("%Y-%m-%d"),
                "us_10y": us_10y,
                "jp_10y": jp_10y,
                "spread_10y": round(us_10y - jp_10y, 4),
                "us_2y": us_2y,
                "jp_2y": jp_2y,
                "spread_2y": round(us_2y - jp_2y, 4),
                "source": "test_seed",
            }
        )

    return bars_map, yield_points


def _make_harness(
    start_utc: datetime | None = None,
    *,
    news_collector: _FakeNewsCollector | None = None,
    ticks_collector: _FakeTicksCollector | None = None,
    calendar_collector: _FakeCalendarCollector | None = None,
    bootstrapper: Any | None = None,
) -> tuple[TestClient, _FakeFirestoreClient, FirestoreStore, _FakeTelegramNotifier, _FakeClock]:
    fake_db = _FakeFirestoreClient()
    store = FirestoreStore(client=fake_db)
    notifier = _FakeTelegramNotifier()
    clock = _FakeClock(start_utc or datetime(2026, 6, 15, 0, 10, tzinfo=timezone.utc))

    collectors: dict[str, Any] = {
        "news": news_collector if news_collector is not None else _FakeNewsCollector(),
        "ticks": ticks_collector if ticks_collector is not None else _FakeTicksCollector(),
        "calendar": calendar_collector if calendar_collector is not None else _FakeCalendarCollector(),
    }
    if bootstrapper is not None:
        collectors["bootstrapper"] = bootstrapper

    app = create_app(
        store=store,
        config=_make_config(),
        oidc_verifier=_valid_oidc_verifier,
        telegram_notifier=notifier,
        collectors=collectors,
        clock=clock,
    )
    return TestClient(app), fake_db, store, notifier, clock


def test_healthz_requires_no_auth_or_firestore_reads() -> None:
    client, fake_db, _store, _notifier, _clock = _make_harness()

    resp = client.get("/healthz")

    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
    assert fake_db.reads == 0
    assert fake_db.writes == 0


def test_tick_auth_matrix() -> None:
    client, _fake_db, _store, _notifier, _clock = _make_harness()

    missing = client.post("/tick")
    assert missing.status_code == 401

    invalid = client.post("/tick", headers={"Authorization": "Bearer bad-token"})
    assert invalid.status_code == 401

    wrong_email = client.post("/tick", headers={"Authorization": "Bearer wrong-email-token"})
    assert wrong_email.status_code == 403

    valid = client.post("/tick", headers={"Authorization": "Bearer valid-token"})
    assert valid.status_code == 200
    assert valid.json()["ok"] is True


def test_tick_routing_dedup_and_interval_skipping() -> None:
    start = datetime(2026, 6, 15, 0, 10, tzinfo=timezone.utc)
    news_items = [
        {
            "url_hash": "hash-1",
            "published_utc": "2026-06-15T00:05:00Z",
            "source": "reuters",
            "title": "Routine FX market update",
            "url": "https://example.com/1",
            "matched_keywords": "",
        }
    ]
    news = _FakeNewsCollector(items=news_items)
    ticks = _FakeTicksCollector(
        snapshot={
            "bars": {
                "JPY=X": [
                    {
                        "symbol": "JPY=X",
                        "timestamp_utc": "2026-06-15T00:10:00Z",
                        "price": 156.5,
                        "open": 156.4,
                        "high": 156.6,
                        "low": 156.3,
                        "volume": 100.0,
                    }
                ]
            },
            "yield_spread": {
                "timestamp_utc": "2026-06-15T00:10:00Z",
                "date": "2026-06-15",
                "us_10y": 4.4,
                "jp_10y": 0.9,
                "spread_10y": 3.5,
            },
        }
    )
    calendar = _FakeCalendarCollector(
        events=[
            {
                "event_hash": "ev-1",
                "timestamp_utc": "2026-06-16T12:30:00Z",
                "currency": "USD",
                "title": "Retail Sales",
                "impact": "medium",
            }
        ]
    )

    client, fake_db, _store, _notifier, clock = _make_harness(
        start_utc=start,
        news_collector=news,
        ticks_collector=ticks,
        calendar_collector=calendar,
    )
    headers = {"Authorization": "Bearer valid-token"}

    first = client.post("/tick", headers=headers)
    assert first.status_code == 200
    body1 = first.json()
    assert body1["news"]["ran"] is True
    assert body1["news"]["news_written"] is True
    assert body1["ticks"]["ran"] is True
    assert body1["calendar"]["ran"] is True
    assert body1["calendar"]["events_count"] == 1
    assert news.calls == 1
    assert ticks.calls == 1
    assert calendar.calls == 1

    # Advance 5 minutes (< 900s ticks interval, same UTC date).
    clock.advance(minutes=5)
    writes_before_second = len(fake_db.write_log)

    second = client.post("/tick", headers=headers)
    assert second.status_code == 200
    body2 = second.json()
    assert body2["news"]["ran"] is True
    assert body2["news"]["news_written"] is False
    assert body2["ticks"]["ran"] is False
    assert body2["ticks"]["skipped"] == "interval_not_elapsed"
    assert body2["calendar"]["ran"] is False
    assert body2["calendar"]["skipped"] == "not_due"
    assert news.calls == 2
    assert ticks.calls == 1
    assert calendar.calls == 1

    # Confirm the duplicate news hash did NOT write to news/rolling_window.
    new_writes = fake_db.write_log[writes_before_second:]
    assert ("news", "rolling_window") not in new_writes


def test_tick_news_failure_isolated_from_ticks_and_daily_summary() -> None:
    # 00:05 UTC == 09:05 JST (>= default 09:00 JST daily summary time)
    start = datetime(2026, 6, 15, 0, 5, tzinfo=timezone.utc)
    news = _FakeNewsCollector(error=RuntimeError("RSS timeout"))
    ticks = _FakeTicksCollector()
    calendar = _FakeCalendarCollector()

    client, _fake_db, store, notifier, _clock = _make_harness(
        start_utc=start,
        news_collector=news,
        ticks_collector=ticks,
        calendar_collector=calendar,
    )
    store.save_runtime_state({"daily_summary_enabled": True, "daily_summary_time_jst": "09:00"})

    resp = client.post("/tick", headers={"Authorization": "Bearer valid-token"})
    assert resp.status_code == 200
    body = resp.json()
    assert "news" in body["errors"]
    assert "RSS timeout" in body["errors"]["news"]
    assert body["ticks"]["ran"] is True
    assert body["summary"]["ran"] is True
    assert body["summary"]["sent"] is True
    assert len(notifier.client.messages) == 1

    # Second tick on the same JST date must NOT resend daily summary.
    resp2 = client.post("/tick", headers={"Authorization": "Bearer valid-token"})
    assert resp2.status_code == 200
    body2 = resp2.json()
    assert body2["summary"]["ran"] is False
    assert body2["summary"]["skipped"] == "not_due"
    assert len(notifier.client.messages) == 1


def test_tick_auto_approves_executed_trade_and_alerts() -> None:
    start = datetime(2026, 6, 15, 0, 10, tzinfo=timezone.utc)
    bars_map, yield_points = _build_bullish_snapshot(start)

    latest_bars = {sym: [rows[-1]] for sym, rows in bars_map.items()}
    ticks = _FakeTicksCollector(snapshot={"bars": latest_bars, "yield_spread": yield_points[-1]})
    client, _fake_db, store, notifier, _clock = _make_harness(
        start_utc=start,
        ticks_collector=ticks,
    )

    for sym, rows in bars_map.items():
        store.upsert_ticks(sym, rows[:-1])
    store.upsert_yield_points("USD/JPY", yield_points[:-1])

    resp = client.post("/tick", headers={"Authorization": "Bearer valid-token"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["ticks"]["ran"] is True
    assert body["ticks"]["receipt_status"] == "EXECUTED"
    assert body["ticks"]["action"] == "BUY"
    assert body["ticks"]["order_id"]
    assert body["ticks"]["alert_sent"] is True

    trades = store.list_recent_paper_trades()
    assert len(trades) == 1
    assert trades[0]["order_id"] == body["ticks"]["order_id"]
    assert trades[0]["status"] == "EXECUTED"
    assert len(notifier.execution_alerts) == 1
    _alert_state, alert_receipt = notifier.execution_alerts[0]
    assert alert_receipt["order_id"] == body["ticks"]["order_id"]


def test_webhook_secret_and_chat_authorization() -> None:
    client, fake_db, store, notifier, _clock = _make_harness()
    payload = {"message": {"chat": {"id": _CHAT_ID}, "text": "/summary off"}}

    missing = client.post("/webhook", json=payload)
    assert missing.status_code == 403

    wrong = client.post(
        "/webhook",
        headers={"X-Telegram-Bot-Api-Secret-Token": "wrong-secret"},
        json=payload,
    )
    assert wrong.status_code == 403

    unauth_payload = {"message": {"chat": {"id": "999999999"}, "text": "/summary off"}}
    writes_before = fake_db.writes
    unauth = client.post(
        "/webhook",
        headers={"X-Telegram-Bot-Api-Secret-Token": _WEBHOOK_SECRET},
        json=unauth_payload,
    )
    assert unauth.status_code == 200
    assert unauth.json()["ignored"] == "unauthorized_chat"
    assert fake_db.writes == writes_before
    assert store.load_runtime_state()["daily_summary_enabled"] is True
    assert notifier.client.messages == []


def test_webhook_summary_commands() -> None:
    client, _fake_db, store, notifier, _clock = _make_harness()
    headers = {"X-Telegram-Bot-Api-Secret-Token": _WEBHOOK_SECRET}

    def send(text: str) -> dict[str, Any]:
        resp = client.post(
            "/webhook",
            headers=headers,
            json={"message": {"chat": {"id": _CHAT_ID}, "text": text}},
        )
        assert resp.status_code == 200
        return resp.json()

    # /summary off
    off_res = send("/summary off")
    assert off_res["command"] == "summary_off"
    assert off_res["enabled"] is False
    assert store.load_runtime_state()["daily_summary_enabled"] is False

    # /summary on 7:30
    on_res = send("/summary on 7:30")
    assert on_res["command"] == "summary_on"
    assert on_res["enabled"] is True
    assert on_res["time_jst"] == "07:30"
    runtime = store.load_runtime_state()
    assert runtime["daily_summary_enabled"] is True
    assert runtime["daily_summary_time_jst"] == "07:30"

    # /summary on 25:00 -> validation error reply without changing schedule
    bad_res = send("/summary on 25:00")
    assert bad_res["command"] == "summary_invalid_time"
    assert "Invalid" in notifier.client.messages[-1][0]
    assert store.load_runtime_state()["daily_summary_time_jst"] == "07:30"

    # /summary now -> evaluates summary + sends message
    msg_count_before = len(notifier.client.messages)
    now_res = send("/summary now")
    assert now_res["command"] == "summary_now"
    assert now_res["enabled"] is True
    assert now_res["time_jst"] == "07:30"
    assert len(notifier.client.messages) == msg_count_before + 1


def test_admin_bootstrap_auth_and_execution() -> None:
    called_with: list[tuple[FirestoreStore, CloudRunnerConfig]] = []

    def fake_bootstrapper(store: FirestoreStore, cfg: CloudRunnerConfig) -> dict[str, Any]:
        called_with.append((store, cfg))
        return {"ok": True, "seeded_symbols": {"JPY=X": 250}}

    client, _fake_db, store, _notifier, _clock = _make_harness(bootstrapper=fake_bootstrapper)

    missing = client.post("/admin/bootstrap")
    assert missing.status_code == 401

    invalid = client.post("/admin/bootstrap", headers={"Authorization": "Bearer bad-token"})
    assert invalid.status_code == 401

    valid = client.post("/admin/bootstrap", headers={"Authorization": "Bearer valid-token"})
    assert valid.status_code == 200
    assert valid.json() == {"ok": True, "seeded_symbols": {"JPY=X": 250}}
    assert len(called_with) == 1
    assert called_with[0][0] is store
    assert called_with[0][1].fx_pair == "USD/JPY"
