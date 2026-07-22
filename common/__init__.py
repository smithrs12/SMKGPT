"""Shared trading package.

Submodules are loaded lazily so lightweight utilities such as signal scoring and
risk sizing can be imported without booting broker, Redis, or UI dependencies.
"""
from __future__ import annotations

from importlib import import_module

__all__ = [
    "ensemble_model",
    "train_dual_horizon_ensemble",
    "retrain_meta_model",
    "predict_weighted_proba",
]


def __getattr__(name: str):
    if name in __all__:
        module = import_module(".ensemble_model", __name__)
        return module if name == "ensemble_model" else getattr(module, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
