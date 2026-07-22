# common/market_regime.py
from __future__ import annotations
from datetime import datetime, timezone
import pandas as pd
import numpy as np

from common.config import config
from common import api_manager
from common.utils.logger import logger

class MarketRegimeDetector:
    """
    Simple, robust regime detector:
      - Pulls daily bars for SPY (optionally QQQ)
      - Computes SMA20 vs SMA50; bullish/bearish/neutral
      - Quiet if data is thin: returns last regime without warning
    """
    def __init__(self):
        self._last_regime = "neutral"
        self._last_log_ts = 0.0  # throttle any warnings

    def _rename_cols(self, df: pd.DataFrame) -> pd.DataFrame:
        if df is None or df.empty:
            return pd.DataFrame()
        if isinstance(df.index, pd.MultiIndex):
            df = df.reset_index()
        rename = {
            "timestamp": "t", "time": "t", "t": "t",
            "close": "c", "Close": "c", "c": "c",
            "symbol": "symbol", "Symbol": "symbol", "sym": "symbol",
            "volume": "v", "Volume": "v", "v": "v",
        }
        for src, dst in list(rename.items()):
            if src in df.columns and (dst not in df.columns or src == dst):
                df = df.rename(columns={src: dst})
        return df

    def _fetch_daily(self, symbols: list[str], limit: int = 60) -> pd.DataFrame:
        client = api_manager.get_api() or api_manager.initialize_api()
        if not client:
            return pd.DataFrame()
        feed = getattr(config, "ALPACA_FEED", "iex")
        resp = api_manager.safe_api_call(client.get_bars, symbols, "1Day", limit=limit, feed=feed)
        df = getattr(resp, "df", None)
        if df is None:
            try:
                df = pd.DataFrame(resp)
            except Exception:
                return pd.DataFrame()
        return self._rename_cols(df)

    def _sma(self, s: pd.Series, n: int) -> pd.Series:
        try:
            return pd.to_numeric(s, errors="coerce").rolling(n, min_periods=n).mean()
        except Exception:
            return pd.Series(dtype=float)

    def detect_market_regime(self) -> str:
        try:
            df = self._fetch_daily(["SPY"], limit=60)
            if df is None or df.empty or not {"symbol", "c"}.issubset(df.columns):
                return self._last_regime  # stay quiet, keep last

            spy = df[df["symbol"] == "SPY"].copy()
            if spy.empty:
                return self._last_regime

            # Sort by time if present
            if "t" in spy.columns:
                spy = spy.sort_values("t")

            c = pd.to_numeric(spy["c"], errors="coerce").dropna()
            if len(c) < 50:
                return self._last_regime

            sma20 = self._sma(c, 20)
            sma50 = self._sma(c, 50)
            if sma20.isna().all() or sma50.isna().all():
                return self._last_regime

            latest20 = float(sma20.iloc[-1])
            latest50 = float(sma50.iloc[-1])
            # small band to avoid flip-flop
            band = 0.002 * latest50  # 0.2%
            if latest20 > latest50 + band:
                regime = "bullish"
            elif latest20 < latest50 - band:
                regime = "bearish"
            else:
                regime = "neutral"

            if regime != self._last_regime:
                logger.deduped_log("info", f"🔄 Regime shift: {self._last_regime} → {regime}")

            self._last_regime = regime
            return regime

        except Exception as e:
            # Only log occasionally to avoid noise
            now = datetime.now(timezone.utc).timestamp()
            if now - self._last_log_ts > 1800:  # 30 min cooldown
                logger.deduped_log("warning", f"⚠️ Regime detection fallback (error: {e})", cooldown_sec=1800)
                self._last_log_ts = now
            return self._last_regime

# export a singleton, as your worker imports `regime_detector`
regime_detector = MarketRegimeDetector()
