from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from common.config import config
from common.risk_sizing import calculate_position_size
from common.signal_engine import evaluate_daytrade_setup
from common import ensemble_model


def _snapshot(*, below_vwap: bool = False, stale: bool = False, bars: int = 90) -> pd.DataFrame:
    if stale:
        end = pd.Timestamp.now(tz="UTC") - pd.Timedelta(minutes=10)
    else:
        ny_now = pd.Timestamp.now(tz="America/New_York")
        end_ny = (ny_now.normalize() - pd.Timedelta(days=1)) + pd.Timedelta(hours=15, minutes=55)
        end = end_ny.tz_convert("UTC")
    index = pd.date_range(end=end, periods=bars, freq="min")
    drift = np.linspace(0.0, 0.75, bars)
    wave = 0.03 * np.sin(np.linspace(0, 5, bars))
    close = 50.0 + drift + wave
    open_ = close - 0.025
    high = close + 0.06
    low = close - 0.06
    volume = np.full(bars, 100_000.0)
    volume[-5:] = 300_000.0
    vwap = close + 0.20 if below_vwap else close - 0.15
    return pd.DataFrame(
        {
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
            "vwap": vwap,
            "rsi": np.full(bars, 61.0),
            "adx": np.full(bars, 27.0),
        },
        index=index,
    )


def test_good_setup_is_transparent_and_approvable(monkeypatch):
    monkeypatch.setattr(config, "DAY_MIN_BARS", 45, raising=False)
    monkeypatch.setattr(config, "DAY_MIN_DOLLAR_VOL", 1_000_000.0, raising=False)
    monkeypatch.setattr(config, "DAY_PRICE_MIN", 2.0, raising=False)
    monkeypatch.setattr(config, "DAY_PRICE_MAX", 500.0, raising=False)
    monkeypatch.setattr(config, "DAY_MAX_SNAPSHOT_AGE_SEC", 1_000_000_000.0, raising=False)
    monkeypatch.setattr(config, "MIN_SETUP_SCORE", 70.0, raising=False)

    result = evaluate_daytrade_setup("TEST", _snapshot(), regime="bullish")

    assert result.approved is True
    assert 70.0 <= result.score <= 100.0
    assert result.grade in {"A", "B"}
    assert result.blockers == ()
    assert result.metrics["rvol_5m"] > 1.5
    assert result.metrics["vwap_distance_pct"] > 0


def test_below_vwap_fails_closed(monkeypatch):
    monkeypatch.setattr(config, "DAY_MIN_BARS", 45, raising=False)
    monkeypatch.setattr(config, "DAY_MIN_DOLLAR_VOL", 1_000_000.0, raising=False)
    monkeypatch.setattr(config, "DAY_MAX_SNAPSHOT_AGE_SEC", 1_000_000_000.0, raising=False)

    result = evaluate_daytrade_setup("TEST", _snapshot(below_vwap=True), regime="bullish")

    assert result.approved is False
    assert any("below VWAP" in reason for reason in result.blockers)


def test_stale_snapshot_fails_closed(monkeypatch):
    monkeypatch.setattr(config, "DAY_MAX_SNAPSHOT_AGE_SEC", 180.0, raising=False)
    result = evaluate_daytrade_setup("TEST", _snapshot(stale=True), regime="bullish")
    assert result.approved is False
    assert any("stale" in reason.lower() for reason in result.blockers)


def test_risk_sizing_obeys_risk_and_notional_caps():
    size = calculate_position_size(
        equity=100_000,
        buying_power=100_000,
        price=100,
        stop_price=98,
        risk_pct=0.0025,
        max_notional_pct=0.10,
        max_trade_amount=50_000,
    )
    # Risk budget allows 125 shares, but 10% notional cap allows only 100.
    assert size.qty == 100
    assert size.risk_dollars == 200.0
    assert size.notional == 10_000.0


def test_risk_sizing_does_not_force_one_share():
    size = calculate_position_size(
        equity=100,
        buying_power=5,
        price=100,
        stop_price=99,
        risk_pct=0.0025,
        max_notional_pct=0.10,
        max_trade_amount=100,
    )
    assert size.qty == 0


def test_heuristic_probability_is_bounded_and_not_execution_confidence():
    probability = ensemble_model._heuristic_probability(_snapshot())
    assert 0.42 <= probability <= 0.58


def test_chronological_split_preserves_time_order():
    frame = ensemble_model._feature_frame(_snapshot(bars=320)).dropna()
    future = pd.Series((np.arange(len(frame)) % 2).astype(int), index=frame.index)
    split = ensemble_model._chronological_split(frame, future, test_fraction=0.25)
    assert split is not None
    X_train, X_test, y_train, y_test = split
    assert len(X_train) > len(X_test) > 0
    assert X_train.index.max() < X_test.index.min()
    assert y_train.index.equals(X_train.index)
    assert y_test.index.equals(X_test.index)

from common.outcome_validation import (
    calculate_long_signal_outcome,
    eligible_intraday_horizons,
    parse_outcome_horizons,
)


def _two_session_snapshot() -> pd.DataFrame:
    session_one = pd.date_range("2026-07-20 13:30:00+00:00", periods=90, freq="min")
    session_two = pd.date_range("2026-07-21 13:30:00+00:00", periods=90, freq="min")
    index = session_one.append(session_two)
    first = np.linspace(100.0, 101.0, len(session_one))
    # Deliberately gap the next session to make cross-session leakage obvious.
    second = np.linspace(115.0, 116.0, len(session_two))
    close = np.concatenate([first, second])
    return pd.DataFrame(
        {
            "open": close - 0.02,
            "high": close + 0.08,
            "low": close - 0.08,
            "close": close,
            "volume": np.full(len(index), 200_000.0),
            "vwap": close - 0.05,
            "rsi": np.full(len(index), 60.0),
            "adx": np.full(len(index), 25.0),
        },
        index=index,
    )


def test_model_training_labels_never_cross_sessions():
    frame = _two_session_snapshot()
    X, y = ensemble_model._training_data(
        frame,
        horizon_bars=5,
        label_threshold_bps=1,
    )
    assert not X.empty
    assert y.index.equals(X.index)
    first_session_end = pd.Timestamp("2026-07-20 14:59:00+00:00")
    # The final five bars of the first session cannot be labeled from the next day's gap.
    forbidden = pd.date_range(end=first_session_end, periods=5, freq="min")
    assert X.index.intersection(forbidden).empty


def test_shadow_horizons_stop_at_regular_session_close():
    signal = "2026-07-21T19:20:00+00:00"  # 3:20 PM Eastern in July
    assert parse_outcome_horizons("60,15,30,30,bad") == [15, 30, 60]
    assert eligible_intraday_horizons(signal, [15, 30, 60]) == [15, 30]


def test_shadow_outcome_math_uses_same_session_only():
    index = pd.date_range("2026-07-21 14:00:00+00:00", periods=31, freq="min")
    close = np.linspace(100.0, 101.0, len(index))
    frame = pd.DataFrame(
        {
            "open": close - 0.02,
            "high": close + 0.10,
            "low": close - 0.20,
            "close": close,
            "volume": np.full(len(index), 100_000.0),
        },
        index=index,
    )
    outcome, reason = calculate_long_signal_outcome(
        frame,
        signal_ts="2026-07-21T14:00:00+00:00",
        due_ts="2026-07-21T14:30:00+00:00",
        entry_price=100.0,
    )
    assert reason == "resolved"
    assert outcome is not None
    assert outcome["final_return_pct"] == 1.0
    assert outcome["mfe_pct"] > 1.0
    assert outcome["mae_pct"] < 0.0
    assert outcome["bars_observed"] == 31


def test_shadow_outcome_requires_checkpoint_coverage():
    index = pd.date_range("2026-07-21 14:00:00+00:00", periods=5, freq="min")
    frame = pd.DataFrame(
        {
            "open": np.full(5, 100.0),
            "high": np.full(5, 100.2),
            "low": np.full(5, 99.8),
            "close": np.full(5, 100.1),
        },
        index=index,
    )
    outcome, reason = calculate_long_signal_outcome(
        frame,
        signal_ts="2026-07-21T14:00:00+00:00",
        due_ts="2026-07-21T14:30:00+00:00",
        entry_price=100.0,
    )
    assert outcome is None
    assert "short" in reason


def test_day_setup_counts_regular_session_bars_only(monkeypatch):
    premarket = pd.date_range("2026-07-21 11:00:00+00:00", periods=60, freq="min")  # 07:00 ET
    regular = pd.date_range("2026-07-21 13:30:00+00:00", periods=30, freq="min")   # 09:30 ET
    index = premarket.append(regular)
    close = np.linspace(50.0, 50.8, len(index))
    frame = pd.DataFrame(
        {
            "open": close - 0.02,
            "high": close + 0.05,
            "low": close - 0.05,
            "close": close,
            "volume": np.full(len(index), 250_000.0),
            "vwap": close - 0.10,
            "rsi": np.full(len(index), 60.0),
            "adx": np.full(len(index), 25.0),
        },
        index=index,
    )
    monkeypatch.setattr(config, "DAY_MIN_BARS", 45, raising=False)
    monkeypatch.setattr(config, "DAY_MAX_SNAPSHOT_AGE_SEC", 1_000_000_000.0, raising=False)
    result = evaluate_daytrade_setup("TEST", frame, regime="bullish")
    assert result.approved is False
    assert any("Only 30 usable bars" in reason for reason in result.blockers)


def test_model_features_exclude_extended_hours():
    frame = _two_session_snapshot()
    extended_index = pd.date_range("2026-07-21 11:00:00+00:00", periods=20, freq="min")
    extended_close = np.linspace(90.0, 91.0, len(extended_index))
    extended = pd.DataFrame(
        {
            "open": extended_close - 0.02,
            "high": extended_close + 0.05,
            "low": extended_close - 0.05,
            "close": extended_close,
            "volume": np.full(len(extended_index), 200_000.0),
            "vwap": extended_close - 0.05,
            "rsi": np.full(len(extended_index), 60.0),
            "adx": np.full(len(extended_index), 25.0),
        },
        index=extended_index,
    )
    features = ensemble_model._feature_frame(pd.concat([extended, frame]).sort_index())
    assert features.index.intersection(extended_index).empty


def test_bot_position_ownership_round_trip(monkeypatch):
    from common.utils import telemetry

    class FakeRedis:
        def __init__(self):
            self.hashes = {}

        def hset(self, name, key, value):
            self.hashes.setdefault(name, {})[key] = value
            return 1

        def hgetall(self, name):
            return dict(self.hashes.get(name, {}))

        def hdel(self, name, key):
            self.hashes.setdefault(name, {}).pop(key, None)
            return 1

    fake = FakeRedis()
    monkeypatch.setattr(telemetry, "get_redis_client", lambda: fake)

    telemetry.mark_bot_position(
        "test-user",
        symbol="nvda",
        order_id="order-123",
        meta={"qty": 4, "execution_mode": "paper"},
    )
    owned = telemetry.fetch_bot_positions("test-user")

    assert set(owned) == {"NVDA"}
    assert owned["NVDA"]["order_id"] == "order-123"
    assert owned["NVDA"]["meta"]["qty"] == 4

    telemetry.clear_bot_position("test-user", "NVDA")
    assert telemetry.fetch_bot_positions("test-user") == {}
