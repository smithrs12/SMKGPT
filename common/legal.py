# common/legal.py
from datetime import datetime
from typing import Optional, Dict, Any

try:
    from common.utils.redis_cache import get_redis_client
except Exception:
    get_redis_client = lambda: None  # noqa: E731

LEGAL_HASH_KEY = "user:{uid}:legal"

def user_has_legal_consent(uid: str) -> bool:
    rc = get_redis_client()
    try:
        h = rc.hgetall(LEGAL_HASH_KEY.format(uid=uid)) if rc else {}
        return str(h.get("accepted", "false")).lower() in ("1", "true", "yes", "on")
    except Exception:
        return False

def record_legal_consent(uid: str, version: str = "1.0", ip: Optional[str] = None) -> bool:
    rc = get_redis_client()
    if not rc:
        return False
    try:
        payload: Dict[str, Any] = {
            "accepted": "true",
            "version": version,
            "ts": datetime.utcnow().isoformat(timespec="seconds"),
        }
        if ip:
            payload["ip"] = ip
        rc.hset(LEGAL_HASH_KEY.format(uid=uid), mapping=payload)
        return True
    except Exception:
        return False
