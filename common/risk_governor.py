# common/risk_governor.py
from __future__ import annotations
import os, json, time, math
from dataclasses import dataclass
from typing import Optional
from common.config import config
from common.utils.redis_cache import get_redis_client

def _bool(env: str, default: bool) -> bool:
    v = os.getenv(env)
    return default if v is None else v.lower() in ("1", "true", "yes", "on")

VOL_TARGET_ANNUAL = float(os.getenv("VOL_TARGET_ANNUAL", "0.12"))  # 12% annualized
DD_HALT_BPS       = int(os.getenv("DD_HALT_BPS", "300"))          # 3% halt
HALT_COOLDOWN_S   = int(os.getenv("HALT_COOLDOWN_SECONDS", "1800"))  # 30 min
USE_RISK_GOV      = _bool("RISK_GOVERNOR_ENABLED", True)

# EWMA volatility with lambda ~ 0.94 (daily); adapt for intraday scaling
LAMBDA = float(os.getenv("VOL_EWMA_LAMBDA", "0.94"))
SECONDS_PER_YEAR = 252 * 6.5 * 3600  # trading seconds ~ 252 days * 6.5h * 3600

@dataclass
class RiskState:
    peak_equity: float = 0.0
    last_equity: float = 0.0
    ewma_var: float = 0.0
    halted_until: float = 0.0

class RiskGovernor:
    def __init__(self, user_id: str):
        self.user_id = user_id or "default"
        self.rc = get_redis_client()
        self.key = f"user:{self.user_id}:risk_state"

    @classmethod
    def for_user(cls, user_id: Optional[str] = None) -> "RiskGovernor":
        return cls(user_id or getattr(config, "USER_ID", "default"))

    def _load(self) -> RiskState:
        if not self.rc:
            return RiskState()
        raw = self.rc.get(self.key)
        if not raw:
            return RiskState()
        try:
            d = json.loads(raw)
            return RiskState(**d)
        except Exception:
            return RiskState()

    def _save(self, s: RiskState) -> None:
        if self.rc:
            self.rc.set(self.key, json.dumps(s, separators=(",", ":")))

    def update_equity(self, equity: float, now: Optional[float] = None) -> None:
        s = self._load()
        now = now or time.time()
        if equity > s.peak_equity:
            s.peak_equity = equity
        s.last_equity = equity
        # drawdown check
        dd_bps = 0
        if s.peak_equity > 0:
            dd_bps = int(10000 * (s.peak_equity - equity) / s.peak_equity)
        if dd_bps >= DD_HALT_BPS:
            s.halted_until = now + HALT_COOLDOWN_S
        self._save(s)

    def is_halted(self) -> bool:
        s = self._load()
        return time.time() < s.halted_until

    def target_position_scale(self, sigma_inst_annual: float) -> float:
        """Scale exposure to hit VOL_TARGET_ANNUAL. If sigma is high, we size down."""
        if sigma_inst_annual <= 0:
            return 1.0
        return min(1.0, VOL_TARGET_ANNUAL / sigma_inst_annual)

    def permit_trade(self, symbol: str) -> bool:
        if not USE_RISK_GOV:
            return True
        return not self.is_halted()

    def on_trade(self, fill_price: float, side: str, qty: float) -> None:
        # hook for future per-trade inventory/cooldown logic
        pass
