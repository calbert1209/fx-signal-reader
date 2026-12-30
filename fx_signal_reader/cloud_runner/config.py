"""Environment-backed configuration for the Cloud Runner service."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from fx_signal_reader.agent.state import parse_regime_overrides_arg

_TRUTHY_VALUES: frozenset[str] = frozenset({"1", "true", "yes", "on"})
_FALSY_VALUES: frozenset[str] = frozenset({"0", "false", "no", "off"})


def default_regime_overrides() -> dict[str, dict[str, Any]]:
    """Return default asymmetrical regime overrides matching ``config/schedule_usdjpy.yaml``."""
    return {
        "RISK_ON": {
            "risk_pct": 1.0,
            "sl_pips": 80,
            "tp_pips": 160,
        },
        "TRANSITIONAL": {
            "risk_pct": 4.0,
            "sl_pips": 120,
            "tp_pips": 240,
        },
    }


def _optional_str(env: Mapping[str, str], key: str) -> str | None:
    raw = env.get(key)
    if raw is None:
        return None
    stripped = raw.strip()
    return stripped or None


def _parse_bool(env: Mapping[str, str], key: str, default: bool) -> bool:
    raw = env.get(key)
    if raw is None or not raw.strip():
        return default
    normalized = raw.strip().lower()
    if normalized in _TRUTHY_VALUES:
        return True
    if normalized in _FALSY_VALUES:
        return False
    raise ValueError(f"Invalid boolean value for {key}: {raw!r}")


def _parse_int(env: Mapping[str, str], key: str, default: int) -> int:
    raw = env.get(key)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"Invalid integer value for {key}: {raw!r}") from exc


@dataclass(frozen=True)
class CloudRunnerConfig:
    """Configuration for the Cloud Runner HTTP service."""

    fx_pair: str = "USD/JPY"
    auto_approve: bool = True
    regime_overrides: dict[str, dict[str, Any]] = field(default_factory=default_regime_overrides)
    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None
    telegram_webhook_secret: str | None = None
    telegram_webapp_url: str | None = None
    summary_time_jst: str = "09:00"
    tick_oidc_audience: str | None = None
    tick_allowed_sa_email: str | None = None
    gcp_project_id: str | None = None
    firestore_database: str = "(default)"
    interval_ticks_sec: int = 900
    calendar_time_utc: str = "00:05"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> CloudRunnerConfig:
        """Build a ``CloudRunnerConfig`` from environment variables."""
        source = os.environ if env is None else env
        parsed_overrides = parse_regime_overrides_arg(source.get("REGIME_OVERRIDES_JSON"))
        return cls(
            fx_pair=_optional_str(source, "FX_PAIR") or "USD/JPY",
            auto_approve=_parse_bool(source, "AUTO_APPROVE", default=True),
            regime_overrides=(
                parsed_overrides if parsed_overrides is not None else default_regime_overrides()
            ),
            telegram_bot_token=_optional_str(source, "TELEGRAM_BOT_TOKEN"),
            telegram_chat_id=_optional_str(source, "TELEGRAM_CHAT_ID"),
            telegram_webhook_secret=_optional_str(source, "TELEGRAM_WEBHOOK_SECRET"),
            telegram_webapp_url=_optional_str(source, "TELEGRAM_WEBAPP_URL"),
            summary_time_jst=_optional_str(source, "TELEGRAM_SUMMARY_TIME_JST") or "09:00",
            tick_oidc_audience=_optional_str(source, "TICK_OIDC_AUDIENCE"),
            tick_allowed_sa_email=_optional_str(source, "TICK_ALLOWED_SA_EMAIL"),
            gcp_project_id=_optional_str(source, "GCP_PROJECT_ID"),
            firestore_database=_optional_str(source, "FIRESTORE_DATABASE") or "(default)",
            interval_ticks_sec=_parse_int(source, "INTERVAL_TICKS", default=900),
            calendar_time_utc=_optional_str(source, "CALENDAR_TIME_UTC") or "00:05",
        )
