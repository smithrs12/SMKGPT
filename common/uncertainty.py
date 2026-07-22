# common/uncertainty.py
from __future__ import annotations
from typing import Optional, Tuple
import numpy as np
from sklearn.calibration import CalibratedClassifierCV

class ProbCalibrator:
    """
    Wraps an existing sklearn-compatible classifier with sigmoid calibration.
    """
    def __init__(self, base_estimator):
        self.base = base_estimator
        self.cal = None

    def fit_with_calibration(self, X: np.ndarray, y: np.ndarray) -> None:
        self.cal = CalibratedClassifierCV(self.base, method="sigmoid", cv=3)
        self.cal.fit(X, y)

    def predict_proba(self, X: np.ndarray) -> np.ndarray:
        if self.cal:
            return self.cal.predict_proba(X)
        return self.base.predict_proba(X)
