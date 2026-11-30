"""Tests for P11-04..P11-08: 1M/3M/6M Regime Chart Mini App & Telegram Integration."""

from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock

from fx_signal_reader.notifications.client import TelegramBotClient
from fx_signal_reader.notifications.settings import TelegramConfig, TelegramSettings
from fx_signal_reader.notifications.telegram import TelegramNotifier
from fx_signal_reader.webapp import (
    build_regime_pages_site,
    classify_vix_regime,
    compute_regime_spans_for_windows,
)


class _StubClient:
    def __init__(self, *, bot_token: str = "tok", chat_id: str = "12345") -> None:
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.sent_messages: list[dict] = []
        self.menu_buttons: list[dict] = []

    def is_authorized_chat(self, chat_id: str | int | None) -> bool:
        return str(chat_id) == self.chat_id

    def send_message(self, text: str, reply_markup: dict | None = None) -> dict:
        self.sent_messages.append({"text": text, "reply_markup": reply_markup})
        return {"message_id": len(self.sent_messages)}

    def set_chat_menu_button(self, text: str, webapp_url: str, *, chat_id: str | int | None = None) -> dict:
        self.menu_buttons.append({"text": text, "webapp_url": webapp_url, "chat_id": chat_id})
        return {"ok": True}


class TestRegimeSpanEngineAndSiteBuilder(unittest.TestCase):
    def test_classify_vix_regime_boundaries(self) -> None:
        self.assertEqual(classify_vix_regime(17.99), "RISK_ON")
        self.assertEqual(classify_vix_regime(18.0), "TRANSITIONAL")
        self.assertEqual(classify_vix_regime(24.99), "TRANSITIONAL")
        self.assertEqual(classify_vix_regime(25.0), "RISK_OFF")

    def test_compute_regime_spans_for_windows_1m_3m_6m(self) -> None:
        anchor = date(2026, 11, 30)
        # Generate 200 days of data:
        # - oldest (>180d ago): RISK_OFF (30.0)
        # - 180d..91d ago: RISK_ON (15.0)
        # - 90d..31d ago: TRANSITIONAL (20.0)
        # - 30d..0d ago: alternating RISK_ON (16.0) and RISK_OFF (26.0)
        series: list[tuple[str, float]] = []
        for offset in range(200, -1, -1):
            d = (anchor - timedelta(days=offset)).strftime("%Y-%m-%d")
            if offset > 180:
                vix = 30.0
            elif offset > 90:
                vix = 15.0
            elif offset > 30:
                vix = 20.0
            else:
                vix = 16.0 if offset >= 15 else 26.0
            series.append((d, vix))

        payload = compute_regime_spans_for_windows(series, as_of_date="2026-11-30")
        self.assertEqual(payload["as_of_date"], "2026-11-30")

        w1m = payload["windows"]["1m"]
        self.assertEqual(len(w1m["points"]), 31)
        self.assertEqual(w1m["counts"]["RISK_ON"], 16)
        self.assertEqual(w1m["counts"]["RISK_OFF"], 15)
        self.assertEqual(w1m["transitions"], 1)
        self.assertEqual(w1m["longest"]["RISK_ON"], 16)

        w3m = payload["windows"]["3m"]
        self.assertEqual(len(w3m["points"]), 91)
        self.assertEqual(w3m["counts"]["TRANSITIONAL"], 60)
        self.assertEqual(w3m["transitions"], 2)

        w6m = payload["windows"]["6m"]
        self.assertEqual(len(w6m["points"]), 181)
        self.assertEqual(w6m["counts"]["RISK_ON"], 106)  # 90 + 16
        self.assertEqual(w6m["transitions"], 3)

    def test_build_regime_pages_site_outputs_html_and_json(self) -> None:
        series = [
            ("2026-11-01", 16.5),
            ("2026-11-15", 21.0),
            ("2026-11-30", 26.5),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = build_regime_pages_site(tmpdir, vix_series=series)
            json_file = out_dir / "regime_spans.json"
            html_file = out_dir / "index.html"
            self.assertTrue(json_file.is_file())
            self.assertTrue(html_file.is_file())

            parsed = json.loads(json_file.read_text(encoding="utf-8"))
            self.assertEqual(set(parsed["windows"].keys()), {"1m", "3m", "6m"})
            self.assertEqual(parsed["windows"]["1m"]["counts"]["RISK_OFF"], 1)

            html = html_file.read_text(encoding="utf-8")
            self.assertIn("https://telegram.org/js/telegram-web-app.js", html)
            self.assertIn("window.__INITIAL_DATA__", html)
            self.assertIn('data-window="1m"', html)
            self.assertIn('data-window="3m"', html)
            self.assertIn('data-window="6m"', html)


class TestTelegramMiniAppIntegration(unittest.TestCase):
    def test_client_set_chat_menu_button_payload(self) -> None:
        client = TelegramBotClient(bot_token="tok", chat_id="999")
        with unittest.mock.patch.object(client, "_request", return_value={"ok": True}) as mock_req:
            res = client.set_chat_menu_button("📊 Regimes", "https://example.github.io/fx/")
        self.assertEqual(res, {"ok": True})
        mock_req.assert_called_once_with(
            "setChatMenuButton",
            {
                "chat_id": "999",
                "menu_button": {
                    "type": "web_app",
                    "text": "📊 Regimes",
                    "web_app": {"url": "https://example.github.io/fx/"},
                },
            },
        )

    def test_notifier_registers_menu_button_and_handles_chart_and_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = TelegramConfig(
                bot_token="tok",
                chat_id="12345",
                settings_path=Path(tmpdir) / "settings.json",
                webapp_url="https://calbert1209.github.io/fx-signal-reader/",
            )
            stub = _StubClient()
            notifier = TelegramNotifier(cfg, client=stub, settings=TelegramSettings())

            # Startup registered menu button
            self.assertEqual(len(stub.menu_buttons), 1)
            self.assertEqual(
                stub.menu_buttons[0]["webapp_url"],
                "https://calbert1209.github.io/fx-signal-reader/",
            )

            # /chart command returns inline web_app button
            res = notifier.handle_chart_command("/chart")
            self.assertEqual(res["command"], "chart")
            self.assertTrue(res["configured"])
            self.assertEqual(
                stub.sent_messages[-1]["reply_markup"]["inline_keyboard"][0][0]["web_app"]["url"],
                "https://calbert1209.github.io/fx-signal-reader/",
            )

            # Daily summary also attaches inline web_app button
            notifier.send_daily_summary(
                {"pair": "USD/JPY", "spot_price": 155.0, "yield_bias": "BULLISH_USD"}
            )
            self.assertEqual(
                stub.sent_messages[-1]["reply_markup"]["inline_keyboard"][0][0]["web_app"]["url"],
                "https://calbert1209.github.io/fx-signal-reader/",
            )


if __name__ == "__main__":
    unittest.main()
