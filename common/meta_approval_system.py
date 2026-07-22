from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional

from common import ensemble_model
from common.config import config
from common.trading_state import trading_state
from common.utils.key_utils import redis_key
from common.utils.logger import logger
from common.utils.redis_cache import redis_cache


class MetaApprovalSystem:
    """Fail-closed approval gate built on out-of-sample model metrics.

    A setup score and a model probability are separate concepts. The model is
    allowed to authorize execution only when it has a chronological holdout,
    sufficient samples and acceptable probability quality.
    """

    def __init__(self) -> None:
        self.performance_log: Dict[str, list[dict[str, Any]]] = {}

    @property
    def min_conf(self) -> float:
        return float(getattr(config, "MIN_MODEL_PROBABILITY", getattr(config, "ENSEMBLE_CONFIDENCE_THRESHOLD", 0.60)))

    @property
    def min_setup_score(self) -> float:
        return float(getattr(config, "MIN_SETUP_SCORE", 70.0))

    def evaluate_model_performance(self) -> None:
        for ticker in list(getattr(trading_state, "model_accuracy", {}) or {}):
            info = ensemble_model.get_model_info(ticker)
            entry = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                **info,
            }
            self.performance_log.setdefault(ticker, []).append(entry)
            self.performance_log[ticker] = self.performance_log[ticker][-50:]
            try:
                redis_cache.set(
                    redis_key("MODEL_PERF", ticker, user_id=config.USER_ID),
                    self.performance_log[ticker],
                    ttl_seconds=86400,
                )
            except Exception:
                pass

    def _set_reason(self, ticker: str, approved: bool, reason: str, payload: Optional[dict] = None) -> None:
        record = {
            "approved": bool(approved),
            "reason": str(reason),
            "ts": datetime.now(timezone.utc).isoformat(),
            **(payload or {}),
        }
        try:
            redis_cache.set(
                redis_key("META_APPROVAL_REASON", ticker, user_id=config.USER_ID),
                record,
                ttl_seconds=900,
            )
        except Exception:
            pass

    def get_last_reason(self, ticker: str) -> Optional[str]:
        try:
            cached = redis_cache.get(redis_key("META_APPROVAL_REASON", ticker, user_id=config.USER_ID))
            return cached.get("reason") if isinstance(cached, dict) else None
        except Exception:
            return None

    def is_model_approved(
        self,
        ticker: str,
        proba: float,
        *,
        setup_score: Optional[float] = None,
    ) -> bool:
        ticker = str(ticker or "").upper().strip()
        try:
            p = float(proba)
        except Exception:
            p = 0.5

        info = ensemble_model.get_model_info(ticker)
        ready = bool(info.get("ready", False))
        backend = str(info.get("backend", "untrained"))
        test_samples = int(info.get("test_samples", 0) or 0)
        quality_weight = float(info.get("quality_weight", 0.0) or 0.0)
        balanced_accuracy = float(info.get("balanced_accuracy", 0.0) or 0.0)
        precision = float(info.get("precision", 0.0) or 0.0)
        brier = float(info.get("brier", 1.0) or 1.0)

        reasons: list[str] = []
        if not ready:
            reasons.append(str(info.get("reason") or "model is not validated"))
        if backend in {"untrained", "heuristic"}:
            reasons.append("heuristic output cannot authorize execution")
        if test_samples < int(getattr(config, "MODEL_MIN_TEST_SAMPLES", 40)):
            reasons.append(f"only {test_samples} holdout samples")
        if quality_weight < float(getattr(config, "MODEL_MIN_QUALITY_WEIGHT", 0.12)):
            reasons.append(f"quality weight {quality_weight:.2f} is too low")
        if p < self.min_conf:
            reasons.append(f"probability {p:.2f} below {self.min_conf:.2f}")
        if setup_score is not None and float(setup_score) < self.min_setup_score:
            reasons.append(f"setup score {float(setup_score):.0f} below {self.min_setup_score:.0f}")

        approved = len(reasons) == 0
        reason = "approved" if approved else "; ".join(dict.fromkeys(reasons))
        self._set_reason(
            ticker,
            approved,
            reason,
            {
                "probability": round(p, 6),
                "setup_score": setup_score,
                "backend": backend,
                "balanced_accuracy": balanced_accuracy,
                "precision": precision,
                "brier": brier,
                "quality_weight": quality_weight,
                "test_samples": test_samples,
            },
        )

        if approved:
            logger.deduped_log(
                "info",
                f"Model approved {ticker}: p={p:.3f}, setup={float(setup_score or 0):.1f}, "
                f"bal_acc={balanced_accuracy:.3f}, brier={brier:.3f}",
                cooldown_sec=120,
            )
        else:
            logger.deduped_log("debug", f"Model rejected {ticker}: {reason}", cooldown_sec=120)
        return approved

    def is_confident_enough(
        self,
        ticker: str,
        proba: Optional[float] = None,
        *,
        snapshot=None,
        setup_score: Optional[float] = None,
    ) -> bool:
        if proba is None:
            proba = ensemble_model.predict_blended_proba(ticker, snapshot=snapshot)
        return self.is_model_approved(ticker, float(proba), setup_score=setup_score)

    def should_execute_trade(self, prediction_confidence: float) -> bool:
        try:
            return float(prediction_confidence) >= self.min_conf
        except Exception:
            return False


meta_approval_system = MetaApprovalSystem()
