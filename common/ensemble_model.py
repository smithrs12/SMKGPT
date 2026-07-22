from __future__ import annotations

"""Honest, leak-resistant intraday probability model.

The previous implementation had multiple competing ensemble objects, random
train/test splits on time-series data, raw price/volume features that saturated
probabilities, and a broken module-level blended-prediction signature. This
module is now the single source of truth for model training and inference.

Public compatibility API:
    train_dual_horizon_ensemble(tickers, user_id=None) -> bool
    retrain_meta_model() -> None
    predict_weighted_proba(ticker) -> float
    predict_blended_proba(ticker, snapshot=None, alpha=None) -> float
    get_model_info(ticker) -> dict
"""

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Dict, Iterable, Optional, Tuple
import math

import numpy as np
import pandas as pd

from common.config import config
from common.utils.logger import logger

try:
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import accuracy_score, balanced_accuracy_score, brier_score_loss, precision_score, recall_score
    from sklearn.pipeline import Pipeline
    from sklearn.preprocessing import StandardScaler

    SKLEARN_AVAILABLE = True
except Exception:  # pragma: no cover - production requirements include sklearn
    SKLEARN_AVAILABLE = False

try:
    from common.technical_indicators import get_indicator_snapshot
except Exception:  # pragma: no cover - keeps imports worker-safe during diagnostics
    get_indicator_snapshot = None  # type: ignore


FEATURE_NAMES = (
    "ret_1",
    "ret_3",
    "ret_5",
    "ema_9_20",
    "ema_20_50",
    "vwap_distance",
    "rvol_5m_log",
    "dollar_volume_5m_log",
    "range_pct",
    "rsi_scaled",
    "adx_scaled",
    "volatility_20",
)


@dataclass
class ModelMetrics:
    backend: str = "untrained"
    ready: bool = False
    train_samples: int = 0
    test_samples: int = 0
    positive_rate: float = 0.0
    accuracy: float = 0.0
    balanced_accuracy: float = 0.0
    precision: float = 0.0
    recall: float = 0.0
    brier: float = 1.0
    quality_weight: float = 0.0
    horizon_bars: int = 5
    label_threshold_bps: float = 0.0
    trained_at: Optional[str] = None
    reason: str = "Model has not been trained"


@dataclass
class ModelBundle:
    logistic: object | None
    forest: object | None
    metrics: ModelMetrics


_MODELS: Dict[str, ModelBundle] = {}


def _close_series(df: pd.DataFrame) -> pd.Series:
    for name in ("close", "c", "Close", "last", "trade_price"):
        if name in df.columns:
            s = pd.to_numeric(df[name], errors="coerce")
            if s.notna().any():
                return s
    return pd.Series(index=df.index, dtype=float)


def _column(df: pd.DataFrame, names: Iterable[str], default: float = 0.0) -> pd.Series:
    for name in names:
        if name in df.columns:
            return pd.to_numeric(df[name], errors="coerce")
    return pd.Series(default, index=df.index, dtype=float)


def _session_key(index: pd.Index) -> pd.Series:
    """Return New York trading-date keys aligned to the input index."""
    if isinstance(index, pd.DatetimeIndex):
        idx = index
        try:
            idx = idx.tz_localize("UTC") if idx.tz is None else idx.tz_convert("UTC")
            values = idx.tz_convert("America/New_York").strftime("%Y-%m-%d")
            return pd.Series(values, index=index, dtype="object")
        except Exception:
            pass
    return pd.Series("session", index=index, dtype="object")


def _regular_session_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Restrict timestamped equity bars to 09:30-16:00 New York time."""
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return pd.DataFrame() if df is None else df.copy()
    frame = df.copy().sort_index()
    if not isinstance(frame.index, pd.DatetimeIndex):
        return frame
    try:
        idx_utc = frame.index.tz_localize("UTC") if frame.index.tz is None else frame.index.tz_convert("UTC")
        idx_et = idx_utc.tz_convert("America/New_York")
        minute_of_day = idx_et.hour * 60 + idx_et.minute
        regular = (
            (minute_of_day >= 9 * 60 + 30)
            & (minute_of_day <= 16 * 60)
            & (idx_et.weekday < 5)
        )
        return frame.loc[regular].copy()
    except Exception:
        return frame


def _group_ewm(series: pd.Series, sessions: pd.Series, span: int) -> pd.Series:
    return series.groupby(sessions, group_keys=False).apply(
        lambda group: group.ewm(span=span, adjust=False).mean()
    ).reindex(series.index)


def _group_rolling(series: pd.Series, sessions: pd.Series, window: int, fn: str) -> pd.Series:
    grouped = series.groupby(sessions, group_keys=False)
    if fn == "sum":
        return grouped.apply(lambda group: group.rolling(window).sum()).reindex(series.index)
    if fn == "median":
        return grouped.apply(lambda group: group.rolling(window).median()).reindex(series.index)
    if fn == "std":
        return grouped.apply(lambda group: group.rolling(window).std()).reindex(series.index)
    raise ValueError(f"Unsupported rolling function: {fn}")


def _feature_frame(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return pd.DataFrame(columns=FEATURE_NAMES)

    frame = _regular_session_frame(df)
    close = _close_series(frame)
    if close.empty:
        return pd.DataFrame(columns=FEATURE_NAMES)

    open_ = _column(frame, ("open", "o"))
    high = _column(frame, ("high", "h"))
    low = _column(frame, ("low", "l"))
    volume = _column(frame, ("volume", "v", "vol"))

    sessions = _session_key(frame.index)
    ema9 = _group_ewm(close, sessions, 9)
    ema20 = _group_ewm(close, sessions, 20)
    ema50 = _group_ewm(close, sessions, 50)

    feed_vwap = _column(frame, ("vwap", "vw"), default=np.nan)
    if not feed_vwap.notna().any():
        typical = (high + low + close) / 3.0
        price_volume = typical * volume
        cumulative_pv = price_volume.groupby(sessions).cumsum()
        cumulative_volume = volume.groupby(sessions).cumsum().replace(0, np.nan)
        feed_vwap = cumulative_pv / cumulative_volume

    five_volume = _group_rolling(volume, sessions, 5, "sum")
    shifted_five = five_volume.groupby(sessions).shift(5)
    prior_five_volume = _group_rolling(shifted_five, sessions, 20, "median")
    rvol = five_volume / prior_five_volume.replace(0, np.nan)
    dollar_volume = _group_rolling(close * volume, sessions, 5, "sum")

    rsi = _column(frame, ("rsi",), default=np.nan)
    if not rsi.notna().any():
        delta = close.groupby(sessions).diff()
        gains = _group_rolling(delta.clip(lower=0), sessions, 14, "sum") / 14.0
        losses = _group_rolling(-delta.clip(upper=0), sessions, 14, "sum") / 14.0
        rs = gains / losses.replace(0, np.nan)
        rsi = 100.0 - (100.0 / (1.0 + rs))

    adx = _column(frame, ("adx",), default=0.0)

    features = pd.DataFrame(index=frame.index)
    features["ret_1"] = close.groupby(sessions).pct_change(1)
    features["ret_3"] = close.groupby(sessions).pct_change(3)
    features["ret_5"] = close.groupby(sessions).pct_change(5)
    features["ema_9_20"] = (ema9 - ema20) / close.replace(0, np.nan)
    features["ema_20_50"] = (ema20 - ema50) / close.replace(0, np.nan)
    features["vwap_distance"] = (close - feed_vwap) / feed_vwap.replace(0, np.nan)
    features["rvol_5m_log"] = np.log1p(rvol.clip(lower=0.0, upper=20.0))
    features["dollar_volume_5m_log"] = np.log1p(dollar_volume.clip(lower=0.0))
    features["range_pct"] = (high - low).abs() / close.replace(0, np.nan)
    features["rsi_scaled"] = (rsi - 50.0) / 50.0
    features["adx_scaled"] = adx.clip(lower=0.0, upper=60.0) / 60.0
    one_bar_returns = close.groupby(sessions).pct_change()
    features["volatility_20"] = _group_rolling(one_bar_returns, sessions, 20, "std")

    return (
        features[list(FEATURE_NAMES)]
        .replace([np.inf, -np.inf], np.nan)
        .astype(float)
    )


def _training_data(
    df: pd.DataFrame,
    *,
    horizon_bars: int,
    label_threshold_bps: float,
) -> Tuple[pd.DataFrame, pd.Series]:
    features = _feature_frame(df)
    close = _close_series(df).reindex(features.index)
    threshold = float(label_threshold_bps) / 10_000.0
    sessions = _session_key(features.index)
    future_close = close.shift(-horizon_bars)
    future_session = sessions.shift(-horizon_bars)
    same_session = sessions.eq(future_session)
    forward_return = (future_close / close - 1.0).where(same_session)

    labels = pd.Series(np.nan, index=features.index, dtype=float)
    labels.loc[forward_return > threshold] = 1.0
    labels.loc[forward_return < -threshold] = 0.0

    valid = features.notna().all(axis=1) & labels.notna()
    X = features.loc[valid].copy()
    y = labels.loc[valid].astype(int)
    return X, y


def _chronological_split(
    X: pd.DataFrame,
    y: pd.Series,
    test_fraction: float = 0.25,
    purge_bars: int = 5,
):
    """Chronological holdout with a purge gap to prevent label overlap leakage."""
    if len(X) != len(y):
        raise ValueError("Feature and label lengths do not match")
    n = len(X)
    min_test = int(getattr(config, "MODEL_MIN_TEST_SAMPLES", 40))
    test_n = max(min_test, int(round(n * test_fraction)))
    test_start = n - test_n
    train_end = max(0, test_start - max(0, int(purge_bars)))
    if train_end < 120 or test_n < min_test:
        return None
    return X.iloc[:train_end], X.iloc[test_start:], y.iloc[:train_end], y.iloc[test_start:]


def _safe_metric(fn, *args, default: float = 0.0, **kwargs) -> float:
    try:
        value = fn(*args, **kwargs)
        return float(value)
    except Exception:
        return float(default)


def _quality_weight(metrics: ModelMetrics) -> float:
    sample_factor = float(np.clip((metrics.train_samples - 120) / 600.0, 0.0, 1.0))
    brier_factor = float(np.clip((0.28 - metrics.brier) / 0.10, 0.0, 1.0))
    balanced_factor = float(np.clip((metrics.balanced_accuracy - 0.50) / 0.15, 0.0, 1.0))
    precision_factor = float(np.clip((metrics.precision - 0.48) / 0.20, 0.0, 1.0))
    return float(np.clip(sample_factor * (0.35 * brier_factor + 0.35 * balanced_factor + 0.30 * precision_factor), 0.0, 1.0))


def _fit_ticker(ticker: str, df: pd.DataFrame) -> ModelBundle:
    horizon = int(getattr(config, "MODEL_HORIZON_BARS", 5))
    cost_bps = float(getattr(config, "MODEL_LABEL_THRESHOLD_BPS", 12.0))
    X, y = _training_data(df, horizon_bars=horizon, label_threshold_bps=cost_bps)

    metrics = ModelMetrics(
        horizon_bars=horizon,
        label_threshold_bps=cost_bps,
        reason="Insufficient training data",
    )

    if not SKLEARN_AVAILABLE:
        metrics.reason = "scikit-learn is unavailable"
        return ModelBundle(None, None, metrics)

    if len(X) < int(getattr(config, "MODEL_MIN_SAMPLES", 220)) or y.nunique() < 2:
        metrics.train_samples = int(len(X))
        metrics.reason = f"Need more labeled samples ({len(X)})"
        return ModelBundle(None, None, metrics)

    session_count = int(_session_key(X.index).nunique())
    min_sessions = int(getattr(config, "MODEL_MIN_SESSIONS", 8))
    if session_count < min_sessions:
        metrics.train_samples = int(len(X))
        metrics.reason = f"Need at least {min_sessions} distinct market sessions ({session_count} available)"
        return ModelBundle(None, None, metrics)

    split = _chronological_split(X, y, purge_bars=horizon)
    if split is None:
        metrics.train_samples = int(len(X))
        metrics.reason = "Not enough chronological holdout data"
        return ModelBundle(None, None, metrics)

    X_train, X_test, y_train, y_test = split
    if y_train.nunique() < 2 or y_test.nunique() < 2:
        metrics.train_samples = int(len(X_train))
        metrics.test_samples = int(len(X_test))
        metrics.reason = "Chronological split contains a single class"
        return ModelBundle(None, None, metrics)

    logistic = Pipeline(
        [
            ("scale", StandardScaler()),
            (
                "model",
                LogisticRegression(
                    max_iter=800,
                    class_weight="balanced",
                    C=0.5,
                    random_state=42,
                ),
            ),
        ]
    )
    forest = RandomForestClassifier(
        n_estimators=250,
        max_depth=5,
        min_samples_leaf=8,
        max_features="sqrt",
        class_weight="balanced_subsample",
        n_jobs=1,
        random_state=42,
    )

    logistic.fit(X_train, y_train)
    forest.fit(X_train, y_train)

    p_log = logistic.predict_proba(X_test)[:, 1]
    p_rf = forest.predict_proba(X_test)[:, 1]
    raw_p = 0.65 * p_log + 0.35 * p_rf
    pred = (raw_p >= 0.5).astype(int)

    metrics.backend = "logistic+random_forest"
    metrics.train_samples = int(len(X_train))
    metrics.test_samples = int(len(X_test))
    metrics.positive_rate = float(y_test.mean())
    metrics.accuracy = _safe_metric(accuracy_score, y_test, pred)
    metrics.balanced_accuracy = _safe_metric(balanced_accuracy_score, y_test, pred)
    metrics.precision = _safe_metric(precision_score, y_test, pred, zero_division=0)
    metrics.recall = _safe_metric(recall_score, y_test, pred, zero_division=0)
    metrics.brier = _safe_metric(brier_score_loss, y_test, raw_p, default=1.0)
    metrics.quality_weight = _quality_weight(metrics)
    metrics.trained_at = datetime.now(timezone.utc).isoformat()

    min_balanced = float(getattr(config, "MODEL_MIN_BALANCED_ACCURACY", 0.52))
    max_brier = float(getattr(config, "MODEL_MAX_BRIER", 0.255))
    min_precision = float(getattr(config, "MODEL_MIN_PRECISION", 0.50))
    min_quality = float(getattr(config, "MODEL_MIN_QUALITY_WEIGHT", 0.12))

    metrics.ready = (
        metrics.balanced_accuracy >= min_balanced
        and metrics.brier <= max_brier
        and metrics.precision >= min_precision
        and metrics.quality_weight >= min_quality
    )
    metrics.reason = (
        "Validated on chronological holdout"
        if metrics.ready
        else (
            "Holdout quality below gate: "
            f"bal_acc={metrics.balanced_accuracy:.3f}, "
            f"precision={metrics.precision:.3f}, brier={metrics.brier:.3f}"
        )
    )

    return ModelBundle(logistic, forest, metrics)


def _predict_raw(bundle: ModelBundle, snapshot: pd.DataFrame) -> Optional[float]:
    if bundle.logistic is None or bundle.forest is None:
        return None
    features = _feature_frame(snapshot).dropna()
    if features.empty:
        return None
    x = features.iloc[[-1]]
    try:
        p_log = float(bundle.logistic.predict_proba(x)[0, 1])
        p_rf = float(bundle.forest.predict_proba(x)[0, 1])
        return float(np.clip(0.65 * p_log + 0.35 * p_rf, 0.0, 1.0))
    except Exception:
        return None


def _heuristic_probability(snapshot: Optional[pd.DataFrame]) -> float:
    """Conservative monitoring fallback; never represents a validated model."""
    if snapshot is None or not isinstance(snapshot, pd.DataFrame) or snapshot.empty:
        return 0.5
    features = _feature_frame(snapshot).dropna()
    if features.empty:
        return 0.5
    row = features.iloc[-1]
    signal = (
        35.0 * float(np.clip(row["ret_3"], -0.01, 0.01))
        + 25.0 * float(np.clip(row["ema_9_20"], -0.01, 0.01))
        + 20.0 * float(np.clip(row["vwap_distance"], -0.015, 0.015))
        + 0.18 * float(row["rsi_scaled"])
        + 0.12 * float(row["adx_scaled"])
    )
    # Deliberately narrow: heuristic evidence should not masquerade as 80%-99% confidence.
    return float(np.clip(0.5 + 0.08 * math.tanh(signal), 0.42, 0.58))


def train_dual_horizon_ensemble(tickers, user_id: Optional[str] = None) -> bool:
    if not isinstance(tickers, (list, tuple, set)) or not tickers:
        return False

    # Imported only for compatibility telemetry. Model feature engineering and
    # validation do not depend on broker/session state.
    try:
        from common.trading_state import trading_state
    except Exception:
        trading_state = None

    trained_any = False
    max_tickers = int(getattr(config, "MODEL_MAX_TICKERS_PER_TRAIN", 12))
    for raw_ticker in list(tickers)[:max_tickers]:
        ticker = str(raw_ticker).upper().strip()
        if not ticker:
            continue
        try:
            if get_indicator_snapshot is None:
                raise RuntimeError("indicator snapshot provider unavailable")
            try:
                train_bars = int(getattr(config, "MODEL_TRAIN_BARS", 5000))
                df = get_indicator_snapshot(ticker, minutes=train_bars, fresh=True)
            except TypeError:
                df = get_indicator_snapshot(ticker)
            bundle = _fit_ticker(ticker, df)
            _MODELS[ticker] = bundle

            metrics = bundle.metrics
            if trading_state is not None:
                trading_state.model_accuracy[ticker] = float(metrics.balanced_accuracy)
                trading_state.model_sample_count[ticker] = int(metrics.train_samples + metrics.test_samples)
            trained_any = trained_any or metrics.ready

            level = "info" if metrics.ready else "warning"
            logger.deduped_log(
                level,
                f"Model {ticker}: {'READY' if metrics.ready else 'NOT READY'} | "
                f"bal_acc={metrics.balanced_accuracy:.3f} precision={metrics.precision:.3f} "
                f"brier={metrics.brier:.3f} n={metrics.train_samples + metrics.test_samples}",
                cooldown_sec=300,
            )
        except Exception as exc:
            logger.warning(f"Model training failed for {ticker}: {exc}")
            _MODELS[ticker] = ModelBundle(None, None, ModelMetrics(reason=str(exc)))
            if trading_state is not None:
                trading_state.model_accuracy[ticker] = 0.0
                trading_state.model_sample_count[ticker] = 0

    if trading_state is not None:
        trading_state.models_trained = bool(trained_any)
    return bool(trained_any)


def retrain_meta_model() -> None:
    # Deliberately no fake stacked model. The approval layer reads honest holdout metrics.
    return None


def predict_blended_proba(
    ticker: str,
    snapshot: Optional[pd.DataFrame] = None,
    alpha: Optional[float] = None,
) -> float:
    ticker = str(ticker or "").upper().strip()
    if snapshot is None and get_indicator_snapshot is not None:
        try:
            snapshot = get_indicator_snapshot(ticker, minutes=180, fresh=False)
        except Exception:
            snapshot = None

    bundle = _MODELS.get(ticker)
    if bundle is None:
        return _heuristic_probability(snapshot)

    raw = _predict_raw(bundle, snapshot) if snapshot is not None else None
    if raw is None:
        return _heuristic_probability(snapshot)

    # Shrink every estimate toward 0.5 according to out-of-sample quality.
    weight = float(np.clip(bundle.metrics.quality_weight, 0.0, 1.0))
    probability = 0.5 + (raw - 0.5) * weight
    return float(np.clip(probability, 0.01, 0.99))


def predict_weighted_proba(ticker: str) -> float:
    return predict_blended_proba(ticker)


def get_model_info(ticker: str) -> dict:
    ticker = str(ticker or "").upper().strip()
    bundle = _MODELS.get(ticker)
    if bundle is None:
        return asdict(ModelMetrics(reason="No trained model for ticker"))
    return asdict(bundle.metrics)


# Compatibility helpers retained for old imports. They no longer train a separate,
# conflicting model stack.
def load_pooled_models(dir_path: str | None = None) -> int:
    return 0


def pooled_tree_proba(snapshot: pd.DataFrame | None) -> float | None:
    return None


def fit_and_save_all(X_train, y_train, save_dir: str):
    raise RuntimeError("Deprecated: use train_dual_horizon_ensemble() as the single model pipeline")


def load_all(save_dir: str):
    return {}


def ensemble_proba(models: dict, X) -> np.ndarray:
    probs = [m.predict_proba(X)[:, 1] for m in models.values() if hasattr(m, "predict_proba")]
    if not probs:
        return np.full(len(X), 0.5, dtype=float)
    return np.mean(np.vstack(probs), axis=0)
