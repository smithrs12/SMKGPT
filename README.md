# SMKGPT Day Trader — V2 Hardened

SMKGPT Day Trader is a Streamlit monitoring dashboard plus a Redis-backed Alpaca worker for intraday equity signals. V2 consolidates the decision path into one canonical worker and defaults to **Shadow mode**, where approved signals are logged and measured but no broker orders are sent.

> This software does not predict profits or eliminate trading risk. Model probabilities are validation outputs, not guarantees. Keep the system in Shadow mode until it has accumulated enough forward outcomes to justify paper testing.

## What V2 changes

- One canonical day-trading decision path: market snapshot → transparent setup score → validated model gate → risk sizing → bracket execution.
- Three explicit modes: `shadow`, `paper`, and `live`.
- Live execution requires both a live Alpaca connection and the server-side `ENABLE_LIVE_AUTOTRADE=True` lock.
- Setup scores are 0–100 quality scores, not probabilities.
- Heuristic model output is restricted to monitoring and cannot authorize an order.
- Chronological, purged model holdouts replace random time-series splits.
- Model features and labels reset by New York market session and exclude extended-hours bars.
- Session VWAP replaces rolling-window pseudo-VWAP.
- Shadow approvals are measured at forward 15/30/60-minute checkpoints with final return, MFE and MAE.
- Risk sizing is based on stop distance and capped by account risk, notional exposure, buying power and maximum quantity.
- Paper/live entries use one broker-managed bracket order; legacy RL/swing execution is disabled by default.

## Quick start

1. Create an environment and install the service requirements.

   ```bash
   python -m venv .venv
   source .venv/bin/activate
   pip install -r services/web/requirements.txt
   pip install -r services/worker/requirements.txt
   ```

2. Copy `.env.example` to `.env` and configure Redis plus Alpaca **paper** credentials.

   ```bash
   cp .env.example .env
   ```

3. Keep these safety settings unchanged initially. For a private single-user build without Stripe, `REQUIRE_ACTIVE_SUBSCRIPTION=False` is an explicit local-only option:

   ```dotenv
   EXECUTION_MODE=shadow
   ENABLE_LIVE_AUTOTRADE=False
   REQUIRE_ACTIVE_SUBSCRIPTION=True
   ENABLE_LEGACY_SWING_EXECUTION=False
   DAY_FAILOPEN_N=0
   EOD_LIQUIDATION_ENABLED=False
   ```

4. Start the worker from the repository root.

   ```bash
   python services/worker/trading_worker.py
   ```

5. Start the dashboard in another terminal.

   ```bash
   streamlit run services/web/app.py
   ```

## Safe promotion sequence

1. **Shadow:** collect forward outcomes across different market regimes and review Model Validation.
2. **Paper:** promote only after the model has real holdout metrics and shadow outcomes are stable after accounting for likely trading costs.
3. **Live:** requires an explicit live account, legal consent, `EXECUTION_MODE=live`, and `ENABLE_LIVE_AUTOTRADE=True`. Start with the smallest practical risk limits.

Do not promote based only on a high displayed probability, one profitable day, or in-sample model accuracy.

## Validation

Run the deterministic local checks:

```bash
python -m compileall -q .
pytest -q
```

Pure tests cover setup blockers, regular-session handling, risk sizing, chronological/purged model behavior, cross-session leakage prevention and shadow outcome calculations. Redis, Streamlit and Alpaca integration tests are opt-in because they require live infrastructure.

## Key documentation

- `V2_AUDIT.md` — detailed logic and safety audit.
- `RUNBOOK.md` — operating modes, telemetry and troubleshooting.
- `SETTINGS.md` — active V2 configuration reference.
- `CHANGELOG.md` — V2 changes.
