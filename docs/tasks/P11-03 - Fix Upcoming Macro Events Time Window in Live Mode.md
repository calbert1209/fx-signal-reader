# P11-03: Fix Upcoming Macro Events Time Window in Live Mode

* **Phase:** Phase 11: Asymmetric Regime Risk & Bracket Configuration
* **Status:** `DONE`
* **Complexity:** Bug Fix & Regression Test
* **Created (UTC):** `2026-11-30T03:17:00Z`
* **Parent Plan:** `docs/USD-JPY Signal Pipeline Plan.md`

---

## 1. Problem & Root Cause

In live mode (`point_in_time=False`, used by `fx-schedule`, `fx-pipeline`, and Telegram `/summary`), `macro_analyst_node` in `fx_signal_reader/agent/nodes.py` called `get_upcoming_macro_events(..., as_of_utc=as_of_utc, past_hours=4, future_hours=48)` where `as_of_utc` was `None`.

Because `get_upcoming_macro_events` in `fx_signal_reader/mcp/server.py` only applies the `[as_of_utc - past_hours, as_of_utc + future_hours]` SQL filter when `as_of_utc` is not `None`, live-mode queries ran with no date filter and `ORDER BY timestamp_utc ASC LIMIT 10`, returning the 10 oldest `High`-impact rows in `macro_events` (including stale events from weeks earlier).

---

## 2. Fix & Acceptance Criteria

1. **Anchor Live-Mode Event Window (`fx_signal_reader/agent/nodes.py`):**
   - Compute `reference_ts_utc` (`as_of_utc` if in PIT mode, otherwise `normalize_datetime_utc(state.get("timestamp_utc"), fallback_now=True)`) **before** calling `get_upcoming_macro_events`.
   - Pass `as_of_utc=reference_ts_utc` to `get_upcoming_macro_events(...)` in `macro_analyst_node`, matching the pattern already used by `risk_committee_node`.
   - Preserve `get_upcoming_macro_events(as_of_utc=None)` unwindowed behavior in `mcp/server.py` for direct MCP queries.
2. **Regression Test (`tests/test_agent_nodes.py` or `tests/test_scheduler_auto_execution.py`):**
   - Verify that `macro_analyst_node` in live mode (`point_in_time=False`) excludes stale past events older than `EVENT_WINDOW_PAST_HOURS` (4h) and includes events within `[now - 4h, now + 48h]`.
   - Run the full test suite to confirm zero regressions.

---

## 3. Checklist
- [x] `macro_analyst_node` passes `as_of_utc=reference_ts_utc` to `get_upcoming_macro_events`
- [x] Regression test added for live-mode stale macro event filtering
- [x] Full test suite passing (`308/308` tests OK)
