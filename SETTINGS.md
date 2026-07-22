# V2 Settings Reference

## Execution safety

| Setting | Default | Meaning |
|---|---:|---|
| `EXECUTION_MODE` | `shadow` | `shadow` logs only, `paper` sends paper orders, `live` sends live orders only when separately unlocked. |
| `ENABLE_LIVE_AUTOTRADE` | `False` | Server-side live-order lock. Keep false unless intentionally deploying live execution. |
| `REQUIRE_ACTIVE_SUBSCRIPTION` | `True` | Keeps hosted/SaaS access fail-closed. Set false only for an intentional private single-user deployment. |
| `ENABLE_LEGACY_SWING_EXECUTION` | `False` | Keeps the old RL/swing engine disabled. The canonical V2 day engine does not use it. |
| `DAY_FAILOPEN_N` | `0` | Fail-open candidate injection is disabled. |
| `MAX_TRADES_PER_CYCLE` | `1` | Maximum new entries per worker cycle. |
| `EOD_LIQUIDATION_ENABLED` | `False` | Optional Paper/Live EOD cleanup. It acts only on symbols recorded as opened by SMKGPT; use a dedicated Alpaca account whenever possible. |

## Setup-quality gate

| Setting | Default | Meaning |
|---|---:|---|
| `MIN_SETUP_SCORE` | `70` | Minimum 0–100 transparent setup-quality score. Not a probability. |
| `DAY_MIN_BARS` | `45` | Minimum usable regular-session 1-minute bars. |
| `DAY_MAX_SNAPSHOT_AGE_SEC` | `180` | Maximum age of the latest snapshot. |
| `DAY_PRICE_MIN` / `DAY_PRICE_MAX` | `2` / `500` | Eligible price range. |
| `DAY_MIN_DOLLAR_VOL` | `1000000` | Minimum rolling 5-minute dollar volume. |
| `MAX_SPREAD_PCT` | repository default | Maximum spread when a usable spread observation is supplied. |

The setup engine also fails closed for invalid OHLCV, below-VWAP long setups, excessive VWAP extension, nonpositive three-bar momentum and overextended RSI.

## Model-validation gate

| Setting | Default | Meaning |
|---|---:|---|
| `MIN_MODEL_PROBABILITY` | `0.60` | Minimum validated probability after quality shrinkage. |
| `MODEL_MIN_SAMPLES` | `220` | Minimum labeled observations before fitting. |
| `MODEL_MIN_SESSIONS` | `8` | Minimum distinct regular market sessions. |
| `MODEL_TRAIN_BARS` | `5000` | Requested 1-minute history for each training ticker. |
| `MODEL_MIN_TEST_SAMPLES` | `40` | Minimum chronological holdout size. |
| `MODEL_HORIZON_BARS` | `5` | Forward-label horizon in bars. |
| `MODEL_LABEL_THRESHOLD_BPS` | `12` | Neutral zone around zero return; small moves are not labeled. |
| `MODEL_MIN_BALANCED_ACCURACY` | `0.52` | Minimum out-of-sample balanced accuracy. |
| `MODEL_MIN_PRECISION` | `0.50` | Minimum positive-class precision. |
| `MODEL_MAX_BRIER` | `0.255` | Maximum probability-error score. Lower is better. |
| `MODEL_MIN_QUALITY_WEIGHT` | `0.12` | Minimum composite quality weight. |
| `MODEL_RETRAIN_FREQUENCY_HOURS` | `24` | Retraining cadence after startup training. |

The heuristic fallback stays close to 50% and cannot authorize execution.

## Risk sizing

| Setting | Default | Meaning |
|---|---:|---|
| `DAY_RISK_PCT` | `0.0025` | Maximum account-equity risk per trade based on entry-to-stop distance (0.25%). |
| `DAY_MAX_NOTIONAL_PCT` | `0.10` | Maximum account-equity notional allocation per trade. |
| `MAX_TRADE_AMOUNT` | repository/user value | Absolute notional cap. |
| `DAY_MIN_RR` | `2.0` | Minimum target distance in units of stop risk. |
| `DAY_USE_BRACKET` | `True` | Uses a broker-managed stop/target bracket. |

Quantity is the minimum allowed by risk budget, notional cap, buying power, maximum trade amount and maximum quantity. If the result is less than one share, the trade is rejected rather than forced to one share.

## Shadow outcome telemetry

| Setting | Default | Meaning |
|---|---:|---|
| `SHADOW_OUTCOME_HORIZONS_MIN` | `15,30,60` | Same-session checkpoints for final return, MFE and MAE. Checkpoints that would cross 4:00 PM ET are not queued. |

## Recommended starting configuration

```dotenv
EXECUTION_MODE=shadow
ENABLE_LIVE_AUTOTRADE=False
ENABLE_LEGACY_SWING_EXECUTION=False
DAY_FAILOPEN_N=0
MIN_SETUP_SCORE=70
MIN_MODEL_PROBABILITY=0.60
DAY_RISK_PCT=0.0025
DAY_MAX_NOTIONAL_PCT=0.10
DAY_MIN_RR=2.0
DAY_USE_BRACKET=True
```

Thresholds should be changed from observed rejection and forward-outcome data. Lowering gates merely to create more signals reduces the integrity of the validation process.
