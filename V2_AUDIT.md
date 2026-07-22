# SMKGPT Day Trader V2 — Logic, Model and Execution Audit

## Executive assessment

The original repository contained a substantial amount of useful infrastructure, but its trading confidence could not be trusted. Multiple decision paths, signature mismatches, random time-series splits, pseudo-confidence fallbacks, unsafe legacy sizing and fail-open behavior made it possible for the UI or worker to report certainty that was not supported by out-of-sample evidence.

V2 does not claim to make the strategy profitable. It makes the system materially more honest, testable and difficult to operate unsafely. The default state is Shadow mode.

## Critical issues corrected

### Decision and model logic

- Repaired the model prediction API mismatch that allowed the intended gate to be bypassed.
- Consolidated model training and inference into `common/ensemble_model.py`.
- Removed fake no-data accuracy/sample defaults and monotonic “accuracy only improves” behavior.
- Replaced raw price/volume confidence inputs with bounded, dimensionless features.
- Replaced random train/test splitting with chronological holdout plus a purge gap.
- Prevented features and labels from crossing New York market sessions.
- Excluded extended-hours bars from the canonical regular-session model.
- Required distinct trading sessions, minimum samples and both classes before readiness.
- Added balanced accuracy, precision, recall, Brier score and a quality weight.
- Shrunk probabilities toward 50% according to out-of-sample quality.
- Restricted heuristic fallback output to a narrow monitoring range and prohibited it from approving orders.

### Market-data integrity

- Replaced rolling-window pseudo-VWAP with New York session VWAP.
- Isolated regular-hours VWAP from pre/post-market prints.
- Preserved timestamps in Redis snapshots so stale-data checks and session boundaries still work after cache hits.
- Removed backward filling of indicator history, which could leak future values into earlier model rows.
- Added regular-session filtering to setup scoring, model features and forward outcome validation.

### Setup quality

- Added a transparent bounded setup score with explicit blockers, positives and cautions.
- Added fail-closed checks for missing/stale data, insufficient bars, invalid price, incomplete OHLCV, weak liquidity, below-VWAP longs, excessive extension, nonpositive short-term momentum and overextended RSI.
- Separated “setup quality” from “probability.”

### Execution safety

- Added explicit Shadow/Paper/Live modes.
- Added a central order-authorization gate and account-scope matching.
- Added a separate server-side live-autotrading lock.
- Disabled legacy RL/swing execution by default.
- Converted the alternate worker entrypoint into an alias of the canonical V2 worker.
- Replaced Kelly/forced-share day sizing with stop-risk sizing and notional/buying-power caps.
- Added duplicate position/open-order checks and an idempotent client-order identifier.
- Replaced unprotected entry/stop sequencing with one broker-managed bracket order.
- Removed market-order fallbacks from legacy limit-order helpers.
- Prevented the position manager from breaking broker OCO brackets.
- Made EOD behavior mode-aware; Shadow mode never modifies broker positions.
- Disabled automatic EOD liquidation by default and limited optional cleanup to Redis-tracked SMKGPT positions instead of account-wide cancellation/liquidation.

### Observability

- Added a Redis decision audit trail for accepted and rejected signals.
- Replaced placeholder Model Stats UI values with recorded model metrics.
- Added 15/30/60-minute Shadow-mode forward checkpoints.
- Added final return, maximum favorable excursion and maximum adverse excursion reporting by horizon.
- Added execution mode, account mode and decision-gate language to the dashboard/settings UI.

### Access control and deployment

- Changed the final subscription fallback from fail-open to fail-closed.
- Replaced the deployment template's live-credential defaults with paper credentials, Shadow mode, disabled live/EOD/legacy locks and a consistent user ID across web and worker services.

## Automated validation performed

- Python compilation across the repository.
- Pure unit tests for:
  - approvable and blocked setups;
  - stale snapshots;
  - regular-session-only setup bars;
  - stop-risk and notional position sizing;
  - no forced minimum share;
  - bounded heuristic probability;
  - chronological split ordering;
  - no cross-session labels;
  - extended-hours model exclusion;
  - same-session horizon eligibility;
  - forward return/MFE/MAE calculations;
  - incomplete checkpoint coverage rejection;
  - Redis bot-position ownership registry round trips.

Redis, Streamlit, Alpaca and broker-order integration tests remain opt-in because this environment does not contain the user's credentials or live infrastructure.

## Remaining limitations and risks

1. **No profitability guarantee.** Correct engineering cannot establish a durable market edge.
2. **Forward checkpoint telemetry is not a fill simulator.** It excludes spread, slippage, latency, fees, rejected orders and partial fills.
3. **Single holdout, not full walk-forward research.** The model is safer than before, but a production research program should add rolling walk-forward evaluation and regime-stratified results.
4. **Per-ticker models are in process memory.** They retrain after worker startup rather than loading versioned persisted artifacts.
5. **IEX/free-feed limitations.** Coverage and quote quality can differ from SIP and live executable prices.
6. **Long-biased setup engine.** Current canonical scoring and outcomes evaluate long intraday setups.
7. **Streamlit monolith.** `services/web/app.py` remains large and contains historical duplicate helpers. It is functional but should eventually be split into page and service modules.
8. **Legacy modules remain in the repository.** They are disabled or bypassed, but further deletion can happen after a stable Shadow/Paper burn-in.
9. **No broker sandbox test was run here.** Paper-order behavior, bracket child orders and EOD flows must be observed against the user's Alpaca paper account.
10. **Market holidays and early closes depend on Alpaca market-clock behavior.** Do not replace broker-clock checks with local weekday assumptions.

## Required rollout

- Keep `EXECUTION_MODE=shadow` initially.
- Run complete regular-market sessions and inspect decision reasons and checkpoint resolution.
- Accumulate a meaningful multi-regime sample before interpreting positive rates.
- Estimate realistic transaction costs and compare them against average final return/MFE.
- Promote to Paper only after the telemetry remains coherent.
- Treat Live mode as a separate deployment decision with minimal risk and explicit human review.
