import os
import pytest

if os.getenv("RUN_WORKER_INTEGRATION_TESTS", "0") != "1":
    pytest.skip("Worker integration tests require Redis, Alpaca SDK and TA dependencies", allow_module_level=True)

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.append(str(Path(__file__).resolve().parents[1]))

import pandas as pd
from services.worker import trading_worker as tw
from services.web import dashboard_data as dash


class DummyLogger:
    def warning(self, *_, **__):
        pass


def test_adaptive_filter_failopen(monkeypatch):
    monkeypatch.setattr(tw, "passes_filters", lambda *_: False, raising=False)
    monkeypatch.setattr(tw, "passes_filters_relaxed", lambda *_: False, raising=False)

    cfg = SimpleNamespace(DAY_FAILOPEN_N=0)
    candidates = ["AAA", "BBB", "CCC", "DDD"]

    filtered, checked, rej = tw._apply_adaptive_filter(candidates, cfg, DummyLogger())

    assert filtered == []
    assert checked == len(candidates)
    assert isinstance(rej, dict)


def test_rotating_day_slice(monkeypatch):
    universe = ["A", "B", "C", "D"]
    tw.trading_state.day_rot_offset = 0

    slice_one = tw._rotate_day_slice(universe, limit=2, step=1)
    slice_two = tw._rotate_day_slice(universe, limit=2, step=1)

    assert slice_one == ["A", "B"]
    assert slice_two == ["B", "C"]
    tw.trading_state.day_rot_offset = 0  # reset for other tests


class _FakeRedis:
    def __init__(self):
        self.set_calls = []

    def set(self, key, value):
        self.set_calls.append((key, value))


class _FakeClient:
    def __init__(self):
        self.cancel_called = False
        self.close_all_called = False

    def cancel_all_orders(self):
        self.cancel_called = True

    def close_all_positions(self, cancel_orders=True):
        self.close_all_called = True
        return True


def test_perform_eod_liquidation_basic(monkeypatch):
    fake_client = _FakeClient()
    fake_redis = _FakeRedis()

    monkeypatch.setattr(tw.api_manager, "api", fake_client, raising=False)
    monkeypatch.setattr(tw.api_manager, "get_api", lambda **_: fake_client, raising=False)
    monkeypatch.setattr(tw.api_manager, "safe_api_call", lambda fn, *a, **k: fn(*a, **k), raising=False)
    monkeypatch.setattr("common.utils.redis_cache.get_redis_client", lambda: fake_redis, raising=False)

    tw.trading_state.eod_liquidation_triggered = False
    monkeypatch.setattr(tw.config, "EXECUTION_MODE", "paper", raising=False)
    monkeypatch.setattr(tw.config, "PAPER_TRADING_MODE", True, raising=False)

    assert tw.perform_eod_liquidation() is True
    assert fake_client.cancel_called is True
    assert fake_client.close_all_called is True
    assert tw.trading_state.eod_liquidation_triggered is True
    assert any(key.endswith(":eod_last_run") for key, _ in fake_redis.set_calls)
    tw.trading_state.eod_liquidation_triggered = False


def test_normalize_trade_logs_df_timezone():
    df = pd.DataFrame(
        {
            "ts": ["2023-01-01T15:30:00Z"],
            "symbol": ["AAPL"],
            "side": ["buy"],
            "qty": [5],
            "price": [150.0],
            "tp": [160.0],
            "sl": [145.0],
        }
    )

    normalized = dash.normalize_trade_log_df(df)
    assert list(normalized.columns)[:4] == ["Time", "Symbol", "Side", "Qty"]
    tz = normalized["Time"].dt.tz
    assert tz is not None and getattr(tz, "zone", str(tz)) in {
        "America/New_York",
        "US/Eastern",
    }
    assert normalized.loc[0, "Symbol"] == "AAPL"
    assert normalized.loc[0, "Qty"] == 5
