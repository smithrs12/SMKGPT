# common/technical_indicators.py

from datetime import datetime, timedelta
import numpy as np
import pandas as pd
import ta

from common import api_manager
from common.utils.redis_cache import redis_cache
from common.utils.key_utils import redis_key
from common.utils.logger import logger
from common.config import config  # for USER_ID namespace


# --- Volatility config (EWMA on 1m returns) ---
VOL_EWMA_LAMBDA = float(getattr(config, "VOL_EWMA_LAMBDA", 0.94))  # decay
BARS_PER_DAY = 390  # 6.5h * 60
BARS_PER_YEAR = 252 * BARS_PER_DAY
MIN_BARS_REQUIRED = 20

# ---- API bindings (safe + Streamlit-aware) ----
try:
    import streamlit as st
except Exception:
    st = None

# alias to avoid NameError in lambdas
safe_api_call = api_manager.safe_api_call

def _client():
    """
    Always return the freshest Alpaca REST client.
    - Prefer the Streamlit session client (web)
    - Otherwise use the module-level api_manager client
    """
    if st is not None:
        c = st.session_state.get("alpaca_api")
        if c is not None:
            return c
    return api_manager.get_api() or api_manager.initialize_api()

def _get_close_series(df: pd.DataFrame) -> pd.Series:
    """
    Robust accessor for 'close-like' prices across SIP/IEX schemas.
    Prefers: 'close' (SIP), then 'c' (IEX), then common fallbacks.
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
    raise ValueError("No usable close-like column found.")


def _compute_sigma_inst_annual(close: pd.Series) -> pd.Series:
    """
    EWMA variance of 1m returns → annualized σ. Returns a series aligned to `close`.
    """
    r = close.pct_change().fillna(0.0).astype(float).values
    if len(r) == 0:
        return pd.Series(index=close.index, dtype=float)

    lam = VOL_EWMA_LAMBDA
    var = 0.0
    out = np.zeros_like(r)
    for i, ret in enumerate(r):
        var = lam * var + (1 - lam) * (ret * ret)
        out[i] = var
    sigma = np.sqrt(out) * np.sqrt(BARS_PER_YEAR)
    return pd.Series(sigma, index=close.index, dtype=float)

def get_indicator_snapshot(ticker: str, minutes: int = 120, fresh: bool = False) -> pd.DataFrame:
    """
    Fetch up to `minutes` 1-minute bars and compute indicators.
    - Uses ALPACA_FEED (defaults to 'iex') to avoid SIP permission errors.
    - Avoids start/end to keep the server-side query simple (reduced 429/timeouts).
    - Results cached in Redis for performance.
    - Set fresh=True to bypass cache (useful for day trading).
    """
    cache_key = redis_key("INDICATOR_SNAPSHOT", ticker, user_id=config.USER_ID)

    # Allow bypassing cache for very fresh data in day-trade mode
    if not fresh:
        cached = redis_cache.get(cache_key)
        if cached:
            try:
                df_cached = pd.DataFrame(cached)
                if not df_cached.empty:
                    if "timestamp" in df_cached.columns:
                        timestamps = pd.to_datetime(df_cached.pop("timestamp"), utc=True, errors="coerce")
                        df_cached.index = pd.DatetimeIndex(timestamps, name="timestamp")
                        df_cached = df_cached.loc[~df_cached.index.isna()].sort_index()
                    if isinstance(df_cached.index, pd.DatetimeIndex) and not df_cached.empty:
                        return df_cached
            except Exception:
                logger.debug(f"Snapshot cache parse failed for {ticker}; refetching.")

    # Ensure we have an Alpaca client (prefer Streamlit session client in UI)
    try:
        client = _client()  # UI may supply this
    except NameError:
        client = None
    if client is None:
        client = api_manager.get_api() or api_manager.initialize_api()
    if client is None:
        logger.warning("⚠️ Alpaca client not ready (get_indicator_snapshot).")
        return pd.DataFrame()

    try:
        feed = getattr(config, "ALPACA_FEED", "iex")

        # Call via the shared safe wrapper
        bars = api_manager.safe_api_call(
            client.get_bars,
            ticker,
            "1Min",
            limit=max(50, int(minutes)),  # at least 50 rows
            feed=feed,
            adjustment="raw",
        )

        # Handle wrapper sentinels / failures
        if not bars or bars == "SIP_SUBSCRIPTION_ERROR":
            return pd.DataFrame()

        # --- Normalize to a DataFrame robustly across SDK variants ---
        df = getattr(bars, "df", None)  # many Alpaca SDKs expose .df
        if df is None:
            if isinstance(bars, pd.DataFrame):
                df = bars
            else:
                # iterable of bar objects -> build rows
                try:
                    seq = list(bars)
                except Exception:
                    seq = bars if isinstance(bars, (list, tuple)) else []
                if not seq or len(seq) < 1:
                    return pd.DataFrame()
                df = pd.DataFrame([{
                    "timestamp": getattr(b, "t", None) or getattr(b, "timestamp", None),
                    "open":      getattr(b, "o", None) or getattr(b, "open", None),
                    "high":      getattr(b, "h", None) or getattr(b, "high", None),
                    "low":       getattr(b, "l", None) or getattr(b, "low", None),
                    "close":     getattr(b, "c", None) or getattr(b, "close", None),
                    "volume":    getattr(b, "v", None) or getattr(b, "volume", None),
                    "vw":        getattr(b, "vw", None) or getattr(b, "vwap", None),
                } for b in seq if b is not None])

        if df is None or df.empty:
            return pd.DataFrame()

        # Standardize shape
        if isinstance(df.index, pd.MultiIndex):
            df = df.reset_index()
        if "timestamp" in df.columns:
            df = df.set_index("timestamp", drop=True)
        try:
            df.index = pd.to_datetime(df.index, utc=True, errors="coerce")
            df = df.loc[~df.index.isna()].sort_index()
        except Exception:
            df = df.sort_index()

        # === Technical Indicators (all optional) ===
        # Intraday VWAP must reset at each New York trading date. The previous
        # implementation used ta's rolling-window VWAP, which is not session VWAP
        # and could make setup decisions disagree with broker/chart VWAP.
        try:
            high = pd.to_numeric(df["high"], errors="coerce")
            low = pd.to_numeric(df["low"], errors="coerce")
            close = pd.to_numeric(df["close"], errors="coerce")
            volume = pd.to_numeric(df["volume"], errors="coerce").fillna(0.0)
            typical = (high + low + close) / 3.0
            if isinstance(df.index, pd.DatetimeIndex):
                idx_utc = df.index.tz_localize("UTC") if df.index.tz is None else df.index.tz_convert("UTC")
                idx_et = idx_utc.tz_convert("America/New_York")
                date_keys = idx_et.strftime("%Y-%m-%d")
                minute_of_day = idx_et.hour * 60 + idx_et.minute
                regular = (minute_of_day >= 9 * 60 + 30) & (minute_of_day <= 16 * 60)
                # Regular-hours VWAP starts at 09:30 ET and is isolated from
                # pre/post-market prints. Extended bars are kept in separate groups.
                group_values = np.where(
                    regular,
                    date_keys + "-regular",
                    date_keys + "-extended-" + idx_et.strftime("%H"),
                )
                session_keys = pd.Series(group_values, index=df.index)
            else:
                session_keys = pd.Series("session", index=df.index)
            cumulative_pv = (typical * volume).groupby(session_keys).cumsum()
            cumulative_volume = volume.groupby(session_keys).cumsum().replace(0, np.nan)
            df["vwap"] = cumulative_pv / cumulative_volume
        except Exception as e:
            logger.debug(f"Session VWAP calc failed for {ticker}: {e}")
            df["vwap"] = np.nan

        try:
            df["rsi"] = ta.momentum.RSIIndicator(df["close"], window=14).rsi()
        except Exception as e:
            logger.debug(f"(Optional) RSI calc failed for {ticker}: {e}")
            df["rsi"] = np.nan

        try:
            df["macd"] = ta.trend.MACD(df["close"]).macd_diff()
        except Exception as e:
            logger.debug(f"(Optional) MACD calc failed for {ticker}: {e}")
            df["macd"] = np.nan

        try:
            df["roc"] = ta.momentum.ROCIndicator(df["close"]).roc()
        except Exception as e:
            logger.debug(f"(Optional) ROC calc failed for {ticker}: {e}")
            df["roc"] = np.nan

        try:
            df["volatility"] = df["close"].pct_change().rolling(window=10).std()
        except Exception as e:
            logger.debug(f"(Optional) Volatility calc failed for {ticker}: {e}")
            df["volatility"] = np.nan

        try:
            df["adx"] = ta.trend.ADXIndicator(df["high"], df["low"], df["close"]).adx()
        except Exception as e:
            logger.debug(f"(Optional) ADX calc failed for {ticker}: {e}")
            df["adx"] = np.nan

        # === Instantaneous annualized sigma (EWMA on returns) ===
        try:
            if "close" in df.columns:
                c_series = pd.to_numeric(df["close"], errors="coerce")
            else:
                c_series = _get_close_series(df)
        except Exception:
            c_series = None
        if c_series is not None and c_series.notna().any():
            try:
                sigma = _compute_sigma_inst_annual(c_series)
                df["sigma_inst_annual"] = sigma.reindex(df.index)
            except Exception:
                df["sigma_inst_annual"] = np.nan
        else:
            df["sigma_inst_annual"] = np.nan

        # === Bollinger band position (0..1) ===
        try:
            bb = ta.volatility.BollingerBands(close=df["close"], window=20, window_dev=2.0)
            l = bb.bollinger_lband()
            h = bb.bollinger_hband()
            band = (h - l).replace(0, np.nan)  # guard divide-by-zero
            df["bb_position"] = ((df["close"] - l) / band)
            df["bb_position"] = df["bb_position"].replace([np.inf, -np.inf], np.nan).fillna(0.5).clip(0, 1)
        except Exception as e:
            logger.debug(f"(Optional) Bollinger calc failed: {e}")
            df["bb_position"] = 0.5

        # Never backfill rolling indicators: bfill injects future observations into
        # earlier rows and contaminates chronological model validation. Keep natural
        # warm-up NaNs and let each consumer enforce its own minimum-bar requirement.
        df = df.sort_index().replace([np.inf, -np.inf], np.nan)
        df = df.dropna(subset=["close", "volume"])

        if not df.empty:
            # Preserve timestamps in Redis so freshness and session boundaries remain
            # enforceable after a cache hit. Keep enough bars for live setup context
            # without storing an entire multi-session training frame.
            ttl = 20 if getattr(config, "DAY_TRADE_MODE", False) else 120
            cache_rows = max(120, min(int(minutes or 120), 500))
            cached_frame = df.tail(cache_rows).copy()
            cached_frame.index.name = "timestamp"
            cached_frame = cached_frame.reset_index()
            cached_frame["timestamp"] = pd.to_datetime(
                cached_frame["timestamp"], utc=True, errors="coerce"
            ).astype(str)
            redis_cache.set(cache_key, cached_frame.to_dict(orient="records"), ttl_seconds=ttl)

        return df

    except Exception as e:
        logger.warning(f"⚠️ Alpaca snapshot failed for {ticker}: {e}")
        return pd.DataFrame()

def extract_features(ticker: str) -> list:
    """
    Return normalized features for the RL model input.
    Keeps vector length stable. Uses robust close detection and adds EWMA σ.
    """
    df = get_indicator_snapshot(ticker)
    if df.empty or len(df) < 2:
        return [0.0] * 10

    latest = df.iloc[-1]
    prev_close = df["close"].iloc[-2] if "close" in df.columns else np.nan

    # Prefer robust close in case df is built from mixed columns
    try:
        c_series = _get_close_series(df)
        close_val = float(c_series.iloc[-1])
        prev_close = float(c_series.iloc[-2])
    except Exception:
        close_val = float(latest.get("close", np.nan))

    # Note: scale(x, min,max) now maps min..max -> [-1, +1] (fix for RSI normalization)
    features = [
        scale(close_val),                                # absolute price (clipped [-1,1]; placeholder)
        scale(latest.get("rsi"), 0, 100),               # RSI normalized to [-1,1]
        scale(latest.get("macd")),                      # MACD diff (clipped)
        scale(latest.get("vwap")),                      # VWAP (clipped)
        scale(latest.get("roc")),                       # ROC (clipped)
        scale(latest.get("sigma_inst_annual"), 0, 1),   # annualized σ, assume 0..1 range
        scale(df["volume"].iloc[-1]),                   # raw volume (clipped)
        scale(float(latest.get("high", 0)) - float(latest.get("low", 0))),  # intrabar range
        scale(close_val - (prev_close if not np.isnan(prev_close) else close_val)),
        scale(df["close"].pct_change().mean() if "close" in df.columns else 0.0),
    ]
    return features

# --- Back-compat filter helpers: tolerate various call signatures ---
# Keep these lightweight so callers across the codebase never NameError.
def passes_vwap(ticker: str,
                user_id: str | None = None,
                price: float | None = None,
                band: float = 0.002,
                data=None) -> bool:
    """
    Pass if last price >= VWAP*(1 - band).
    Accepts optional `data` (pd.DataFrame-like), else pulls via get_indicator_snapshot.
    """
    try:
        import pandas as pd  # lazy import to avoid hard dependency at module import time
    except Exception:
        pd = None

    try:
        df = data if data is not None else get_indicator_snapshot(ticker, user_id=user_id)  # noqa: F821
    except TypeError:
        df = data if data is not None else get_indicator_snapshot(ticker)                   # noqa: F821
    except Exception:
        return False

    if df is None:
        return False

    # normalize to DataFrame if possible
    if pd is not None and not isinstance(df, pd.DataFrame):
        try:
            df = pd.DataFrame(df)
        except Exception:
            pass

    # try to read price
    px = price
    if px is None:
        try:
            for col in ("close", "c", "last", "trade_price", "vw", "vwap"):
                if getattr(df, "get", lambda *_: None)(col) is not None:
                    series = pd.to_numeric(df[col], errors="coerce") if pd else df[col]
                    px = float(series.iloc[-1])
                    break
        except Exception:
            px = None

    # read vwap
    vwap_val = None
    try:
        for col in ("vwap", "vw"):
            if getattr(df, "get", lambda *_: None)(col) is not None:
                series = pd.to_numeric(df[col], errors="coerce") if pd else df[col]
                vwap_val = float(series.iloc[-1])
                break
    except Exception:
        vwap_val = None

    if px is None or vwap_val is None:
        return False
    return float(px) >= (vwap_val * (1.0 - band))

def passes_volume_spike(ticker: str,
                        user_id: str | None = None,
                        mult: float = 1.2,
                        data=None) -> bool:
    """
    Pass if current vol >= avg20 * mult.
    Accepts optional `data`; else pulls snapshot.
    """
    try:
        import pandas as pd
    except Exception:
        pd = None

    try:
        df = data if data is not None else get_indicator_snapshot(ticker, user_id=user_id)  # noqa: F821
    except TypeError:
        df = data if data is not None else get_indicator_snapshot(ticker)                   # noqa: F821
    except Exception:
        return False

    if df is None:
        return False

    # normalize to DataFrame
    if pd is not None and not isinstance(df, pd.DataFrame):
        try:
            df = pd.DataFrame(df)
        except Exception:
            pass

    # current volume
    vol = None
    try:
        for k in ("volume", "vol", "Volume", "v"):
            if getattr(df, "get", lambda *_: None)(k) is not None:
                sv = pd.to_numeric(df[k], errors="coerce") if pd else df[k]
                vol = float(sv.iloc[-1])
                break
    except Exception:
        vol = None

    # average volume (20)
    avg = None
    try:
        # prefer precomputed columns
        for k in ("avg_volume_20", "avg_volume", "avg_vol_20"):
            if getattr(df, "get", lambda *_: None)(k) is not None:
                sa = pd.to_numeric(df[k], errors="coerce") if pd else df[k]
                avg = float(sa.iloc[-1])
                break
        # fallback: rolling mean on 'volume'
        if avg is None and getattr(df, "get", lambda *_: None)("volume") is not None:
            s = pd.to_numeric(df["volume"], errors="coerce") if pd else df["volume"]
            if getattr(s, "shape", [0])[0] >= 5:
                avg = float(s.tail(20).mean())
    except Exception:
        avg = None

    if vol is None or avg in (None, 0.0):
        return False
    return vol >= (avg * mult)

def scale(x, min_val=None, max_val=None):
    """
    If min_val/max_val provided, map x from [min_val, max_val] -> [-1, +1] and clip.
    Otherwise, clip raw x to [-1, +1].
    """
    try:
        if x is None or pd.isna(x):
            return 0.0
        x = float(x)
        if min_val is not None and max_val is not None and max_val > min_val:
            # normalize to 0..1, then map to -1..1
            z = (x - float(min_val)) / (float(max_val) - float(min_val))
            return float(np.clip(2.0 * z - 1.0, -1.0, 1.0))
        # fallback: simple clip (legacy behavior)
        return float(np.clip(x, -1.0, 1.0))
    except Exception:
        return 0.0
