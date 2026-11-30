# P11-07: Daily GitHub Actions Pages Workflow

* **Phase:** Phase 11: Asymmetric Regime Risk & Bracket Configuration
* **Execution Track:** Downstream Track D
* **Status:** `PLANNED`
* **Dependencies:** `P11-04`, `P11-05`
* **Parent Plan:** `docs/Telegram Mini App Regime Chart Plan.md`

---

## 1. Objective & Scope

Automate daily rebuilding and deployment of the static 1M/3M/6M VIX regime chart to GitHub Pages via GitHub Actions without committing generated files to the repository.

---

## 2. Deliverables & Acceptance Criteria

1. Create `.github/workflows/deploy-regime-chart.yml`:
   - Triggers on `schedule: cron: "0 22 * * 1-5"` (22:00 UTC / 07:00 JST Mon–Fri), `workflow_dispatch`, and `push` to `main` touching `fx_signal_reader/webapp/**` or the workflow file.
   - Runs `python -m fx_signal_reader.webapp.regime_chart --out _site`.
   - Deploys `_site` via `actions/upload-pages-artifact@v3` and `actions/deploy-pages@v4`.

## 3. Checklist
- [ ] `.github/workflows/deploy-regime-chart.yml` created
- [ ] Permissions (`pages: write`, `id-token: write`) configured for `deploy-pages`
