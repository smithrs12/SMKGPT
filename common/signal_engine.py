from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Optional

import numpy as np
import pandas as pd

from common.config import config


@dataclass(frozen=True)
class SetupEvaluation:
    symbol: str
    approved: bool
    score: float
    grade: str
    blockers: tuple[str, ...]
    positives: tuple[str, ...]
    cautions: tuple[str, ...]
    metrics: Dict[str, float | str | None]
    evaluated_at: str

    def to_dict(self) -> Dict[str, Any]:
        payload = asdict(self)
        payload["blockers"] = list(self.blockers)
        payload["positives"] = list(self.positives)
        payload["cautions"] = list(self.cautions)
        return payload


def _series(df: pd.DataFrame, names: Iterable[str]) -> pd.Series:
    for name in names:
        if name in df.columns:
            s = pd.to_numeric(df[name], errors="coerce")
            if s.notna().any():
                return s
    return pd.Series(index=df.index, dtype=float)


def _last(s: pd.Series, default: float = 0.0) -> float:
    try:
        clean = pd.to_numeric(s, errors="coerce").dropna()
        return float(clean.iloc[-1]) if not clean.empty else float(default)
    except Exception:
        return float(default)


def _bounded(value: float, low: float, high: float) -> float:
    if high <= low:
        return 0.0
    return float(np.clip((value - low) / (high - low), 0.0, 1.0))


def _timestamp_age_seconds(df: pd.DataFrame) -> Optional[float]:
    try:
        index = df.index
        if not isinstance(index, pd.DatetimeIndex):
            return None
        ts = index[-1]
        if ts.tzinfo is None:
            ts = ts.tz_localize("UTC")
        else:
            ts = ts.tz_convert("UTC")
        return max(0.0, (pd.Timestamp.now(tz="UTC") - ts).total_seconds())
    except Exception:
        return None


def _rvol_5m(volume: pd.Series) -> float:
    v = pd.to_numeric(volume, errors="coerce").fillna(0.0)
    if len(v) < 30:
        return 0.0
    current = float(v.tail(5).sum())
    prior = v.iloc[:-5].rolling(5).sum().dropna().tail(20)
    baseline = float(prior.median()) if not prior.empty else 0.0
    return current / baseline if baseline > 0 else 0.0


def _session_vwap(high: pd.Series, low: pd.Series, close: pd.Series, volume: pd.Series) -> pd.Series:
    typical = (high + low + close) / 3.0
    denom = volume.cumsum().replace(0, np.nan)
    return (typical * volume).cumsum() / denom


def evaluate_daytrade_setup(
    symbol: str,
    snapshot: pd.DataFrame,
    *,
    regime: str = "neutral",
    spread_pct: Optional[float] = None,
) -> SetupEvaluation:
    """Evaluate a long intraday setup using transparent, dimensionless inputs.

    The score is a setup-quality score, not a claimed probability of profit.
    Hard blockers fail closed. Missing optional indicators reduce the score rather
    than silently passing the setup.
    """

    symbol = str(symbol or "").upper().strip()
    now_iso = datetime.now(timezone.utc).isoformat()

    if snapshot is None or not isinstance(snapshot, pd.DataFrame) or snapshot.empty:
        return SetupEvaluation(
            symbol=symbol,
            approved=False,
            score=0.0,
            grade="Blocked",
            blockers=("No market snapshot",),
            positives=(),
            cautions=(),
            metrics={},
            evaluated_at=now_iso,
        )

    df = snapshot.copy().sort_index()
    raw_snapshot_age_seconds = _timestamp_age_seconds(df)
    if isinstance(df.index, pd.DatetimeIndex) and len(df.index) > 0:
        try:
            idx = df.index
            idx_utc = idx.tz_localize("UTC") if idx.tz is None else idx.tz_convert("UTC")
            idx_et = idx_utc.tz_convert("America/New_York")
            session_keys = idx_et.strftime("%Y-%m-%d")
            latest_session = session_keys[-1]
            minute_of_day = idx_et.hour * 60 + idx_et.minute
            regular_session = (
                (session_keys == latest_session)
                & (minute_of_day >= 9 * 60 + 30)
                & (minute_of_day <= 16 * 60)
                & (idx_et.weekday < 5)
            )
            df = df.loc[regular_session].copy()
        except Exception:
            pass
    close = _series(df, ("close", "c", "last", "trade_price"))
    open_ = _series(df, ("open", "o"))
    high = _series(df, ("high", "h"))
    low = _series(df, ("low", "l"))
    volume = _series(df, ("volume", "v", "vol"))

    blockers: list[str] = []
    positives: list[str] = []
    cautions: list[str] = []

    min_bars = int(getattr(config, "DAY_MIN_BARS", 45))
    if len(close.dropna()) < min_bars:
        blockers.append(f"Only {len(close.dropna())} usable bars; need {min_bars}")

    price = _last(close)
    min_price = float(getattr(config, "DAY_PRICE_MIN", 2.0))
    max_price = float(getattr(config, "DAY_PRICE_MAX", 500.0))
    if price <= 0:
        blockers.append("Invalid price")
    elif not (min_price <= price <= max_price):
        blockers.append(f"Price outside ${min_price:g}-${max_price:g} range")

    age_seconds = raw_snapshot_age_seconds
    if age_seconds is None:
        age_seconds = _timestamp_age_seconds(df)
    max_age = float(getattr(config, "DAY_MAX_SNAPSHOT_AGE_SEC", 180.0))
    if age_seconds is not None and age_seconds > max_age:
        blockers.append(f"Snapshot is stale ({int(age_seconds)}s)")

    max_spread_pct = float(getattr(config, "MAX_SPREAD_PCT", 0.005))
    if spread_pct is not None and np.isfinite(spread_pct):
        if float(spread_pct) > max_spread_pct:
            blockers.append(f"Spread {spread_pct:.3%} exceeds {max_spread_pct:.3%}")

    if high.empty or low.empty or volume.empty:
        blockers.append("OHLCV data incomplete")

    computed_vwap = _session_vwap(high, low, close, volume) if not high.empty and not low.empty else pd.Series(dtype=float)
    feed_vwap = _series(df, ("vwap", "vw"))
    vwap_series = feed_vwap if feed_vwap.notna().any() else computed_vwap
    vwap = _last(vwap_series)
    vwap_distance = ((price - vwap) / vwap) if vwap > 0 else 0.0

    ret_1 = float(close.pct_change(1).iloc[-1]) if len(close.dropna()) >= 2 else 0.0
    ret_3 = float(close.pct_change(3).iloc[-1]) if len(close.dropna()) >= 4 else 0.0
    ret_5 = float(close.pct_change(5).iloc[-1]) if len(close.dropna()) >= 6 else 0.0

    ema9 = close.ewm(span=9, adjust=False).mean()
    ema20 = close.ewm(span=20, adjust=False).mean()
    ema_spread = ((_last(ema9) - _last(ema20)) / price) if price > 0 else 0.0

    rvol = _rvol_5m(volume)
    dollar_volume_5m = float((close.tail(5) * volume.tail(5)).sum()) if len(close) >= 5 else 0.0
    min_dollar_volume = float(getattr(config, "DAY_MIN_DOLLAR_VOL", 1_000_000.0))
    if dollar_volume_5m < min_dollar_volume:
        blockers.append(
            f"5-minute dollar volume ${dollar_volume_5m:,.0f} below ${min_dollar_volume:,.0f}"
        )

    session_open = _last(open_.head(1), price)
    gap_from_open = ((price - session_open) / session_open) if session_open > 0 else 0.0

    opening_bars = max(5, int(getattr(config, "DAY_OPENING_RANGE_BARS", 15)))
    opening_high = float(high.head(opening_bars).max()) if not high.empty else price
    opening_low = float(low.head(opening_bars).min()) if not low.empty else price
    opening_range = max(opening_high - opening_low, 0.0)
    breakout_pct = ((price - opening_high) / opening_high) if opening_high > 0 else 0.0

    rsi = _last(_series(df, ("rsi",)), 50.0)
    adx = _last(_series(df, ("adx",)), 0.0)

    # Score components. Each component is intentionally bounded so raw price or
    # volume cannot dominate and create fake 99%-100% confidence.
    score = 0.0

    liquidity_component = 15.0 * _bounded(
        np.log10(max(dollar_volume_5m, 1.0)),
        np.log10(max(min_dollar_volume, 1.0)),
        np.log10(max(min_dollar_volume * 20.0, min_dollar_volume + 1.0)),
    )
    score += liquidity_component
    if liquidity_component >= 10:
        positives.append("Strong intraday liquidity")

    rvol_component = 15.0 * _bounded(rvol, 0.8, 2.5)
    score += rvol_component
    if rvol >= 1.5:
        positives.append(f"Relative volume {rvol:.2f}x")
    elif rvol < 1.0:
        cautions.append(f"Relative volume only {rvol:.2f}x")

    # Long setups should be above VWAP, but excessive extension is penalized.
    if vwap <= 0:
        cautions.append("VWAP unavailable")
        vwap_component = 0.0
    elif vwap_distance < -0.002:
        vwap_component = 0.0
        blockers.append("Price is below VWAP")
    elif vwap_distance <= 0.015:
        vwap_component = 15.0
        positives.append("Price is holding above VWAP")
    elif vwap_distance <= 0.03:
        vwap_component = 8.0
        cautions.append(f"Extended {vwap_distance:.1%} above VWAP")
    else:
        vwap_component = 0.0
        blockers.append(f"Chasing risk: {vwap_distance:.1%} above VWAP")
    score += vwap_component

    momentum_raw = 0.45 * ret_1 + 0.35 * ret_3 + 0.20 * ret_5
    momentum_component = 15.0 * _bounded(momentum_raw, -0.001, 0.006)
    score += momentum_component
    if ret_3 > 0 and ret_5 > 0:
        positives.append("Short-term momentum is aligned")
    elif ret_3 <= 0:
        blockers.append("Three-bar momentum is not positive")

    trend_component = 15.0 * _bounded(ema_spread, -0.001, 0.006)
    score += trend_component
    if ema_spread > 0:
        positives.append("EMA trend is positive")
    else:
        cautions.append("EMA trend is flat or negative")

    if breakout_pct >= 0:
        breakout_component = 10.0 * _bounded(breakout_pct, 0.0, 0.01)
        if breakout_pct > 0:
            positives.append("Above opening-range high")
    else:
        breakout_component = 4.0 * _bounded(price, opening_low, opening_high) if opening_range > 0 else 0.0
        cautions.append("Still inside opening range")
    score += breakout_component

    indicator_component = 0.0
    if 45 <= rsi <= 72:
        indicator_component += 5.0
    elif rsi > 80:
        blockers.append(f"RSI is overextended ({rsi:.0f})")
    else:
        cautions.append(f"RSI {rsi:.0f} is not ideal")

    if adx >= 20:
        indicator_component += 5.0
        positives.append(f"Trend strength ADX {adx:.0f}")
    elif adx > 0:
        indicator_component += 2.0 * _bounded(adx, 10.0, 20.0)
        cautions.append(f"Trend strength is modest (ADX {adx:.0f})")
    else:
        cautions.append("ADX unavailable")
    score += indicator_component

    regime_normalized = str(regime or "neutral").strip().lower()
    regime_component = 0.0
    if regime_normalized == "bullish":
        regime_component = 5.0
        positives.append("Market regime is bullish")
    elif regime_normalized == "neutral":
        regime_component = 2.5
    elif regime_normalized == "bearish":
        cautions.append("Market regime is bearish")
    score += regime_component

    score = float(np.clip(score, 0.0, 100.0))
    min_score = float(getattr(config, "MIN_SETUP_SCORE", 70.0))
    approved = not blockers and score >= min_score

    if blockers:
        grade = "Blocked"
    elif score >= 85:
        grade = "A"
    elif score >= 75:
        grade = "B"
    elif score >= 65:
        grade = "C"
    else:
        grade = "Watch"

    if not blockers and score < min_score:
        cautions.append(f"Setup score {score:.0f} below {min_score:.0f}")

    metrics: Dict[str, float | str | None] = {
        "price": round(price, 6),
        "vwap": round(vwap, 6) if vwap > 0 else None,
        "vwap_distance_pct": round(vwap_distance * 100.0, 4),
        "rvol_5m": round(rvol, 4),
        "dollar_volume_5m": round(dollar_volume_5m, 2),
        "return_1m_pct": round(ret_1 * 100.0, 4),
        "return_3m_pct": round(ret_3 * 100.0, 4),
        "return_5m_pct": round(ret_5 * 100.0, 4),
        "ema_spread_pct": round(ema_spread * 100.0, 4),
        "gap_from_session_open_pct": round(gap_from_open * 100.0, 4),
        "opening_range_breakout_pct": round(breakout_pct * 100.0, 4),
        "rsi": round(rsi, 2),
        "adx": round(adx, 2),
        "regime": regime_normalized,
        "snapshot_age_seconds": round(age_seconds, 1) if age_seconds is not None else None,
        "spread_pct": round(float(spread_pct) * 100.0, 4) if spread_pct is not None else None,
    }

    return SetupEvaluation(
        symbol=symbol,
        approved=approved,
        score=round(score, 2),
        grade=grade,
        blockers=tuple(dict.fromkeys(blockers)),
        positives=tuple(dict.fromkeys(positives)),
        cautions=tuple(dict.fromkeys(cautions)),
        metrics=metrics,
        evaluated_at=now_iso,
    )
