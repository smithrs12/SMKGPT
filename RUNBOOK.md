# SMKGPT V2 Operations Runbook

## Operating principle

The worker is designed to fail closed. Missing market data, stale bars, an unvalidated model, account-mode mismatch, unavailable risk controls or an execution-lock mismatch should prevent a new order.

## Subscription mode

Hosted/SaaS deployments should keep `REQUIRE_ACTIVE_SUBSCRIPTION=True`. A private single-user deployment may set it to `False` explicitly; this bypasses billing access checks but does not weaken Shadow/Paper/Live order safety.

## Execution modes

### Shadow

`EXECUTION_MODE=shadow`

- Scans, scores and validates signals.
- Sends no orders and does not modify positions.
- Logs accepted and rejected decisions.
- Queues same-session forward checkpoints at configured horizons.
- Recommended default for development and ongoing strategy validation.

### Paper

`EXECUTION_MODE=paper`

- Requires the connected Alpaca account to be paper.
- Uses stop-risk sizing and one bracket order per entry.
- Rejects duplicate entries when a position or open buy order already exists.
- Still carries realistic limitations: paper fills do not prove live fill quality.

### Live

```dotenv
EXECUTION_MODE=live
ENABLE_LIVE_AUTOTRADE=True
```

Live mode also requires the worker to confirm a live Alpaca scope. The dashboard will not save Live mode unless the server lock, account mode and legal consent all agree.

## Decision pipeline

1. Fetch fresh 1-minute bars.
2. Restrict the day setup and model to 09:30–16:00 New York time.
3. Evaluate hard blockers and a bounded 0–100 setup score.
4. Run model inference.
5. Confirm model readiness using chronological holdout sample count, balanced accuracy, precision, Brier score and quality weight.
6. Confirm execution mode and Alpaca account scope.
7. Confirm position limit, cooldown, buying power and risk-governor state.
8. Calculate quantity from stop risk and notional caps.
9. Submit a single broker-managed bracket order in Paper/Live mode only.

## Signal language

- **Setup rejected:** hard market-data, liquidity, momentum, VWAP or quality blocker.
- **Model rejected:** setup passed, but the model is untrained, insufficiently validated or below the probability gate.
- **Shadow approved:** both gates passed; no order was sent.
- **Order submitted:** Alpaca accepted the bracket-order request.
- **Execution rejected:** the final executor or broker rejected the order.

None of these statuses guarantees that a trade will be profitable.

## Redis telemetry

- `user:{uid}:decisions` — rolling decision audit trail.
- `user:{uid}:last_decision` — latest decision.
- `user:{uid}:pending_signal_outcomes` — due shadow validation checkpoints.
- `user:{uid}:signal_outcomes` — resolved and expired checkpoints.
- `user:{uid}:last_cycle_summary` — latest worker-cycle counts and mode.
- `user:{uid}:last_rejections` — recent worker rejection reasons.
- `user:{uid}:equity_curve` — account-equity snapshots.
- `user:{uid}:worker_hb` — worker heartbeat.
- `user:{uid}:eod_last_run` / `eod_last_status` — EOD audit.

## Shadow validation interpretation

The Model Validation page reports:

- Final return at each checkpoint.
- MFE: maximum favorable movement after the signal.
- MAE: maximum adverse movement after the signal.
- Positive-at-checkpoint rate by horizon.

These are raw long-signal market movements, not backtested fills. They exclude spread, slippage, latency, rejected orders, partial fills and fees. A strategy should be judged on a sufficiently large sample across market regimes, not on a few checkpoints.

## EOD behavior

- New entries stop near the market close.
- Shadow mode records an EOD dry run and never changes broker positions.
- Paper/Live liquidation requires execution authorization and matching account scope.
- Automatic liquidation is disabled by default. When enabled, it acts only on Redis-tracked SMKGPT positions and never calls account-wide cancel/close endpoints.
- A dedicated Alpaca account is still recommended because brokers aggregate manual and automated shares by symbol.

## Troubleshooting

### No signals are approved

Check the Decision Feed and Model Validation page. Common causes:

- Fewer than `DAY_MIN_BARS` regular-session bars.
- Stale snapshot.
- Price below VWAP or overextended above it.
- Insufficient 5-minute dollar volume.
- Nonpositive short-term momentum.
- Model not trained across enough distinct sessions.
- Holdout quality below the gate.

Do not fix this by enabling fail-open behavior. Adjust a threshold only after reviewing rejected telemetry and forward outcomes.

### Model never becomes ready

- Confirm `MODEL_TRAIN_BARS` supplies enough 1-minute history.
- Confirm the data includes at least `MODEL_MIN_SESSIONS` distinct regular sessions.
- Inspect holdout sample count and class balance.
- A model that fails quality gates should remain unready; do not substitute fake confidence.

### Worker is running but dashboard is empty

- Verify `REDIS_URL` is identical for web and worker.
- Check `user:{uid}:worker_hb`.
- Confirm both services use the same `USER_ID`/`USER_SESSION_ID`.
- Confirm Alpaca credentials are stored under the same user.

### Orders are blocked

Inspect decision reasons and confirm:

- `EXECUTION_MODE` matches the Alpaca paper/live scope.
- Live mode has the server lock enabled.
- No position or open entry order already exists.
- Risk sizing produced a quantity greater than zero.
- Subscription and risk-governor checks are available.

## Release validation

```bash
python -m compileall -q .
pytest -q
```

Then run at least one full regular-market session in Shadow mode and inspect decisions, checkpoint resolution, worker heartbeat and model metadata before enabling Paper mode.
