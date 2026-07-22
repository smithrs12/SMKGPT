# execution_manager.py
from __future__ import annotations
import os
import time
from datetime import datetime
from urllib.parse import urlparse
import pandas as pd 
import redis
import numpy as np
from common.filter_logic import build_indicator_snapshot, passes_daytrade_filters  # day mode helpers
# from alpaca_trade_api.rest import REST  # not needed directly

from common.config import config
from common.trading_state import trading_state
from common.utils.redis_cache import redis_cache, get_redis_client
from common.model_training import ensemble_model
from common.technical_indicators import extract_features, get_indicator_snapshot  # (no direct vwap/volume imports here)
from common.meta_approval_system import meta_approval_system
from common.risk_management import risk_manager
from common.sentiment_analysis import get_sentiment
from common.filter_logic import passes_all_filters
from common.utils.logger import logger  # use logger.deduped_log(...) below for consistency
from common.utils.key_utils import redis_key
from common import api_manager
from common.risk_governor import RiskGovernor  # <-- added import
from common import ensemble_model

try:
    import streamlit as st
except Exception:
    st = None  # worker-safe: no hard dependency on Streamlit

# --- Back-compat bindings for filter helpers (avoid NameError everywhere) ---
_fl_passes_vwap = None
_fl_passes_volume_spike = None
_ti_passes_vwap = None
_ti_passes_volume_spike = None

try:
    # Preferred: filter_logic variants (accept shared snapshot; tolerant signatures)
    from common.filter_logic import passes_vwap as _fl_passes_vwap  # type: ignore
    from common.filter_logic import passes_volume_spike as _fl_passes_volume_spike  # type: ignore
except Exception:
    pass

try:
    # Fallbacks: technical_indicators variants
    from common.technical_indicators import passes_vwap as _ti_passes_vwap  # type: ignore
    from common.technical_indicators import passes_volume_spike as _ti_passes_volume_spike  # type: ignore
except Exception:
    pass
    
__all__ = ["ultra_advanced_trading_logic_day"]


def _orders_authorized() -> tuple[bool, str]:
    """Central order safety gate used by every legacy and management path."""
    mode = str(getattr(config, "EXECUTION_MODE", "shadow") or "shadow").strip().lower()
    is_paper_account = bool(getattr(config, "PAPER_TRADING_MODE", True))
    if mode == "shadow":
        return False, "shadow mode"
    if mode == "paper" and not is_paper_account:
        return False, "paper execution requested while connected to a live account"
    if mode == "live":
        if is_paper_account:
            return False, "live execution requested while connected to a paper account"
        if not bool(getattr(config, "ENABLE_LIVE_AUTOTRADE", False)):
            return False, "live execution safety lock"
    if mode not in {"paper", "live"}:
        return False, "unknown execution mode"
    return True, "authorized"


def _atr_from_snapshot(df: pd.DataFrame, period: int = 14) -> float:
    """
    Compute ATR on 1-min bars. Uses `ta` if available, else a simple TR mean.
    """
    try:
        import ta
        h = pd.to_numeric(df.get("high"), errors="coerce")
        l = pd.to_numeric(df.get("low"), errors="coerce")
        c = pd.to_numeric(df.get("close", df.get("c")), errors="coerce")
        atr = ta.volatility.AverageTrueRange(h, l, c, window=period).average_true_range()
        atr = atr.dropna()
        return float(atr.iloc[-1]) if len(atr) else 0.0
    except Exception:
        h = pd.to_numeric(df.get("high"), errors="coerce").fillna(method="ffill")
        l = pd.to_numeric(df.get("low"), errors="coerce").fillna(method="ffill")
        c = pd.to_numeric(df.get("close", df.get("c")), errors="coerce").fillna(method="ffill")
        tr1 = (h - l).abs()
        tr2 = (h - c.shift(1)).abs()
        tr3 = (l - c.shift(1)).abs()
        tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
        trm = tr.rolling(period).mean().dropna()
        return float(trm.iloc[-1]) if len(trm) else 0.0

def _latest_price_safe(ticker: str) -> float:
    try:
        px = float(get_price(ticker) or 0.0)  # you already have get_price()
        if px and np.isfinite(px) and px > 0:
            return px
    except Exception:
        pass
    return 0.0


def _load_quick_snapshot(ticker: str, minutes: int = 120) -> pd.DataFrame:
    """
    Best-effort snapshot for VWAP/ADX/ATR decisions.
    Uses your TI snapshot first; if missing, enriches Alpaca bars.
    """
    df = None
    try:
        from common.technical_indicators import get_indicator_snapshot as _get  # type: ignore
    except Exception:
        _get = None

    if _get:
        try:
            df = _get(ticker, minutes=minutes, fresh=False)  # type: ignore
        except Exception:
            df = None

    if df is None or getattr(df, "empty", False):
        # Fallback: use your filter_logic helpers
        try:
            from common.filter_logic import _build_snapshot_via_alpaca
            df_raw = _build_snapshot_via_alpaca(ticker, minutes=minutes)
            df = build_indicator_snapshot(ticker, df=df_raw)
        except Exception:
            df = pd.DataFrame()

    # normalize index best-effort
    try:
        if not isinstance(df.index, pd.DatetimeIndex):
            if "timestamp" in df.columns:
                df = df.set_index(pd.to_datetime(df["timestamp"], utc=True, errors="coerce")).sort_index()
            else:
                df.index = pd.to_datetime(df.index, utc=True, errors="coerce")
        df = df.sort_index()
    except Exception:
        pass

    return df if isinstance(df, pd.DataFrame) else pd.DataFrame()


def _find_symbol_stop_order(open_orders: list, symbol: str, long_side: bool):
    """
    From a list of open orders, find the active stop for this symbol.
    Returns (order_obj, stop_price_float) or (None, None).
    """
    for o in (open_orders or []):
        try:
            sym = getattr(o, "symbol", None) or getattr(o, "Symbol", None)
            if str(sym or "").upper() != str(symbol).upper():
                continue
            side = str(getattr(o, "side", "")).lower()
            typ  = str(getattr(o, "type", getattr(o, "order_type", ""))).lower()
            stp  = getattr(o, "stop_price", None)
            if stp is None:
                # some sdk spellings
                stp = getattr(o, "stop", None)
            if typ in ("stop", "stop_limit"):
                if long_side and side == "sell":
                    try:
                        return o, float(stp)
                    except Exception:
                        return o, None
                if (not long_side) and side == "buy":
                    try:
                        return o, float(stp)
                    except Exception:
                        return o, None
        except Exception:
            continue
    return None, None


def _replace_or_resubmit_stop(api, order, symbol: str, side: str, qty: int, new_stop: float) -> bool:
    """
    Tries to replace the existing stop. If that fails (SDK variance), cancel and submit a fresh stop.
    """
    # 1) replace attempt
    try:
        oid = getattr(order, "id", None) or getattr(order, "order_id", None)
        if oid:
            try:
                # different sdks accept different params; safe_api_call filters unknowns
                out = api_manager.safe_api_call(api.replace_order, oid, stop_price=round(new_stop, 4))
                if out:
                    return True
            except Exception:
                pass
    except Exception:
        pass
    # 2) cancel + submit new stop
    try:
        if getattr(order, "id", None):
            try:
                api_manager.safe_api_call(api.cancel_order, order.id)
            except Exception:
                pass
        # submit new protective stop
        out2 = api_manager.safe_api_call(
            api.submit_order,
            symbol=symbol,
            qty=int(max(1, qty)),
            side=side,
            type="stop",
            time_in_force="day",
            stop_price=round(new_stop, 4),
        )
        return bool(out2)
    except Exception:
        return False


def manage_open_positions():
    """
    Hybrid intraday manager (run once per cycle):
      • Move stop to breakeven after +1R
      • Trail stop by ATR*mult after +1.5R
      • Exit on VWAP invalidation (optional)
    Knobs (env/config):
      POSITION_MGR_ENABLED (default True)
      PM_MOVE_TO_BREAKEVEN_AT_R (default 1.0)
      PM_TRAIL_ATR_MULT (default 1.2)
      PM_TRAIL_START_R (default 1.5)
      PM_VWAP_INVALIDATION (default True)
      PM_ADX_WEAK (default 12)
    """
    try:
        authorized, reason = _orders_authorized()
        if not authorized:
            logger.debug(f"Position manager inactive: {reason}")
            return
        if not bool(getattr(config, "DAY_TRADE_MODE", False)):
            return
        if not bool(getattr(config, "POSITION_MGR_ENABLED", True)):
            return

        # Broker-managed bracket orders already own the protective stop and target.
        # Replacing child orders here can break the OCO relationship or leave a
        # position with mismatched protection, so dynamic management is disabled
        # while bracket execution is enabled.
        if bool(getattr(config, "DAY_USE_BRACKET", True)):
            return

        api = api_manager.get_api()
        if api is None:
            return

        # knobs
        r_breakeven = float(getattr(config, "PM_MOVE_TO_BREAKEVEN_AT_R", 1.0))
        trail_mult  = float(getattr(config, "PM_TRAIL_ATR_MULT", 1.2))
        trail_start = float(getattr(config, "PM_TRAIL_START_R", 1.5))
        vwap_inval  = bool(getattr(config, "PM_VWAP_INVALIDATION", True))
        adx_weak    = float(getattr(config, "PM_ADX_WEAK", 12.0))

        try:
            positions = api_manager.safe_api_call(api.list_positions) or []
        except Exception:
            positions = []

        try:
            open_orders = api_manager.safe_api_call(api.list_orders, status="open", limit=500) or []
        except Exception:
            open_orders = []

        for p in positions:
            try:
                symbol = str(getattr(p, "symbol", "")).upper()
                side_long = str(getattr(p, "side", "")).lower() == "long"
                qty = int(float(getattr(p, "qty", "0") or 0))
                if qty <= 0 or not symbol:
                    continue

                entry = float(getattr(p, "avg_entry_price", 0.0) or 0.0)
                if not entry or not np.isfinite(entry):
                    continue

                # find current stop
                stop_order, stop_px = _find_symbol_stop_order(open_orders, symbol, side_long)

                # quick market context
                snap = _load_quick_snapshot(symbol, minutes=120)
                atr = _atr_from_snapshot(snap, period=int(getattr(config, "DAY_ATR_PERIOD", 14)))
                vwap = None
                adx = None
                try:
                    if "vwap" in snap.columns:
                        vwap = float(pd.to_numeric(snap["vwap"], errors="coerce").dropna().iloc[-1])
                except Exception:
                    pass
                try:
                    if "adx" in snap.columns:
                        adx = float(pd.to_numeric(snap["adx"], errors="coerce").dropna().iloc[-1])
                except Exception:
                    pass

                last = _latest_price_safe(symbol)
                if not last:
                    continue

                # Determine 1R from current stop (if present) or ATR*mult
                if stop_px and np.isfinite(stop_px):
                    r_per_share = abs(entry - float(stop_px))
                else:
                    # fallback to ATR stop template
                    atr_mult  = float(getattr(config, "DAY_ATR_MULT", 1.0))
                    stop_R    = float(getattr(config, "DAY_STOP_R", 1.0))
                    r_per_share = max(0.01, float(atr) * atr_mult * stop_R)

                if r_per_share <= 0 or not np.isfinite(r_per_share):
                    continue

                # Unrealized in R
                if side_long:
                    unreal_R = (last - entry) / r_per_share
                else:
                    unreal_R = (entry - last) / r_per_share

                # --- Rule 1: Move to breakeven after +1R ---
                if unreal_R >= r_breakeven and stop_order is not None:
                    new_stop = entry  # breakeven
                    # For longs, ensure stop < last; for shorts, stop > last
                    if side_long and new_stop < last and (stop_px is None or new_stop > float(stop_px) + 1e-6):
                        ok = _replace_or_resubmit_stop(api, stop_order, symbol, "sell", qty, new_stop)
                        if ok:
                            logger.deduped_log("info", f"🔒 {symbol} stop moved to breakeven @ {new_stop:.2f}")
                    elif (not side_long) and new_stop > last and (stop_px is None or new_stop < float(stop_px) - 1e-6):
                        ok = _replace_or_resubmit_stop(api, stop_order, symbol, "buy", qty, new_stop)
                        if ok:
                            logger.deduped_log("info", f"🔒 {symbol} stop moved to breakeven @ {new_stop:.2f}")

                # --- Rule 2: ATR trailing after +1.5R ---
                if unreal_R >= trail_start and atr and np.isfinite(atr) and stop_order is not None:
                    if side_long:
                        trail_stop = last - (atr * trail_mult)
                        if (stop_px is None) or (trail_stop > float(stop_px) + 1e-6) and trail_stop < last:
                            ok = _replace_or_resubmit_stop(api, stop_order, symbol, "sell", qty, trail_stop)
                            if ok:
                                logger.deduped_log("info", f"📉 {symbol} ATR trail stop → {trail_stop:.2f}")
                    else:
                        trail_stop = last + (atr * trail_mult)
                        if (stop_px is None) or (trail_stop < float(stop_px) - 1e-6) and trail_stop > last:
                            ok = _replace_or_resubmit_stop(api, stop_order, symbol, "buy", qty, trail_stop)
                            if ok:
                                logger.deduped_log("info", f"📉 {symbol} ATR trail stop → {trail_stop:.2f}")

                # --- Rule 3: VWAP invalidation exit (optional) ---
                if vwap_inval and vwap and np.isfinite(vwap) and adx and np.isfinite(adx):
                    if side_long and last < vwap and adx < adx_weak:
                        try:
                            lp = protect_limit_price(symbol, last, "sell")
                        except Exception:
                            lp = last
                        out = api_manager.safe_api_call(
                            api.submit_order,
                            symbol=symbol,
                            qty=qty,
                            side="sell",
                            type="limit",
                            time_in_force="day",
                            limit_price=round(lp, 4),
                        )
                        if out:
                            logger.deduped_log("info", f"🚪 {symbol} exit on VWAP invalidation ({last:.2f} < vwap {vwap:.2f}, ADX {adx:.1f})")
                            continue
                    if (not side_long) and last > vwap and adx < adx_weak:
                        try:
                            lp = protect_limit_price(symbol, last, "buy")
                        except Exception:
                            lp = last
                        out = api_manager.safe_api_call(
                            api.submit_order,
                            symbol=symbol,
                            qty=qty,
                            side="buy",
                            type="limit",
                            time_in_force="day",
                            limit_price=round(lp, 4),
                        )
                        if out:
                            logger.deduped_log("info", f"🚪 {symbol} exit on VWAP invalidation (short)")
                            continue

            except Exception as e:
                logger.debug(f"position manager skipped one symbol: {e}")
                continue

    except Exception as e:
        logger.debug(f"position manager error: {e}")

def _dt_place_bracket_scaled(ticker: str, side: str, entry: float, equity: float, snap: pd.DataFrame) -> bool:
    """
    Place TWO bracket orders (scale-out) for the same symbol:
    - Leg1 qty: w1 * total, TP at R1
    - Leg2 qty: w2 * total, TP at R2
    Both share the same stop (R stop).
    Env/Config knobs (all optional):
      DAY_RISK_PCT (default 0.005 → 0.5% equity per idea)
      DAY_ATR_PERIOD (14), DAY_ATR_MULT (1.0), DAY_STOP_R (1.0)
      DAY_TP_R1 (1.0), DAY_TP_R2 (2.0), DAY_SCALE_SPLIT ("50/50")
    """
    authorized, reason = _orders_authorized()
    if not authorized or not bool(getattr(config, "ENABLE_LEGACY_SWING_EXECUTION", False)):
        logger.debug(f"Legacy scaled bracket blocked for {ticker}: {reason}")
        return False
    if not isinstance(snap, pd.DataFrame) or snap.empty or not entry or not np.isfinite(entry):
        return False

    atr = _atr_from_snapshot(snap, period=int(getattr(config, "DAY_ATR_PERIOD", 14)))
    if not atr or not np.isfinite(atr):
        return False

    risk_pct  = float(getattr(config, "DAY_RISK_PCT", 0.005))   # 0.5%
    atr_mult  = float(getattr(config, "DAY_ATR_MULT", 1.0))
    stop_R    = float(getattr(config, "DAY_STOP_R", 1.0))
    tp1_R     = float(getattr(config, "DAY_TP_R1", 1.0))
    tp2_R     = float(getattr(config, "DAY_TP_R2", 2.0))
    split_raw = str(getattr(config, "DAY_SCALE_SPLIT", "50/50")).strip()

    r_per_share = atr * atr_mult * stop_R
    if r_per_share <= 0:
        return False

    dollar_risk = max(0.0, float(equity)) * max(1e-4, risk_pct)
    qty_total = int(max(1, dollar_risk // r_per_share))
    if qty_total <= 0:
        return False

    # split "A/B" → w1 = A/(A+B)
    try:
        if "/" in split_raw:
            a, b = split_raw.split("/", 1)
            w1 = float(a) / (float(a) + float(b))
        else:
            w1 = 0.5
    except Exception:
        w1 = 0.5
    q1 = max(1, int(qty_total * w1))
    q2 = max(1, qty_total - q1)

    if side.lower() == "buy":
        stop_price = entry - r_per_share
        tp1 = entry + (atr * atr_mult * tp1_R)
        tp2 = entry + (atr * atr_mult * tp2_R)
    else:
        stop_price = entry + r_per_share
        tp1 = entry - (atr * atr_mult * tp1_R)
        tp2 = entry - (atr * atr_mult * tp2_R)

    # protective limit (spread guard) if available
    try:
        limit_price = protect_limit_price(ticker, entry, side)
    except Exception:
        limit_price = entry

    api = api_manager.get_api()
    if api is None:
        return False

    ok = False
    try:
        o1 = api_manager.safe_api_call(
            api.submit_order,
            symbol=ticker,
            qty=q1,
            side=side,
            type="limit",
            time_in_force="day",
            limit_price=round(limit_price, 4),
            order_class="bracket",
            take_profit={"limit_price": round(tp1, 4)},
            stop_loss={"stop_price": round(stop_price, 4)}
        )
        ok = True if o1 else ok
    except Exception as e:
        logger.debug(f"scale-out leg1 failed for {ticker}: {e}")

    try:
        o2 = api_manager.safe_api_call(
            api.submit_order,
            symbol=ticker,
            qty=q2,
            side=side,
            type="limit",
            time_in_force="day",
            limit_price=round(limit_price, 4),
            order_class="bracket",
            take_profit={"limit_price": round(tp2, 4)},
            stop_loss={"stop_price": round(stop_price, 4)}
        )
        ok = True if o2 else ok
    except Exception as e:
        logger.debug(f"scale-out leg2 failed for {ticker}: {e}")

    if ok:
        logger.deduped_log(
            "info",
            f"🟢 {ticker} scale-out brackets placed: {q1}@{tp1:.2f} / {q2}@{tp2:.2f} (stop {stop_price:.2f})"
        )
    return ok

def passes_vwap(*args, **kwargs) -> bool:
    """Dispatch to the available implementation; prefer filter_logic variant."""
    if callable(_fl_passes_vwap):
        try:
            return bool(_fl_passes_vwap(*args, **kwargs))
        except Exception:
            logger.debug("passes_vwap(filter_logic) failed; trying TI variant")
    if callable(_ti_passes_vwap):
        try:
            return bool(_ti_passes_vwap(*args, **kwargs))
        except Exception:
            logger.debug("passes_vwap(technical_indicators) failed")
    return False

def passes_volume_spike(*args, **kwargs) -> bool:
    """Dispatch to the available implementation; prefer filter_logic variant."""
    if callable(_fl_passes_volume_spike):
        try:
            return bool(_fl_passes_volume_spike(*args, **kwargs))
        except Exception:
            logger.debug("passes_volume_spike(filter_logic) failed; trying TI variant")
    if callable(_ti_passes_volume_spike):
        try:
            return bool(_ti_passes_volume_spike(*args, **kwargs))
        except Exception:
            logger.debug("passes_volume_spike(technical_indicators) failed")
    return False
# --- end back-compat bindings ---

# ---------------------------
# Alpaca client accessor
# ---------------------------
def _client():
    """Always fetch the *current* Alpaca REST client."""
    return api_manager.get_api() or api_manager.initialize_api()

# --- Redis client (supports redis:// and rediss://) ---
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379")
_redis_client = None
try:
    _redis_client = redis.Redis.from_url(
        REDIS_URL,
        decode_responses=True,
        socket_connect_timeout=5,
        socket_timeout=5,
    )
    _redis_client.ping()
except Exception as e:
    print(f"⚠️ Redis not available in execution_manager: {e}")
    _redis_client = None

redis_client = _redis_client

def check_subscription(user_id: str) -> bool:
    """Fail-closed: if Redis is unavailable OR value isn't 'true', return False."""
    try:
        if not redis_client:
            return False
        active = redis_client.get(f"user:{user_id}:active")
        return active == "true"
    except Exception:
        return False

def check_alpaca_subscription_status():
    """Check if the current Alpaca account is reachable (and heuristically if SIP is required)."""
    try:
        client = _client()
        if not client:
            return False, "No API credentials"

        # Basic account check (safe, doesn't require SIP)
        acct = api_manager.safe_api_call(client.get_account)
        if acct is None:
            return False, "API connection error"

        # Try a quote — if SIP blocked, Alpaca may throw a permission/403 error
        q = api_manager.safe_api_call(client.get_latest_quote, "AAPL")
        if q == "SIP_SUBSCRIPTION_ERROR":
            return False, "SIP subscription required"
        # If None, could be transient; treat as reachable for now
        return True, "API access available"
    except Exception as e:
        return False, f"API connection error: {e}"

def _dt_place_bracket(ticker: str, side: str, entry: float, equity: float, df: pd.DataFrame) -> bool:
    """
    Risk-based qty using ATR; bracket with 0.6R stop, 1.2R take-profit (tweakable).
    """
    authorized, reason = _orders_authorized()
    if not authorized or not bool(getattr(config, "ENABLE_LEGACY_SWING_EXECUTION", False)):
        logger.debug(f"Legacy bracket blocked for {ticker}: {reason}")
        return False
    try:
        import ta
        client = api_manager.get_api()
        if client is None:
            return False

        # --- Sizing ---
        atr = ta.volatility.AverageTrueRange(
            high=pd.to_numeric(df["high"], errors="coerce"),
            low=pd.to_numeric(df["low"], errors="coerce"),
            close=pd.to_numeric(df["close"], errors="coerce"),
            window=14
        ).average_true_range().iloc[-1]
        if not np.isfinite(atr) or atr <= 0:
            atr = max(0.004 * entry, 0.05)  # fallback: 0.4% or 5c

        risk_pct_equity = 0.01  # 1% account risk per trade (conservative)
        risk_dollars = min(float(config.MAX_TRADE_AMOUNT), float(equity) * risk_pct_equity)

        stop_dist = max(0.6 * atr, 0.003 * entry)  # >= 0.3%
        qty = max(1, int(risk_dollars / stop_dist))
        # spread/slip guard
        slip = float(getattr(config, "ENTRY_SLIP_EPS", 0.002))
        tif  = getattr(config, "LIMIT_TIF", "day")

        if side == "buy":
            limit = entry * (1.0 + slip)
            stop  = entry - stop_dist
            take  = entry + (2.0 * stop_dist)  # 2R target
        else:
            limit = entry * (1.0 - slip)
            stop  = entry + stop_dist
            take  = entry - (2.0 * stop_dist)

        # Round to sensible ticks
        limit = float(round(limit, 2))
        stop  = float(round(stop, 2))
        take  = float(round(take, 2))

        client.submit_order(
            symbol=ticker,
            qty=qty,
            side=side,
            type="limit",
            time_in_force=tif,
            limit_price=limit,
            order_class="bracket",
            take_profit={"limit_price": take},
            stop_loss={"stop_price": stop}
        )
        logger.info(f"🧱 Bracket {side.upper()} {ticker} qty={qty} limit={limit:.2f} tp={take:.2f} sl={stop:.2f}")
        return True
    except Exception as e:
        logger.error(f"❌ Bracket submit failed for {ticker}: {e}")
        return False

# Subscription and broker gates are evaluated by the worker at runtime. Avoid
# mutating global trading state during module import, because imports also occur
# in the web app, tests and maintenance jobs.

_q_agent = None


def _legacy_q_agent():
    global _q_agent
    if _q_agent is None:
        from common.reinforcement import PyTorchQLearningAgent
        _q_agent = PyTorchQLearningAgent()
    return _q_agent

# === Decision Mapping ===
ACTION_MAP = {0: "buy", 1: "sell", 2: "hold"}

from common.utils.logger import logger

from typing import Optional, Dict, Any

def ultra_advanced_trading_logic_day(
    ticker: str,
    snapshot: Optional[pd.DataFrame] = None,
    account_bp: Optional[float] = None,
    decision: Optional[Dict[str, Any]] = None,
) -> bool:
    """Submit one risk-defined long bracket order for a validated day setup.

    V2 intentionally removes Kelly sizing, forced minimum shares and unprotected
    market-entry paths. Position size is derived from stop risk and capped by
    notional exposure. Shadow/live safety is rechecked here even though the
    worker performs the same gate.
    """
    from common.risk_sizing import calculate_position_size
    from common.utils.telemetry import mark_bot_position, write_trade_log

    ticker = str(ticker or "").upper().strip()
    execution_mode = str(getattr(config, "EXECUTION_MODE", "shadow") or "shadow").lower()
    authorized, auth_reason = _orders_authorized()
    if not authorized:
        logger.debug(f"{ticker}: day executor blocked: {auth_reason}")
        return False

    client = api_manager.get_api()
    if client is None or not ticker:
        return False

    if snapshot is None or not isinstance(snapshot, pd.DataFrame) or snapshot.empty:
        logger.debug(f"{ticker}: no snapshot supplied to executor")
        return False

    close = pd.to_numeric(snapshot.get("close", snapshot.get("c")), errors="coerce").dropna()
    if close.empty:
        return False
    price = float(close.iloc[-1])
    if not np.isfinite(price) or price <= 0:
        return False

    # Idempotency: do not create a second entry while a position or entry order exists.
    try:
        position = api_manager.safe_api_call(client.get_position, ticker)
        if position is not None and abs(float(getattr(position, "qty", 0) or 0)) > 0:
            logger.debug(f"{ticker}: position already open")
            return False
    except Exception:
        pass

    try:
        open_orders = api_manager.safe_api_call(client.list_orders, status="open", limit=500) or []
        for existing in open_orders:
            if str(getattr(existing, "symbol", "")).upper() == ticker:
                side = str(getattr(existing, "side", "")).lower()
                if side == "buy":
                    logger.debug(f"{ticker}: open entry order already exists")
                    return False
    except Exception:
        pass

    atr_period = int(getattr(config, "DAY_ATR_PERIOD", 14))
    atr = _atr_from_snapshot(snapshot, period=atr_period)
    fallback_stop_pct = float(getattr(config, "DAY_STOP_PCT", 0.006))
    atr_mult = float(getattr(config, "DAY_ATR_MULT", 1.15))

    stop_distance = max(price * fallback_stop_pct, (atr * atr_mult) if atr and np.isfinite(atr) else 0.0)
    max_stop_pct = float(getattr(config, "DAY_MAX_STOP_PCT", 0.03))
    if stop_distance <= 0 or stop_distance / price > max_stop_pct:
        logger.debug(f"{ticker}: stop distance invalid or too wide ({stop_distance / price:.2%})")
        return False

    min_rr = max(1.25, float(getattr(config, "DAY_MIN_RR", 2.0)))
    stop_price = max(0.01, price - stop_distance)
    take_price = price + (stop_distance * min_rr)

    try:
        account = api_manager.safe_api_call(client.get_account)
        equity = float(getattr(account, "equity", 0) or 0)
        buying_power = float(
            account_bp
            if account_bp is not None
            else (getattr(account, "buying_power", 0) or 0)
        )
    except Exception:
        equity = 0.0
        buying_power = float(account_bp or 0.0)

    size = calculate_position_size(
        equity=equity,
        buying_power=buying_power,
        price=price,
        stop_price=stop_price,
        risk_pct=float(getattr(config, "DAY_RISK_PCT", 0.0025)),
        max_notional_pct=float(getattr(config, "DAY_MAX_NOTIONAL_PCT", 0.10)),
        max_trade_amount=float(getattr(config, "MAX_TRADE_AMOUNT", 5_000.0)),
        max_qty=int(getattr(config, "DAY_MAX_QTY", 10_000)),
    )
    if size.qty <= 0:
        logger.debug(f"{ticker}: position sizing rejected trade: {size.reason}")
        return False

    # Price tick handling. Most US equities above $1 use penny increments.
    decimals = 2 if price >= 1 else 4
    stop_price = round(stop_price, decimals)
    take_price = round(take_price, decimals)

    try:
        governor = RiskGovernor.for_user(getattr(config, "USER_ID", "default"))
        if not governor.permit_trade(ticker):
            logger.warning(f"{ticker}: risk governor halted new entries")
            return False
    except Exception:
        # Risk-governor infrastructure errors fail closed for new entries.
        logger.warning(f"{ticker}: risk governor unavailable; entry blocked")
        return False

    client_order_id = (
        f"smk-{getattr(config, 'USER_ID', 'user')}-{ticker}-{datetime.utcnow().strftime('%Y%m%d%H%M')}"
    )[-48:]

    try:
        order = api_manager.safe_api_call(
            client.submit_order,
            symbol=ticker,
            side="buy",
            type="market",
            qty=int(size.qty),
            time_in_force="day",
            order_class="bracket",
            take_profit={"limit_price": float(take_price)},
            stop_loss={"stop_price": float(stop_price)},
            client_order_id=client_order_id,
        )
    except Exception as exc:
        logger.error(f"Submit bracket failed for {ticker}: {exc}")
        return False

    if order is None:
        logger.warning(f"{ticker}: broker returned no order object")
        return False

    try:
        if not hasattr(trading_state, "last_trade_time"):
            trading_state.last_trade_time = {}
        if not hasattr(trading_state, "position_meta"):
            trading_state.position_meta = {}
        trading_state.last_trade_time[ticker] = datetime.utcnow()
        trading_state.position_meta[ticker] = {
            "mode": "bracket",
            "entry": price,
            "base_qty": int(size.qty),
            "stop": stop_price,
            "tp": take_price,
            "risk_dollars": size.risk_dollars,
            "notional": size.notional,
            "decision": decision or {},
        }
    except Exception:
        pass

    try:
        order_id = str(getattr(order, "id", "") or getattr(order, "client_order_id", "") or "")
        write_trade_log(
            getattr(config, "USER_ID", "default"),
            symbol=ticker,
            side="buy",
            qty=float(size.qty),
            approx_price=price,
            take_profit=take_price,
            stop_loss=stop_price,
            order_id=order_id,
            meta={
                "mode": "day",
                "execution_mode": execution_mode,
                "risk": size.to_dict(),
                "decision": decision or {},
            },
        )
        mark_bot_position(
            getattr(config, "USER_ID", "default"),
            symbol=ticker,
            order_id=order_id,
            meta={
                "execution_mode": execution_mode,
                "qty": int(size.qty),
                "entry": price,
                "stop": stop_price,
                "take_profit": take_price,
            },
        )
    except Exception:
        # Redis telemetry failure must not turn a broker-accepted order into a
        # duplicate retry. The client order id remains the broker-side guard.
        pass

    logger.info(
        f"BUY {ticker} qty={size.qty} ~{price:.2f} | SL={stop_price:.2f} "
        f"TP={take_price:.2f} | risk=${size.risk_dollars:,.2f} notional=${size.notional:,.2f}"
    )
    return True

def manage_open_positions_day(snapshot_cache: Optional[dict] = None) -> None:
    """
    Intraday position manager for Day Mode:
      - Pyramiding: add to winners at +step_r * R intervals (up to max_adds)
      - Trailing stop: raise stop with ATR trail or breakeven at first add
      - Maintains a single stop for TOTAL position qty (cancels & replaces)
    Requires: ultra_advanced_trading_logic_day managed-risk path (no bracket).
    """
    from common import api_manager
    from common.config import config
    from common.trading_state import trading_state
    from datetime import datetime

    authorized, reason = _orders_authorized()
    if not authorized or not bool(getattr(config, "ENABLE_LEGACY_SWING_EXECUTION", False)):
        logger.debug(f"Legacy day position manager inactive: {reason}")
        return

    client = api_manager.get_api()
    if client is None:
        return

    # Helper: latest price
    def _last_px(sym: str) -> float:
        try:
            if snapshot_cache and sym in snapshot_cache:
                df = snapshot_cache[sym]
                c = pd.to_numeric(df.get("close", df.get("c")), errors="coerce").dropna()
                if len(c):
                    return float(c.iloc[-1])
        except Exception:
            pass
        try:
            tr = api_manager.safe_api_call(client.get_latest_trade, sym)
            return float(getattr(tr, "price", None) or getattr(tr, "p", None) or 0.0)
        except Exception:
            return 0.0

    # Helper: ATR quick calc if we have a snapshot
    def _atr_from_cache(sym: str, period: int = 14) -> float:
        try:
            if not snapshot_cache or sym not in snapshot_cache:
                return float("nan")
            df = snapshot_cache[sym]
            h = pd.to_numeric(df.get("high"), errors="coerce")
            l = pd.to_numeric(df.get("low"), errors="coerce")
            c = pd.to_numeric(df.get("close", df.get("c")), errors="coerce")
            if h.isna().all() or l.isna().all() or c.isna().all():
                return float("nan")
            tr1 = (h - l).abs()
            tr2 = (h - c.shift(1)).abs()
            tr3 = (l - c.shift(1)).abs()
            tr  = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
            atr = tr.rolling(period).mean().iloc[-1]
            return float(atr) if np.isfinite(atr) else float("nan")
        except Exception:
            return float("nan")

    # Helpers for stop maintenance
    def _open_stop_orders(sym: str):
        try:
            orders = api_manager.safe_api_call(client.get_orders, status="open", limit=200)
            out = []
            for o in (orders or []):
                try:
                    if getattr(o, "symbol", "") == sym and str(getattr(o, "side", "")).lower() == "sell":
                        typ = str(getattr(o, "type", "")).lower()
                        if "stop" in typ:  # stop or stop_limit
                            out.append(o)
                except Exception:
                    continue
            return out
        except Exception:
            return []

    def _cancel_orders(orders):
        for o in (orders or []):
            try:
                oid = getattr(o, "id", None) or getattr(o, "client_order_id", None)
                if oid:
                    api_manager.safe_api_call(client.cancel_order, oid)
            except Exception:
                continue

    def _place_stop(sym: str, qty: int, stop_price: float):
        if qty <= 0 or stop_price <= 0:
            return None
        return api_manager.safe_api_call(
            client.submit_order,
            symbol=sym,
            side="sell",
            type="stop",
            qty=qty,
            stop_price=round(stop_price, 2),
            time_in_force="day",
        )

    # Pull all open positions
    try:
        positions = api_manager.safe_api_call(client.list_positions) or []
    except Exception:
        positions = []

    if not positions:
        return

    # BP for add checks
    try:
        acct = api_manager.safe_api_call(client.get_account)
        buying_power = float(getattr(acct, "buying_power", 0) or 0)
    except Exception:
        buying_power = 0.0

    atr_period     = int(getattr(config, "DAY_ATR_PERIOD", 14))
    trail_mult_cfg = float(getattr(config, "DAY_TRAIL_ATR_MULT", 1.2))
    step_r_default = float(getattr(config, "DAY_PYRAMID_STEP_R", 0.5))
    max_adds_def   = int(getattr(config, "DAY_PYRAMID_MAX_ADDS", 2))
    add_frac_def   = float(getattr(config, "DAY_PYRAMID_ADD_FRACTION", 0.5))
    stop_pct_fb    = float(getattr(config, "DAY_STOP_PCT", 0.006))

    for pos in positions:
        try:
            sym = getattr(pos, "symbol", "")
            qty_total = int(float(getattr(pos, "qty", 0) or 0))
            if not sym or qty_total <= 0:
                continue  # long-only day path

            px = _last_px(sym)
            if px <= 0:
                continue

            # Meta
            if not hasattr(trading_state, "position_meta"):
                trading_state.position_meta = {}
            meta = trading_state.position_meta.get(sym, {}) or {}

            # Skip bracket-managed positions for pyramiding (we can't resize bracket children safely)
            if meta.get("mode") == "bracket":
                continue

            entry = float(meta.get("entry") or getattr(pos, "avg_entry_price", 0) or 0)
            if entry <= 0:
                entry = px

            # Risk per share (R) from initial stop
            stop_cur = float(meta.get("stop") or 0)
            if stop_cur <= 0:
                # derive fallback stop from pct if we lack it
                stop_cur = round(max(0.01, entry * (1.0 - stop_pct_fb)), 2)
            rps = max(0.01, entry - stop_cur)

            # ATR (from cache if possible)
            atr = meta.get("atr")
            if atr is None or not np.isfinite(atr):
                atr = _atr_from_cache(sym, period=atr_period)
            if not np.isfinite(atr) or atr <= 0:
                atr = px * stop_pct_fb  # fallback

            trail_mult = float(meta.get("trail_mult", trail_mult_cfg))
            step_r     = float(meta.get("step_r", step_r_default))
            max_adds   = int(meta.get("max_adds", max_adds_def))
            add_frac   = float(meta.get("add_frac", add_frac_def))
            added      = int(meta.get("added", 0))
            base_qty   = int(meta.get("base_qty", max(1, qty_total)))  # on resume, approximate

            # Current R multiple
            r_mult = (px - entry) / rps if rps > 0 else 0.0

            # --- Pyramiding trigger ---
            next_add_r = float(meta.get("last_add_r", 0.0)) + step_r
            did_add = False
            if added < max_adds and r_mult >= next_add_r:
                # Proposed add size
                add_qty = max(1, int(base_qty * add_frac))
                # Ensure BP
                est_cost = add_qty * px
                if buying_power >= est_cost:
                    order = api_manager.safe_api_call(
                        client.submit_order,
                        symbol=sym,
                        side="buy",
                        type="market",
                        qty=add_qty,
                        time_in_force="day",
                    )
                    if order is not None:
                        added += 1
                        meta["added"] = added
                        meta["last_add_r"] = next_add_r
                        # After first add, bump stop to breakeven
                        if added >= 1:
                            stop_cur = max(stop_cur, entry)
                        # Recompute total qty after add for stop maintenance
                        try:
                            qpos = api_manager.safe_api_call(client.get_position, sym)
                            qty_total = int(float(getattr(qpos, "qty", qty_total) or qty_total))
                        except Exception:
                            pass
                        did_add = True
                        logger.info(f"➕ {sym}: pyramiding add {add_qty} @ ~{px:.2f} (adds={added}/{max_adds})")

            # --- Trailing stop maintenance ---
            trail_stop = px - trail_mult * atr
            new_stop   = max(stop_cur, trail_stop)
            # Never below breakeven once we crossed 1R
            if r_mult >= 1.0:
                new_stop = max(new_stop, entry)

            # Keep a small buffer to avoid immediate stop-outs on tiny retraces
            buff = float(getattr(config, "DAY_STOP_BUFFER", 0.00))
            new_stop = round(max(0.01, new_stop - buff), 2)

            # Replace existing stop(s) with one consolidated stop for total qty
            # (Replace if we added or if stop moved up meaningfully)
            replace_needed = did_add or (new_stop > stop_cur + 0.01)

            if replace_needed:
                # Cancel old stops
                open_stops = _open_stop_orders(sym)
                _cancel_orders(open_stops)
                # Place new stop for total qty
                _ = _place_stop(sym, qty_total, new_stop)
                meta["stop"] = new_stop
                meta["atr"]  = float(atr)

            # Persist meta
            trading_state.position_meta[sym] = meta

        except Exception as e:
            logger.debug(f"manage_open_positions_day error on {getattr(pos, 'symbol', '?')}: {e}")
            continue

# === Ultra Advanced Trading Logic ===
def ultra_advanced_trading_logic(ticker: str) -> bool:
    """Performs signal checks, model prediction, and executes a trade if approved."""
    try:
        # Re-apply latest user settings from Redis
        config.reload_user_settings()

        if not bool(getattr(config, "ENABLE_LEGACY_SWING_EXECUTION", False)):
            logger.debug(f"{ticker}: legacy swing executor disabled")
            return False

        authorized, reason = _orders_authorized()
        if not authorized:
            logger.debug(f"{ticker}: legacy executor blocked: {reason}")
            return False

        if trading_state.trading_disabled:
            logger.deduped_log("info", f"🚫 Trading disabled: {trading_state.disabled_reason}")
            return False

        client = _client()
        if not client:
            logger.deduped_log("warning", f"🚫 No API available for {ticker}")
            return False

        # 1) Filters: use Day vs Swing filters consistently
        try:
            is_day = bool(getattr(config, "DAY_TRADE_MODE", False))
        except Exception:
            is_day = False

        filter_ok = passes_daytrade_filters(ticker) if is_day else passes_all_filters(ticker)
        if not filter_ok:
            logger.deduped_log("debug", f"❌ Filters failed for {ticker} ({'day' if is_day else 'swing'})")
            return False

        # 2) Risk governor checks (only if filters passed)
        rg = RiskGovernor.for_user(getattr(config, "USER_ID", "default"))
        if rg.is_halted():
            logger.warning("⛔ RiskGovernor: trading halted by drawdown governor")
            return False
        if not rg.permit_trade(ticker):
            logger.deduped_log("debug", f"⛔ RiskGovernor: trade not permitted for {ticker}")
            return False

        # Get features & confidence
        features = extract_features(ticker)
        confidence = ensemble_model.predict_weighted_proba(ticker)
        action_index = _legacy_q_agent().act(features)
        action = ACTION_MAP[action_index]

        logger.deduped_log("debug", f"📊 {ticker} - RL Decision: {action} | Confidence: {confidence:.2f}")

        if not passes_sector_allocation(ticker):
            return False

        if risk_manager.block_trades_if_risky():
            logger.warning(f"🚫 Trade blocked due to risk controls for {ticker}")
            return False

        if not is_meta_approved(ticker, confidence):
            return False

        if action == "buy" and can_enter_position(ticker):
            # Day mode → priority: ATR-sized bracket order (OCO)
            try:
                if bool(getattr(config, "DAY_TRADE_MODE", False)):
                    # Build or enrich a local snapshot for ATR/targets
                    snap = None
                    try:
                        snap = get_indicator_snapshot(ticker, minutes=180, fresh=False)
                    except Exception:
                        snap = None
                    if isinstance(snap, pd.DataFrame) and not snap.empty:
                        snap = build_indicator_snapshot(ticker, df=snap)
                    else:
                        snap = pd.DataFrame()

                    # Estimate entry (prefer latest price)
                    try:
                        entry = float(get_price(ticker) or 0.0)
                    except Exception:
                        entry = 0.0
                    if (not entry) and isinstance(snap, pd.DataFrame) and not snap.empty:
                        try:
                            entry = float(pd.to_numeric(snap.get("close", snap.get("c")), errors="coerce").dropna().iloc[-1])
                        except Exception:
                            entry = 0.0

                    if entry and np.isfinite(entry) and entry > 0 and isinstance(snap, pd.DataFrame):
                        # Account equity is used for contract sizing in the bracket helper
                        try:
                            acct = api_manager.safe_api_call(api_manager.api.get_account)
                            equity = float(getattr(acct, "equity", 0.0) or 0.0)
                        except Exception:
                            equity = 0.0

                        # === NEW: scale-out if enabled; else single bracket ===
                        if bool(getattr(config, "DAY_SCALE_OUT_ENABLED", True)):
                            ok = _dt_place_bracket_scaled(ticker, "buy", entry, equity, snap)
                        else:
                            ok = _dt_place_bracket(ticker, "buy", entry, equity, snap)

                        return bool(ok)
            except Exception as e:
                logger.debug(f"day-mode bracket path failed, falling back: {e}")

            # Fallback: standard buy (Kelly or fixed-cap)
            size = calculate_kelly_position_size(ticker, confidence)
            return execute_buy(ticker, features, size)

        elif action == "sell" and has_open_position(ticker):
            if should_exit_due_to_profit_decay(ticker):
                return execute_sell(ticker, features)

        elif should_add_to_position(ticker, confidence):
            logger.deduped_log("info", f"➕ Adding to {ticker} position (pyramiding)")
            size = calculate_kelly_position_size(ticker, confidence)
            return execute_buy(ticker, features, size)

        elif action == "hold" and has_open_position(ticker):
            if should_hold_position(ticker, confidence):
                logger.deduped_log("info", f"🤝 HOLD {ticker}")
                return False

        return False

    except Exception as e:
        logger.error(f"❌ Trade logic error for {ticker}: {e}")
        return False

def get_sector_for_ticker(ticker: str) -> str:
    # Placeholder: replace with live sector lookup
    sector_map = {
        "AAPL": "Technology", "MSFT": "Technology", "GOOGL": "Technology",
        "NVDA": "Technology", "META": "Technology", "AMD": "Technology",
        "TSLA": "Consumer Discretionary", "AMZN": "Consumer Discretionary",
        "JPM": "Financials", "BAC": "Financials",
        "XOM": "Energy", "CVX": "Energy",
        "JNJ": "Healthcare", "PFE": "Healthcare",
        "WMT": "Consumer Staples", "KO": "Consumer Staples",
    }
    return sector_map.get(ticker.upper(), "Other")

def _legacy_perform_eod_liquidation():
    if not bool(getattr(config, "ENABLE_LEGACY_SWING_EXECUTION", False)):
        return False
    if not getattr(config, "EOD_LIQUIDATION_ENABLED", False):
        return False
    logger.deduped_log("info", "🧯 Performing EOD liquidation")
    for pos in list(trading_state.open_positions):
        ticker = pos.get("ticker")
        if not ticker:
            continue
        try:
            execute_sell(ticker)
            logger.deduped_log("info", f"💣 EOD liquidation: {ticker}")
        except Exception as e:
            logger.error(f"❌ Failed to liquidate {ticker}: {e}")
    trading_state.eod_liquidation_triggered = True

def can_enter_position(ticker: str) -> bool:
    if len(trading_state.open_positions) >= config.MAX_POSITIONS:
        return False
    if is_on_cooldown(ticker):
        return False
    return True

def is_on_cooldown(ticker: str) -> bool:
    key = redis_key("COOLDOWN", ticker, user_id=config.USER_ID)
    timestamp = redis_cache.get(key)
    if not timestamp:
        return False
    try:
        last_time = datetime.fromisoformat(timestamp)
        return (datetime.now() - last_time).total_seconds() < config.TRADE_COOLDOWN_MINUTES * 60
    except Exception:
        return False

def has_open_position(ticker: str) -> bool:
    return any(pos.get("ticker") == ticker for pos in trading_state.open_positions)

def execute_buy(ticker: str, features=None, size: int = 1) -> bool:
    try:
        authorized, reason = _orders_authorized()
        if not authorized:
            logger.debug(f"BUY {ticker} blocked: {reason}")
            return False
        tif = str(getattr(config, "LIMIT_TIF", "day")).lower()
        if tif not in ("day", "gtc", "ioc", "fok", "opg", "cls"):
            tif = "day"

        bp, ap, lp = _get_quote_and_last(ticker)
        limit_px, skip = _compute_protective_limit("buy", bp, ap, lp)
        if skip:
            logger.deduped_log("warning", f"🚫 BUY {ticker} skipped: {skip}")
            return False

        # Submit protective LIMIT first
        order = api_manager.safe_api_call(
            lambda: api_manager.api.submit_order(
                symbol=ticker,
                qty=size,
                side="buy",
                type="limit",
                time_in_force=tif,
                limit_price=limit_px,
            )
        )

        if not order:
            logger.deduped_log("warning", f"⚠️ LIMIT buy failed for {ticker}; order blocked without market fallback")
            return False

        entry_price = get_price(ticker)
        position = {
            "ticker": ticker,
            "entry_time": datetime.now(),
            "entry_price": entry_price,
            "features": features,
            "size": size,
            "peak_price": entry_price,
        }
        sector = get_sector_for_ticker(ticker)
        position["sector"] = sector
        trading_state.sector_allocations[ticker] = sector
        trading_state.open_positions.append(position)
        trading_state.positions_by_ticker[ticker] = position

        update_cooldown(ticker)
        logger.deduped_log("info", f"🟢 BUY {ticker} @ ~${entry_price:.2f} x{size} (limit {limit_px})")
        return True
    except Exception as e:
        logger.error(f"❌ Buy execution failed for {ticker}: {e}")
        return False

def execute_sell(ticker: str, features=None) -> bool:
    try:
        authorized, reason = _orders_authorized()
        if not authorized:
            logger.debug(f"SELL {ticker} blocked: {reason}")
            return False
        tif = str(getattr(config, "LIMIT_TIF", "day")).lower()
        if tif not in ("day", "gtc", "ioc", "fok", "opg", "cls"):
            tif = "day"

        size = 1
        entry = trading_state.positions_by_ticker.get(ticker)
        if entry:
            size = int(entry.get("size", 1)) or 1

        bp, ap, lp = _get_quote_and_last(ticker)
        limit_px, skip = _compute_protective_limit("sell", bp, ap, lp)
        if skip:
            logger.deduped_log("warning", f"🚫 SELL {ticker} skipped: {skip}")
            return False

        order = api_manager.safe_api_call(
            lambda: api_manager.api.submit_order(
                symbol=ticker,
                qty=size,
                side="sell",
                type="limit",
                time_in_force=tif,
                limit_price=limit_px,
            )
        )
        if not order:
            logger.deduped_log("warning", f"⚠️ LIMIT sell failed for {ticker}; order blocked without market fallback")
            return False

        exit_price = get_price(ticker)
        pnl = None
        if entry:
            entry_price = float(entry.get("entry_price", 0.0) or 0.0)
            pnl = round((exit_price - entry_price) * size, 2)
            outcome = {
                "ticker": ticker,
                "entry_time": entry.get("entry_time"),
                "exit_time": datetime.now(),
                "entry_price": entry_price,
                "exit_price": exit_price,
                "pnl": pnl,
                "size": size,
                "hold_duration": datetime.now() - entry.get("entry_time", datetime.now()),
            }
            trading_state.trade_outcomes.append(outcome)
            trading_state.positions_by_ticker.pop(ticker, None)

        trading_state.open_positions = [p for p in trading_state.open_positions if p.get("ticker") != ticker]
        update_cooldown(ticker)

        msg = f"🔴 SELL {ticker} @ ~${exit_price:.2f} (limit {limit_px})"
        if pnl is not None:
            msg += f" | PnL: ${pnl:.2f}"
        logger.deduped_log("info", msg)
        return True
    except Exception as e:
        logger.error(f"❌ Sell execution failed for {ticker}: {e}")
        return False

def get_price(ticker: str) -> float:
    """
    Best-effort last trade price:
      1) tiny in-process cache (2s)
      2) Redis cache (60s TTL)
      3) Live from Alpaca if a client exists
      4) Conservative fallback
    """
    try:
        # small in-process cache to avoid bursty reads
        now_ts = time.time()
        key_local = f"{config.USER_ID}:{ticker}"
        if not hasattr(get_price, "_local"):
            get_price._local = {}
        local = get_price._local  # type: ignore[attr-defined]
        ent = local.get(key_local)
        if ent and (now_ts - ent["ts"] < 2.0):
            return float(ent["v"])

        # Redis cache
        cache_key = redis_key("LAST_PRICE", ticker, user_id=config.USER_ID)
        cached = redis_cache.get(cache_key)
        if cached is not None:
            try:
                price = float(cached)
                local[key_local] = {"v": price, "ts": now_ts}
                return price
            except Exception:
                pass

        # Live call (only if a client actually exists)
        client = _client()
        if client:
            trade = api_manager.safe_api_call(client.get_latest_trade, ticker)
            if trade and hasattr(trade, "price"):
                price = float(trade.price)
                try:
                    redis_cache.set(cache_key, price, ttl_seconds=60)
                except Exception:
                    pass
                local[key_local] = {"v": price, "ts": now_ts}
                return price
        else:
            logger.deduped_log("warning", "⚠️ No Alpaca client; using fallback price")

    except Exception as e:
        logger.warning(f"⚠️ get_price failed for {ticker}: {e}")

    # Conservative fallback
    return 100.0

def _get_quote_and_last(ticker: str):
    """
    Return (bid, ask, last_trade_price) best-effort using Alpaca with feed fallback.
    """
    try:
        client = api_manager.get_api() or api_manager.initialize_api()
        if not client:
            return None, None, None

        q = api_manager.safe_api_call(client.get_latest_quote, ticker)
        bp = getattr(q, "bp", None) or getattr(q, "bid_price", None)
        ap = getattr(q, "ap", None) or getattr(q, "ask_price", None)

        last_trade = api_manager.safe_api_call(client.get_latest_trade, ticker)
        lp = getattr(last_trade, "price", None)

        try:
            bp = float(bp) if bp is not None else None
            ap = float(ap) if ap is not None else None
            lp = float(lp) if lp is not None else None
        except Exception:
            pass

        return bp, ap, lp
    except Exception:
        return None, None, None


def _compute_protective_limit(side: str, bp: float | None, ap: float | None, lp: float | None):
    """
    Decide a protective limit price and whether we should skip due to spread.
    Returns (limit_price, skip_reason or None).
    """
    try:
        eps_entry = float(getattr(config, "ENTRY_SLIP_EPS", 0.002))
        eps_exit  = float(getattr(config, "EXIT_SLIP_EPS", 0.002))
        max_spread = float(getattr(config, "MAX_SPREAD_PCT", 0.005))

        if bp and ap and ap > 0:
            spread = ap - bp
            spread_pct = spread / ap
            if spread_pct > max_spread:
                return None, f"spread too wide ({spread_pct:.2%})"

        if side == "buy":
            # favor ask; protect a touch above
            base = ap or lp or bp
            if not base:
                return None, "no quote"
            limit_price = float(base) * (1.0 + eps_entry)
        else:  # sell
            base = bp or lp or ap
            if not base:
                return None, "no quote"
            limit_price = float(base) * (1.0 - eps_exit)

        return round(limit_price, 4), None
    except Exception as e:
        return None, f"limit calc error: {e}"

def _last_price_from_bar(symbol: str, feed: str = None) -> float | None:
    api = api_manager.get_api() or api_manager.initialize_api()
    if api is None: 
        return None
    try:
        bar = api_manager.safe_api_call(api.get_latest_bar, symbol, feed=(feed or getattr(config, "ALPACA_FEED", "iex")))
        if not bar:
            return None
        return float(getattr(bar, "c", getattr(bar, "close", None)) or 0) or None
    except Exception:
        return None

def update_cooldown(ticker: str):
    key = redis_key("COOLDOWN", ticker, user_id=config.USER_ID)
    redis_cache.set(key, datetime.now().isoformat(), ttl_seconds=config.TRADE_COOLDOWN_MINUTES * 60)

def is_meta_approved(ticker: str, proba: float) -> bool:
    if not meta_approval_system.is_model_approved(ticker, proba):
        logger.deduped_log("warning", f"⚠️ Trade rejected by meta model for {ticker}")
        return False
    return True

def calculate_kelly_position_size(ticker: str, confidence: float) -> int:
    try:
        price = max(0.01, float(get_price(ticker) or 100.0))
        max_dollars = float(getattr(config, "MAX_TRADE_AMOUNT", 10000))
        mode = str(getattr(config, "POSITION_SIZING_MODE", "Kelly Criterion")).lower()

        if mode == "fixed":
            base_dollars = float(getattr(config, "FIXED_TRADE_AMOUNT", 1000))
            dollars = min(base_dollars, max_dollars)
            return max(1, int(dollars // price))

        kelly_fraction = ((2.0 * float(confidence)) - 1.0) * float(getattr(config, "KELLY_MULTIPLIER", 0.5))
        kelly_fraction = max(0.01, min(kelly_fraction, float(getattr(config, "MAX_PORTFOLIO_RISK", 0.25))))

        client = _client()
        account = api_manager.safe_api_call(client.get_account) if client else None
        if account:
            equity_cash = float(getattr(account, "cash", 0.0))
            dollars = min(equity_cash * kelly_fraction, max_dollars)
            return max(1, int(dollars // price))
    except Exception as e:
        logger.error(f"❌ Kelly sizing failed for {ticker}: {e}")

    try:
        price = max(0.01, float(get_price(ticker) or 100.0))
        max_dollars = float(getattr(config, "MAX_TRADE_AMOUNT", 10000))
        return max(1, int(max_dollars // price))
    except Exception:
        return 1

def log_trade_outcome(ticker: str, result: dict):
    outcome = {"ticker": ticker, "time": datetime.now().isoformat(), **result}
    trading_state.trade_outcomes.append(outcome)
    try:
        client = _client()
        account = api_manager.safe_api_call(client.get_account) if client else None
        if account:
            trading_state.equity_curve.append({"time": datetime.now(), "equity": float(account.equity)})
    except Exception as e:
        logger.warning(f"⚠️ Equity logging failed: {e}")

def passes_sector_allocation(ticker: str) -> bool:
    sector = get_sector_for_ticker(ticker)
    sector_count = list(trading_state.sector_allocations.values()).count(sector)
    if sector_count >= getattr(config, "MAX_SECTOR_ALLOCATION", 2):
        logger.deduped_log("warning", f"⚠️ Sector cap reached for {sector}")
        return False
    return True

def should_hold_position(ticker: str, confidence: float) -> bool:
    return 0.4 < confidence < 0.7

def should_exit_due_to_profit_decay(ticker: str) -> bool:
    position = trading_state.positions_by_ticker.get(ticker)
    if not position:
        return False
    current_price = get_price(ticker)
    peak_price = position.get("peak_price", current_price)
    entry_price = position["entry_price"]
    if current_price > peak_price:
        position["peak_price"] = current_price
        return False
    drawdown = (peak_price - current_price) / max(peak_price, 1e-9)
    gain = (current_price - entry_price) / max(entry_price, 1e-9)
    profit_decay_exit = gain > 0.03 and drawdown > 0.01

    max_hold_minutes = getattr(config, "MAX_HOLD_DURATION_MINUTES", 180)
    age_minutes = (datetime.now() - position["entry_time"]).total_seconds() / 60
    age_exit = age_minutes > max_hold_minutes

    if age_exit:
        logger.deduped_log("info", f"⏳ Exiting {ticker} due to max hold duration ({int(age_minutes)} min)")
    if profit_decay_exit:
        logger.deduped_log("info", f"📉 Exiting {ticker} due to profit decay (gain={gain:.2%}, drawdown={drawdown:.2%})")
    return age_exit or profit_decay_exit

def should_add_to_position(ticker: str, confidence: float) -> bool:
    return has_open_position(ticker) and confidence >= 0.9

def update_subscription_status():
    try:
        user_ok = check_subscription(config.USER_ID)
        alpaca_ok, alpaca_msg = check_alpaca_subscription_status()
        if not user_ok:
            trading_state.trading_disabled = True
            trading_state.disabled_reason = "No active subscription"
            return False
        if not alpaca_ok:
            trading_state.trading_disabled = True
            trading_state.disabled_reason = f"Alpaca subscription: {alpaca_msg}"
            return False
        trading_state.trading_disabled = False
        trading_state.disabled_reason = None
        return True
    except Exception as e:
        logger.error(f"Error updating subscription status: {e}")
        trading_state.trading_disabled = True
        trading_state.disabled_reason = f"Subscription check error: {e}"
        return False
