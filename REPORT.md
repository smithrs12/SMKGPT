# V2 Architecture Report

## Canonical runtime

```text
Streamlit UI
    ↕ Redis settings, decisions, outcomes, account telemetry
Canonical trading worker
    → Alpaca market data
    → regular-session setup engine
    → validated per-ticker model gate
    → execution/account safety gate
    → stop-risk position sizing
    → broker bracket order (Paper/Live only)
```

## Primary modules

- `services/web/app.py` — dashboard, settings, account connection and Model Validation UI.
- `services/worker/trading_worker.py` — only canonical scanning/decision/execution loop.
- `services/worker/main_user_isolated.py` — compatibility alias to the canonical worker.
- `common/signal_engine.py` — transparent regular-session long setup evaluation.
- `common/ensemble_model.py` — feature engineering, chronological training, inference and validation metrics.
- `common/meta_approval_system.py` — fail-closed model readiness/probability gate.
- `common/risk_sizing.py` — deterministic stop-risk sizing.
- `common/execution_manager.py` — authorized bracket execution and guarded management paths.
- `common/outcome_validation.py` — pure forward checkpoint math.
- `common/utils/telemetry.py` — Redis decision, outcome, trade, equity and bot-position ownership records.
- `common/technical_indicators.py` — timestamp-preserving snapshots and session VWAP.

## Safety defaults

| Flag | V2 default |
|---|---:|
| `EXECUTION_MODE` | `shadow` |
| `ENABLE_LIVE_AUTOTRADE` | `False` |
| `ENABLE_LEGACY_SWING_EXECUTION` | `False` |
| `DAY_FAILOPEN_N` | `0` |
| `MAX_TRADES_PER_CYCLE` | `1` |
| `DAY_RISK_PCT` | `0.0025` |
| `DAY_MAX_NOTIONAL_PCT` | `0.10` |
| `DAY_USE_BRACKET` | `True` |
| `EOD_LIQUIDATION_ENABLED` | `False` |
| `REQUIRE_ACTIVE_SUBSCRIPTION` | `True` |

See `V2_AUDIT.md` for detailed findings and remaining limitations.
