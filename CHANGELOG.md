# Changelog

## V2 Hardened

### Added

- Transparent regular-session setup engine with explicit blockers and a bounded quality score.
- Single leak-resistant per-ticker model pipeline with chronological purged holdout validation.
- Model readiness gates for samples, sessions, balanced accuracy, precision, Brier score and quality weight.
- Shadow/Paper/Live execution modes and a separate live-order server lock.
- Stop-risk position sizing and one broker-managed bracket order.
- Decision telemetry and Shadow-mode 15/30/60-minute forward outcome validation.
- Model Validation dashboard using recorded metrics rather than placeholders.
- Pure tests for setup, model, session, sizing, outcome behavior and bot-position ownership telemetry.
- `V2_AUDIT.md` and revised operations/settings documentation.

### Changed

- Consolidated all worker entrypoints onto `services/worker/trading_worker.py`.
- Changed day-trading model features and labels to regular New York sessions only.
- Changed VWAP from a rolling indicator to session cumulative VWAP.
- Changed snapshot caching to preserve timestamps.
- Changed model probability to shrink toward 50% based on holdout quality.
- Changed subscription verification failure to deny protected access.
- Changed EOD behavior to respect execution mode and account scope.
- Disabled automatic EOD liquidation by default and restricted optional cleanup to Redis-tracked SMKGPT positions; account-wide cancel/close endpoints are no longer used.
- Removed duplicate top-level Streamlit helper definitions that could silently override earlier behavior.
- Hardened `render.yaml` to deploy in Shadow mode with paper credentials and one consistent Redis user ID across web and worker services.
- Added an explicit `REQUIRE_ACTIVE_SUBSCRIPTION` switch for private single-user deployments while preserving fail-closed hosted defaults.
- Fixed the web container to include legal documents, use no-cache dependency installation and start cleanly with or without a platform-provided port.

### Removed or disabled

- Random time-series split.
- Fake model performance/sample fallbacks.
- Fail-open candidate injection.
- Heuristic approval of orders.
- Forced minimum one-share sizing.
- Unprotected day entry followed by a separate stop.
- Legacy limit-to-market fallback orders.
- Independent alternate worker logic.
- Legacy RL/swing execution by default.
