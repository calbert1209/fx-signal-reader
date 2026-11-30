# P11-06: Telegram Menu Button and Chart Command Integration

* **Phase:** Phase 11: Asymmetric Regime Risk & Bracket Configuration
* **Execution Track:** Parallel Track C
* **Status:** `DONE`
* **Dependencies:** None
* **Parent Plan:** `docs/Telegram Mini App Regime Chart Plan.md`

---

## 1. Objective & Scope

Wire the Mini App `https://` URL into `TelegramConfig`, `TelegramBotClient`, and `TelegramNotifier` so users can open the regime chart modal from the persistent Telegram Chat Menu Button (`📊 Regimes`), via `/chart`, or from an inline `web_app` button on daily summaries.

---

## 2. Deliverables & Acceptance Criteria

1. `fx_signal_reader/notifications/settings.py`: Add `webapp_url: str | None = None` to `TelegramConfig` (loaded from `TELEGRAM_WEBAPP_URL`).
2. `fx_signal_reader/notifications/client.py`: Add `set_chat_menu_button(text, webapp_url, chat_id=None)` calling Telegram's `setChatMenuButton` API.
3. `fx_signal_reader/notifications/telegram.py`:
   - Register the `📊 Regimes` chat menu button on startup when `webapp_url` is configured (non-fatal warning on failure).
   - Handle `/chart` command and optionally attach an inline `web_app` button to daily summaries.
4. `.env.example`: Document `TELEGRAM_WEBAPP_URL`.

## 3. Checklist
- [x] `TelegramConfig.webapp_url` added
- [x] `TelegramBotClient.set_chat_menu_button` implemented
- [x] `TelegramNotifier` menu button + `/chart` handler wired
- [x] `.env.example` updated
