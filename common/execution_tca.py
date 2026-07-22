# common/execution_tca.py
from __future__ import annotations
import json, time
from dataclasses import dataclass, asdict
from typing import Optional
from common.config import config
from common.utils.redis_cache import get_redis_client

@dataclass
class TCAEvent:
    ts: float
    type: str          # "submit" | "fill"
    symbol: str
    side: str          # "buy" | "sell"
    qty: float
    arrival: float     # price at decision
    limit: Optional[float] = None
    fill: Optional[float] = None
    order_id: Optional[str] = None

class TCA:
    def __init__(self, user_id: str):
        self.user_id = user_id
        self.rc = get_redis_client()
        self.key = f"user:{user_id}:tca"

    @classmethod
    def for_user(cls, user_id: Optional[str] = None) -> "TCA":
        from common.config import config
        return cls(user_id or getattr(config, "USER_ID", "default"))

    def _push(self, e: TCAEvent) -> None:
        if self.rc:
            self.rc.lpush(self.key, json.dumps(asdict(e), separators=(",", ":")))
            self.rc.ltrim(self.key, 0, 2000)  # keep last 2k events

    def log_submission(self, symbol: str, side: str, qty: float, arrival: float, limit: Optional[float], order_id: Optional[str] = None):
        self._push(TCAEvent(ts=time.time(), type="submit", symbol=symbol, side=side, qty=qty, arrival=arrival, limit=limit, order_id=order_id))

    def log_fill(self, symbol: str, side: str, qty: float, arrival: float, fill: float, order_id: Optional[str] = None):
        self._push(TCAEvent(ts=time.time(), type="fill", symbol=symbol, side=side, qty=qty, arrival=arrival, fill=fill, order_id=order_id))
