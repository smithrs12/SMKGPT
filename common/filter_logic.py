# common/filter_logic.py
from typing import Optional

import os
import numpy as np
import pandas as pd
from datetime import time as _dtime

from common.config import config
from common.utils.logger import logger

# Optional imports kept for compatibility (even if unused directly here)
from common.utils.key_utils import redis_key  # noqa: F401
from common.utils.redis_cache import redis_cache  # noqa: F401

# ----------------------------
# Feature toggles / env flags
# ----------------------------
DEV_RELAX = os.getenv("DEV_RELAX_FILTERS", "0").lower() in ("1", "true", "yes", "on")

# --------------------------------------
# Safe imports from technical_indicators
# --------------------------------------

def _last_float(x):
    """Return last numeric value from scalar/Series/list; NaN on failure."""
    try:
        if isinstance(x, pd.Series):
            x = x.dropna()
            return float(x.iloc[-1]) if len(x) else float("nan")
        if isinstance(x, (list, tuple)):
            return float(pd.Series(x).dropna().iloc[-1])
        return float(x)
    except Exception:
        return float("nan")

# We resolve functions lazily + back-compat so callers never see NameError.
try:
    from common.technical_indicators import get_indicator_snapshot as _ti_get_snapshot  # type: ignore
except Exception:
    _ti_get_snapshot = None  # type: ignore

try:
    from common.technical_indicators import passes_vwap as _ti_passes_vwap  # type: ignore
except Exception:
    _ti_passes_vwap = None  # type: ignore

try:
    from common.technical_indicators import passes_volume_spike as _ti_passes_volume_spike  # type: ignore
except Exception:
    _ti_passes_volume_spike = None  # type: ignore

# Sentiment (optional)
try:
    from common.sentiment_analysis import get_sentiment  # type: ignore
except Exception:
    def get_sentiment(*args, **kwargs):
        raise RuntimeError("sentiment unavailable")


# -------------------------------------------------------------------
# Provider toggle: support both signatures (with/without user_id arg)
# -------------------------------------------------------------------
try:
    from common.utils.providers import is_sentiment_enabled as _is_sentiment_enabled  # type: ignore

    def is_sentiment_enabled_safe() -> bool:
        try:
            return bool(_is_sentiment_enabled(config.USER_ID))  # repo variant with arg
        except TypeError:
            return bool(_is_sentiment_enabled())  # repo variant without arg
        except Exception:
            return False
except Exception:
    def is_sentiment_enabled_safe() -> bool:
        return False

# -------------------------
# Rejection logging helper
# -------------------------

def _rej(ticker: str, reason: str, user_id: Optional[str] = None):
    try:
        from common.execution_manager import _write_rejection  # lazy import
        _write_rejection(user_id or config.USER_ID, ticker, reason)
    except Exception:
        pass
    logger.debug(f"filter: {ticker} rejected: {reason}")

# -----------------------------------------------------------
# Public wrappers & tiny helpers (stable signatures)
# -----------------------------------------------------------

def _last_float(x):
    """Return last numeric from scalar/Series/list; NaN on failure."""
    try:
        if isinstance(x, pd.Series):
            x = x.dropna()
            return float(x.iloc[-1]) if len(x) else float("nan")
        if isinstance(x, (list, tuple)):
            return float(pd.Series(x).dropna().iloc[-1])
        return float(x)
    except Exception:
        return float("nan")

def _get_close_from_df(df: pd.DataFrame) -> float:
    """Return last close-like value from a frame."""
    for c in ("close", "c", "last", "vw", "vwap"):
        if c in df.columns:
            v = pd.to_numeric(df[c], errors="coerce").dropna()
            if not v.empty:
                return float(v.iloc[-1])
    v = pd.to_numeric(df.select_dtypes(include="number").iloc[-1], errors="coerce").dropna()
    return float(v.iloc[-1]) if not v.empty else float("nan")

def _calc_momentum_from_df(df: pd.DataFrame, N: int = 3) -> float:
    """Simple N-bar momentum: (last - prev)/prev over N bars."""
    try:
        c = pd.to_numeric(df.get("close", df.get("c")), errors="coerce").dropna()
        if len(c) <= N:
            return 0.0
        prev = float(c.iloc[-(N+1)])
        last = float(c.iloc[-1])
        return (last - prev) / prev if prev else 0.0
    except Exception:
        return 0.0

def get_indicator_snapshot(ticker: str, user_id: Optional[str] = None, **kwargs) -> Optional[pd.DataFrame]:
    """
    Wrapper around technical_indicators.get_indicator_snapshot if present.
    Falls back to kwargs.get("data") (already-built snapshot) or None.
    """
    if _ti_get_snapshot is None:
        return kwargs.get("data")
    try:
        try:
            return _ti_get_snapshot(ticker, user_id=user_id)  # type: ignore[misc]
        except TypeError:
            return _ti_get_snapshot(ticker)  # type: ignore[misc]
    except Exception as e:
        logger.debug(f"get_indicator_snapshot failed for {ticker}: {e}")
        return kwargs.get("data")

def passes_vwap(
    ticker: str,
    user_id: Optional[str] = None,
    data: Optional[pd.DataFrame] = None,
    price: Optional[float] = None,
    band: float = 0.002,
) -> bool:
    """
    Prefer repo's TI implementation; otherwise use a simple VWAP proximity check:
      |price - vwap|/vwap <= band
    """
    if _ti_passes_vwap is not None:
        try:
            return bool(_ti_passes_vwap(ticker, user_id=user_id, data=data, price=price, band=band))  # type: ignore[misc]
        except TypeError:
            return bool(_ti_passes_vwap(ticker, data=data, price=price, band=band))  # type: ignore[misc]
        except Exception as e:
            logger.debug(f"passes_vwap(ti) failed for {ticker}: {e}")
    if data is None or data.empty:
        return False
    vwap = None
    for col in ("vwap", "vw"):
        if col in data.columns:
            vwap = pd.to_numeric(data[col], errors="coerce").dropna().iloc[-1]
            break
    if vwap is None or not np.isfinite(vwap) or vwap <= 0:
        return False
    px = float(price) if price is not None else float(pd.to_numeric(data.get("close", data.get("c")), errors="coerce").dropna().iloc[-1])
    return abs(px - vwap) / vwap <= float(band)

def passes_volume_spike(
    ticker: str,
    user_id: Optional[str] = None,
    data: Optional[pd.DataFrame] = None,
    mult: float = 1.5,
) -> bool:
    """
    Prefer repo's TI implementation; otherwise detect 5-bar volume > mult * mean of prior 20 five-bar sums.
    """
    if _ti_passes_volume_spike is not None:
        try:
            return bool(_ti_passes_volume_spike(ticker, user_id=user_id, data=data, mult=mult))  # type: ignore[misc]
        except TypeError:
            return bool(_ti_passes_volume_spike(ticker, data=data, mult=mult))  # type: ignore[misc]
        except Exception as e:
            logger.debug(f"passes_volume_spike(ti) failed for {ticker}: {e}")
    if data is None or data.empty:
        return False
    v = pd.to_numeric(data.get("volume"), errors="coerce").fillna(0.0)
    v5 = v.rolling(5).sum()
    base = v5.shift(5).rolling(20).mean()
    if base.empty or not np.isfinite(base.iloc[-1]) or base.iloc[-1] <= 0:
        return False
    return float(v5.iloc[-1]) > float(mult) * float(base.iloc[-1])

def build_indicator_snapshot(
    ticker: str,
    df: Optional[pd.DataFrame] = None,
    include_ta: bool = True,
) -> pd.DataFrame:
    """
    Lightweight snapshot builder used by the worker. If `df` is provided, enrich it
    with a few helpful columns when missing: rsi, adx, vwap, 5m dollar vol.
    """
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return pd.DataFrame()
    out = df.copy()
    # VWAP proxy/from feed
    if "vwap" not in out.columns and "vw" in out.columns:
        out["vwap"] = pd.to_numeric(out["vw"], errors="coerce")
    if "vwap" not in out.columns:
        try:
            p = pd.to_numeric(out.get("close", out.get("c")), errors="coerce")
            v = pd.to_numeric(out.get("volume"), errors="coerce")
            num = (p * v).cumsum()
            den = v.cumsum().replace(0, np.nan)
            out["vwap"] = (num / den).fillna(method="ffill")
        except Exception:
            pass
    # RSI/ADX via ta if available
    if include_ta and ("rsi" not in out.columns or "adx" not in out.columns):
        try:
            import ta  # lazy
            c = pd.to_numeric(out.get("close", out.get("c")), errors="coerce")
            h = pd.to_numeric(out.get("high"), errors="coerce")
            l = pd.to_numeric(out.get("low"), errors="coerce")
            if "rsi" not in out.columns and c is not None:
                out["rsi"] = ta.momentum.RSIIndicator(c).rsi()
            if "adx" not in out.columns and h is not None and l is not None and c is not None:
                out["adx"] = ta.trend.ADXIndicator(h, l, c).adx()
        except Exception:
            pass
    # 5m dollar volume helper
    if "dollar_vol_5m" not in out.columns:
        try:
            close = pd.to_numeric(out.get("close", out.get("c")), errors="coerce")
            vol   = pd.to_numeric(out.get("volume"), errors="coerce")
            out["dollar_vol_5m"] = (close * vol).rolling(5).sum()
        except Exception:
            pass
    return out
    
# -------------------------
# Snapshot + access helpers
# -------------------------
def _get_snapshot(ticker: str, user_id: Optional[str] = None) -> Optional[pd.DataFrame]:
    """
    Get a pandas snapshot (our project typically returns OHLCV rows).
    Returns None on failure.
    """
    if _ti_get_snapshot is None:
        return None
    try:
        # Some repos use user_id kw, some don't.
        try:
            return _ti_get_snapshot(ticker, user_id=user_id)  # type: ignore
        except TypeError:
            return _ti_get_snapshot(ticker)  # type: ignore
    except Exception as e:
        logger.debug(f"get_indicator_snapshot failed for {ticker}: {e}")
        return None

# --- Day-trade helpers --------------------------------------------------------
def _session_open_price(df: pd.DataFrame) -> float:
    """Price at today's 9:30 ET session open (fallback to first bar of today)."""
    idx = df.index
    if not pd.api.types.is_datetime64_any_dtype(idx):
        raise ValueError("Index must be datetime-like")
    if idx.tz is None:
        # assume UTC from Alpaca
        idx = idx.tz_localize("UTC")
    et = idx.tz_convert("America/New_York")
    day = et[-1].date()
    today_mask = (et.date == day)
    dft = df.loc[today_mask]
    if dft.empty:
        dft = df
    # find first bar at/after 09:30 ET
    try:
        times = et[today_mask].time
        i = int(np.argmax(np.array([t >= _dtime(9, 30) for t in times])))
        if times[i] < _dtime(9, 30):
            i = 0
        row = dft.iloc[i]
    except Exception:
        row = dft.iloc[0]
    # close-like field
    for c in ("close", "c", "last", "vw", "vwap"):
        if c in dft.columns:
            v = pd.to_numeric(dft[c], errors="coerce").iloc[row.name]
            if pd.notna(v):
                return float(v)
    v = pd.to_numeric(dft.select_dtypes(include="number").iloc[0], errors="coerce").dropna()
    return float(v.iloc[-1]) if not v.empty else float("nan")
    
def _rvol_5m(df: pd.DataFrame) -> float:
    """
    Relative volume using a 5-minute roll:
    last 5 bars sum / rolling mean of prior 20 sums (shifted to avoid peeking).
    """
    try:
        v = pd.to_numeric(df.get("volume"), errors="coerce").fillna(0)
        v5 = v.rolling(5).sum()
        base = v5.shift(5).rolling(20).mean()
        rv = float(v5.iloc[-1] / base.iloc[-1]) if base.iloc[-1] and base.iloc[-1] > 0 else 0.0
        return rv if np.isfinite(rv) else 0.0
    except Exception:
        return 0.0

def _dollar_vol_5m(df: pd.DataFrame) -> float:
    """Approximate 5-minute dollar volume = sum(5 bars volume) * last close."""
    try:
        v = pd.to_numeric(df.get("volume"), errors="coerce").fillna(0).rolling(5).sum().iloc[-1]
        px = float(_get_close_from_df(df))
        return float(v * max(px, 0.0))
    except Exception:
        return 0.0

def _gap_from_open(df: pd.DataFrame) -> float:
    """
    Intraday gap from the first bar in the snapshot.
    If your snapshot includes only today’s session, this approximates day gap.
    """
    try:
        o0 = pd.to_numeric(df.get("open"), errors="coerce").dropna().iloc[0]
        last = float(_get_close_from_df(df))
        return float((last - o0) / o0) if o0 else 0.0
    except Exception:
        return 0.0

# --- Minimal Alpaca snapshot fallback (used only if no snapshot was provided) ---
def _build_snapshot_via_alpaca(ticker: str, limit: int = 180) -> pd.DataFrame:
    """
    Try to fetch ~last 180 1-min bars from Alpaca and shape into our standard frame.
    Returns an empty DataFrame on failure.
    """
    # Try a project-level API accessor if you have one
    api = None
    try:
        from common.api_manager import get_api  # your project wrapper, if present
        api = get_api()
    except Exception:
        pass

    # Fallback: import Alpaca REST directly (uses env/config creds)
    if api is None:
        try:
            import alpaca_trade_api as ata
            # Prefer environment-based init; avoid passing unknown kwargs like timeout
            api = ata.REST()
        except Exception:
            return pd.DataFrame()

    # Pick a feed; retry with 'iex' on 403/subscription issues
    feed = getattr(config, "ALPACA_FEED", "iex") or "iex"

    def _fetch(_feed: str):
        try:
            bars = api.get_bars(ticker, "1Min", limit=limit, feed=_feed)
            # normalize to DataFrame
            if hasattr(bars, "df"):
                df = bars.df
                # sometimes df index is MultiIndex [symbol, time]
                try:
                    if isinstance(df.index, pd.MultiIndex) and ticker in df.index.levels[0]:
                        df = df.xs(ticker, level=0)
                except Exception:
                    pass
            elif isinstance(bars, pd.DataFrame):
                df = bars
            else:
                try:
                    df = pd.DataFrame(bars)
                except Exception:
                    df = pd.DataFrame()
            # unify columns
            rename = {"o": "open", "h": "high", "l": "low", "c": "close", "v": "volume", "vw": "vw", "t": "timestamp"}
            for k, v in rename.items():
                if k in df.columns and v not in df.columns:
                    df[v] = df[k]
            # index to UTC datetime
            if "timestamp" in df.columns:
                df = df.set_index(pd.to_datetime(df["timestamp"], utc=True))
            elif "t" in df.columns:
                df = df.set_index(pd.to_datetime(df["t"], utc=True))
            df = df.sort_index()
            return df
        except Exception as e:
            # 403 or subscription error -> try iex
            msg = str(e).lower()
            if "403" in msg or "subscription" in msg:
                if _feed != "iex":
                    return _fetch("iex")
            return pd.DataFrame()

    df = _fetch(feed)
    if df is None or df.empty:
        return pd.DataFrame()

    # Enrich with lightweight TA so filters have what they need
    return build_indicator_snapshot(ticker, df)

# === Dynamic day-scan helpers (bulk + rotating) ==============================
# These rotate across your full universe and compute cheap tape metrics in bulk
# so Day Mode can evaluate MANY symbols each cycle without API thrashing.

# Scanner knobs (read from config with safe defaults)
SCAN_CHUNK = int(getattr(config, "DAY_SCAN_CHUNK", 250))          # symbols per cycle chunk
SCAN_BARS  = int(getattr(config, "DAY_SCAN_BARS", 120))           # 1-min bars lookback
SCAN_TF    = getattr(config, "DAY_SCAN_TIMEFRAME", "1Min")        # timeframe
SCAN_FEED  = getattr(config, "ALPACA_FEED", "iex") or "iex"       # default feed
SCAN_TOPN  = int(getattr(config, "DAY_WATCHLIST_SIZE", 50))       # return top-N
SCAN_SLEEP_PER_SYMBOL = float(getattr(config, "DAY_SCAN_SLEEP_PER_SYMBOL", 0.0))  # loop fallback throttle

def _next_scan_chunk(universe: list[str]) -> list[str]:
    """Rotate through the full universe and return the next chunk for this cycle."""
    n = len(universe or [])
    if n == 0:
        return []
    off = int(getattr(trading_state, "scan_offset", 0) or 0) % n
    size = max(1, min(SCAN_CHUNK, n))
    tickers = universe[off:off + size]
    if len(tickers) < size:  # wrap-around
        tickers += universe[: size - len(tickers)]
    # advance pointer for next cycle
    try:
        trading_state.scan_offset = (off + size) % n
    except Exception:
        pass
    return tickers

def _try_multi_get_bars(api, symbols: list[str], timeframe: str, limit: int, feed: str) -> pd.DataFrame | None:
    """
    Fast path: many Alpaca SDK versions accept a list of symbols and return a MultiIndex DataFrame.
    Returns a DataFrame or None on failure.
    """
    try:
        bars = api.get_bars(symbols, timeframe, limit=limit, feed=feed)  # type: ignore[arg-type]
        if hasattr(bars, "df"):
            df = bars.df
        else:
            df = pd.DataFrame(bars)

        # MultiIndex (symbol, timestamp)
        if isinstance(df.index, pd.MultiIndex) and "symbol" in df.index.names:
            return df

        # Some SDKs return columns with 'symbol' + 't' timestamp
        if "symbol" in df.columns:
            if "t" in df.columns and "timestamp" not in df.columns:
                df["timestamp"] = pd.to_datetime(df["t"], utc=True, errors="coerce")
            if "timestamp" not in df.columns:
                # best-effort
                df["timestamp"] = pd.to_datetime(df.index, utc=True, errors="coerce")
            df = df.dropna(subset=["timestamp"]).sort_values(["symbol", "timestamp"])
            df = df.set_index(["symbol", "timestamp"])
            return df

        return df
    except Exception:
        return None

def _fallback_loop_get_bars(api, symbols: list[str], timeframe: str, limit: int, feed: str) -> pd.DataFrame:
    """
    Slow path: loop each symbol (with optional tiny sleep to ease rate limits).
    Normalizes to MultiIndex [symbol, timestamp].
    """
    frames = []
    for s in symbols:
        try:
            b = api.get_bars(s, timeframe, limit=limit, feed=feed)
            if hasattr(b, "df"):
                df = b.df
                # some SDKs provide a MultiIndex even for single symbol
                if isinstance(df.index, pd.MultiIndex) and s in df.index.get_level_values(0):
                    df = df.xs(s, level=0)
            elif isinstance(b, pd.DataFrame):
                df = b
            else:
                df = pd.DataFrame(b)

            # normalize timestamp + index
            if "t" in df.columns and "timestamp" not in df.columns:
                df["timestamp"] = pd.to_datetime(df["t"], utc=True, errors="coerce")
            if "timestamp" not in df.columns:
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

# --- Dual-horizon bias helpers (15m & 60m) ---

def _tf_bias_from_multi(df_multi: pd.DataFrame) -> pd.DataFrame:
    """
    Compute a simple momentum/bias per symbol from a MultiIndex bars frame.
    Returns per-symbol DataFrame with columns: ['bias'] in [-1..+1] roughly.
    Bias = tanh( pct_change(last 3 bars) * 10 ), cheap & smooth.
    """
    if df_multi is None or df_multi.empty:
        return pd.DataFrame(columns=["bias"])

    cols = df_multi.columns
    def col(*names):
        for n in names:
            if n in cols:
                return n
        return None

    c_col = col("close", "c")
    if c_col is None:
        return pd.DataFrame(columns=["bias"])

    def _sym_bias(g: pd.DataFrame) -> float:
        c = pd.to_numeric(g[c_col], errors="coerce").dropna()
        if len(c) < 4:
            return 0.0
        # 3-bar momentum in this timeframe
        mom = float(c.pct_change().tail(3).sum())
        return float(np.tanh(mom * 10.0))

    out = df_multi.groupby(level=0).apply(lambda g: pd.Series({"bias": _sym_bias(g)}))
    return out


def _dual_horizon_bias(api, symbols: list[str]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Fetch 15m and 60m bars in bulk (multi or loop fallback) and compute per-symbol biases.
    Returns (bias15_df, bias60_df) with 'bias' column each.
    """
    try:
        df15 = _multi_or_loop_bars(api, symbols, "15Min", limit=60, feed=SCAN_FEED)
    except Exception:
        df15 = pd.DataFrame()
    try:
        df60 = _multi_or_loop_bars(api, symbols, "1Hour", limit=60, feed=SCAN_FEED)
    except Exception:
        df60 = pd.DataFrame()

    b15 = _tf_bias_from_multi(df15) if isinstance(df15, pd.DataFrame) and not df15.empty else pd.DataFrame()
    b60 = _tf_bias_from_multi(df60) if isinstance(df60, pd.DataFrame) and not df60.empty else pd.DataFrame()
    return b15, b60

def _multi_or_loop_bars(api, symbols: list[str], timeframe: str, limit: int, feed: str) -> pd.DataFrame:
    """Try multi-symbol bars; fall back to symbol loop."""
    # keep only plausible ticker strings
    symbols = [s for s in symbols if isinstance(s, str) and (s.isalpha() or ":" in s or "." in s or "-" in s)]
    if not symbols:
        return pd.DataFrame()
    df = _try_multi_get_bars(api, symbols, timeframe, limit, feed)
    if isinstance(df, pd.DataFrame) and not df.empty:
        return df
    return _fallback_loop_get_bars(api, symbols, timeframe, limit, feed)

def _fast_tape_metrics(df_multi: pd.DataFrame) -> pd.DataFrame:
    """
    Compute cheap day metrics per symbol from a MultiIndex bars frame:
      - last close (px)
      - RVOL 5 (sum(last 5 vol) / mean of prior 20 five-bar sums)
      - $Vol 5m (sum(last 5 vol) * last close)
      - gap = abs((last_close - first_open)/first_open)
      - momentum = sum of last-3 pct changes (rough)
    Returns per-symbol DataFrame with columns: ['px','rvol5','dvol5','gap','mom'].
    """
    if df_multi is None or df_multi.empty:
        return pd.DataFrame(columns=["px", "rvol5", "dvol5", "gap", "mom"])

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
        return pd.DataFrame(columns=["px", "rvol5", "dvol5", "gap", "mom"])

    def _metrics(g: pd.DataFrame) -> pd.Series:
        g = g.copy()
        c = pd.to_numeric(g[c_col], errors="coerce").fillna(method="ffill")
        o = pd.to_numeric(g[o_col], errors="coerce").fillna(method="ffill")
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
            mom = float(c.pct_change().tail(3).sum())
        except Exception:
            mom = np.nan

        return pd.Series({"px": px, "rvol5": rvol5, "dvol5": dvol5, "gap": gap, "mom": mom})

    out = df_multi.groupby(level=0).apply(_metrics)
    return out

def scan_daytrade_candidates_dynamic(api, cfg, universe: list[str], limit: int = SCAN_TOPN) -> list[str]:
    """
    Rotate through a large universe in chunks, compute cheap tape metrics in bulk,
    apply day thresholds, then return the top-N symbols by score.
    """
    if not universe:
        return []

    chunk = _next_scan_chunk(universe)
    if not chunk:
        return []

    # Fetch bars with multi → loop fallback (and your safe_api_call handles feed fallback/403s)
    try:
        df = _multi_or_loop_bars(api, chunk, SCAN_TF, SCAN_BARS, getattr(cfg, "ALPACA_FEED", "iex") or "iex")
    except Exception:
        df = pd.DataFrame()
    if df is None or df.empty:
        return []

    metrics = _fast_tape_metrics(df).dropna()
    if metrics.empty:
        return []

    # thresholds from config (mirror your day filters)
    price_min   = float(getattr(cfg, "DAY_PRICE_MIN", 2.0))
    price_max   = float(getattr(cfg, "DAY_PRICE_MAX", 150.0))
    rvol_min    = float(getattr(cfg, "DAY_RVOL_MIN", 1.5))
    dvol_min    = float(getattr(cfg, "DAY_MIN_DOLLAR_VOL", 5_000_000))
    gap_min_abs = float(getattr(cfg, "DAY_GAP_MIN", 0.02))
    mom_min     = float(getattr(cfg, "PRICE_MOMENTUM_MIN", 0.0))

    if bool(getattr(cfg, "LOOSE_FILTERS", False)):
        rvol_min *= 0.8
        dvol_min = max(0, dvol_min * 0.8)
        gap_min_abs *= 0.8

    m = metrics.copy()
    m = m[(m["px"] >= price_min) & (m["px"] <= price_max)]
    m = m[(m["rvol5"] >= rvol_min) & (m["dvol5"] >= dvol_min)]
    m = m[(m["gap"].abs() >= gap_min_abs)]
    # Allow tiny epsilon below zero when mom_min == 0.0 (helps flat tapes)
    eps = 1e-4
    m = m[(m["mom"] >= (mom_min - eps))]

    if m.empty:
        return []

    # --- Dual-horizon bias (15m & 60m) ---
    use_bias = bool(getattr(cfg, "DAY_USE_BIAS", True))
    if use_bias:
        try:
            b15, b60 = _dual_horizon_bias(api, list(m.index))
        except Exception:
            b15, b60 = (pd.DataFrame(), pd.DataFrame())

        # Join biases if available (missing → 0.0)
        if isinstance(b15, pd.DataFrame) and not b15.empty:
            m = m.join(b15.rename(columns={"bias": "bias15"}), how="left")
        if isinstance(b60, pd.DataFrame) and not b60.empty:
            m = m.join(b60.rename(columns={"bias": "bias60"}), how="left")
        m["bias15"] = m.get("bias15", 0.0).fillna(0.0)
        m["bias60"] = m.get("bias60", 0.0).fillna(0.0)
    else:
        m["bias15"] = 0.0
        m["bias60"] = 0.0

    # Weights (configurable)
    w_rvol = float(getattr(cfg, "DAY_W_RVOL",   0.40))
    w_dvol = float(getattr(cfg, "DAY_W_DVOL",   0.20))
    w_gap  = float(getattr(cfg, "DAY_W_GAP",    0.15))
    w_mom  = float(getattr(cfg, "DAY_W_MOM",    0.10))
    w_b15  = float(getattr(cfg, "DAY_W_BIAS15", 0.08))
    w_b60  = float(getattr(cfg, "DAY_W_BIAS60", 0.07))

    # Score: favor liquid movers, then gap/momentum, then higher-TF bias
    m = m.assign(
        score = w_rvol * np.tanh((m["rvol5"] - rvol_min) / max(0.1, rvol_min)) +
                w_dvol * np.tanh((m["dvol5"] / max(1.0, dvol_min)) - 1.0) +
                w_gap  * np.clip(m["gap"], 0, 0.10) +
                w_mom  * np.clip(m["mom"], -0.02, 0.02) +
                w_b15  * m["bias15"] +
                w_b60  * m["bias60"]
    ).sort_values("score", ascending=False)

    out = list(m.index[:max(1, int(limit))])
    return out

# === End dynamic day-scan helpers ============================================

# --- Day-trade filter ---------------------------------------------------------
def passes_daytrade_filters(ticker: str, data: Optional[pd.DataFrame] = None) -> bool:
    """
    Day-trader lens:
      - Price within DAY_PRICE_[MIN,MAX]
      - RVOL_5m >= DAY_RVOL_MIN
      - $Vol_5m >= DAY_MIN_DOLLAR_VOL
      - abs(Gap) >= DAY_GAP_MIN
      - VWAP OR Volume Spike (unless both disabled)
      - Momentum >= PRICE_MOMENTUM_MIN (epsilon allows -0.0001 when min=0.0)
      - RSI in wide band (default 10–90)
      - ADX low bar (default >=5)
      - Does NOT reject on Bollinger extremes
    """
    # --- knobs (day defaults + UI toggles) ---
    price_min   = float(getattr(config, "DAY_PRICE_MIN", 2.0))
    price_max   = float(getattr(config, "DAY_PRICE_MAX", 150.0))
    rvol_min    = float(getattr(config, "DAY_RVOL_MIN", 1.5))
    dvol_min    = float(getattr(config, "DAY_MIN_DOLLAR_VOL", 5_000_000))
    gap_min_abs = float(getattr(config, "DAY_GAP_MIN", 0.02))       # 2%
    mom_min     = float(getattr(config, "PRICE_MOMENTUM_MIN", 0.0)) # relaxed for day
    rsi_lo      = int(getattr(config, "RSI_MIN", 10))
    rsi_hi      = int(getattr(config, "RSI_MAX", 90))
    adx_min     = float(max(5.0, getattr(config, "ADX_MIN_THRESHOLD", 5.0)))  # day trading keeps this low

    # VWAP/Spike policy — for day trading we prefer OR logic
    vwap_or_volume = bool(getattr(config, "FILTER_VWAP_OR_VOLUME", True))

    # Accept legacy env names too (your .env uses USE_VWAP_FILTER / USE_VOLUME_SPIKE_FILTER / LOOSE)
    require_vwap = bool(
        getattr(config, "REQUIRE_VWAP", None)
        if getattr(config, "REQUIRE_VWAP", None) is not None
        else getattr(config, "USE_VWAP_FILTER", False)
    )
    require_spike = bool(
        getattr(config, "REQUIRE_VOLUME_SPIKE", None)
        if getattr(config, "REQUIRE_VOLUME_SPIKE", None) is not None
        else getattr(config, "USE_VOLUME_SPIKE_FILTER", False)
    )
    loose_mode = bool(
        getattr(config, "LOOSE_FILTERS", None)
        if getattr(config, "LOOSE_FILTERS", None) is not None
        else getattr(config, "LOOSE", False)
    )

    if loose_mode:
        rvol_min *= 0.8
        dvol_min = max(0, dvol_min * 0.8)
        gap_min_abs *= 0.8

    # --- snapshot reuse / build ---
    if data is None or (isinstance(data, pd.DataFrame) and data.empty):
        # 1) prefer project snapshot if available
        snap = get_indicator_snapshot(ticker, data=data)
        # 2) if still missing, try to build from Alpaca bars
        if snap is None or (isinstance(snap, pd.DataFrame) and snap.empty):
            try:
                snap = _build_snapshot_via_alpaca(ticker)  # defined earlier in this module
            except Exception:
                snap = None
        data = snap

    if data is None or not isinstance(data, pd.DataFrame) or data.empty:
        _rej(ticker, "no snapshot")
        return False

    latest = data.iloc[-1]

    # --- price band ---
    try:
        px = float(_get_close_from_df(data))
        if not (price_min <= px <= price_max):
            _rej(ticker, f"price {px:.2f} not in [{price_min},{price_max}]")
            return False
    except Exception:
        _rej(ticker, "no last price")
        return False

    # --- activity: RVOL and $Vol (5m) ---
    def _safe_rvol(df: pd.DataFrame) -> float:
        try:
            return float(_rvol_5m(df))
        except Exception:
            try:
                v = pd.to_numeric(df["volume"], errors="coerce")
                if v.notna().sum() >= 25:
                    five = float(v.tail(5).sum())
                    avg5 = float(v.tail(20).rolling(5).sum().mean())
                    return (five / avg5) if avg5 > 0 else 0.0
            except Exception:
                pass
            return 0.0

    def _safe_dollar_vol(df: pd.DataFrame) -> float:
        try:
            return float(_dollar_vol_5m(df))
        except Exception:
            try:
                close = pd.to_numeric(df.get("close", df.get("c")), errors="coerce")
                vol   = pd.to_numeric(df["volume"], errors="coerce")
                dv = (close * vol).tail(5).sum()
                return float(dv) if pd.notna(dv) else 0.0
            except Exception:
                return 0.0

    rvol = _safe_rvol(data)
    dvol = _safe_dollar_vol(data)
    if rvol < rvol_min:
        _rej(ticker, f"rvol5m {rvol:.2f} < {rvol_min:.2f}")
        return False
    if dvol < dvol_min:
        _rej(ticker, f"dollarVol5m {int(dvol):,} < {int(dvol_min):,}")
        return False

    # --- gap from open (abs) ---
    def _safe_gap(df: pd.DataFrame) -> float:
        try:
            return abs(float(_gap_from_open(df)))
        except Exception:
            try:
                c = pd.to_numeric(df.get("close", df.get("c")), errors="coerce")
                o = pd.to_numeric(df.get("open", df.get("o")), errors="coerce")
                if c.notna().any() and o.notna().any():
                    first_o = float(o.iloc[0])
                    last_c  = float(c.iloc[-1])
                    return abs((last_c - first_o) / first_o) if first_o else 0.0
            except Exception:
                pass
            return 0.0

    gap = _safe_gap(data)
    if gap < gap_min_abs:
        _rej(ticker, f"gap {gap:.3f} < {gap_min_abs:.3f}")
        return False

    # --- VWAP / Volume Spike (respect toggles) ---
    try:
        vwap_ok = bool(passes_vwap(ticker, data=data))
    except Exception:
        vwap_ok = False
    try:
        spike_ok = bool(passes_volume_spike(ticker, data=data))
    except Exception:
        spike_ok = False

    if require_vwap or require_spike:
        if require_vwap and require_spike:
            if vwap_or_volume:
                if not (vwap_ok or spike_ok):
                    _rej(ticker, "vwap_or_volume failed")
                    return False
            else:
                if not (vwap_ok and spike_ok):
                    _rej(ticker, "vwap_and_volume failed")
                    return False
        elif require_vwap and not vwap_ok:
            _rej(ticker, "vwap failed")
            return False
        elif require_spike and not spike_ok:
            _rej(ticker, "volume spike failed")
            return False

    # --- momentum (intraday) with tiny epsilon ---
    try:
        mom = float(calculate_price_momentum(ticker, window=3, data=data))
    except Exception:
        mom = float(_calc_momentum_from_df(data, N=3))
    eps = 1e-4
    # Allow a tiny epsilon when min is 0.0 to catch liftoff
    eps = 0.0002 if mom_min <= 0.0 else 0.0
    if mom < (mom_min - eps):
        _rej(ticker, f"momentum {mom:.4f} < {mom_min:.4f} (eps={eps:.4f})")
        return False

    # --- RSI wide (only if present) ---
    rsi_val = _last_float(latest.get("rsi", None))
    if rsi_val is not None and not pd.isna(rsi_val):
        lo = min(rsi_lo, rsi_hi)
        hi = max(rsi_lo, rsi_hi)
        if not (lo <= float(rsi_val) <= hi):
            _rej(ticker, f"RSI {float(rsi_val):.2f} out of [{lo},{hi}]")
            return False

    # --- ADX low bar (only if present) ---
    adx_val = _last_float(latest.get("adx", None))
    if adx_val is not None and not pd.isna(adx_val):
        if float(adx_val) < adx_min:
            _rej(ticker, f"ADX {float(adx_val):.2f} < {adx_min:.2f}")
            return False

    logger.debug(
        f"✅ day OK {ticker} | px≈{px:.2f} rvol5m={rvol:.2f} $vol5m={int(dvol):,} "
        f"gap={gap:.3f} vwap={vwap_ok} spike={spike_ok} mom={mom:.4f} "
        f"rsi={('NA' if rsi_val is None or pd.isna(rsi_val) else f'{float(rsi_val):.2f}')} "
        f"adx={('NA' if adx_val is None or pd.isna(adx_val) else f'{float(adx_val):.2f}')}"
    )
    return True

def _close_series(df: pd.DataFrame) -> pd.Series:
    """
    Robust accessor for a 'close-like' column.
    """
    for col in ("close", "c", "Close", "last", "trade_price", "vw", "vwap"):
        if col in df.columns:
            s = pd.to_numeric(df[col], errors="coerce")
            if s.notna().any():
                return s
    # last resort: any numeric column
    for col in reversed(df.columns.tolist()):
        s = pd.to_numeric(df[col], errors="coerce")
        if s.notna().any():
            return s
    raise ValueError("No usable close-like column in snapshot.")


def _get_close_from_df(df: pd.DataFrame) -> float:
    for c in ("close", "c", "last", "trade_price", "vw", "vwap"):
        if c in df.columns:
            v = pd.to_numeric(df[c], errors="coerce")
            if v.notna().any():
                return float(v.iloc[-1])
    # absolute fallback
    num = df.select_dtypes(include="number")
    if num.empty:
        raise ValueError("No numeric columns in snapshot.")
    return float(num.iloc[-1].iloc[-1])


def _calc_momentum_from_df(df: pd.DataFrame, N: int = 5) -> float:
    try:
        s = None
        for c in ("close", "c", "last", "vw", "vwap"):
            if c in df.columns:
                s = pd.to_numeric(df[c], errors="coerce")
                break
        if s is None:
            s = pd.to_numeric(df.select_dtypes(include="number").iloc[:, -1], errors="coerce")
        s = s.dropna()
        if len(s) <= N:
            return 0.0
        return float((s.iloc[-1] / s.iloc[-1 - N]) - 1.0)
    except Exception:
        return 0.0


def calculate_price_momentum(ticker: str, window: int = 5, data: Optional[pd.DataFrame] = None) -> float:
    """
    Momentum ≈ % change over the last `window` bars using a robust close accessor.
    Returns 0.0 on failure.
    """
    try:
        df = data if data is not None else _get_snapshot(ticker, user_id=config.USER_ID)
        if df is None or df.empty or len(df) < window + 1:
            return 0.0
        c = _close_series(df).astype(float)
        curr = float(c.iloc[-1])
        past = float(c.iloc[-window])
        if past == 0 or np.isnan(curr) or np.isnan(past):
            return 0.0
        return (curr - past) / past
    except Exception as e:
        logger.debug(f"Failed to calculate momentum for {ticker}: {e}")
        return 0.0


# --------------------------------------------------------
# Back-compatible wrappers for VWAP / Volume Spike checks
# --------------------------------------------------------
def passes_vwap(
    ticker: str,
    user_id: Optional[str] = None,
    data: Optional[pd.DataFrame] = None,
    price: Optional[float] = None,
    band: float = 0.002,
) -> bool:
    """
    Back-compat wrapper:
    - If TI exposes passes_vwap, call it with best-effort signature.
    - Otherwise compute from snapshot: price >= vwap*(1 - band).
    Accepts `data=` kwarg so legacy calls don't explode.
    """
    if _ti_passes_vwap:
        try:
            # Preferred richest signature:
            return bool(_ti_passes_vwap(ticker, price=price, user_id=user_id, band=band))  # type: ignore
        except TypeError:
            # Legacy signature fallbacks
            try:
                return bool(_ti_passes_vwap(ticker, price=price))  # type: ignore
            except TypeError:
                return bool(_ti_passes_vwap(ticker))  # type: ignore
        except Exception as e:
            logger.debug(f"TI passes_vwap crashed for {ticker}: {e}")

    # Local compute
    df = data if data is not None else _get_snapshot(ticker, user_id=user_id or config.USER_ID)
    if df is None or df.empty:
        return False
    # price
    px = price
    if px is None:
        try:
            px = _get_close_from_df(df)
        except Exception:
            px = None
    # vwap
    vwap_val = None
    for k in ("vwap", "vw"):
        if k in df.columns:
            sv = pd.to_numeric(df[k], errors="coerce")
            if sv.notna().any():
                vwap_val = float(sv.iloc[-1])
                break
    if vwap_val is None or px is None:
        return False
    return float(px) >= (vwap_val * (1.0 - band))


def passes_volume_spike(
    ticker: str,
    user_id: Optional[str] = None,
    data: Optional[pd.DataFrame] = None,
    mult: float = 1.2,
) -> bool:
    """
    Back-compat wrapper:
    - If TI exposes passes_volume_spike, call it with best-effort signature.
    - Otherwise compute vol >= avg20 * mult.
    Accepts `data=` kwarg so legacy calls don't explode.
    """
    if _ti_passes_volume_spike:
        try:
            return bool(_ti_passes_volume_spike(ticker, mult=mult, user_id=user_id))  # type: ignore
        except TypeError:
            try:
                return bool(_ti_passes_volume_spike(ticker, mult=mult))  # type: ignore
            except TypeError:
                return bool(_ti_passes_volume_spike(ticker))  # type: ignore
        except Exception as e:
            logger.debug(f"TI passes_volume_spike crashed for {ticker}: {e}")

    df = data if data is not None else _get_snapshot(ticker, user_id=user_id or config.USER_ID)
    if df is None or df.empty:
        return False

    # current volume (last bar)
    vol = None
    for k in ("volume", "vol", "Volume", "v"):
        if k in df.columns:
            sv = pd.to_numeric(df[k], errors="coerce")
            if sv.notna().any():
                vol = float(sv.iloc[-1])
                break

    # average volume (20)
    avg = None
    for k in ("avg_volume_20", "avg_volume", "avg_vol_20"):
        if k in df.columns:
            sa = pd.to_numeric(df[k], errors="coerce")
            if sa.notna().any():
                avg = float(sa.iloc[-1])
                break
    if avg is None:
        try:
            s = pd.to_numeric(df.get("volume"), errors="coerce")
            if s is not None and s.notna().sum() >= 5:
                avg = float(s.tail(20).mean())
        except Exception:
            avg = None

    if vol is None or avg in (None, 0.0):
        return False
    return vol >= (avg * mult)


# -------------------------
# Main gate
# -------------------------
def passes_all_filters(
    ticker: str,
    data: Optional[pd.DataFrame] = None,
    regime: str = "neutral",
) -> bool:
    """
    Combines sentiment, VWAP, volume, momentum, RSI, ADX, Bollinger, and (optionally) regime checks.
    - Reuses a single snapshot (no extra API hits).
    - Missing signals are skipped unless required.
    - Thresholds come from config with safe defaults.
    - DEV_RELAX softens thresholds for pipeline validation.
    """
    logger.debug(f"🔍 Filtering {ticker} for USER={config.USER_ID}")

    # ---- knobs (with sensible defaults) ----
    require_vwap   = bool(getattr(config, "REQUIRE_VWAP", True))
    require_spike  = bool(getattr(config, "REQUIRE_VOLUME_SPIKE", True))
    enforce_regime = bool(getattr(config, "ENFORCE_REGIME_FILTER", False))
    loose_mode     = bool(getattr(config, "LOOSE_FILTERS", False))
    vwap_or_volume = bool(getattr(config, "FILTER_VWAP_OR_VOLUME", False))

    min_price      = float(getattr(config, "MIN_PRICE", 1.0))
    max_price      = float(getattr(config, "MAX_PRICE", 1000.0))
    min_avg_vol    = float(getattr(config, "MIN_AVG_VOLUME", 100_000.0))
    mom_min        = float(getattr(config, "PRICE_MOMENTUM_MIN", 0.01))
    rsi_min        = int(getattr(config, "RSI_MIN", 30))
    rsi_max        = int(getattr(config, "RSI_MAX", 70))
    adx_min        = float(getattr(config, "ADX_MIN_THRESHOLD", 25.0))
    sent_min       = float(getattr(config, "SENTIMENT_THRESHOLD", 0.10))

    # ---- DEV_RELAX override ----
    if DEV_RELAX:
        require_vwap   = False
        require_spike  = False
        vwap_or_volume = True          # pass if either VWAP or Spike holds
        enforce_regime = False
        min_avg_vol    = 0.0
        mom_min        = 0.0
        rsi_min, rsi_max = 0, 100
        adx_min        = 0.0
        logger.debug("🔧 DEV_RELAX active: using tolerant thresholds")

    # ---- reuse a single snapshot across all checks ----
    if data is None:
        # Use your existing indicator fetch; if you have a custom _get_snapshot, swap here.
        data = get_indicator_snapshot(ticker)
        if data is None or data.empty:
            _rej(ticker, "no data snapshot")
            return False

    latest = data.iloc[-1]

    # ---- Price/Volume sanity ----
    try:
        last_price = _get_close_from_df(data)
        if not (min_price <= last_price <= max_price):
            _rej(ticker, f"price {last_price:.2f} not in [{min_price},{max_price}]")
            return False
    except Exception:
        if not loose_mode:
            _rej(ticker, "could not read last price")
            return False

    if "volume" in data.columns and min_avg_vol > 0:
        try:
            avg20 = pd.to_numeric(data["volume"], errors="coerce").tail(20).mean()
            if pd.notna(avg20) and avg20 < min_avg_vol:
                _rej(ticker, f"avg vol {avg20:.0f} < {min_avg_vol:.0f}")
                return False
        except Exception:
            if not loose_mode:
                _rej(ticker, "volume check failed")
                return False

    # ---- Sentiment (optional) ----
    use_sentiment = is_sentiment_enabled_safe()
    if use_sentiment and sent_min > 0:
        try:
            sentiment_score = get_sentiment(ticker)
        except Exception as e:
            logger.debug(f"ℹ️ Sentiment fetch failed for {ticker}: {e}")
            sentiment_score = None
        if sentiment_score is None:
            if not loose_mode:
                _rej(ticker, "no sentiment")
                return False
        elif float(sentiment_score) < sent_min:
            _rej(ticker, f"sent {float(sentiment_score):.3f} < {sent_min:.3f}")
            return False
    else:
        logger.debug("ℹ️ Sentiment disabled — skipping sentiment filter")

    # ---- VWAP / Volume Spike ----
    try:
        vwap_ok = passes_vwap(ticker, data=data)
    except Exception:
        vwap_ok = False
    try:
        spike_ok = passes_volume_spike(ticker, data=data)
    except Exception:
        spike_ok = False

    if vwap_or_volume:
        if (require_vwap or require_spike) and not (vwap_ok or spike_ok):
            _rej(ticker, "vwap_or_volume failed")
            return False
    else:
        if require_vwap and not vwap_ok:
            _rej(ticker, "vwap failed")
            return False
        if require_spike and not spike_ok:
            _rej(ticker, "volume spike failed")
            return False

    # ---- Momentum ----
    try:
        price_momentum = calculate_price_momentum(ticker, data=data)
    except Exception:
        price_momentum = _calc_momentum_from_df(data, N=5)

    thr = mom_min * (0.5 if loose_mode else 1.0)
    if abs(price_momentum) < thr:
        _rej(ticker, f"momentum {price_momentum:.4f} < {thr}")
        return False

    # ---- RSI ----
    rsi_val = latest.get("rsi", None)
    if rsi_val is None or pd.isna(rsi_val):
        try:
            import ta  # lazy
            s = None
            for c in ("close", "c", "last", "vw", "vwap"):
                if c in data.columns:
                    s = pd.to_numeric(data[c], errors="coerce")
                    break
            if s is not None and s.notna().sum() >= 15:
                rsi_val = ta.momentum.RSIIndicator(s).rsi().iloc[-1]
        except Exception:
            rsi_val = None
    if rsi_val is None or pd.isna(rsi_val):
        if not loose_mode:
            _rej(ticker, "RSI missing")
            return False
    else:
        lo = min(rsi_min, rsi_max) - (10 if loose_mode else 0)
        hi = max(rsi_min, rsi_max) + (10 if loose_mode else 0)
        if not (lo <= float(rsi_val) <= hi):
            _rej(ticker, f"RSI {float(rsi_val):.2f} not in [{lo},{hi}]")
            return False

    # ---- ADX ----
    adx_val = latest.get("adx", None)
    if adx_val is None or pd.isna(adx_val):
        try:
            import ta  # lazy
            h = pd.to_numeric(data.get("high"), errors="coerce")
            l = pd.to_numeric(data.get("low"), errors="coerce")
            c = pd.to_numeric(data.get("close", data.get("c")), errors="coerce")
            if h is not None and l is not None and c is not None:
                adx_val = ta.trend.ADXIndicator(h, l, c).adx().iloc[-1]
        except Exception:
            adx_val = None
    if adx_val is not None and not pd.isna(adx_val):
        if float(adx_val) < (adx_min * (0.8 if loose_mode else 1.0)):
            _rej(ticker, f"ADX {float(adx_val):.2f} < {adx_min}")
            return False

    # ---- Bollinger band position ----
    bb_pos = latest.get("bb_position", None)
    if bb_pos is None or pd.isna(bb_pos):
        try:
            close_s = None
            for c in ("close", "c", "last", "vw", "vwap"):
                if c in data.columns:
                    close_s = pd.to_numeric(data[c], errors="coerce")
                    break
            if close_s is not None and close_s.dropna().shape[0] >= 20:
                m = close_s.rolling(20).mean()
                s = close_s.rolling(20).std()
                up = m + 2 * s
                dn = m - 2 * s
                last = float(close_s.iloc[-1])
                rng = max(float(up.iloc[-1] - dn.iloc[-1]), 1e-9)
                bb_pos = float(np.clip((last - float(dn.iloc[-1])) / rng, 0.0, 1.0))
        except Exception:
            bb_pos = None
    if bb_pos is not None and not pd.isna(bb_pos):
        if bb_pos > 0.98 or bb_pos < 0.02:
            _rej(ticker, f"bb_pos {bb_pos:.3f} out of range")
            return False

    # ---- Regime gating ----
    if enforce_regime and str(regime).lower() == "bearish":
        if not loose_mode or abs(price_momentum) < (mom_min * 2.0):
            _rej(ticker, f"regime {regime}")
            return False

    return True

# Explicit exports so other modules can import these safely.
__all__ = [
    "passes_daytrade_filters",
    "passes_all_filters",
    "passes_vwap",
    "passes_volume_spike",
    "calculate_price_momentum",
    "get_indicator_snapshot",
    "build_indicator_snapshot",
    "scan_daytrade_candidates_dynamic",
]
