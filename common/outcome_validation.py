"""Pure helpers for validating shadow-mode intraday signals.

These helpers deliberately avoid broker, Redis, Streamlit and model imports so the
outcome math can be tested independently. Outcomes are descriptive telemetry for a
long signal; they are not simulated fills and do not include spread, slippage, fees,
latency or order-queue effects.
"""

from __future__ import annotations

from datetime import datetime, time as dt_time, timezone
from typing import Any, Iterable
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

EASTERN = ZoneInfo("America/New_York")
REGULAR_OPEN = dt_time(9, 30)
REGULAR_CLOSE = dt_time(16, 0)


def parse_outcome_horizons(
    value: Any,
    default: Iterable[int] = (15, 30, 60),
) -> list[int]:
    """Return sorted, unique, positive checkpoint horizons in minutes."""
    if value is None:
        raw_values: Iterable[Any] = default
    elif isinstance(value, str):
        raw_values = value.replace(";", ",").split(",")
    elif isinstance(value, (list, tuple, set)):
        raw_values = value
    else:
        raw_values = (value,)

    parsed: set[int] = set()
    for item in raw_values:
        try:
            minutes = int(str(item).strip())
        except (TypeError, ValueError):
            continue
        if 1 <= minutes <= 390:
            parsed.add(minutes)

    if not parsed:
        return parse_outcome_horizons(default, default=())
    return sorted(parsed)


def parse_utc_timestamp(value: Any) -> datetime | None:
    """Parse an ISO string, epoch or datetime and normalize it to aware UTC."""
    try:
        if isinstance(value, datetime):
            parsed = value
        elif isinstance(value, (int, float)) and np.isfinite(float(value)):
            parsed = datetime.fromtimestamp(float(value), tz=timezone.utc)
        else:
            text = str(value or "").strip()
            if not text:
                return None
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except Exception:
        return None


def eligible_intraday_horizons(
    signal_ts: Any,
    horizons_minutes: Iterable[int],
) -> list[int]:
    """Keep checkpoints that complete before the same regular-session close."""
    signal_utc = parse_utc_timestamp(signal_ts)
    if signal_utc is None:
        return []

    signal_et = signal_utc.astimezone(EASTERN)
    if signal_et.weekday() >= 5:
        return []
    if not (REGULAR_OPEN <= signal_et.time() < REGULAR_CLOSE):
        return []

    close_et = signal_et.replace(hour=16, minute=0, second=0, microsecond=0)
    eligible: list[int] = []
    for horizon in parse_outcome_horizons(horizons_minutes, default=()):
        due_utc = signal_utc.timestamp() + horizon * 60
        due_et = datetime.fromtimestamp(due_utc, tz=timezone.utc).astimezone(EASTERN)
        if due_et.date() == signal_et.date() and due_et <= close_et:
            eligible.append(horizon)
    return eligible


def _numeric_series(df: pd.DataFrame, aliases: tuple[str, ...]) -> pd.Series:
    lookup = {str(column).lower(): column for column in df.columns}
    for alias in aliases:
        column = lookup.get(alias.lower())
        if column is not None:
            series = pd.to_numeric(df[column], errors="coerce")
            if series.notna().any():
                return series
    return pd.Series(index=df.index, dtype=float)


def _normalize_time_index(df: pd.DataFrame) -> pd.DataFrame:
    frame = df.copy()
    if isinstance(frame.index, pd.DatetimeIndex):
        index = pd.to_datetime(frame.index, utc=True, errors="coerce")
    else:
        lookup = {str(column).lower(): column for column in frame.columns}
        time_column = lookup.get("timestamp") or lookup.get("time") or lookup.get("datetime")
        if time_column is not None:
            index = pd.to_datetime(frame[time_column], utc=True, errors="coerce")
        else:
            index = pd.to_datetime(frame.index, utc=True, errors="coerce")

    frame.index = pd.DatetimeIndex(index)
    frame = frame.loc[~frame.index.isna()].sort_index()
    return frame.loc[~frame.index.duplicated(keep="last")]


def calculate_long_signal_outcome(
    snapshot: pd.DataFrame,
    *,
    signal_ts: Any,
    due_ts: Any,
    entry_price: float,
    coverage_tolerance_seconds: int = 120,
) -> tuple[dict[str, Any] | None, str]:
    """Calculate final return, MFE and MAE for a long shadow signal.

    The result is ready only when the data reaches the requested checkpoint (within
    a small tolerance). Bars are restricted to the signal's Eastern regular session,
    preventing an outcome from silently crossing overnight.
    """
    try:
        entry = float(entry_price)
    except (TypeError, ValueError):
        return None, "invalid entry price"
    if not np.isfinite(entry) or entry <= 0:
        return None, "invalid entry price"
    if snapshot is None or not isinstance(snapshot, pd.DataFrame) or snapshot.empty:
        return None, "market data unavailable"

    signal_utc = parse_utc_timestamp(signal_ts)
    due_utc = parse_utc_timestamp(due_ts)
    if signal_utc is None or due_utc is None or due_utc <= signal_utc:
        return None, "invalid checkpoint timestamps"

    signal_et = signal_utc.astimezone(EASTERN)
    due_et = due_utc.astimezone(EASTERN)
    if signal_et.date() != due_et.date():
        return None, "checkpoint crosses trading sessions"

    try:
        frame = _normalize_time_index(snapshot)
    except Exception:
        return None, "could not normalize market timestamps"
    if frame.empty:
        return None, "market data unavailable"

    close = _numeric_series(frame, ("close", "c", "last", "trade_price"))
    high = _numeric_series(frame, ("high", "h"))
    low = _numeric_series(frame, ("low", "l"))
    if close.dropna().empty or high.dropna().empty or low.dropna().empty:
        return None, "OHLC data incomplete"

    frame = frame.assign(_close=close, _high=high, _low=low).dropna(
        subset=["_close", "_high", "_low"]
    )
    if frame.empty:
        return None, "OHLC data incomplete"

    eastern_index = frame.index.tz_convert(EASTERN)
    session_mask = eastern_index.date == signal_et.date()
    regular_mask = np.array(
        [REGULAR_OPEN <= timestamp.time() <= REGULAR_CLOSE for timestamp in eastern_index],
        dtype=bool,
    )
    start = pd.Timestamp(signal_utc)
    end = pd.Timestamp(due_utc)
    window = frame.loc[session_mask & regular_mask]
    window = window.loc[(window.index >= start) & (window.index <= end)]
    if window.empty:
        return None, "no bars in checkpoint window"

    latest_bar = window.index[-1]
    coverage_gap = max(0.0, (end - latest_bar).total_seconds())
    if coverage_gap > max(0, int(coverage_tolerance_seconds)):
        return None, f"checkpoint data is {int(coverage_gap)}s short"

    final_price = float(window["_close"].iloc[-1])
    max_price = float(window["_high"].max())
    min_price = float(window["_low"].min())
    if not all(np.isfinite(value) and value > 0 for value in (final_price, max_price, min_price)):
        return None, "invalid checkpoint prices"

    final_return_pct = (final_price / entry - 1.0) * 100.0
    mfe_pct = (max_price / entry - 1.0) * 100.0
    mae_pct = (min_price / entry - 1.0) * 100.0

    return {
        "status": "resolved",
        "entry_price": round(entry, 6),
        "final_price": round(final_price, 6),
        "final_return_pct": round(float(final_return_pct), 5),
        "mfe_pct": round(float(mfe_pct), 5),
        "mae_pct": round(float(mae_pct), 5),
        "positive": bool(final_return_pct > 0),
        "bars_observed": int(len(window)),
        "last_bar_ts": latest_bar.isoformat(),
        "coverage_gap_seconds": round(float(coverage_gap), 1),
    }, "resolved"
