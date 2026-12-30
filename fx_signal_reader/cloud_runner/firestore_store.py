"""Firestore Rolling-Buffer persistence layer for the Cloud Runner service.

Document layout:
- ``live_ticks/{safe_symbol}``: ``{"symbol": str, "bars": list[dict], "updated_at_utc": str}``
- ``yield_history/{safe_pair}``: ``{"pair": str, "points": list[dict], "updated_at_utc": str}``
- ``calendar/active_week``: ``{"events": list[dict], "source_used": str | None, "updated_at_utc": str}``
- ``news/rolling_window``: ``{"seen_hashes": list[str], "alerts": list[dict], "updated_at_utc": str}``
- ``state/runtime``: runtime scheduler & daily-summary flags merged over defaults
- ``paper_trades/{order_id}``: serialized ``ExecutionReceipt`` dict
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
from typing import Any

DEFAULT_RUNTIME_STATE: dict[str, Any] = {
    "daily_summary_enabled": True,
    "daily_summary_time_jst": "09:00",
    "last_summary_sent_jst_date": None,
    "last_ticks_run_utc": None,
    "last_news_run_utc": None,
    "last_calendar_date_utc": None,
}

_DOC_ID_SLASH_RE = re.compile(r"[/\\]+")


def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _doc_id(raw: str) -> str:
    """Sanitize a symbol or pair identifier for use as a Firestore document ID."""
    sanitized = _DOC_ID_SLASH_RE.sub("_", str(raw).strip())
    if not sanitized:
        raise ValueError("Firestore document ID cannot be empty.")
    return sanitized


def _extract_sort_key(item: Mapping[str, Any], primary: str, fallback: str) -> str:
    value = item.get(primary)
    if value is None or str(value).strip() == "":
        value = item.get(fallback)
    return str(value or "").strip()


def _merge_series(
    existing: list[dict[str, Any]],
    incoming: list[dict[str, Any]],
    *,
    primary_key: str,
    fallback_key: str,
    max_items: int,
) -> list[dict[str, Any]]:
    by_key: dict[str, dict[str, Any]] = {}
    unkeyed: list[dict[str, Any]] = []

    for row in existing:
        row_copy = dict(row)
        key = _extract_sort_key(row_copy, primary_key, fallback_key)
        if key:
            by_key[key] = row_copy
        else:
            unkeyed.append(row_copy)

    for row in incoming:
        row_copy = dict(row)
        key = _extract_sort_key(row_copy, primary_key, fallback_key)
        if key:
            by_key[key] = row_copy
        else:
            unkeyed.append(row_copy)

    ordered = [by_key[k] for k in sorted(by_key)] + unkeyed
    if max_items <= 0:
        return []
    return ordered[-max_items:]


def _receipt_to_dict(receipt: Any) -> dict[str, Any]:
    if isinstance(receipt, Mapping):
        return dict(receipt)
    if hasattr(receipt, "model_dump") and callable(receipt.model_dump):
        return dict(receipt.model_dump(mode="json"))
    if hasattr(receipt, "to_dict") and callable(receipt.to_dict):
        return dict(receipt.to_dict())
    if hasattr(receipt, "dict") and callable(receipt.dict):
        return dict(receipt.dict())
    raise TypeError(f"Unsupported receipt type for record_paper_trade: {type(receipt).__name__}")


def _unwrap_snapshot_dict(snap: Any) -> dict[str, Any] | None:
    if snap is None:
        return None
    if hasattr(snap, "exists") and not snap.exists:
        return None
    if hasattr(snap, "to_dict") and callable(snap.to_dict):
        data = snap.to_dict()
        return dict(data) if isinstance(data, Mapping) else None
    if isinstance(snap, Mapping):
        return dict(snap)
    return None


class FirestoreStore:
    """Bounded Rolling-Buffer store backed by Google Cloud Firestore (Native mode)."""

    def __init__(
        self,
        client: Any | None = None,
        project_id: str | None = None,
        database: str = "(default)",
    ) -> None:
        self._project_id = project_id
        self._database = database
        if client is not None:
            self._client = client
        else:
            from google.cloud import firestore  # lazy import for local/test environments

            self._client = firestore.Client(project=project_id, database=database)

    def _doc_ref(self, collection: str, doc_id: str) -> Any:
        return self._client.collection(collection).document(doc_id)

    def _get_doc_dict(self, collection: str, doc_id: str) -> dict[str, Any]:
        snap = self._doc_ref(collection, doc_id).get()
        return _unwrap_snapshot_dict(snap) or {}

    def get_ticks(self, symbol: str) -> list[dict[str, Any]]:
        """Return buffered OHLCV bars for ``symbol`` (ascending by timestamp)."""
        doc = self._get_doc_dict("live_ticks", _doc_id(symbol))
        raw_bars = doc.get("bars")
        if not isinstance(raw_bars, list):
            return []
        return [dict(bar) for bar in raw_bars if isinstance(bar, Mapping)]

    def upsert_ticks(
        self,
        symbol: str,
        bars: list[dict[str, Any]],
        max_bars: int = 250,
    ) -> list[dict[str, Any]]:
        """Merge, deduplicate by ``timestamp_utc``/``timestamp``, sort, trim, and persist bars."""
        existing = self.get_ticks(symbol)
        if not bars:
            return existing

        merged = _merge_series(
            existing,
            bars,
            primary_key="timestamp_utc",
            fallback_key="timestamp",
            max_items=max_bars,
        )
        self._doc_ref("live_ticks", _doc_id(symbol)).set(
            {
                "symbol": symbol,
                "bars": merged,
                "updated_at_utc": _now_utc_iso(),
            }
        )
        return merged

    def get_yield_history(self, pair: str) -> list[dict[str, Any]]:
        """Return buffered yield-spread points for ``pair`` (ascending by timestamp/date)."""
        doc = self._get_doc_dict("yield_history", _doc_id(pair))
        raw_points = doc.get("points")
        if not isinstance(raw_points, list):
            return []
        return [dict(point) for point in raw_points if isinstance(point, Mapping)]

    def upsert_yield_point(
        self,
        pair: str,
        point: dict[str, Any],
        max_points: int = 300,
    ) -> list[dict[str, Any]]:
        """Upsert a single yield-spread point into ``yield_history/{safe_pair}``."""
        return self.upsert_yield_points(pair, [point], max_points=max_points)

    def upsert_yield_points(
        self,
        pair: str,
        points: list[dict[str, Any]],
        max_points: int = 300,
    ) -> list[dict[str, Any]]:
        """Merge, deduplicate by ``timestamp_utc``/``date``, sort, trim, and persist yield points."""
        existing = self.get_yield_history(pair)
        if not points:
            return existing

        merged = _merge_series(
            existing,
            points,
            primary_key="timestamp_utc",
            fallback_key="date",
            max_items=max_points,
        )
        self._doc_ref("yield_history", _doc_id(pair)).set(
            {
                "pair": pair,
                "points": merged,
                "updated_at_utc": _now_utc_iso(),
            }
        )
        return merged

    def get_calendar(self) -> list[dict[str, Any]]:
        """Return active-week economic calendar events from ``calendar/active_week``."""
        doc = self._get_doc_dict("calendar", "active_week")
        raw_events = doc.get("events")
        if not isinstance(raw_events, list):
            return []
        return [dict(event) for event in raw_events if isinstance(event, Mapping)]

    def replace_calendar(
        self,
        events: list[dict[str, Any]],
        source_used: str | None = None,
        updated_at_utc: str | None = None,
    ) -> None:
        """Replace ``calendar/active_week`` with the latest weekly events."""
        self._doc_ref("calendar", "active_week").set(
            {
                "events": [dict(event) for event in events],
                "source_used": source_used,
                "updated_at_utc": updated_at_utc or _now_utc_iso(),
            }
        )

    def get_news_window(self) -> dict[str, Any]:
        """Return ``{"seen_hashes": list[str], "alerts": list[dict]}`` from ``news/rolling_window``."""
        doc = self._get_doc_dict("news", "rolling_window")
        raw_hashes = doc.get("seen_hashes")
        raw_alerts = doc.get("alerts")
        seen_hashes = [str(h) for h in raw_hashes] if isinstance(raw_hashes, list) else []
        alerts = (
            [dict(item) for item in raw_alerts if isinstance(item, Mapping)]
            if isinstance(raw_alerts, list)
            else []
        )
        return {"seen_hashes": seen_hashes, "alerts": alerts}

    def merge_news_items(
        self,
        items: list[dict[str, Any]],
        max_hashes: int = 500,
        max_alerts: int = 50,
    ) -> bool:
        """Merge unseen news items into ``news/rolling_window``.

        Returns ``False`` without calling Firestore ``set``/``update`` when no new
        ``url_hash`` is present, conserving daily write quota.
        """
        window = self.get_news_window()
        seen_hashes: list[str] = window["seen_hashes"]
        alerts: list[dict[str, Any]] = window["alerts"]
        seen_set = set(seen_hashes)

        new_hashes: list[str] = []
        new_alerts: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, Mapping):
                continue
            url_hash = str(item.get("url_hash") or "").strip()
            if not url_hash or url_hash in seen_set:
                continue
            seen_set.add(url_hash)
            new_hashes.append(url_hash)
            matched_kw = str(item.get("matched_keywords") or item.get("keywords_matched") or "").strip()
            is_alert = bool(item.get("is_intervention_alert")) or bool(matched_kw)
            if not is_alert:
                raw_tier = item.get("tier") if item.get("tier") is not None else item.get("intervention_tier")
                try:
                    is_alert = raw_tier is not None and int(raw_tier) >= 1
                except (TypeError, ValueError):
                    is_alert = False
            if is_alert:
                new_alerts.append(dict(item))

        if not new_hashes:
            return False

        updated_hashes = (seen_hashes + new_hashes)[-max_hashes:] if max_hashes > 0 else []
        updated_alerts = (alerts + new_alerts)[-max_alerts:] if max_alerts > 0 else []
        self._doc_ref("news", "rolling_window").set(
            {
                "seen_hashes": updated_hashes,
                "alerts": updated_alerts,
                "updated_at_utc": _now_utc_iso(),
            }
        )
        return True

    def load_runtime_state(self) -> dict[str, Any]:
        """Load ``state/runtime`` merged over ``DEFAULT_RUNTIME_STATE``."""
        stored = self._get_doc_dict("state", "runtime")
        merged = dict(DEFAULT_RUNTIME_STATE)
        merged.update(stored)
        return merged

    def save_runtime_state(self, patch: dict[str, Any]) -> dict[str, Any]:
        """Merge ``patch`` into ``state/runtime`` and return the updated state dict."""
        merged = self.load_runtime_state()
        merged.update(dict(patch))
        self._doc_ref("state", "runtime").set(merged)
        return merged

    def record_paper_trade(self, receipt: Any) -> dict[str, Any]:
        """Persist an ``ExecutionReceipt`` or mapping under ``paper_trades/{order_id}``."""
        payload = _receipt_to_dict(receipt)
        order_id = str(payload.get("order_id") or "").strip()
        if not order_id:
            raise ValueError("Paper trade receipt must include a non-empty 'order_id'.")
        self._doc_ref("paper_trades", _doc_id(order_id)).set(payload)
        return payload

    def list_recent_paper_trades(self, limit: int = 20) -> list[dict[str, Any]]:
        """Return up to ``limit`` paper trades ordered newest-first by ``executed_at_utc``."""
        if limit <= 0:
            return []

        col = self._client.collection("paper_trades")
        snapshots: Iterable[Any] | None = None

        if hasattr(col, "order_by") and callable(col.order_by):
            try:
                query = col.order_by("executed_at_utc", direction="DESCENDING")
                if hasattr(query, "limit") and callable(query.limit):
                    query = query.limit(limit)
                if hasattr(query, "stream") and callable(query.stream):
                    snapshots = query.stream()
                elif hasattr(query, "get") and callable(query.get):
                    snapshots = query.get()
            except Exception:
                snapshots = None

        if snapshots is None:
            if hasattr(col, "stream") and callable(col.stream):
                snapshots = col.stream()
            elif hasattr(col, "get") and callable(col.get):
                snapshots = col.get()
            else:
                snapshots = []

        trades: list[dict[str, Any]] = []
        for snap in snapshots:
            data = _unwrap_snapshot_dict(snap)
            if data is not None:
                trades.append(data)

        trades.sort(key=lambda row: str(row.get("executed_at_utc") or ""), reverse=True)
        return trades[:limit]
