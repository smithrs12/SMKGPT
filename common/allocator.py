# common/allocator.py
from __future__ import annotations
import math, json
from typing import Dict, List
from common.utils.redis_cache import get_redis_client
from common.config import config

class BanditAllocator:
    def __init__(self, user_id: str):
        self.user_id = user_id
        self.rc = get_redis_client()
        self.key = f"user:{user_id}:bandit_ucb1"

    def _load(self) -> Dict[str, Dict[str, float]]:
        if not self.rc:
            return {}
        raw = self.rc.get(self.key)
        return json.loads(raw) if raw else {}

    def _save(self, state: Dict[str, Dict[str, float]]) -> None:
        if self.rc:
            self.rc.set(self.key, json.dumps(state, separators=(",", ":")))

    def select_weights(self, arms: List[str]) -> Dict[str, float]:
        st = self._load()
        total_n = sum(int(st.get(a, {}).get("n", 0)) for a in arms) + 1
        scores = {}
        for a in arms:
            info = st.get(a, {"n": 0, "r": 0.0})
            n = int(info["n"])
            r = float(info["r"])  # avg reward
            bonus = math.sqrt(2.0 * math.log(total_n) / (n + 1))  # exploration
            scores[a] = r + bonus
        s = sum(scores.values()) or 1.0
        return {a: scores[a] / s for a in arms}

    def update_reward(self, arm: str, reward: float) -> None:
        st = self._load()
        info = st.get(arm, {"n": 0, "r": 0.0})
        n = int(info["n"])
        r = float(info["r"])
        new_r = (r * n + reward) / (n + 1)
        st[arm] = {"n": n + 1, "r": new_r}
        self._save(st)
