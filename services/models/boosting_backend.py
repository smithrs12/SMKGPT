# services/models/boosting_backend.py
from __future__ import annotations
import numpy as np

# Try XGBoost first (optional)
try:
    import xgboost as xgb  # type: ignore
    XGB_AVAILABLE = True
except Exception:
    xgb = None  # type: ignore
    XGB_AVAILABLE = False

# Fallback: sklearn (always available in your repo)
from sklearn.ensemble import GradientBoostingClassifier, GradientBoostingRegressor


class BoostedClassifier:
    """
    Unified boosting classifier:
      - Uses XGBoost if installed
      - Falls back to sklearn.ensemble.GradientBoostingClassifier otherwise
    Exposes .fit, .predict, .predict_proba
    """
    def __init__(self, random_state: int = 42):
        if XGB_AVAILABLE:
            self.model = xgb.XGBClassifier(
                n_estimators=400,
                max_depth=4,
                learning_rate=0.05,
                subsample=0.9,
                colsample_bytree=0.9,
                tree_method="hist",
                objective="binary:logistic",
                eval_metric="logloss",
                n_jobs=0,
                random_state=random_state,
            )
            self.backend = "xgboost"
        else:
            # sklearn GBDT as a compatible fallback
            self.model = GradientBoostingClassifier(
                n_estimators=400,
                max_depth=3,
                learning_rate=0.05,
                subsample=0.9,
                random_state=random_state,
            )
            self.backend = "sklearn_gbdt"

    def fit(self, X, y):
        return self.model.fit(X, y)

    def predict(self, X):
        return self.model.predict(X)

    def predict_proba(self, X):
        if hasattr(self.model, "predict_proba"):
            return self.model.predict_proba(X)
        # very rare fallback; synthesize a probability
        pred = self.model.predict(X)
        pred = np.asarray(pred, dtype=float)
        return np.vstack([1.0 - pred, pred]).T


class BoostedRegressor:
    """
    Unified boosting regressor (optional, in case your ensemble uses regression)
      - Uses XGBoost if installed
      - Falls back to sklearn.ensemble.GradientBoostingRegressor otherwise
    Exposes .fit, .predict
    """
    def __init__(self, random_state: int = 42):
        if XGB_AVAILABLE:
            self.model = xgb.XGBRegressor(
                n_estimators=400,
                max_depth=4,
                learning_rate=0.05,
                subsample=0.9,
                colsample_bytree=0.9,
                tree_method="hist",
                objective="reg:squarederror",
                n_jobs=0,
                random_state=random_state,
            )
            self.backend = "xgboost"
        else:
            self.model = GradientBoostingRegressor(
                n_estimators=400,
                max_depth=3,
                learning_rate=0.05,
                subsample=0.9,
                random_state=random_state,
            )
            self.backend = "sklearn_gbdt"

    def fit(self, X, y):
        return self.model.fit(X, y)

    def predict(self, X):
        return self.model.predict(X)
