# P11-08: Regime Chart Mini App Test Suite and Verification

* **Phase:** Phase 11: Asymmetric Regime Risk & Bracket Configuration
* **Execution Track:** Final Track E
* **Status:** `DONE`
* **Dependencies:** `P11-04`, `P11-05`, `P11-06`
* **Parent Plan:** `docs/Telegram Mini App Regime Chart Plan.md`

---

## 1. Objective & Scope

Add automated unit and integration tests covering regime-span window slicing, static HTML/JSON site generation, `setChatMenuButton`, and `/chart` inline `web_app` markup, and verify zero regressions across the full test suite.

---

## 2. Deliverables & Acceptance Criteria

1. Create `tests/test_webapp_regime_chart.py` covering:
   - `compute_regime_spans_for_windows` (`1m`, `3m`, `6m` counts, spans, transitions, longest spans).
   - `build_regime_pages_site` output (`index.html` + `regime_spans.json`).
   - `TelegramBotClient.set_chat_menu_button` and `TelegramNotifier` `/chart` `web_app` button payload.
2. Run `.venv/bin/python -m unittest discover -s tests -q` with zero failures.

## 3. Checklist
- [x] `tests/test_webapp_regime_chart.py` added and passing (`5/5` tests OK)
- [x] Full regression test suite passing (`313/313` tests OK)
