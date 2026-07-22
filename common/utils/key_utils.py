# common/utils/key_utils.py
import os
from typing import Optional, Iterable

def _current_user_id(default: str = "default_user") -> str:
    """
    Resolve the active user id.
    Priority: config.USER_ID (if importable) -> env USER_SESSION_ID -> env USER_ID -> default.
    """
    try:
        # Avoid circular import at module load; import inside function.
        from common.config import config  # type: ignore
        uid = getattr(config, "USER_ID", None)
        if uid:
            return str(uid)
    except Exception:
        pass

    return (
        os.getenv("USER_SESSION_ID")
        or os.getenv("USER_ID")
        or default
    )

def _clean_parts(parts: Iterable[Optional[str]]) -> list[str]:
    out: list[str] = []
    for p in parts:
        if p is None:
            continue
        s = str(p).strip()
        if not s:
            continue
        out.append(s)
    return out

def redis_key(suffix: str, *parts: Optional[str], user_id: Optional[str] = None) -> str:
    """
    Build a namespaced Redis key consistently across the codebase.

    Examples:
        redis_key("mode")
          -> "user:<UID>:mode"

        redis_key("COOLDOWN", "AAPL", user_id="bob")
          -> "user:bob:COOLDOWN:AAPL"
    """
    uid = (user_id or _current_user_id()).strip()
    tail_parts = _clean_parts((suffix, *parts))
    tail = ":".join(tail_parts) if tail_parts else "misc"
    return f"user:{uid}:{tail}"
