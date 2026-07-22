# trading_worker.py

import os
import time
import json
import redis
import threading
import sys
from datetime import datetime, timedelta, timezone
import pandas as pd

from common.config import config, set_user_id
from common.trading_state import trading_state
from common.market_regime import regime_detector, MarketRegimeDetector
from common.utils.logger import logger, deduped_log

# Use TI only for the snapshot (filters come from filter_logic)
from common.technical_indicators import get_indicator_snapshot

# Ensemble model (module alias via common/__init__.py)
from common import ensemble_model

from common.meta_approval_system import meta_approval_system

# Prefer the tolerant filter wrappers exported by filter_logic
from common.filter_logic import (
    calculate_price_momentum,
    passes_all_filters,
    passes_vwap,
    passes_volume_spike,
    passes_daytrade_filters,
    scan_daytrade_candidates_dynamic,
)
from common.signal_engine import evaluate_daytrade_setup
from common.outcome_validation import (
    calculate_long_signal_outcome,
    eligible_intraday_horizons,
    parse_outcome_horizons,
)
from common.utils.telemetry import (
    fetch_pending_signal_outcomes,
    queue_signal_outcomes,
    replace_pending_signal_outcomes,
    write_decision_log,
    write_signal_outcome,
)

# ✅ execution layer
from common.execution_manager import ultra_advanced_trading_logic

# worker helpers
from services.worker.watchlist_optimizer import optimize_watchlist
from common.market_status_manager import MarketStatusManager
from common.utils.watchlist import get_user_watchlist, get_current_universe
from services.worker.daytrade_scanner import scan_daytrade_candidates

from common import api_manager
from common.utils.redis_cache import get_redis_client
from common.utils.key_utils import redis_key

# --- Indicator snapshot compatibility shim ---
try:
    # If your repo exposes a builder in filter_logic, use it.
    from common.filter_logic import build_indicator_snapshot as get_indicator_snapshot  # type: ignore
except Exception:
    # Last-resort: avoid NameError; just return whatever was passed as `data`
    def get_indicator_snapshot(ticker: str, *_, **kwargs):
        """
        Fallback snapshot builder. If callers pass data=<snapshot-like>, return it.
        Prevents NameError when a dedicated indicator module isn't present.
        """
        return kwargs.get("data") or {}

# --- BEGIN PATCH: cycle cadence controls (scale-friendly) ---
import os
import time
import hashlib

CYCLE_INTERVAL_OPEN_SEC = int(os.getenv("CYCLE_INTERVAL_OPEN_SEC", "60"))       # during trading window
CYCLE_INTERVAL_CLOSED_SEC = int(os.getenv("CYCLE_INTERVAL_CLOSED_SEC", "300"))  # market closed / outside window
CYCLE_JITTER_SEC = int(os.getenv("CYCLE_JITTER_SEC", "5"))                     # deterministic per-user jitter (0..N)

def _deterministic_jitter_seconds(user_id: str, max_jitter: int) -> int:
    if not user_id or max_jitter <= 0:
        return 0
    h = hashlib.sha256(user_id.encode("utf-8")).digest()
    return int(h[0]) % (max_jitter + 1)

def _target_cycle_interval_sec(user_id: str, market_open: bool, trading_window: bool) -> int:
    base = CYCLE_INTERVAL_OPEN_SEC if (market_open and trading_window) else CYCLE_INTERVAL_CLOSED_SEC
    return max(5, int(base) + _deterministic_jitter_seconds(user_id, CYCLE_JITTER_SEC))

def _sleep_to_maintain_cadence(loop_started_monotonic: float, target_interval_sec: int) -> None:
    elapsed = time.monotonic() - loop_started_monotonic
    sleep_for = max(0.0, float(target_interval_sec) - float(elapsed))
    time.sleep(sleep_for)
# --- END PATCH ---


# =========================
# Redis + Auth helpers
# =========================

# --- Dynamic day-scan helpers (bulk + rotating) ---
import math
import numpy as np

# Config knobs (can also mirror in your Streamlit/Redis later)
SCAN_CHUNK = int(getattr(config, "DAY_SCAN_CHUNK", 250))         # how many symbols to scan per cycle
SCAN_BARS  = int(getattr(config, "DAY_SCAN_BARS", 120))          # 1-min bars depth for metrics
SCAN_TF    = getattr(config, "DAY_SCAN_TIMEFRAME", "1Min")       # "1Min"
SCAN_FEED  = getattr(config, "ALPACA_FEED", "iex") or "iex"      # default feed (fallback to 'iex')
SCAN_TOPN  = int(getattr(config, "DAY_WATCHLIST_SIZE", 50))      # how many names to return to the worker
SCAN_SLEEP_PER_SYMBOL = float(getattr(config, "DAY_SCAN_SLEEP_PER_SYMBOL", 0.0))  # safety if falling back

# === Unified market snapshot fetch (cached → fresh → Alpaca fallback) ===
import time
import pandas as pd

def _fetch_snapshot(ticker: str, fresh_pull: bool = False, minutes: int = 180) -> pd.DataFrame | None:
    """
    Try your project's indicator snapshot first (cached/fresh), then fall back to Alpaca bars
    and enrich to include vwap/rsi/adx, etc. Returns a DataFrame or None.
    """
    # 1) try project snapshot function(s)
    try:
        # prefer common.technical_indicators.get_indicator_snapshot if your repo has it
        from common.technical_indicators import get_indicator_snapshot as _get  # type: ignore
    except Exception:
        _get = None

    df = None
    if _get:
        try:
            df = _get(ticker, minutes=minutes, fresh=fresh_pull)  # type: ignore
        except TypeError:
            try:
                # some repos don't support minutes/fresh kwargs
                df = _get(ticker)  # type: ignore
            except Exception:
                df = None
        except Exception:
            df = None

        # if fresh failed, try cached
        if (df is None or getattr(df, "empty", False)) and fresh_pull:
            try:
                df = _get(ticker, minutes=minutes, fresh=False)  # type: ignore
            except Exception:
                df = None

    # 2) fallback: quick build from Alpaca bars
    if df is None or getattr(df, "empty", False):
        try:
            from common.filter_logic import _build_snapshot_via_alpaca, build_indicator_snapshot  # type: ignore
        except Exception:
            _build_snapshot_via_alpaca = None
            build_indicator_snapshot = None

        try:
            if _build_snapshot_via_alpaca:
                df_raw = _build_snapshot_via_alpaca(ticker, minutes=minutes)
                if build_indicator_snapshot:
                    df = build_indicator_snapshot(ticker, df=df_raw)
                else:
                    df = df_raw
        except Exception:
            df = None

    # 3) final sanity
    if df is not None and isinstance(df, pd.DataFrame) and not df.empty:
        # make sure index is time-ordered and tz-aware
        try:
            if not isinstance(df.index, pd.DatetimeIndex):
                if "timestamp" in df.columns:
                    df = df.set_index(pd.to_datetime(df["timestamp"], utc=True, errors="coerce")).sort_index()
                else:
                    df.index = pd.to_datetime(df.index, utc=True, errors="coerce")
            df = df.sort_index()
        except Exception:
            pass
        return df

    return None


def _configured_shadow_outcome_horizons() -> list[int]:
    raw = getattr(
        config,
        "SHADOW_OUTCOME_HORIZONS_MIN",
        os.getenv("SHADOW_OUTCOME_HORIZONS_MIN", "15,30,60"),
    )
    return parse_outcome_horizons(raw)


def _resolve_pending_signal_outcomes(user_id: str, *, max_records: int = 500) -> dict:
    """Resolve due shadow checkpoints without sending or modifying broker orders."""
    pending = fetch_pending_signal_outcomes(user_id, limit=max_records)
    if not pending:
        return {"resolved": 0, "expired": 0, "remaining": 0}

    now_epoch = datetime.now(timezone.utc).timestamp()
    remaining = []
    snapshots: dict[str, pd.DataFrame | None] = {}
    resolved = 0
    expired = 0

    for record in pending:
        try:
            due_epoch = float(record.get("due_ts") or 0)
        except (TypeError, ValueError):
            due_epoch = 0.0

        if due_epoch <= 0:
            write_signal_outcome(
                user_id,
                {**record, "status": "expired", "reason": "invalid due timestamp"},
            )
            expired += 1
            continue

        if now_epoch < due_epoch:
            remaining.append(record)
            continue

        symbol = str(record.get("symbol") or "").upper().strip()
        if not symbol:
            write_signal_outcome(
                user_id,
                {**record, "status": "expired", "reason": "missing symbol"},
            )
            expired += 1
            continue

        if symbol not in snapshots:
            try:
                horizon = int(record.get("horizon_minutes") or 60)
            except (TypeError, ValueError):
                horizon = 60
            snapshots[symbol] = _fetch_snapshot(
                symbol,
                fresh_pull=True,
                minutes=max(240, horizon + 120),
            )

        outcome, reason = calculate_long_signal_outcome(
            snapshots.get(symbol),
            signal_ts=record.get("signal_ts"),
            due_ts=due_epoch,
            entry_price=record.get("entry_price"),
        )
        if outcome is not None:
            write_signal_outcome(user_id, {**record, **outcome})
            resolved += 1
            continue

        # Allow for ordinary quote/bar latency, but do not carry intraday checkpoints
        # indefinitely or accidentally resolve them against the next trading day.
        stale_after = due_epoch + 20 * 60
        if now_epoch >= stale_after:
            write_signal_outcome(
                user_id,
                {**record, "status": "expired", "reason": reason},
            )
            expired += 1
        else:
            remaining.append(record)

    replace_pending_signal_outcomes(user_id, remaining)
    return {"resolved": resolved, "expired": expired, "remaining": len(remaining)}



def _utcnow():
    try:
        return datetime.now(timezone.utc)
    except Exception:
        return datetime.utcnow().replace(tzinfo=timezone.utc)

def is_near_eod(client, *, minutes: int = None) -> bool:
    """
    True if market is open and we are within `minutes` of next close.
    """
    minutes = int(minutes or os.getenv("EOD_BUFFER_MINUTES", "15"))
    try:
        clock = api_manager.safe_api_call(client.get_clock)
        if not clock or not getattr(clock, "is_open", False):
            return False
        nxt_close = getattr(clock, "next_close", None)
        if not nxt_close:
            return False
        # Alpaca v2 returns aware datetimes; normalize to aware UTC
        now = _utcnow()
        close_dt = nxt_close if getattr(nxt_close, "tzinfo", None) else nxt_close.replace(tzinfo=timezone.utc)
        return (close_dt - now) <= timedelta(minutes=minutes)
    except Exception:
        return False

# ==== Risk / Circuit-Breaker helpers (worker-local shim) ======================
# These mirror the helpers used in the app/UI so workers can run independently.
try:
    from common.utils.redis_cache import get_redis_client as _get_rc
except Exception:
    _get_rc = lambda: None  # fallback if common isn't available

def _b(x):
    if isinstance(x, (bytes, bytearray)):
        try:
            return x.decode("utf-8", errors="ignore")
        except Exception:
            return str(x)
    return x

def _is_true(val) -> bool:
    s = str(_b(val) if val is not None else "false").strip().lower()
    return s in ("1", "true", "yes", "on")

def _is_halted(uid: str, rc=None) -> bool:
    """
    Check if user is halted by circuit breaker.
    Reads Redis key: user:{uid}:breaker:halted  ∈ {"true"/"false"}.
    """
    rc = rc or _get_rc()
    if not rc:
        return False
    try:
        return _is_true(rc.get(f"user:{uid}:breaker:halted"))
    except Exception:
        return False

def _halt(uid: str, reason: str, ttl: int = 3600, rc=None):
    """
    Trip the circuit breaker with a reason for a TTL (seconds).
    Writes:
      user:{uid}:breaker:halted = "true"
      user:{uid}:breaker:last_reason = <reason>
    """
    rc = rc or _get_rc()
    if not rc:
        return
    try:
        p = rc.pipeline()
        p.set(f"user:{uid}:breaker:halted", "true", ex=ttl)
        p.set(f"user:{uid}:breaker:last_reason", reason, ex=ttl)
        p.execute()
    except Exception:
        pass

def _last_halt_reason(uid: str, rc=None) -> str:
    """
    Return last breaker reason (empty if none).
    """
    rc = rc or _get_rc()
    if not rc:
        return ""
    try:
        v = rc.get(f"user:{uid}:breaker:last_reason")
        return _b(v) or ""
    except Exception:
        return ""

def _error_burst(uid: str, inc: bool = False, rc=None, window_sec: int = None) -> int:
    """
    Track short-term error bursts to trigger a temporary halt.
    Key: user:{uid}:breaker:error_burst (with TTL)
    """
    rc = rc or _get_rc()
    if not rc:
        return 0
    key = f"user:{uid}:breaker:error_burst"
    if inc:
        import os
        win = window_sec or int(os.getenv("ERROR_BURST_WINDOW", "60"))
        try:
            p = rc.pipeline()
            p.incr(key, 1)
            p.expire(key, win)
            val, _ = p.execute()
            try:
                return int(val or 0)
            except Exception:
                return 0
        except Exception:
            return 0
    else:
        try:
            return int(rc.get(key) or 0)
        except Exception:
            return 0
# ==============================================================================

# ---------------- Daily rollover & breaker helpers ----------------
from datetime import date  # (keep if you don't already import it above)

try:
    from common.utils.redis_cache import get_redis_client
except Exception:
    def get_redis_client():
        return None

def _risk_reset_if_new_day(uid: str, rc=None, logger=None):
    """
    Idempotent daily reset. If Redis 'day_date' != today:
      - resets daily risk counters
      - clears breaker flags/reasons
      - rotates per-day logs
    Safe to call at any time (market open/closed).
    """
    try:
        rc = rc or get_redis_client()
        if not rc:
            return  # no Redis, nothing to reset

        today = date.today().isoformat()
        key_day   = f"user:{uid}:day_date"
        last = rc.get(key_day) or ""

        # only do work once per day
        if str(last) != today:
            p = rc.pipeline()
            p.set(key_day, today)

            # risk counters you use elsewhere
            p.set(f"user:{uid}:risk:daily_loss", "0")
            p.set(f"user:{uid}:risk:daily_trades", "0")

            # breaker flags/messages
            p.set(f"user:{uid}:breaker:active", "false")
            p.delete(f"user:{uid}:breaker:last_reason")

            # per-day debug lists (optional)
            p.delete(f"user:{uid}:last_rejections")

            # you can add more per-day keys here if you use them
            p.execute()

            if logger is not None and hasattr(logger, "deduped_log"):
                logger.deduped_log("info", f"🔁 New trading day detected — counters reset ({today})")
    except Exception:
        # Never let this stop the loop
        pass

def _probe_scan_datapath(tag="scan-probe"):
    try:
        from common import api_manager
        from common.config import config as _cfg
        api = api_manager.api
        if not api:
            return
        end = datetime.now(timezone.utc)
        start = end - timedelta(minutes=30)
        syms = ["SPY", "AAPL", "MSFT", "NVDA"]

        resp = api_manager.safe_api_call(
            api.get_bars, syms, "1Min",
            start=start.isoformat(), end=end.isoformat(),
            feed=getattr(_cfg, "ALPACA_FEED", "iex"), limit=30, adjustment="raw"
        )
        df = getattr(resp, "df", None)
        if df is None:
            try:
                import pandas as pd
                df = pd.DataFrame(resp)
            except Exception:
                df = None

        if df is None or df.empty:
            logger.warning(f"🧪 {tag}: 1Min bars came back EMPTY (feed={getattr(_cfg, 'ALPACA_FEED', 'iex')})")
        else:
            try:
                if hasattr(df, "index") and hasattr(df.index, "names") and isinstance(df.index, tuple):
                    df = df.reset_index()
            except Exception:
                pass
            uniq = len(set(df["symbol"])) if "symbol" in df.columns else None
            logger.info(f"🧪 {tag}: 1Min bars ok shape={getattr(df, 'shape', None)} symbols={uniq}")
    except Exception as e:
        logger.error(f"🧪 {tag}: probe failed: {type(e).__name__}: {e}")

def _apply_adaptive_filter(candidates, config, logger, trading_state=None, snap=None):
    """Apply only deterministic pre-filtering before the V2 setup evaluator.

    Day-trade candidates are intentionally retained here because the per-ticker
    setup engine evaluates fresh OHLCV, liquidity, VWAP, momentum and staleness.
    The old implementation referenced undefined predicates and could silently
    pass every symbol or inject fail-open candidates.
    """
    candidates = [str(sym or "").upper().strip() for sym in (candidates or [])]
    candidates = [sym for sym in candidates if sym]
    checked = len(candidates)
    rejections = {}

    if bool(getattr(config, "DAY_TRADE_MODE", False)):
        filtered = list(dict.fromkeys(candidates))
    else:
        filtered = []
        for sym in candidates:
            try:
                if passes_all_filters(sym):
                    filtered.append(sym)
                else:
                    rejections["legacy_swing_filters"] = rejections.get("legacy_swing_filters", 0) + 1
            except Exception as exc:
                key = f"error:{type(exc).__name__}"
                rejections[key] = rejections.get(key, 0) + 1

    try:
        if trading_state is not None:
            trading_state.qualified_watchlist = list(filtered)
    except Exception:
        pass

    return filtered, checked, rejections

def _next_scan_chunk(universe: list[str]) -> list[str]:
    """Rotate across the full universe: return the next chunk for this cycle."""
    n = len(universe or [])
    if n == 0:
        return []
    off = int(getattr(trading_state, "scan_offset", 0) or 0) % n
    size = max(1, min(SCAN_CHUNK, n))
    tickers = universe[off:off + size]
    # wrap-around if needed
    if len(tickers) < size:
        tickers += universe[: size - len(tickers)]
    trading_state.scan_offset = (off + size) % n
    return tickers


def _rotate_day_slice(universe: list[str], limit: int, step: int | None = None) -> list[str]:
    """Return the next rotating slice of the day-trade universe."""
    if not universe:
        return []

    n = len(universe)
    step = step if step is not None else int(getattr(config, "DAY_ROTATION_STEP", 25))
    step = max(1, step)
    offset = int(getattr(trading_state, "day_rot_offset", 0)) % n
    ring = list(universe[offset:]) + list(universe[:offset])
    slice_size = max(1, min(int(limit or len(universe)), n))
    out = ring[:slice_size]
    trading_state.day_rot_offset = (offset + step) % n
    return out

def _try_multi_get_bars(api, symbols: list[str], timeframe: str, limit: int, feed: str) -> pd.DataFrame | None:
    """
    Fast path: many Alpaca SDKs accept a list of symbols and return a MultiIndex DataFrame.
    Returns DataFrame or None on failure.
    """
    try:
        bars = api.get_bars(symbols, timeframe, limit=limit, feed=feed)  # type: ignore
        if hasattr(bars, "df"):
            df = bars.df
        else:
            df = pd.DataFrame(bars)
        if isinstance(df.index, pd.MultiIndex) and "symbol" in df.index.names:
            return df
        # Some SDKs give columns like ['symbol','t','o','h','l','c','v','vw']
        if "symbol" in df.columns and "t" in df.columns:
            df["timestamp"] = pd.to_datetime(df["t"], utc=True, errors="coerce")
            df = df.dropna(subset=["timestamp"]).sort_values(["symbol", "timestamp"])
            df = df.set_index(["symbol", "timestamp"])
            return df
        return df
    except Exception:
        return None

def _fallback_loop_get_bars(api, symbols: list[str], timeframe: str, limit: int, feed: str) -> pd.DataFrame:
    frames = []
    for s in symbols:
        try:
            b = api.get_bars(s, timeframe, limit=limit, feed=feed)
            if hasattr(b, "df"):
                df = b.df
                if isinstance(df.index, pd.MultiIndex) and s in df.index.get_level_values(0):
                    df = df.xs(s, level=0)
            elif isinstance(b, pd.DataFrame):
                df = b
            else:
                df = pd.DataFrame(b)
            # normalize
            if "t" in df.columns:
                df["timestamp"] = pd.to_datetime(df["t"], utc=True, errors="coerce")
            elif "timestamp" not in df.columns and df.index.name not in ("timestamp", None):
                # best effort
                df["timestamp"] = pd.to_datetime(df.index, utc=True, errors="coerce")
            df["symbol"] = s
            df = df.dropna(subset=["timestamp"]).sort_values("timestamp").set_index(["symbol", "timestamp"])
            frames.append(df)
            if SCAN_SLEEP_PER_SYMBOL:
                time.sleep(SCAN_SLEEP_PER_SYMBOL)
        except Exception:
            continue
    if frames:
        return pd.concat(frames, axis=0, sort=False)
    return pd.DataFrame()

def _multi_or_loop_bars(api, symbols: list[str], timeframe: str, limit: int, feed: str) -> pd.DataFrame:
    symbols = [s for s in symbols if isinstance(s, str) and s.isalpha() or ":" in s or "." in s]
    if not symbols:
        return pd.DataFrame()
    # try multi
    df = _try_multi_get_bars(api, symbols, timeframe, limit, feed)
    if isinstance(df, pd.DataFrame) and not df.empty:
        return df
    # fallback loop
    return _fallback_loop_get_bars(api, symbols, timeframe, limit, feed)

def _fast_tape_metrics(df_multi: pd.DataFrame) -> pd.DataFrame:
    """
    Compute cheap day metrics per symbol from a MultiIndex bars frame:
      - last close, first open of session (approx from window)
      - RVOL 5 (sum of last 5 / mean of prev 20 sums)
      - $Vol 5m (sum(last 5 vol) * last close)
      - gap = abs((last_close - first_open)/first_open)
      - simple momentum = pct change over last 3 bars
    Returns a per-symbol DataFrame with columns: ['px','rvol5','dvol5','gap','mom'].
    """
    if df_multi is None or df_multi.empty:
        return pd.DataFrame(columns=["px","rvol5","dvol5","gap","mom"])

    # unify column names
    cols = df_multi.columns
    def col(*names):
        for n in names:
            if n in cols:
                return n
        return None

    c_col = col("close", "c")
    o_col = col("open", "o")
    v_col = col("volume", "v")

    if c_col is None or o_col is None or v_col is None:
        return pd.DataFrame(columns=["px","rvol5","dvol5","gap","mom"])

    def _sym_metrics(g: pd.DataFrame) -> pd.Series:
        g = g.copy()
        # numeric
        c = pd.to_numeric(g[c_col], errors="coerce").ffill()
        o = pd.to_numeric(g[o_col], errors="coerce").ffill()
        v = pd.to_numeric(g[v_col], errors="coerce").fillna(0)

        px = float(c.iloc[-1]) if len(c) else np.nan

        v5 = v.rolling(5).sum()
        base = v5.shift(5).rolling(20).mean()
        rvol5 = float(v5.iloc[-1] / base.iloc[-1]) if len(base) and base.iloc[-1] > 0 else np.nan

        dvol5 = float((c.tail(5) * v.tail(5)).sum()) if len(c) >= 5 else np.nan

        try:
            first_o = float(o.iloc[0])
            gap = abs((px - first_o) / first_o) if first_o else np.nan
        except Exception:
            gap = np.nan

        try:
            mom = float(c.pct_change().tail(3).sum())  # rough 3-bar momentum
        except Exception:
            mom = np.nan

        return pd.Series({"px": px, "rvol5": rvol5, "$vol5": dvol5, "gap": gap, "mom": mom})

    out = df_multi.groupby(level=0).apply(_sym_metrics)
    out.rename(columns={"$vol5": "dvol5"}, inplace=True)
    return out

def scan_daytrade_candidates_dynamic(api, cfg, universe: list[str], limit: int = SCAN_TOPN) -> list[str]:
    """
    Rotate through the full universe in chunks, compute cheap tape metrics in bulk,
    apply day thresholds, then return the top N symbols by score.
    """
    if not universe:
        return []

    chunk = _next_scan_chunk(universe)
    if not chunk:
        return []

    # fetch bars in bulk (multi → loop fallback), with feed fallback to 'iex' on sub errors
    df = _multi_or_loop_bars(api, chunk, SCAN_TF, SCAN_BARS, SCAN_FEED)
    if df is None or df.empty:
        return []

    metrics = _fast_tape_metrics(df)
    if metrics.empty:
        return []

    # thresholds from config (match your day filter)
    price_min   = float(getattr(cfg, "DAY_PRICE_MIN", 2.0))
    price_max   = float(getattr(cfg, "DAY_PRICE_MAX", 150.0))
    rvol_min    = float(getattr(cfg, "DAY_RVOL_MIN", 1.5))
    dvol_min    = float(getattr(cfg, "DAY_MIN_DOLLAR_VOL", 5_000_000))
    gap_min_abs = float(getattr(cfg, "DAY_GAP_MIN", 0.02))
    mom_min     = float(getattr(cfg, "PRICE_MOMENTUM_MIN", 0.0))

    # loose mode softens a bit
    if bool(getattr(cfg, "LOOSE_FILTERS", False)):
        rvol_min *= 0.8
        dvol_min = max(0, dvol_min * 0.8)
        gap_min_abs *= 0.8

    # filter
    m = metrics.dropna()
    m = m[(m["px"] >= price_min) & (m["px"] <= price_max)]
    m = m[(m["rvol5"] >= rvol_min) & (m["dvol5"] >= dvol_min)]
    m = m[(m["gap"].abs() >= gap_min_abs)]
    # allow a tiny epsilon below zero if mom_min == 0.0
    eps = 1e-4
    m = m[(m["mom"] >= (mom_min - eps))]

    if m.empty:
        return []

    # score: RVOL (weighted) + normalized $Vol + gap + momentum
    # keep it simple but favor liquid movers
    m = m.assign(
        score = 0.45 * np.tanh((m["rvol5"] - rvol_min) / max(0.1, rvol_min)) +
                0.25 * np.tanh((m["dvol5"] / max(1.0, dvol_min)) - 1.0) +
                0.20 * np.clip(m["gap"], 0, 0.10) +
                0.10 * np.clip(m["mom"], -0.02, 0.02)
    )
    m = m.sort_values("score", ascending=False)

    # return top-N symbols
    out = list(m.index[:max(1, int(limit))])
    return out

def _debug_log_alpaca_hash(user_id: str):
    """Log which *field names* exist (secrets masked) so we can align schemas."""
    try:
        rc = get_redis_client()
    except Exception:
        rc = None
    if not rc:
        logger.deduped_log("warning", "Redis unavailable while checking alpaca hash")
        return
    try:
        h = rc.hgetall(f"user:{user_id}:alpaca") or {}
        keys_present = sorted(list(h.keys()))
        # Mask for safety; just show names present
        logger.deduped_log("warning", f"🔎 user:{user_id}:alpaca fields present → {keys_present}", cooldown_sec=120)
    except Exception as e:
        logger.deduped_log("warning", f"Could not read user:{user_id}:alpaca: {e}", cooldown_sec=120)

def _redis():
    url = os.getenv("REDIS_URL", "redis://localhost:6379")
    try:
        r = redis.Redis.from_url(url, decode_responses=True)
        r.ping()
        print("✅ Redis connected (worker)")
        return r
    except Exception as e:
        print(f"⚠️ Redis not available in worker: {e}")
        return None

redis_client = _redis()

import pandas as pd

# Use the filter module’s builders/fallbacks
from common.filter_logic import (
    get_indicator_snapshot,
    build_indicator_snapshot,
)

# Optional: if you added the Alpaca fallback builder there too
try:
    from common.filter_logic import _build_snapshot_via_alpaca  # type: ignore
except Exception:
    _build_snapshot_via_alpaca = None  # type: ignore

def _compute_snapshot(ticker: str, existing: pd.DataFrame | None = None) -> pd.DataFrame:
    """
    Get a usable snapshot for filters/logging:
      1) use existing if non-empty,
      2) try project indicator snapshot,
      3) try Alpaca bars (if helper present),
      4) last resort: enrich whatever we got.
    """
    if isinstance(existing, pd.DataFrame) and not existing.empty:
        return existing

    snap = get_indicator_snapshot(ticker, data=existing)  # may return None/empty

    if (not isinstance(snap, pd.DataFrame)) or snap.empty:
        if _build_snapshot_via_alpaca is not None:
            try:
                snap = _build_snapshot_via_alpaca(ticker)
            except Exception:
                snap = None

    if (not isinstance(snap, pd.DataFrame)) or snap.empty:
        # last resort: at least return a DataFrame
        snap = pd.DataFrame()

    # Enrich with lightweight indicators if needed
    try:
        snap = build_indicator_snapshot(ticker, df=snap)
    except Exception:
        pass

    return snap if isinstance(snap, pd.DataFrame) else pd.DataFrame()

class _SubscriptionGate:
    """Caches subscription state per user for a short TTL to reduce Redis pings."""
    def __init__(self, ttl_seconds: int = 30):
        self.ttl = ttl_seconds
        self._cache = {}  # user_id -> {"value": bool, "next_check": datetime}

    def is_active(self, user_id: str) -> bool:
        now = datetime.utcnow()
        entry = self._cache.get(user_id)
        if entry and now < entry["next_check"]:
            return bool(entry["value"])

        value = bool(subscription_manager.check_user_subscription(user_id))
        self._cache[user_id] = {"value": value, "next_check": now + timedelta(seconds=self.ttl)}
        return value

_sub_gate = _SubscriptionGate(ttl_seconds=30)

# Cached subscription check (reduces Redis pings)
from common.subscription_manager import subscription_manager
_SUB_CACHE = {"value": True, "next_check": datetime.min}

def check_subscription(user_id: str) -> bool:
    """Return the active-subscription state or an explicit private-mode bypass.

    The bypass is never implicit: hosted/SaaS deployments remain fail-closed by
    default. A private single-user deployment may set
    ``REQUIRE_ACTIVE_SUBSCRIPTION=False`` deliberately.
    """
    if not bool(getattr(config, "REQUIRE_ACTIVE_SUBSCRIPTION", True)):
        return True
    return _sub_gate.is_active(user_id)

# --- Alpaca credential resolvers & diagnostics ---

def _safe_log_redis_url():
    """Log which Redis the worker is using (host:port only)."""
    try:
        import os
        from urllib.parse import urlparse
        ru = os.getenv("REDIS_URL", "")
        if not ru:
            logger.deduped_log("warning", "REDIS_URL is empty in worker env", cooldown_sec=300)
            return
        parts = urlparse(ru)
        hostinfo = f"{parts.hostname}:{parts.port}" if parts.hostname else "(unknown)"
        logger.deduped_log("info", f"🔗 Worker Redis host: {hostinfo}", cooldown_sec=600)
    except Exception as e:
        logger.deduped_log("warning", f"Could not parse REDIS_URL: {e}", cooldown_sec=300)

def _scan_user_keys(user_id: str, prefix_only: bool = True):
    """
    LIGHTWEIGHT namespace peek to confirm we’re looking at the right Redis and the right user_id.
    Logs up to ~30 keys of the form user:{uid}:* (names only).
    """
    try:
        rc = get_redis_client()
    except Exception:
        rc = None
    if not rc:
        logger.deduped_log("warning", "Redis unavailable while scanning user namespace", cooldown_sec=300)
        return
    try:
        pattern = f"user:{user_id}:*"
        names = []
        for i, k in enumerate(rc.scan_iter(match=pattern, count=200)):
            names.append(k)
            if i >= 30:  # cap logs
                break
        logger.deduped_log("info", f"🗂️ Keys under user:{user_id}: → {names}", cooldown_sec=600)
    except Exception as e:
        logger.deduped_log("warning", f"Namespace scan error: {e}", cooldown_sec=300)

# --- add below your existing imports/helpers (e.g., after get_redis_client / redis_key) ---

def _list_candidate_users(rc) -> list[str]:
    """
    Discover user IDs that should have a worker.
    We key off of:
      - user:{uid}:alpaca (creds saved)
      - user:{uid}:active == "true" (billing)
      - user:{uid}:settings (UI saved settings)
    """
    users = set()
    if not rc:
        return []
    try:
        for k in rc.scan_iter(match="user:*:alpaca"):
            try:
                users.add(k.split(":")[1])
            except Exception:
                pass
        for k in rc.scan_iter(match="user:*:active"):
            try:
                users.add(k.split(":")[1])
            except Exception:
                pass
        for k in rc.scan_iter(match="user:*:settings"):
            try:
                users.add(k.split(":")[1])
            except Exception:
                pass
    except Exception as e:
        logger.warning(f"⚠️ Supervisor scan_iter failed: {e}")
    return sorted(u for u in users if u and u != "default")


def _should_run_for_user(rc, uid: str) -> bool:
    """
    Cheap gate so we don't spin a thread for dead accounts.
    Active if:
      - subscription active, AND
      - alpaca hash present (creds saved)
    """
    try:
        active = str(rc.get(f"user:{uid}:active") or "").lower() == "true"
        has_creds = bool(rc.hgetall(f"user:{uid}:alpaca"))
        return active and has_creds
    except Exception:
        return False


def _threaded_supervisor_loop_legacy(poll_seconds: int = 15):
    """Spawn/maintain one worker thread per eligible user."""
    rc = get_redis_client()
    logger.info("🧩 Supervisor: multi-tenant mode ON")
    if not rc:
        logger.warning("⚠️ No Redis client; supervisor idle.")
        while True:
            time.sleep(30)

    threads: dict[str, threading.Thread] = {}

    while True:
        try:
            candidates = _list_candidate_users(rc)
            # start or revive workers
            for uid in candidates:
                if not _should_run_for_user(rc, uid):
                    # If we previously started one, let it die naturally
                    continue
                th = threads.get(uid)
                if th is None or not th.is_alive():
                    logger.info(f"🧵 Spawning worker for {uid}")
                    t = threading.Thread(
                        target=main_loop,
                        args=(uid,),
                        daemon=True,
                        name=f"worker-{uid}",
                    )
                    threads[uid] = t
                    t.start()

            # Optional: prune threads for users that became ineligible
            dead = [u for u, th in threads.items() if not th.is_alive()]
            for u in dead:
                threads.pop(u, None)

        except Exception as e:
            logger.error(f"❌ Supervisor error: {e}")

        time.sleep(max(5, int(poll_seconds)))

def _resolve_alpaca_creds(user_id: str, scope: str):
    """
    Resolve per-user Alpaca creds from multiple places (legacy-compatible).
    Returns (key, secret, base, source_where_found).
    Search order:
      1) HGETALL user:{uid}:alpaca  (paper_* / live_* or generic ALPACA_* fields)
      2) HGETALL user:{uid}:settings (ALPACA_* fields some UIs save here)
      3) GET user:{uid}:ALPACA_*     (string keys, older versions)
      4) (Optional) Env fallback ONLY if ALLOW_ENV_FALLBACK_FOR_ALPACA=1
    """
    try:
        rc = get_redis_client()
    except Exception:
        rc = None

    def _pick(d, names, default=""):
        for n in names:
            v = d.get(n)
            if v:
                return v
        return default

    def _read_hash(key):
        if not rc: return {}
        try: return rc.hgetall(key) or {}
        except Exception: return {}

    def _read_str(key):
        if not rc: return ""
        try: return rc.get(key) or ""
        except Exception: return ""

    scope_is_paper = str(scope).lower().startswith("paper")

    # 1) user:{uid}:alpaca (hash)
    h = _read_hash(f"user:{user_id}:alpaca")
    if not h:
        # try case variants
        h = _read_hash(f"user:{user_id.lower()}:alpaca") or _read_hash(f"user:{user_id.upper()}:alpaca")

    PAPER_KEY_ALIASES   = ["paper_api_key", "ALPACA_PAPER_API_KEY", "paper_key_id", "paper_key", "alpaca_paper_api_key", "alpaca_paper_key_id"]
    PAPER_SEC_ALIASES   = ["paper_secret_key", "ALPACA_PAPER_SECRET_KEY", "paper_secret", "alpaca_paper_secret_key"]
    PAPER_BASE_ALIASES  = ["paper_base_url", "ALPACA_PAPER_BASE_URL", "base_url_paper"]
    LIVE_KEY_ALIASES    = ["live_api_key", "ALPACA_LIVE_API_KEY", "live_key_id", "live_key", "alpaca_live_api_key", "alpaca_live_key_id"]
    LIVE_SEC_ALIASES    = ["live_secret_key", "ALPACA_LIVE_SECRET_KEY", "live_secret", "alpaca_live_secret_key"]
    LIVE_BASE_ALIASES   = ["live_base_url", "ALPACA_LIVE_BASE_URL", "base_url_live"]
    GEN_KEY_ALIASES     = ["ALPACA_API_KEY", "api_key", "key_id"]
    GEN_SEC_ALIASES     = ["ALPACA_SECRET_KEY", "api_secret", "secret_key"]
    GEN_BASE_ALIASES    = ["ALPACA_BASE_URL", "base_url"]

    if h:
        if scope_is_paper:
            key  = _pick(h, PAPER_KEY_ALIASES + GEN_KEY_ALIASES)
            sec  = _pick(h, PAPER_SEC_ALIASES + GEN_SEC_ALIASES)
            base = _pick(h, PAPER_BASE_ALIASES + GEN_BASE_ALIASES, "https://paper-api.alpaca.markets")
        else:
            key  = _pick(h, LIVE_KEY_ALIASES + GEN_KEY_ALIASES)
            sec  = _pick(h, LIVE_SEC_ALIASES + GEN_SEC_ALIASES)
            base = _pick(h, LIVE_BASE_ALIASES + GEN_BASE_ALIASES, "https://api.alpaca.markets")
        if key and sec:
            return key, sec, base, "user:{uid}:alpaca"

    # 2) user:{uid}:settings (hash)
    s = _read_hash(f"user:{user_id}:settings")
    if s:
        if scope_is_paper:
            key  = _pick(s, ["ALPACA_PAPER_API_KEY"] + GEN_KEY_ALIASES)
            sec  = _pick(s, ["ALPACA_PAPER_SECRET_KEY"] + GEN_SEC_ALIASES)
            base = _pick(s, ["ALPACA_PAPER_BASE_URL"] + GEN_BASE_ALIASES, "https://paper-api.alpaca.markets")
        else:
            key  = _pick(s, ["ALPACA_LIVE_API_KEY"] + GEN_KEY_ALIASES)
            sec  = _pick(s, ["ALPACA_LIVE_SECRET_KEY"] + GEN_SEC_ALIASES)
            base = _pick(s, ["ALPACA_LIVE_BASE_URL"] + GEN_BASE_ALIASES, "https://api.alpaca.markets")
        if key and sec:
            return key, sec, base, "user:{uid}:settings"

    # 3) user:{uid}:ALPACA_* (string keys)
    if scope_is_paper:
        key  = _read_str(f"user:{user_id}:ALPACA_PAPER_API_KEY") or _read_str(f"user:{user_id}:ALPACA_API_KEY")
        sec  = _read_str(f"user:{user_id}:ALPACA_PAPER_SECRET_KEY") or _read_str(f"user:{user_id}:ALPACA_SECRET_KEY")
        base = _read_str(f"user:{user_id}:ALPACA_PAPER_BASE_URL") or _read_str(f"user:{user_id}:ALPACA_BASE_URL") or "https://paper-api.alpaca.markets"
    else:
        key  = _read_str(f"user:{user_id}:ALPACA_LIVE_API_KEY") or _read_str(f"user:{user_id}:ALPACA_API_KEY")
        sec  = _read_str(f"user:{user_id}:ALPACA_LIVE_SECRET_KEY") or _read_str(f"user:{user_id}:ALPACA_SECRET_KEY")
        base = _read_str(f"user:{user_id}:ALPACA_LIVE_BASE_URL") or _read_str(f"user:{user_id}:ALPACA_BASE_URL") or "https://api.alpaca.markets"
    if key and sec:
        return key, sec, base, "user:{uid}:ALPACA_* (string keys)"

    # 4) Optional env fallback (disabled by default)
    import os
    if os.getenv("ALLOW_ENV_FALLBACK_FOR_ALPACA", "0") == "1":
        if scope_is_paper:
            key  = os.getenv("ALPACA_PAPER_API_KEY", "")
            sec  = os.getenv("ALPACA_PAPER_SECRET_KEY", "")
            base = os.getenv("ALPACA_PAPER_BASE_URL", "https://paper-api.alpaca.markets")
        else:
            key  = os.getenv("ALPACA_LIVE_API_KEY", "")
            sec  = os.getenv("ALPACA_LIVE_SECRET_KEY", "")
            base = os.getenv("ALPACA_LIVE_BASE_URL", "https://api.alpaca.markets")
        if key and sec:
            return key, sec, base, "env"

    return "", "", "https://paper-api.alpaca.markets" if scope_is_paper else "https://api.alpaca.markets", "(none)"

# BEGIN PATCH: worker settings schema compatibility (UI uppercase keys + legacy aliases)
def _read_settings(user_id: str) -> dict:
    """
    Read user settings from Redis and normalize field names so _apply_settings() receives
    the expected snake_case schema, while remaining backward-compatible with the UI's
    UPPER_SNAKE_CASE keys and older aliases.
    """
    defaults = {
        "trading_mode": "Paper Trading",
        "max_positions": 10,
        "confidence_threshold": 0.65,
        "max_trade_amount": 10000,
        "execution_mode": "shadow",
        "min_setup_score": 70.0,
        "min_model_probability": 0.60,
        "day_risk_pct": 0.0025,
        "day_max_notional_pct": 0.10,
        "rsi_min": 30,
        "rsi_max": 70,
        "use_custom_watchlist": False,
        # BEGIN PATCH: add missing defaults for kelly + filter knobs
        "use_kelly": False,
        "kelly_fraction": 0.10,
        "adx_min_threshold": 25.0,
        "price_momentum_min": 0.01,
        "sentiment_threshold": 0.0,
        "enforce_regime_filter": False,
        # END PATCH
        # day-trade defaults
        "daytrade_mode": True,
        "day_watchlist_size": 30,
        "day_gap_min": 0.02,
        "day_price_min": 2.0,
        "day_price_max": 150.0,
        "day_rvol_min": 1.5,
        "day_min_dollar_vol": 5_000_000,
        # newer filter toggles
        "require_vwap": False,
        "require_volume_spike": False,
        "loose_filters": False,
        "min_avg_volume": 0.0,
    }

    if not (redis_client and user_id):
        return dict(defaults)

    try:
        raw0 = redis_client.hgetall(f"user:{user_id}:settings") or {}
        raw = {}
        for k, v in raw0.items():
            kk = k.decode("utf-8") if isinstance(k, (bytes, bytearray)) else str(k)
            if v is None:
                vv = ""
            else:
                vv = v.decode("utf-8") if isinstance(v, (bytes, bytearray)) else str(v)
            raw[kk] = vv.strip()
    except Exception as e:
        logger.warning(f"Failed to read settings from Redis: {e}")
        return dict(defaults)

    def _pick(*keys):
        for key in keys:
            val = raw.get(key)
            if val is not None and str(val).strip() != "":
                return str(val).strip()
        return None

    def _to_int(v, d):
        if v is None:
            return d
        try:
            return int(float(str(v).strip()))
        except Exception:
            return d

    def _to_float(v, d):
        if v is None:
            return d
        try:
            return float(str(v).strip())
        except Exception:
            return d

    def _to_bool(v, d=False):
        if v is None:
            return d
        if isinstance(v, bool):
            return v
        s = str(v).strip().lower()
        if s in ("1", "true", "yes", "on"):
            return True
        if s in ("0", "false", "no", "off"):
            return False
        return d

    out = dict(defaults)

    # trading mode
    out["trading_mode"] = _pick("trading_mode", "TRADING_MODE") or out["trading_mode"]

    # core risk knobs
    out["max_positions"] = _to_int(_pick("max_positions", "MAX_POSITIONS"), out["max_positions"])
    out["execution_mode"] = (_pick("execution_mode", "EXECUTION_MODE") or out["execution_mode"]).strip().lower()
    if out["execution_mode"] not in ("shadow", "paper", "live"):
        out["execution_mode"] = "shadow"
    out["min_setup_score"] = _to_float(
        _pick("min_setup_score", "MIN_SETUP_SCORE"), out["min_setup_score"]
    )
    out["min_model_probability"] = _to_float(
        _pick("min_model_probability", "MIN_MODEL_PROBABILITY", "ENSEMBLE_CONFIDENCE_THRESHOLD"),
        out["min_model_probability"],
    )
    out["day_risk_pct"] = _to_float(_pick("day_risk_pct", "DAY_RISK_PCT"), out["day_risk_pct"])
    out["day_max_notional_pct"] = _to_float(
        _pick("day_max_notional_pct", "DAY_MAX_NOTIONAL_PCT"), out["day_max_notional_pct"]
    )

    # UI uses ENSEMBLE_CONFIDENCE_THRESHOLD; worker expects confidence_threshold
    out["confidence_threshold"] = _to_float(
        _pick("confidence_threshold", "ensemble_confidence_threshold", "ENSEMBLE_CONFIDENCE_THRESHOLD"),
        out["confidence_threshold"],
    )

    # UI uses MAX_TRADE_AMOUNT; env sometimes uses FIXED_TRADE_AMOUNT
    out["max_trade_amount"] = _to_float(
        _pick("max_trade_amount", "MAX_TRADE_AMOUNT", "FIXED_TRADE_AMOUNT"),
        out["max_trade_amount"],
    )

    out["rsi_min"] = _to_int(_pick("rsi_min", "RSI_MIN"), out["rsi_min"])
    out["rsi_max"] = _to_int(_pick("rsi_max", "RSI_MAX"), out["rsi_max"])

    # BEGIN PATCH: map UI keys -> worker settings schema
    out["use_kelly"] = _to_bool(
        _pick("use_kelly", "USE_KELLY", "POSITION_SIZE_KELLY_ENABLED"),
        out.get("use_kelly", False),
    )

    out["kelly_fraction"] = _to_float(
        _pick("kelly_fraction", "KELLY_FRACTION", "KELLY_MULTIPLIER"),
        out.get("kelly_fraction", 0.10),
    )

    out["adx_min_threshold"] = _to_float(
        _pick("adx_min_threshold", "ADX_MIN_THRESHOLD"),
        out.get("adx_min_threshold", 25.0),
    )

    out["price_momentum_min"] = _to_float(
        _pick("price_momentum_min", "PRICE_MOMENTUM_MIN"),
        out.get("price_momentum_min", 0.01),
    )

    out["sentiment_threshold"] = _to_float(
        _pick("sentiment_threshold", "SENTIMENT_THRESHOLD"),
        out.get("sentiment_threshold", 0.10),
    )

    out["enforce_regime_filter"] = _to_bool(
        _pick("enforce_regime_filter", "ENFORCE_REGIME_FILTER"),
        out.get("enforce_regime_filter", False),
    )
    # END PATCH

    # custom watchlist toggle
    out["use_custom_watchlist"] = _to_bool(
        _pick("use_custom_watchlist", "USE_CUSTOM_WATCHLIST"),
        out["use_custom_watchlist"],
    )

    # day-trade controls (UI writes DAY_* keys)
    out["daytrade_mode"] = _to_bool(_pick("daytrade_mode", "DAY_TRADE_MODE"), out["daytrade_mode"])
    out["day_watchlist_size"] = _to_int(_pick("day_watchlist_size", "DAY_WATCHLIST_SIZE"), out["day_watchlist_size"])
    out["day_gap_min"] = _to_float(_pick("day_gap_min", "DAY_GAP_MIN"), out["day_gap_min"])
    out["day_price_min"] = _to_float(_pick("day_price_min", "DAY_PRICE_MIN"), out["day_price_min"])
    out["day_price_max"] = _to_float(_pick("day_price_max", "DAY_PRICE_MAX"), out["day_price_max"])
    out["day_rvol_min"] = _to_float(_pick("day_rvol_min", "DAY_RVOL_MIN"), out["day_rvol_min"])
    out["day_min_dollar_vol"] = _to_int(
        _pick("day_min_dollar_vol", "DAY_MIN_DOLLAR_VOL"),
        out["day_min_dollar_vol"],
    )

    # optional newer filter toggles (if you later surface them in UI)
    out["require_vwap"] = _to_bool(_pick("require_vwap", "REQUIRE_VWAP"), out["require_vwap"])
    out["require_volume_spike"] = _to_bool(
        _pick("require_volume_spike", "REQUIRE_VOLUME_SPIKE"),
        out["require_volume_spike"],
    )
    out["loose_filters"] = _to_bool(_pick("loose_filters", "LOOSE_FILTERS"), out["loose_filters"])
    out["min_avg_volume"] = _to_float(_pick("min_avg_volume", "MIN_AVG_VOLUME"), out["min_avg_volume"])

    return out
# END PATCH

# --- Add to trading_worker.py top-level ---

def _parse_watchlist_value(val):
    """Accept list, JSON string, CSV string, or bytes; return deduped uppercase list."""
    if val is None:
        return []
    if isinstance(val, list):
        seq = val
    else:
        if isinstance(val, (bytes, bytearray)):
            try:
                val = val.decode("utf-8", errors="ignore")
            except Exception:
                val = str(val)
        if isinstance(val, str):
            s = val.strip()
            if not s:
                return []
            if s.startswith("[") and s.endswith("]"):
                try:
                    parsed = json.loads(s)
                    seq = parsed if isinstance(parsed, list) else [s]
                except Exception:
                    seq = [x for x in s.replace("\n", ",").split(",")]
            else:
                seq = [x for x in s.replace("\n", ",").split(",")]
        else:
            seq = [str(val)]

    out, seen = [], set()
    for x in seq:
        t = str(x).strip().upper()
        if not t:
            continue
        if t not in seen:
            out.append(t)
            seen.add(t)
    return out


def get_universe():
    """
    Toggle-aware universe loader for the worker:
      - If settings.use_custom_watchlist is ON -> use redis_key("WATCHLIST", user_id)
      - Else -> use config.WATCHLIST / config.TICKERS
      - Fallback to a safe default list
    Also supports legacy key 'user:{uid}:watchlist' if present.
    """
    uid = getattr(config, "USER_ID", "default")
    try:
        rc = get_redis_client()
    except Exception:
        rc = None

    use_custom = False
    if rc:
        try:
            flag = rc.hget(f"user:{uid}:settings", "use_custom_watchlist")
            use_custom = str(flag or "false").lower() in ("1", "true", "yes", "on")
        except Exception:
            use_custom = False

    if use_custom and rc:
        try:
            k = redis_key("WATCHLIST", user_id=uid)
            v = rc.get(k)
            wl = _parse_watchlist_value(v)
            if not wl:
                v2 = rc.get(f"user:{uid}:watchlist")  # legacy alias
                wl = _parse_watchlist_value(v2)
            if wl:
                return wl
        except Exception:
            pass

    for attr in ("WATCHLIST", "TICKERS"):
        v = getattr(config, attr, None)
        wl = _parse_watchlist_value(v)
        if wl:
            return wl

    return ["AAPL", "MSFT", "NVDA", "TSLA", "AMZN", "META", "GOOGL", "AMD", "NFLX", "INTC"]

def _write_cycle_debug(user_id: str, payload: dict):
    """Write a compact summary of the last cycle to Redis for UI inspection."""
    try:
        if redis_client:
            key = f"user:{user_id}:last_cycle_summary"
            # keep a short TTL so it stays fresh
            redis_client.set(key, json.dumps(payload, default=str), ex=300)
    except Exception:
        pass

def _write_rejection(user_id: str, ticker: str, reason: str):
    """Append a small rejection record to a Redis list (capped)."""
    try:
        if redis_client:
            key = f"user:{user_id}:last_rejections"
            item = json.dumps({
                "t": datetime.utcnow().isoformat(),
                "ticker": ticker,
                "reason": reason
            })
            redis_client.lpush(key, item)
            redis_client.ltrim(key, 0, 99)  # cap at 100
            redis_client.expire(key, 3600)
    except Exception:
        pass

def _load_watchlist_from_redis(user_id: str) -> list[str]:
    """Prefer a user-managed watchlist in Redis: user:{id}:watchlist (list)."""
    if not redis_client:
        return []
    try:
        wl = redis_client.lrange(f"user:{user_id}:watchlist", 0, -1) or []
        return [t.strip().upper() for t in wl if isinstance(t, str) and t.strip()]
    except Exception:
        return []

def _ensure_watchlist(user_id: str) -> list[str]:
    """
    Ensure trading_state.current_watchlist has something usable.
    Order of preference: qualified -> current -> Redis -> fallback.
    """
    wl = trading_state.qualified_watchlist or trading_state.current_watchlist
    if not wl:
        wl = _load_watchlist_from_redis(user_id)
    if not wl:
        # Very small, safe fallback to prove the loop works
        wl = ["AAPL", "MSFT", "NVDA", "TSLA", "AMZN"]
    trading_state.current_watchlist = wl
    return wl

def _apply_settings(settings: dict):
    try:
        def _b(v, default=False):
            if isinstance(v, bool):
                return v
            s = str(v).strip().lower()
            if s in ("1", "true", "yes", "on"):  return True
            if s in ("0", "false", "no", "off"): return False
            return default

        # --- RSI bounds (normalize order) ---
        rmin_raw = int(settings.get("rsi_min", 30))
        rmax_raw = int(settings.get("rsi_max", 70))
        rmin = min(rmin_raw, rmax_raw)
        rmax = max(rmin_raw, rmax_raw)

        # --- Core limits/thresholds ---
        config.MAX_POSITIONS = int(settings.get("max_positions", 10))
        config.ENSEMBLE_CONFIDENCE_THRESHOLD = float(settings.get("confidence_threshold", 0.65))
        config.RSI_MIN = rmin
        config.RSI_MAX = rmax

        max_trade_amount = int(settings.get("max_trade_amount", 10000))
        config.MAX_TRADE_AMOUNT = max_trade_amount
        config.FIXED_TRADE_AMOUNT = max_trade_amount

        execution_mode = str(settings.get("execution_mode", getattr(config, "EXECUTION_MODE", "shadow"))).strip().lower()
        config.EXECUTION_MODE = execution_mode if execution_mode in ("shadow", "paper", "live") else "shadow"
        config.MIN_SETUP_SCORE = float(settings.get("min_setup_score", getattr(config, "MIN_SETUP_SCORE", 70.0)))
        config.MIN_MODEL_PROBABILITY = float(
            settings.get("min_model_probability", getattr(config, "MIN_MODEL_PROBABILITY", 0.60))
        )
        config.ENSEMBLE_CONFIDENCE_THRESHOLD = config.MIN_MODEL_PROBABILITY
        config.DAY_RISK_PCT = float(settings.get("day_risk_pct", getattr(config, "DAY_RISK_PCT", 0.0025)))
        config.DAY_MAX_NOTIONAL_PCT = float(
            settings.get("day_max_notional_pct", getattr(config, "DAY_MAX_NOTIONAL_PCT", 0.10))
        )

        # --- Watchlist toggle ---
        config.USE_CUSTOM_WATCHLIST = _b(settings.get("use_custom_watchlist", False))

        # --- Filter knobs (used by filter_logic) ---
        config.PRICE_MOMENTUM_MIN    = float(settings.get("price_momentum_min", 0.01))
        config.ADX_MIN_THRESHOLD     = float(settings.get("adx_min_threshold", 25.0))
        config.SENTIMENT_THRESHOLD   = float(settings.get("sentiment_threshold", 0.10))
        config.ENFORCE_REGIME_FILTER = _b(settings.get("enforce_regime_filter", False))

        # --- VWAP/Spike/Loose toggles + Avg Volume ---
        config.REQUIRE_VWAP         = _b(settings.get("require_vwap", getattr(config, "REQUIRE_VWAP", False)))
        config.REQUIRE_VOLUME_SPIKE = _b(settings.get("require_volume_spike", getattr(config, "REQUIRE_VOLUME_SPIKE", False)))
        config.LOOSE_FILTERS        = _b(settings.get("loose_filters", getattr(config, "LOOSE_FILTERS", False)))
        # treat as integer bars volume; 0 disables the guard
        config.MIN_AVG_VOLUME       = int(float(settings.get("min_avg_volume", getattr(config, "MIN_AVG_VOLUME", 100000))))

        # --- Day-trade knobs ---
        config.DAY_TRADE_MODE      = _b(settings.get("daytrade_mode", True))
        config.DAY_WATCHLIST_SIZE  = int(settings.get("day_watchlist_size", 30))
        config.DAY_GAP_MIN         = float(settings.get("day_gap_min", 0.02))
        config.DAY_PRICE_MIN       = float(settings.get("day_price_min", 2.0))
        config.DAY_PRICE_MAX       = float(settings.get("day_price_max", 150.0))
        config.DAY_RVOL_MIN        = float(settings.get("day_rvol_min", 1.5))
        config.DAY_MIN_DOLLAR_VOL  = int(settings.get("day_min_dollar_vol", 5_000_000))

        # --- Position sizing / Kelly (map to engine fields) ---
        use_kelly  = _b(settings.get("use_kelly", False))
        kelly_frac = float(settings.get("kelly_fraction", 0.10))
        config.POSITION_SIZING_MODE = "Kelly Criterion" if use_kelly else "fixed"
        config.KELLY_MULTIPLIER     = kelly_frac  # engine uses this
        # legacy flags for any other modules
        config.USE_KELLY      = use_kelly
        config.KELLY_FRACTION = kelly_frac

        # --- Trading mode passthrough (paper/live) ---
        tm = str(settings.get("trading_mode", "Paper Trading")).lower()
        config.PAPER_TRADING_MODE = ("paper" in tm)

        # --- Day-Trade defaults/relaxations (only if UI didn't override) ---
        if getattr(config, "DAY_TRADE_MODE", False):
            # Prefer VWAP OR Volume Spike gate in day mode
            setattr(config, "FILTER_VWAP_OR_VOLUME", bool(getattr(config, "FILTER_VWAP_OR_VOLUME", True)))

            # If user didn't explicitly set momentum min, relax to 0.0 (but never negative)
            if "price_momentum_min" not in settings:
                config.PRICE_MOMENTUM_MIN = 0.0
            else:
                config.PRICE_MOMENTUM_MIN = max(0.0, float(config.PRICE_MOMENTUM_MIN))

            # Relax RSI/ADX bounds for intraday action (only if user left them tight)
            if rmin_raw == 30 and rmax_raw == 70:
                config.RSI_MIN = 10
                config.RSI_MAX = 90
            # Clamp ADX into [5, 12] unless the user chose otherwise
            if "adx_min_threshold" not in settings:
                config.ADX_MIN_THRESHOLD = 8.0  # sweet spot; your filter clamps at ~0.8x in loose anyway

            # Default VWAP/Spike requirements OFF in day mode unless the UI asked otherwise
            if "require_vwap" not in settings:
                config.REQUIRE_VWAP = False
            if "require_volume_spike" not in settings:
                config.REQUIRE_VOLUME_SPIKE = False

            # Make avg volume guard permissive for scanning unless UI set it
            if "min_avg_volume" not in settings:
                config.MIN_AVG_VOLUME = 0


        # --- One-line summary ---
        logger.deduped_log(
            "info",
            (
                "⚙️ Applied settings → MODE={mode}, MAX_POS={pos}, CONF={conf:.2f}, "
                "RSI=[{rmin},{rmax}], MAX_TRADE=${max_tr:,}, MOM>={mom:.3f}, "
                "ADX>={adx:.1f}, SENT>={sent:.2f}, REGIME={regime}, "
                "KELLY={kel}@{kel_frac:.2f}, VWAP={vwap}, SPIKE={spike}, "
                "LOOSE={loose}, MIN_AVG_VOL={min_vol}, DT_MODE={dt}"
            ).format(
                mode=settings.get("trading_mode", "Paper Trading"),
                pos=config.MAX_POSITIONS,
                conf=config.ENSEMBLE_CONFIDENCE_THRESHOLD,
                rmin=config.RSI_MIN, rmax=config.RSI_MAX,
                max_tr=max_trade_amount,
                mom=config.PRICE_MOMENTUM_MIN,
                adx=config.ADX_MIN_THRESHOLD,
                sent=config.SENTIMENT_THRESHOLD,
                regime=config.ENFORCE_REGIME_FILTER,
                kel=use_kelly, kel_frac=config.KELLY_MULTIPLIER,
                vwap=config.REQUIRE_VWAP, spike=config.REQUIRE_VOLUME_SPIKE,
                loose=config.LOOSE_FILTERS,
                min_vol=config.MIN_AVG_VOLUME,
                dt=getattr(config, "DAY_TRADE_MODE", False),
            ),
            cooldown_sec=60,
        )
    except Exception as e:
        logger.warning(f"⚠️ Failed to apply settings: {e}")

def _mode_from_redis(user_id: str) -> str:
    # Prefer JSON blob written by UI
    if redis_client:
        try:
            raw = redis_client.get(f"user:{user_id}:mode")
            if raw:
                obj = json.loads(raw)
                return "paper" if obj.get("paper", True) else "live"
        except Exception as e:
            logger.warning(f"⚠️ Could not read user:{user_id}:mode JSON: {e}")
    # Fallback to settings
    s = _read_settings(user_id).get("trading_mode", "Paper Trading").strip().lower()
    return "paper" if "paper" in s else "live"

def _load_alpaca_creds(user_id: str) -> dict:
    if not (redis_client and user_id):
        return {"api_key_paper": "", "secret_key_paper": "", "api_key_live": "", "secret_key_live": ""}
    try:
        h = redis_client.hgetall(f"user:{user_id}:alpaca") or {}
        return {k: ("" if v is None else str(v).strip()) for k, v in h.items()}
    except Exception as e:
        logger.warning(f"⚠️ Failed to read Alpaca creds: {e}")
        return {"api_key_paper": "", "secret_key_paper": "", "api_key_live": "", "secret_key_live": ""}

# --- Data warmer: prefetch indicators/bars so first live cycle isn't "cold" ---
def _warm_caches_once(universe: list[str], minutes: int = 240, max_symbols: int = 40) -> None:
    """
    Best-effort warm-up:
      - calls get_indicator_snapshot() to populate its Redis cache
      - lightly touches daily bars to keep Alpaca fast for training later
    Safe to call when market is closed.
    """
    try:
        from common import api_manager
        from common.config import config
        feed = getattr(config, "ALPACA_FEED", "iex")
        client = api_manager.get_api() or api_manager.initialize_api()
        if client is None:
            logger.deduped_log("warning", "⏭️ warmer: Alpaca client not ready", cooldown_sec=300)
            return

        symbols = list(universe)[:max_symbols]
        for sym in symbols:
            try:
                # Warm indicator snapshot cache (this is what your filters/model use intraday)
                _ = get_indicator_snapshot(sym, minutes=minutes)

                # Light daily ping (don’t store; just tick the server cache)
                _ = api_manager.safe_api_call(client.get_bars, sym, "1Day", limit=50, feed=feed)
                time.sleep(0.05)  # polite pacing
            except Exception:
                continue

        logger.deduped_log("info", f"🔥 Warmed caches for {len(symbols)} symbols", cooldown_sec=900)
    except Exception as e:
        logger.warning(f"warmer failed: {e}")

def _connect_alpaca(user_id: str, scope: str) -> bool:
    """
    Build api_manager.api for this user_id & scope using api_manager's own
    Redis/ENV resolver. Does NOT mutate config.ALPACA_* directly.
    """
    try:
        # Preview (sanitized) which creds/base the manager will use
        creds = api_manager.load_alpaca_credentials(user_id=user_id, scope=scope)
        key   = creds.get("api_key", "")
        base  = creds.get("base_url", "")
        src   = creds.get("_src", "?")
        masked_key = f"{key[:4]}…{key[-4:]}" if len(key) >= 8 else ("(missing)" if not key else "••••")
        logger.deduped_log(
            "info",
            f"🔑 Alpaca creds scope={scope} key={masked_key} base={base or '(missing)'} src={src} uid={user_id}",
            cooldown_sec=120,
        )
    except Exception:
        pass

    # Initialize (or re-init) the singleton client for this user/scope
    try:
        api_manager.reinitialize_api(scope=scope, user_id=user_id)
        client = api_manager.get_api(scope=scope, user_id=user_id)
    except Exception as e:
        logger.deduped_log("warning", f"⚠️ Alpaca init error: {e}", cooldown_sec=60)
        return False

    if client is None:
        logger.deduped_log("warning", f"⚠️ Alpaca init failed (missing/invalid {scope} creds)", cooldown_sec=60)
        return False

    # enable_alpaca_feed_fallback is already applied inside initialize_api;
    # it’s idempotent, but we can safely skip calling it here.

    is_paper_scope = str(scope).lower().startswith("paper")
    try:
        config.PAPER_TRADING_MODE = is_paper_scope
        config.TRADING_MODE = "paper" if is_paper_scope else "live"
    except Exception:
        pass
    logger.info(f"🔌 Alpaca connected ({'PAPER' if is_paper_scope else 'LIVE'})")
    return True

def perform_eod_liquidation():
    """Close only positions recorded as opened by the canonical SMKGPT executor.

    V2 never calls Alpaca's account-wide ``cancel_all_orders`` or
    ``close_all_positions`` endpoints. That prevents an automated day-trading
    cleanup from liquidating unrelated manual holdings in the same account.
    Automatic EOD liquidation is disabled by default and should still be used
    with a dedicated Alpaca account whenever possible.
    """
    from common.utils.telemetry import clear_bot_position, fetch_bot_positions

    uid = getattr(config, "USER_ID", "default")
    execution_mode = str(getattr(config, "EXECUTION_MODE", "shadow") or "shadow").strip().lower()
    is_paper_account = bool(getattr(config, "PAPER_TRADING_MODE", True))

    def _finish(status: str, ok: bool) -> bool:
        try:
            trading_state.eod_liquidation_triggered = True
            trading_state.eod_liquidation_at = _utcnow().isoformat()
        except Exception:
            pass
        try:
            rc = get_redis_client()
            if rc:
                rc.set(
                    f"user:{uid}:eod_last_run",
                    getattr(trading_state, "eod_liquidation_at", _utcnow().isoformat()),
                )
                rc.set(f"user:{uid}:eod_last_status", status)
        except Exception:
            pass
        return ok

    # Shadow mode stops new entries near the close but never touches the broker.
    if execution_mode == "shadow":
        logger.info("EOD: shadow mode; no broker orders or position closures sent.")
        return _finish("shadow_skipped", True)

    if execution_mode == "paper" and not is_paper_account:
        logger.error("EOD blocked: paper execution mode is connected to a live account.")
        return _finish("account_mode_mismatch", False)
    if execution_mode == "live":
        if is_paper_account or not bool(getattr(config, "ENABLE_LIVE_AUTOTRADE", False)):
            logger.error("EOD blocked by live execution safety lock/account mismatch.")
            return _finish("live_lock_blocked", False)
    if execution_mode not in {"paper", "live"}:
        logger.error(f"EOD blocked: unknown execution mode {execution_mode!r}.")
        return _finish("unknown_mode", False)

    tracked = fetch_bot_positions(uid)
    if not tracked:
        logger.info("EOD: no SMKGPT-owned positions are registered; nothing to close.")
        return _finish("no_bot_positions", True)

    client = getattr(api_manager, "get_api", lambda: None)() or getattr(api_manager, "api", None)
    if client is None:
        logger.error("EOD: no Alpaca client; cannot close SMKGPT-owned positions.")
        return _finish("no_alpaca_client", False)

    try:
        positions = api_manager.safe_api_call(client.list_positions) or []
    except Exception:
        positions = []
    position_by_symbol = {
        str(getattr(position, "symbol", "") or "").upper(): position
        for position in positions
        if getattr(position, "symbol", None)
    }

    try:
        open_orders = api_manager.safe_api_call(
            client.list_orders,
            status="open",
            limit=500,
            nested=True,
        ) or []
    except Exception:
        open_orders = []

    def _iter_orders(orders):
        for order in orders or []:
            yield order
            legs = getattr(order, "legs", None) or []
            yield from _iter_orders(legs)

    all_open_orders = list(_iter_orders(open_orders))
    ok = True
    closed = 0

    for symbol, ownership in sorted(tracked.items()):
        symbol = str(symbol or "").upper().strip()
        if not symbol:
            continue

        position = position_by_symbol.get(symbol)
        if position is None:
            # The bracket may already have closed the trade. Remove stale ownership.
            clear_bot_position(uid, symbol)
            logger.info(f"EOD: {symbol} is no longer open; ownership record cleared.")
            continue

        try:
            current_qty = float(getattr(position, "qty", 0) or 0)
        except Exception:
            current_qty = 0.0
        if current_qty <= 0:
            logger.error(f"EOD: {symbol} is not a positive long position; automatic close blocked.")
            ok = False
            continue

        meta = ownership.get("meta", {}) if isinstance(ownership, dict) else {}
        try:
            tracked_qty = float(meta.get("qty", 0) or 0)
        except Exception:
            tracked_qty = 0.0
        close_qty = min(current_qty, tracked_qty) if tracked_qty > 0 else 0.0
        if close_qty <= 0:
            logger.error(f"EOD: {symbol} has no trustworthy tracked quantity; automatic close blocked.")
            ok = False
            continue

        tracked_order_id = str((ownership or {}).get("order_id", "") or "")
        # Cancel only SMKGPT-owned parent/child orders for this symbol. Never
        # cancel every order in the account or every order for the symbol.
        for order in all_open_orders:
            if str(getattr(order, "symbol", "") or "").upper() != symbol:
                continue
            order_id = str(getattr(order, "id", "") or "")
            parent_id = str(getattr(order, "parent_order_id", "") or "")
            client_id = str(getattr(order, "client_order_id", "") or "")
            is_owned = bool(
                client_id.startswith("smk-")
                or (tracked_order_id and order_id == tracked_order_id)
                or (tracked_order_id and parent_id == tracked_order_id)
            )
            if not is_owned or not order_id:
                continue
            try:
                api_manager.safe_api_call(client.cancel_order, order_id)
            except Exception as exc:
                logger.warning(f"EOD: could not cancel owned {symbol} order {order_id}: {exc}")

        # Canonical day entries use integer quantities, but preserve a decimal
        # representation for compatibility with broker responses.
        qty_arg = int(close_qty) if float(close_qty).is_integer() else str(close_qty)
        eod_client_id = (
            f"smk-eod-{uid}-{symbol}-{datetime.utcnow().strftime('%Y%m%d%H%M%S')}"
        )[-48:]
        try:
            order = api_manager.safe_api_call(
                client.submit_order,
                symbol=symbol,
                side="sell",
                type="market",
                qty=qty_arg,
                time_in_force="day",
                client_order_id=eod_client_id,
            )
        except Exception as exc:
            logger.error(f"EOD: close order failed for {symbol}: {exc}")
            order = None

        if order is None:
            logger.error(f"EOD: broker did not accept the close order for {symbol}.")
            ok = False
            continue

        # Keep the ownership record until a later broker reconciliation confirms
        # the position is gone. An accepted order is not the same as a fill.
        closed += 1
        logger.info(f"EOD: submitted SMKGPT-owned close for {symbol}, qty={close_qty:g}.")

    status = "ok" if ok else "partial_error"
    logger.info(f"EOD: submitted {closed} bot-owned close order(s); status={status}.")
    return _finish(status, ok)



def _record_rejection(sym: str, reason: str = "unknown"):
    import json  # ensure available even if module top lacks it
    uid = getattr(config, "USER_ID", "default")
    try:
        from common.utils.redis_cache import get_redis_client
        rc = get_redis_client()
    except Exception:
        rc = None

    msg = {"t": _utcnow().isoformat(), "symbol": sym, "reason": reason}
    logger.info(f"🛒 Declined {sym} — {reason}")
    if rc:
        try:
            rc.lpush(f"user:{uid}:last_rejections", json.dumps(msg))
            rc.ltrim(f"user:{uid}:last_rejections", 0, 49)
        except Exception:
            pass


def _force_test_buy(sym: str, notional_usd: float = 10.0):
    """
    Debug-only tiny buy to validate the pipeline end-to-end.
    Enable with FORCE_TEST_TRADES=1
    """
    enabled = str(os.getenv("FORCE_TEST_TRADES", "0")).strip().lower() in {"1", "true", "yes", "on"}
    execution_mode = str(getattr(config, "EXECUTION_MODE", "shadow") or "shadow").strip().lower()
    is_paper_account = bool(getattr(config, "PAPER_TRADING_MODE", True))
    if not enabled:
        logger.warning("force_test_buy blocked: FORCE_TEST_TRADES is not enabled")
        return False
    if execution_mode != "paper" or not is_paper_account:
        logger.error("force_test_buy is restricted to an explicitly armed paper account")
        return False

    client = getattr(api_manager, "get_api", lambda: None)() or getattr(api_manager, "api", None)
    if client is None:
        logger.warning("force_test_buy: no client")
        return False

    # Try notional first; if account doesn't allow it, fall back to qty=1
    try:
        order = api_manager.safe_api_call(
            client.submit_order,
            symbol=sym,
            side="buy",
            type="market",
            notional=float(notional_usd),
            time_in_force="day",
        )
        if order:
            logger.info(f"🧪 FORCED TEST BUY {sym} (${notional_usd:.2f})")
            return True
    except Exception as e:
        logger.warning(f"force_test_buy (notional) failed: {e}")

    try:
        order = api_manager.safe_api_call(
            client.submit_order,
            symbol=sym,
            side="buy",
            type="market",
            qty="1",
            time_in_force="day",
        )
        if order:
            logger.info(f"🧪 FORCED TEST BUY {sym} (qty=1)")
            return True
    except Exception as e:
        logger.warning(f"force_test_buy (qty=1) failed: {e}")

    return False

# =========================
# Main loop
# =========================

def main_loop(user_id: str, iterations: int = 0):
    set_user_id(user_id)
    _safe_log_redis_url()
    _scan_user_keys(user_id)
    logger.deduped_log("info", f"👤 Worker boot USER_ID={user_id}", cooldown_sec=300)
    _debug_log_alpaca_hash(user_id)
    try:
        rc = get_redis_client()
    except Exception:
        rc = None

    # === Universe (toggle-aware) ===
    universe = get_universe()
    trading_state.current_watchlist = list(universe)
    _last_wl_refresh = time.time()
    WL_REFRESH_SECONDS = int(getattr(config, "WATCHLIST_REFRESH_SECONDS", 60))

    # Ensure we never reuse another user's API session
    try:
        api_manager.api = None
    except Exception:
        pass

    # Sync settings + connect API
    settings = _read_settings(user_id)
    _apply_settings(settings)
    scope = _mode_from_redis(user_id)
    if not _connect_alpaca(user_id, scope):
        trading_state.trading_disabled = True
        trading_state.disabled_reason = f"No valid {scope} credentials"

    try:
        _warm_caches_once(universe)
        _last_warm = datetime.now()
    except Exception:
        pass

    msm = MarketStatusManager()
    # Reset daily counters/halts on boot and each new UTC day
    _risk_reset_if_new_day(config.USER_ID)
    last_heartbeat = datetime.min
    last_watchlist_optimization = datetime.min
    last_model_retrain = datetime.min
    last_eod_check = datetime.now().date()
    last_settings_refresh = datetime.min
    last_mode_check = datetime.min
    _last_warm = datetime.min
    _last_probe_ts = None
    WARM_INTERVAL_SECONDS = int(os.getenv("WARM_INTERVAL_SECONDS", "1800"))  # 30m default

    loop_count = 0
    completed = 0

    while True:
        _cycle_started = time.monotonic()
        market_open = False
        trading_window = False

        # Refresh watchlist periodically so UI changes take effect without redeploy
        if time.time() - _last_wl_refresh >= WL_REFRESH_SECONDS:
            try:
                new_u = get_universe()
                if new_u != universe:
                    universe = new_u
                    trading_state.current_watchlist = list(universe)  # keep state in sync
                    logger.deduped_log("info", f"🔄 Watchlist updated: {universe}")
                    try:
                        _warm_caches_once(universe)   # <-- re-warm on change
                        _last_warm = datetime.now()
                    except Exception as e:
                        logger.debug(f"warm failed: {e}")
            except Exception as e:
                logger.debug(f"watchlist refresh failed: {e}")
            _last_wl_refresh = time.time()

        # ===== Global pause gate (set from Web UI) =====
        try:
            paused_flag = rc.get(f"user:{config.USER_ID}:bot_pause") if rc else None
            is_paused = str(paused_flag or "false").lower() in ("1", "true", "yes", "on")
            if is_paused:
                trading_state.trading_disabled = True
                trading_state.disabled_reason = "Paused by user"

                # ✅ Send heartbeat so UI shows the bot is alive even when paused
                try:
                    if rc:
                        rc.set(f"user:{config.USER_ID}:worker_hb", datetime.utcnow().isoformat())
                except Exception as e:
                    logger.debug(f"heartbeat while paused failed: {e}")

                if iterations:
                    return
                _sleep_to_maintain_cadence(_cycle_started, 5)
                continue

            # If we were paused and are now unpaused, clear the pause reason only
            if getattr(trading_state, "disabled_reason", "") == "Paused by user":
                trading_state.trading_disabled = False
                trading_state.disabled_reason = ""
        except Exception:
            # If Redis temporarily fails, don't crash; continue trading
            pass

        try:
            now = datetime.now()
            loop_count += 1

            # === periodic settings refresh (30s) ===
            if (now - last_settings_refresh).total_seconds() > 30:
                s = _read_settings(user_id)
                if json.dumps(s, sort_keys=True) != json.dumps(settings, sort_keys=True):
                    settings = s
                    _apply_settings(settings)
                last_settings_refresh = now

            # === periodic mode check (60s) ===
            if (now - last_mode_check).total_seconds() > 60:
                desired = _mode_from_redis(user_id)
                if desired != scope or api_manager.api is None:
                    if _connect_alpaca(user_id, desired):
                        scope = desired
                        # Clear any stale “no creds” gate on success
                        if getattr(trading_state, "disabled_reason", "").startswith("No valid"):
                            trading_state.trading_disabled = False
                            trading_state.disabled_reason = ""
                    else:
                        trading_state.trading_disabled = True
                        trading_state.disabled_reason = f"No valid {desired} credentials"
                last_mode_check = now

            # Ensure client is available before any market calls
            if api_manager.api is None:
                # Try once to reconnect with the current scope
                _connect_alpaca(user_id, scope)
                if api_manager.api is None:
                    logger.deduped_log("warning", "🧰 Alpaca client not ready; retrying in 5s", cooldown_sec=30)
                    if iterations:
                        return
                    _sleep_to_maintain_cadence(_cycle_started, 5)
                    continue

            # Resolve due shadow-signal checkpoints independently of execution mode.
            # This is read-only market validation and never places or changes orders.
            try:
                outcome_summary = _resolve_pending_signal_outcomes(config.USER_ID)
                if outcome_summary.get("resolved") or outcome_summary.get("expired"):
                    logger.info(
                        "Shadow outcome checkpoints: "
                        f"resolved={outcome_summary.get('resolved', 0)}, "
                        f"expired={outcome_summary.get('expired', 0)}, "
                        f"remaining={outcome_summary.get('remaining', 0)}"
                    )
            except Exception as outcome_error:
                logger.debug(f"shadow outcome validation failed: {outcome_error}")

            # === Market Status ===
            market_open = msm.is_market_open()
            trading_window = msm.is_in_trading_window()
            near_eod = msm.is_near_eod()

            current_regime = regime_detector.detect_market_regime()
            if current_regime != getattr(trading_state, "market_regime", None):
                logger.deduped_log("info", f"🔄 Regime shift: {getattr(trading_state, 'market_regime', 'unknown')} → {current_regime}")
            trading_state.market_regime = current_regime
            # --- BEGIN PATCH: publish market regime for the web dashboard ---
            try:
                if rc:
                    _uid = user_id or getattr(config, "USER_ID", None) or ""
                    _uid = str(_uid).strip()
                    if _uid:
                        rc.set(f"user:{_uid}:market_regime", str(current_regime), ex=86400)  # 24h TTL
                        rc.set(f"user:{_uid}:market_regime_at", datetime.utcnow().isoformat(), ex=86400)
            except Exception:
                pass
            # --- END PATCH ---

            # === Heartbeat (60s) ===
            if (now - last_heartbeat).total_seconds() > 60:
                print(f"❤️ [{config.USER_ID}] Heartbeat {loop_count} @ {now.strftime('%H:%M:%S')}")
                last_heartbeat = now
                try:
                    if rc:
                        rc.set(f"user:{config.USER_ID}:worker_hb", datetime.utcnow().isoformat())
                except Exception:
                    pass
                # (Optional) nudge the sub cache to re-check sooner after heartbeat
                try:
                    _SUB_CACHE["next_check"] = datetime.min  # Option A cache
                    # or: _sub_gate._cache.pop(config.USER_ID, None)  # Option B cache
                except Exception:
                    pass

            logger.deduped_log("info", f"📊 Market: Open={market_open}, Window={trading_window}, NearEOD={near_eod}, Regime={current_regime}")

            # Gate by subscription (bi-directional: flip OFF when user becomes active)
            if check_subscription(config.USER_ID):
                if getattr(trading_state, "disabled_reason", "") == "No active subscription":
                    trading_state.trading_disabled = False
                    trading_state.disabled_reason = ""
            else:
                trading_state.trading_disabled = True
                trading_state.disabled_reason = "No active subscription"

            # === Market Open Logic ===
            if market_open:
                # If client is missing/disabled, avoid doing work in the open window
                if trading_state.trading_disabled:
                    logger.deduped_log("info", f"🚫 Trading disabled: {trading_state.disabled_reason}")
                    if iterations:
                        return
                    _sleep_to_maintain_cadence(_cycle_started, _target_cycle_interval_sec(config.USER_ID, market_open, trading_window))
                    continue

                # Smart EOD handling. New entries always stop near the close. Position
                # liquidation occurs only when explicitly enabled and authorized.
                if near_eod and not getattr(trading_state, "eod_liquidation_triggered", False):
                    if bool(getattr(config, "EOD_LIQUIDATION_ENABLED", False)):
                        ok_eod = perform_eod_liquidation()
                        reason = "EOD liquidation completed" if ok_eod else "EOD liquidation blocked or failed"
                    else:
                        ok_eod = True
                        trading_state.eod_liquidation_triggered = True
                        trading_state.eod_liquidation_at = _utcnow().isoformat()
                        reason = "EOD entry breaker active; liquidation disabled"
                        logger.info(reason)
                    # Prevent any new orders this session and skip the rest of the cycle.
                    trading_state.trading_disabled = True
                    trading_state.disabled_reason = reason
                    if iterations:
                        return
                    _sleep_to_maintain_cadence(_cycle_started, _target_cycle_interval_sec(config.USER_ID, market_open, trading_window))
                    continue

                # Hard-stop the rest of the session once EOD liquidation has fired
                if getattr(trading_state, "eod_liquidation_triggered", False):
                    trading_state.trading_disabled = True
                    trading_state.disabled_reason = "EOD breaker active"
                    if iterations:
                        return
                    _sleep_to_maintain_cadence(_cycle_started, _target_cycle_interval_sec(config.USER_ID, market_open, trading_window))
                    continue

                # ---- Breakers & readiness gates --------------------------------------------
                _risk_reset_if_new_day(config.USER_ID)

                if _is_halted(config.USER_ID):
                    # decode reason safely without relying on _b()
                    reason = ""
                    try:
                        if rc:
                            raw = rc.get(f"user:{config.USER_ID}:breaker:last_reason")
                            if isinstance(raw, (bytes, bytearray)):
                                reason = raw.decode(errors="ignore").strip()
                            elif raw is not None:
                                reason = str(raw).strip()
                    except Exception:
                        pass
                    logger.deduped_log("warning", f"⛔ Trading halted — {reason or 'breaker active'}")
                    if iterations:
                        return
                    _sleep_to_maintain_cadence(_cycle_started, _target_cycle_interval_sec(config.USER_ID, market_open, trading_window))
                    continue

                # ---- Main intraday window --------------------------------------------------
                if trading_window:
                    if trading_state.trading_disabled:
                        logger.deduped_log("info", f"🚫 Trading disabled: {trading_state.disabled_reason}")
                    else:
                        logger.deduped_log("info", "🚀 Executing intraday strategy...")

                        # ---- Probe data path every ~10 minutes (pre-scan) ----
                        if (_last_probe_ts is None) or ((now - _last_probe_ts).total_seconds() >= 600):
                            _probe_scan_datapath(tag="pre-scan")
                            _last_probe_ts = now

                        # Dynamic Watchlist Refresh
                        if (now - last_watchlist_optimization).total_seconds() >= getattr(config, "DYNAMIC_WATCHLIST_REFRESH_HOURS", 6) * 3600:
                            try:
                                optimized = optimize_watchlist(user_id=config.USER_ID)
                                if optimized:
                                    trading_state.qualified_watchlist = optimized
                                    logger.deduped_log("info", f"✅ Watchlist refreshed: {len(optimized)} tickers")
                            except Exception as e:
                                logger.warning(f"⚠️ Watchlist optimization failed: {e}")
                            last_watchlist_optimization = now

                        # ----- Custom watchlist preference (driven by Redis toggle) -----
                        use_custom = False
                        try:
                            if rc:
                                raw = rc.hget(f"user:{config.USER_ID}:settings", "use_custom_watchlist")
                                use_custom = str(raw or "false").lower() in ("1", "true", "yes", "on")
                        except Exception:
                            pass

                        if use_custom:
                            try:
                                user_list = get_user_watchlist(config.USER_ID)
                                if user_list:
                                    trading_state.current_watchlist = user_list
                                    logger.deduped_log("info", f"📜 Using custom watchlist ({len(user_list)} tickers)")
                            except Exception as e:
                                logger.warning(f"⚠️ Could not load custom watchlist: {e}")

                        # ----- Day-trading mode dynamic scan (bulk + rotating) -----
                        dt_list = None
                        if getattr(config, "DAY_TRADE_MODE", False):
                            try:
                                dt_limit = int(getattr(config, "DAY_WATCHLIST_SIZE", 50))

                                # Prefer dynamic bulk scanner
                                try:
                                    dt_list = scan_daytrade_candidates_dynamic(api_manager.api, config, universe, limit=dt_limit)
                                except Exception as e:
                                    logger.debug(f"dynamic scan failed, falling back: {e}")
                                    try:
                                        dt_list = scan_daytrade_candidates(api_manager.api, config, limit=dt_limit)
                                    except Exception:
                                        dt_list = None

                                # 🔁 Rotating-universe fallback so we never get stuck on the same names
                                if not dt_list:
                                    dt_list = _rotate_day_slice(list(universe), dt_limit)
                                    if dt_list:
                                        logger.deduped_log("info", f"⚡ Day-trade scan empty; rotating slice → {len(dt_list)} tickers")

                                if dt_list:
                                    trading_state.qualified_watchlist = dt_list
                                    logger.deduped_log(
                                        "info",
                                        f"⚡ Day-trade scan → {len(dt_list)} tickers: {', '.join(dt_list[:10])}{'…' if len(dt_list)>10 else ''}"
                                    )
                                    try:
                                        if rc:
                                            rc.set(f"user:{config.USER_ID}:daytrade_watchlist", json.dumps(dt_list), ex=600)
                                    except Exception:
                                        pass
                            except Exception as e:
                                logger.warning(f"⚠️ Day-trade scan failed: {e}")
                        else:
                            dt_list = []

                        # ----- Choose final working list (Day Mode: mix + fill) -----
                        def _unique_preserve(seq):
                            seen, out = set(), []
                            for s in (seq or []):
                                if s not in seen:
                                    seen.add(s)
                                    out.append(s)
                            return out

                        use_dt   = bool(getattr(config, "DAY_TRADE_MODE", False))
                        min_fill = int(getattr(config, "DAY_MIN_CANDIDATES", max(10, int(getattr(config, "DAY_WATCHLIST_SIZE", 50)))))
                        base     = list(dt_list or [])
                        user_list = []
                        try:
                            if rc:
                                raw = rc.hget(f"user:{config.USER_ID}:settings", "use_custom_watchlist")
                                if str(raw or "false").lower() in ("1", "true", "yes", "on"):
                                    user_list = get_user_watchlist(config.USER_ID) or []
                        except Exception:
                            pass

                        fallback_pool = _ensure_watchlist(config.USER_ID) or []

                        if use_dt:
                            mixed = list(base)
                            if len(mixed) < min_fill and user_list:
                                for t in user_list:
                                    if len(mixed) >= min_fill:
                                        break
                                    if t not in mixed:
                                        mixed.append(t)
                            if len(mixed) < min_fill and fallback_pool:
                                for t in fallback_pool:
                                    if len(mixed) >= min_fill:
                                        break
                                    if t not in mixed:
                                        mixed.append(t)
                            current_watchlist = _unique_preserve(mixed)
                            logger.deduped_log("info", f"🟠 Day Mode: scanner {len(base)} → mixed {len(current_watchlist)} (min_fill={min_fill})")
                        else:
                            current_watchlist = fallback_pool

                        # If still empty, bail this cycle
                        if not current_watchlist:
                            _write_cycle_debug(config.USER_ID, {
                                "time": datetime.utcnow().isoformat(),
                                "market_open": market_open,
                                "trading_window": trading_window,
                                "near_eod": near_eod,
                                "regime": current_regime,
                                "watchlist_size": 0,
                                "qualified_size": 0,
                                "filter_checked": 0,
                                "filter_rejections": {},
                                "trade_checked": 0,
                                "trade_rejections": 0,
                                "passed_gate": 0,
                                "trades_executed": 0,
                                "paused": getattr(trading_state, "trading_disabled", False),
                                "reason": "empty watchlist",
                                "api_connected": bool(api_manager.api is not None),
                                "paper_mode": (scope == "paper"),
                            })
                            logger.deduped_log("warning", "⚠️ Empty watchlist — nothing to do this cycle.")
                            time.sleep(2)
                            continue

                        meta_approval_system.evaluate_model_performance()

                        # Cache account/buying power once per cycle
                        api_connected = api_manager.api is not None
                        account_bp = None
                        if api_connected:
                            try:
                                acct = api_manager.safe_api_call(api_manager.api.get_account)
                                if acct is not None:
                                    account_bp = float(getattr(acct, "buying_power", 0) or 0)
                                else:
                                    logger.debug("get_account returned None; proceeding without buying_power this cycle.")
                            except Exception as e:
                                logger.debug(f"get_account failed (continuing without BP): {e}")

                        trades_executed = 0
                        limit = int(getattr(config, "WATCHLIST_LIMIT", 20) or 20)
                        try:
                            max_per_cycle = int(getattr(config, "MAX_TRADES_PER_CYCLE", 0) or 0)
                        except Exception:
                            max_per_cycle = 0
                        env_max = os.getenv("MAX_TRADES_PER_CYCLE")
                        if env_max:
                            try:
                                max_per_cycle = int(env_max)
                            except Exception:
                                pass

                        # ----- Select rotating candidate slice for this cycle -----
                        wl = list(current_watchlist or [])
                        if wl:
                            offset = int(getattr(trading_state, "cycle_offset", 0) or 0) % len(wl)
                            ring = wl[offset:] + wl[:offset]
                            candidates = ring[:max(1, limit)]
                            trading_state.cycle_offset = (offset + max(1, limit)) % len(wl)
                        else:
                            candidates = []
                        logger.info(f"🧭 Candidates this cycle ({len(candidates)}/{len(wl)}): {', '.join(candidates[:12])}{'…' if len(candidates) > 12 else ''}")

                        # ---- Adaptive filter (keeps “from N total” math correct) ----
                        pre_filter_n = len(candidates)
                        try:
                            filtered_candidates, filter_checked, filter_rejections = _apply_adaptive_filter(
                                candidates, config=config, logger=logger,
                                trading_state=trading_state, snap=locals().get("snap")
                            )
                            candidates = filtered_candidates
                        except Exception:
                            filter_checked, filter_rejections = 0, {}
                        kept = len(candidates)
                        logger.info(f"🔍 Filtered {kept} tickers from {pre_filter_n} total")

                        # ================== PER-TICKER LOOP ==================
                        trade_rejections = 0
                        trade_checked = 0
                        passed_gate = 0
                        signals_approved = 0

                        for ticker in candidates:
                            try:
                                trade_checked += 1

                                # Pull indicator snapshot (fresh for first few to limit rate hits)
                                fresh_pull = bool(getattr(config, "DAY_TRADE_MODE", False) and trade_checked <= 8)
                                snapshot = None
                                try:
                                    snapshot = get_indicator_snapshot(ticker, minutes=180, fresh=fresh_pull)
                                    if (snapshot is None or getattr(snapshot, "empty", False)) and fresh_pull:
                                        snapshot = get_indicator_snapshot(ticker, minutes=180, fresh=False)
                                except Exception as e:
                                    logger.debug(f"snapshot error for {ticker}: {e}")
                                    snapshot = None

                                # Fallback via Alpaca if needed
                                if snapshot is None or getattr(snapshot, "empty", False):
                                    try:
                                        from common.filter_logic import _build_snapshot_via_alpaca, build_indicator_snapshot
                                        raw = _build_snapshot_via_alpaca(ticker)
                                        snapshot = build_indicator_snapshot(ticker, df=raw)
                                    except Exception as _e:
                                        logger.debug(f"alpaca snapshot fallback failed for {ticker}: {_e}")
                                        snapshot = None

                                if snapshot is None or getattr(snapshot, "empty", False):
                                    _write_rejection(config.USER_ID, ticker, "no snapshot"); trade_rejections += 1
                                    continue

                                # Transparent setup evaluation + honest model gate.
                                setup_eval = None
                                setup_score = None
                                p_blend = None
                                decision_context = None

                                if getattr(config, "DAY_TRADE_MODE", False):
                                    setup_eval = evaluate_daytrade_setup(
                                        ticker,
                                        snapshot,
                                        regime=current_regime,
                                    )
                                    setup_score = float(setup_eval.score)
                                    if not setup_eval.approved:
                                        reasons = list(setup_eval.blockers or setup_eval.cautions)
                                        reason_text = "; ".join(reasons[:3]) or "setup score below threshold"
                                        _write_rejection(config.USER_ID, ticker, f"setup blocked: {reason_text}")
                                        write_decision_log(
                                            config.USER_ID,
                                            symbol=ticker,
                                            status="setup_rejected",
                                            setup_score=setup_score,
                                            approved=False,
                                            reasons=reasons,
                                            metrics=setup_eval.metrics,
                                            execution_mode=getattr(config, "EXECUTION_MODE", "shadow"),
                                        )
                                        trade_rejections += 1
                                        continue

                                    try:
                                        p_blend = float(ensemble_model.predict_blended_proba(ticker, snapshot=snapshot))
                                    except Exception as exc:
                                        p_blend = 0.5
                                        logger.debug(f"model inference failed for {ticker}: {exc}")

                                    model_ok = meta_approval_system.is_model_approved(
                                        ticker,
                                        p_blend,
                                        setup_score=setup_score,
                                    )
                                    if not model_ok:
                                        model_reason = meta_approval_system.get_last_reason(ticker) or "model not validated"
                                        _write_rejection(config.USER_ID, ticker, f"model blocked: {model_reason}")
                                        write_decision_log(
                                            config.USER_ID,
                                            symbol=ticker,
                                            status="model_rejected",
                                            setup_score=setup_score,
                                            model_probability=p_blend,
                                            approved=False,
                                            reasons=[model_reason],
                                            metrics={**setup_eval.metrics, "model": ensemble_model.get_model_info(ticker)},
                                            execution_mode=getattr(config, "EXECUTION_MODE", "shadow"),
                                        )
                                        trade_rejections += 1
                                        continue

                                    decision_context = {
                                        "setup": setup_eval.to_dict(),
                                        "model_probability": p_blend,
                                        "model": ensemble_model.get_model_info(ticker),
                                    }
                                    signals_approved += 1
                                    logger.info(
                                        f"Signal {ticker}: setup={setup_score:.0f}/100, p={p_blend:.3f}, "
                                        f"mode={getattr(config, 'EXECUTION_MODE', 'shadow')}"
                                    )
                                else:
                                    ok = passes_all_filters(ticker, data=snapshot, regime=current_regime)
                                    if not ok:
                                        _write_rejection(config.USER_ID, ticker, "failed swing filters")
                                        trade_rejections += 1
                                        continue

                                execution_mode = str(getattr(config, "EXECUTION_MODE", "shadow") or "shadow").lower()
                                if execution_mode == "shadow":
                                    queued = 0
                                    signal_ts = getattr(setup_eval, "evaluated_at", None)
                                    entry_price = None
                                    if setup_eval is not None:
                                        entry_price = (setup_eval.metrics or {}).get("price")
                                        horizons = eligible_intraday_horizons(
                                            signal_ts,
                                            _configured_shadow_outcome_horizons(),
                                        )
                                        if horizons and entry_price:
                                            queued = queue_signal_outcomes(
                                                config.USER_ID,
                                                symbol=ticker,
                                                entry_price=float(entry_price),
                                                setup_score=setup_score,
                                                model_probability=p_blend,
                                                signal_ts=signal_ts,
                                                horizons_minutes=horizons,
                                            )

                                    reasons = ["Signal approved; no order sent in shadow mode"]
                                    if queued:
                                        reasons.append(f"Queued {queued} forward outcome checkpoint(s)")
                                    write_decision_log(
                                        config.USER_ID,
                                        symbol=ticker,
                                        status="shadow_approved",
                                        setup_score=setup_score,
                                        model_probability=p_blend,
                                        approved=True,
                                        reasons=reasons,
                                        metrics={
                                            **(decision_context or {}),
                                            "outcome_checkpoints_queued": queued,
                                        },
                                        execution_mode=execution_mode,
                                    )
                                    passed_gate += 1
                                    continue

                                if execution_mode == "paper" and scope != "paper":
                                    reason = "Execution mode is paper but the connected Alpaca account is live"
                                    _write_rejection(config.USER_ID, ticker, reason)
                                    write_decision_log(
                                        config.USER_ID,
                                        symbol=ticker,
                                        status="scope_mismatch",
                                        setup_score=setup_score,
                                        model_probability=p_blend,
                                        approved=False,
                                        reasons=[reason],
                                        metrics=(decision_context or {}),
                                        execution_mode=execution_mode,
                                    )
                                    trade_rejections += 1
                                    continue

                                if execution_mode == "live":
                                    live_enabled = bool(getattr(config, "ENABLE_LIVE_AUTOTRADE", False))
                                    if scope != "live" or not live_enabled:
                                        _write_rejection(config.USER_ID, ticker, "live execution safety lock")
                                        write_decision_log(
                                            config.USER_ID,
                                            symbol=ticker,
                                            status="live_locked",
                                            setup_score=setup_score,
                                            model_probability=p_blend,
                                            approved=False,
                                            reasons=["Live execution requires live scope and ENABLE_LIVE_AUTOTRADE=True"],
                                            metrics=(decision_context or {}),
                                            execution_mode=execution_mode,
                                        )
                                        trade_rejections += 1
                                        continue

                                # Position limit
                                try:
                                    if hasattr(trading_state, "open_positions") and isinstance(trading_state.open_positions, dict):
                                        if len(trading_state.open_positions) >= int(getattr(config, "MAX_POSITIONS", 10)):
                                            _write_rejection(config.USER_ID, ticker, "max positions reached"); trade_rejections += 1
                                            continue
                                except Exception:
                                    pass

                                # Cooldown per symbol
                                try:
                                    last_map = getattr(trading_state, "last_trade_time", {}) or {}
                                    last_t = last_map.get(ticker)
                                    if last_t and (datetime.utcnow() - last_t).total_seconds() < int(getattr(config, "TRADE_COOLDOWN_MINUTES", 30)) * 60:
                                        _write_rejection(config.USER_ID, ticker, "cooldown"); trade_rejections += 1
                                        continue
                                except Exception:
                                    pass

                                # Client & BP gates
                                if not api_connected:
                                    _write_rejection(config.USER_ID, ticker, "api not connected"); trade_rejections += 1
                                    continue
                                if account_bp is not None and account_bp <= 0:
                                    _write_rejection(config.USER_ID, ticker, "no buying power"); trade_rejections += 1
                                    break  # end this cycle

                                passed_gate += 1
                                logger.info(f"✅ {ticker} passed gates; attempting trade… (bp={account_bp if account_bp is not None else 'n/a'})")

                                traded = False
                                try:
                                    # Late import to avoid circulars
                                    try:
                                        from common.execution_manager import ultra_advanced_trading_logic_day as _exec_day
                                    except Exception:
                                        _exec_day = None
                                    try:
                                        from common.execution_manager import ultra_advanced_trading_logic as _exec_swing
                                    except Exception:
                                        _exec_swing = None

                                    use_day = bool(getattr(config, "DAY_TRADE_MODE", False) and _exec_day is not None)
                                    exec_fn = _exec_day if use_day else (_exec_swing or _exec_day)
                                    if exec_fn is None:
                                        raise RuntimeError("No trade executor available")

                                    if exec_fn is _exec_day:
                                        traded = bool(exec_fn(ticker, snapshot=snapshot, account_bp=account_bp, decision=decision_context))
                                    else:
                                        traded = bool(exec_fn(ticker))
                                except Exception as te:
                                    _write_rejection(config.USER_ID, ticker, f"trade error: {te}")
                                    logger.error(f"❌ Error trading {ticker}: {te}")
                                    traded = False

                                write_decision_log(
                                    config.USER_ID,
                                    symbol=ticker,
                                    status="order_submitted" if traded else "execution_rejected",
                                    setup_score=setup_score,
                                    model_probability=p_blend,
                                    approved=bool(traded),
                                    reasons=(
                                        ["Broker bracket order submitted"]
                                        if traded
                                        else ["Executor declined or broker did not accept the order"]
                                    ),
                                    metrics=(decision_context or {}),
                                    execution_mode=execution_mode,
                                )

                                if traded:
                                    trades_executed += 1
                                    if max_per_cycle and trades_executed >= max_per_cycle:
                                        logger.deduped_log("info", f"🛑 Reached MAX_TRADES_PER_CYCLE={max_per_cycle}")
                                        break

                                time.sleep(0.75)  # gentle pacing

                            except Exception as e:
                                _write_rejection(config.USER_ID, ticker, f"loop error: {e}")
                                logger.error(f"❌ Error trading {ticker}: {e}")
                                continue

                        # --- Hybrid position manager & equity snapshot ---
                        try:
                            from common.execution_manager import manage_open_positions
                            manage_open_positions()
                        except Exception as e:
                            logger.debug(f"position manager error: {e}")

                        try:
                            if api_manager.api is not None:
                                acct = api_manager.safe_api_call(api_manager.api.get_account)
                                pv = float(getattr(acct, "portfolio_value", 0) or getattr(acct, "equity", 0) or 0)
                                if pv > 0:
                                    from common.utils.telemetry import push_equity_snapshot
                                    from common.config import config as _cfg
                                    push_equity_snapshot(getattr(_cfg, "USER_ID", "default"), pv)
                        except Exception:
                            pass

                        # Per-cycle summary & logs
                        _write_cycle_debug(config.USER_ID, {
                            "time": datetime.utcnow().isoformat(),
                            "market_open": market_open,
                            "trading_window": trading_window,
                            "near_eod": near_eod,
                            "regime": current_regime,
                            "watchlist_size": pre_filter_n,
                            "qualified_size": kept,
                            "filter_checked": filter_checked if 'filter_checked' in locals() else 0,
                            "filter_rejections": filter_rejections if 'filter_rejections' in locals() else {},
                            "trade_checked": trade_checked,
                            "trade_rejections": trade_rejections,
                            "passed_gate": passed_gate,
                            "signals_approved": signals_approved,
                            "execution_mode": getattr(config, "EXECUTION_MODE", "shadow"),
                            "trades_executed": trades_executed,
                            "paused": getattr(trading_state, "trading_disabled", False),
                            "reason": getattr(trading_state, "disabled_reason", None),
                            "api_connected": bool(api_manager.api is not None),
                            "paper_mode": (scope == "paper"),
                        })
                        logger.deduped_log("info", f"📈 Cycle finished: {trades_executed} trades")

                        # ----- Custom watchlist preference (ignored in Day Mode) -----
                        use_custom = False
                        try:
                            if rc:
                                raw = rc.hget(f"user:{config.USER_ID}:settings", "use_custom_watchlist")
                                use_custom = str(raw or "false").lower() in ("1", "true", "yes", "on")
                        except Exception:
                            pass

                        if use_custom and not getattr(config, "DAY_TRADE_MODE", False):
                            try:
                                user_list = get_user_watchlist(config.USER_ID)
                                if user_list:
                                    trading_state.current_watchlist = user_list
                                    logger.deduped_log("info", f"📜 Using custom watchlist ({len(user_list)} tickers)")
                            except Exception as e:
                                logger.warning(f"⚠️ Could not load custom watchlist: {e}")

                        
                    # === Model Retraining ===
                    if (now - last_model_retrain).total_seconds() > getattr(config, "MODEL_RETRAIN_FREQUENCY_HOURS", 1) * 3600:
                        try:
                            tickers_for_training = (
                                trading_state.qualified_watchlist
                                or trading_state.current_watchlist[:getattr(config, "MIN_TICKERS_FOR_TRAINING", 5)]
                            )
                            ok = ensemble_model.train_dual_horizon_ensemble(tickers_for_training, config.USER_ID)
                            trading_state.models_trained = bool(ok)
                            logger.deduped_log("info", "🔄 Ensemble retrained" if ok else "⚠️ Ensemble retrain failed")
                        except Exception as e:
                            logger.error(f"❌ Retraining failed: {e}")
                        last_model_retrain = now

                else:
                    # Window not open → maintenance
                    logger.deduped_log("info", "🕓 Waiting for trading window...")
                    trading_state.update_ultra_advanced_risk_metrics()

                    # expire stale sentiment cache (1h)
                    cutoff = now.timestamp() - 3600
                    trading_state.sentiment_cache = {
                        k: v for k, v in trading_state.sentiment_cache.items()
                        if isinstance(v, dict) and 'timestamp' in v and v['timestamp'].timestamp() > cutoff
                    }

            # === Market Closed ===
            else:
                logger.deduped_log("info", "🌙 Market closed — performing overnight ops")
                # Ensure counters/halts roll over on new day
                _risk_reset_if_new_day(config.USER_ID)

                if now.date() != last_eod_check:
                    trading_state.reset_daily()
                    last_eod_check = now.date()
                    logger.deduped_log("info", "🌄 Daily reset completed")

                # Periodic backups + (optional) overnight retraining
                if loop_count % 10 == 0:
                    try:
                        os.makedirs("backups", exist_ok=True)
                        path = f"backups/backup_{now.strftime('%Y%m%d_%H%M%S')}.json"
                        # be tolerant if trade_outcomes is a deque or None
                        _outcomes = list(getattr(trading_state, "trade_outcomes", []) or [])[-100:]
                        backup = {
                            "trade_outcomes": _outcomes,
                            "risk_metrics": getattr(trading_state, "risk_metrics", {}),
                            "model_accuracy": getattr(trading_state, "model_accuracy", {}),
                            "watchlist_performance": getattr(trading_state, "watchlist_performance", {}),
                        }
                        with open(path, "w") as f:
                            json.dump(backup, f, indent=2, default=str)
                        logger.deduped_log("info", f"💾 Backup saved to: {path}")

                        # ---- Overnight retraining (guarded) ----
                        qualified = trading_state.qualified_watchlist or trading_state.current_watchlist or []
                        min_needed = int(getattr(config, "MIN_TICKERS_FOR_TRAINING", 5))

                        # ❌ Do NOT re-import api_manager here; use the module import at top-level
                        try:
                            client_ready = (api_manager.get_api() is not None)
                        except Exception:
                            client_ready = False

                        if not client_ready:
                            logger.deduped_log(
                                "warning",
                                "⏭️ Skipping overnight retrain — Alpaca client not ready",
                                cooldown_sec=300,
                            )
                        else:
                            if len(qualified) >= min_needed:
                                try:
                                    # meta model is optional; ignore failures
                                    ensemble_model.retrain_meta_model()
                                except Exception:
                                    pass
                                try:
                                    sample = list(qualified)[:min_needed]
                                    ok = ensemble_model.train_dual_horizon_ensemble(sample, config.USER_ID)
                                    if ok:
                                        logger.deduped_log("info", "✅ Overnight model retraining done.", cooldown_sec=300)
                                    else:
                                        logger.deduped_log("warning", "⚠️ Overnight retrain returned no models.", cooldown_sec=300)
                                except Exception as e:
                                    logger.warning(f"⚠️ Overnight retrain failed: {e}")
                            else:
                                logger.warning("⚠️ Insufficient tickers for retraining")
                    except Exception as e:
                        logger.error(f"❌ Backup or retrain failed: {e}")

                # Sleep if far from open
                try:
                    tto = msm.get_time_until_market_open().total_seconds()
                except Exception:
                    tto = 0
                if tto > 3600:
                    logger.deduped_log("info", "😴 Sleeping 5 min...")
                    if iterations:
                        return
                    _sleep_to_maintain_cadence(_cycle_started, 300)
                    continue

            # Step cadence
            # Step cadence (prevents immediate back-to-back cycles)
            if not iterations:
                try:
                    _sleep_to_maintain_cadence(
                        _cycle_started,
                        _target_cycle_interval_sec(config.USER_ID, market_open, trading_window),
                    )
                except Exception:
                    time.sleep(1)

            completed += 1

            if iterations and completed >= iterations:
                break

        except KeyboardInterrupt:
            logger.deduped_log("info", "🛑 Graceful shutdown triggered")
            break
        except Exception as e:
            logger.error(f"❌ Fatal error in main loop: {e}")
            if iterations:
                return
            time.sleep(5)

# =========================
# Multi-tenant supervisor (optional)
# =========================

def _now_iso():
    return datetime.utcnow().isoformat()

def _list_active_users(r):
    try:
        return list(r.smembers("subs:active") or [])
    except Exception:
        return []

def _acquire_user_lock(r, user_id: str, ttl_sec: int = 55) -> bool:
    # Per-user non-blocking lock so multiple worker replicas won't double-process
    try:
        return bool(r.set(f"lock:{user_id}:loop", _now_iso(), nx=True, ex=ttl_sec))
    except Exception:
        return False

def _heartbeat(r, user_id: str):
    try:
        r.set(f"user:{user_id}:worker_hb", _now_iso(), ex=300)
    except Exception:
        pass

def supervisor_loop():
    r = redis_client
    if not r:
        print("❌ Redis unavailable — supervisor idle.")
        while True:
            time.sleep(10)

    scan_interval = int(os.getenv("WORKER_SCAN_INTERVAL_SEC", "60"))
    idle_sleep = max(5, scan_interval // 12)

    print("🧩 Supervisor: multi-tenant mode ON")
    while True:
        # Refresh active user list
        try:
            users = _list_active_users(r)
        except Exception:
            users = []

        # Iterate each active user once per scan
        for uid in users:
            try:
                # lock per user
                if not _acquire_user_lock(r, uid, ttl_sec=55):
                    continue

                # one iteration of that user's loop
                main_loop(uid, iterations=1)

                # per-user heartbeat
                _heartbeat(r, uid)

            except Exception as e:
                logger.error(f"❌ user {uid} cycle error: {e}")

        # worker heartbeat
        try:
            r.set("worker:heartbeat", _now_iso(), ex=120)
        except Exception:
            pass

        time.sleep(idle_sleep)

# === ENTRYPOINT ===
if __name__ == "__main__":
    import sys

    supervisor_on = (
        os.getenv("MULTI_TENANT", "0").lower() in ("1", "true", "yes")
        or ("--supervisor" in sys.argv)
    )

    if supervisor_on:
        logger.info("🧩 Supervisor: multi-tenant mode ON")
        supervisor_loop()
    else:
        # Single-user mode
        user_id = (
            os.getenv("USER_ID")
            or os.getenv("USER_SESSION_ID")
            or getattr(config, "USER_ID", "default")
        )
        set_user_id(user_id)
        logger.info(f"👤 Single-user worker boot USER_ID={config.USER_ID}")

        # Initial subscription gate. Private single-user deployments may bypass
        # billing only through the explicit REQUIRE_ACTIVE_SUBSCRIPTION=False flag.
        if not bool(getattr(config, "REQUIRE_ACTIVE_SUBSCRIPTION", True)):
            active = True
        else:
            try:
                rc = get_redis_client()
                active = str(rc.get(f"user:{user_id}:active") or "").lower() == "true" if rc else False
            except Exception:
                active = False

        if not active:
            trading_state.trading_disabled = True
            trading_state.disabled_reason = "No active subscription"
            logger.warning(f"🚫 User {config.USER_ID} not active. Worker will idle until activated.")
        else:
            trading_state.trading_disabled = False
            trading_state.disabled_reason = None

        main_loop(user_id)
