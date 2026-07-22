from __future__ import annotations

"""Compatibility layer for the single model pipeline in common.ensemble_model.

Legacy code imports `ensemble_model` from this module. Keeping one source of
truth prevents the web app, worker and execution layer from reporting different
probabilities for the same ticker.
"""

from typing import List, Optional

from common import ensemble_model as ensemble_module


class EnsembleModelAdapter:
    def predict_weighted_proba(self, ticker: str) -> float:
        return float(ensemble_module.predict_weighted_proba(ticker))

    def predict_blended_proba(self, ticker: str, snapshot=None, alpha=None) -> float:
        return float(ensemble_module.predict_blended_proba(ticker, snapshot=snapshot, alpha=alpha))

    def train_dual_horizon_ensemble(self, tickers: List[str], user_id: Optional[str] = None) -> bool:
        return bool(ensemble_module.train_dual_horizon_ensemble(tickers, user_id=user_id))

    def retrain_meta_model(self) -> None:
        ensemble_module.retrain_meta_model()

    def get_model_info(self, ticker: str) -> dict:
        return ensemble_module.get_model_info(ticker)

    def train_and_save_base_learners(self, tickers: List[str], models_dir: Optional[str] = None) -> bool:
        # Separate pooled learners were removed because they used a different
        # feature schema and could not be validated consistently.
        return bool(ensemble_module.train_dual_horizon_ensemble(tickers))


ensemble_model = EnsembleModelAdapter()


def train_all_models(tickers: List[str], user_id: Optional[str] = None) -> bool:
    return ensemble_model.train_dual_horizon_ensemble(tickers, user_id=user_id)


def train_and_save_base_learners(tickers: List[str], models_dir: Optional[str] = None) -> bool:
    return ensemble_model.train_and_save_base_learners(tickers, models_dir=models_dir)
