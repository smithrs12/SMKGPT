from typing import Optional, Dict
from common.utils.redis_cache import get_redis_client

PROVIDERS_HASH = "providers"  # stored under user:{uid}:providers

def _norm_uid(user_id: Optional[str]) -> str:
    return (user_id or "").strip().lower()

def _hkey(user_id: str) -> str:
    return f"user:{_norm_uid(user_id)}:{PROVIDERS_HASH}"

def _to_bool_str(v) -> str:
    """Normalize truthy/falsey values into 'true'/'false' strings for storage."""
    if v is True:
        return "true"
    if isinstance(v, str) and v.strip().lower() in {"1", "true", "yes", "y", "on"}:
        return "true"
    return "false"

def _from_bool_str(s: Optional[str]) -> str:
    """Return 'true' or 'false' given a stored string (default false)."""
    return "true" if str(s or "").strip().lower() in {"1", "true", "yes", "y", "on"} else "false"

def load_providers(user_id: str) -> Dict[str, str]:
    """
    Returns a dict with normalized fields:
      - enable_news: "true"/"false"
      - enable_sentiment: "true"/"false"
      - newsapi_key: (string or absent)
      - finnhub_api_key: (string or absent)
    """
    r = get_redis_client()
    uid = _norm_uid(user_id)
    if not (r and uid):
        return {}
    try:
        h = r.hgetall(_hkey(uid)) or {}
        h["enable_news"] = _from_bool_str(h.get("enable_news"))
        h["enable_sentiment"] = _from_bool_str(h.get("enable_sentiment"))
        # keys may or may not exist; leave them as-is if present
        return h
    except Exception:
        return {}

def save_providers(user_id: str, allow_clear: bool = True, **fields) -> bool:
    """
    Save provider settings. Booleans are stored as 'true'/'false'.
    If allow_clear=True and a key field is an empty string, it will be removed.
    Recognized key fields: 'newsapi_key', 'finnhub_api_key'
    """
    r = get_redis_client()
    uid = _norm_uid(user_id)
    if not (r and uid and fields):
        return False

    to_write: Dict[str, str] = {}
    to_delete = []

    for k, v in fields.items():
        if k in {"enable_news", "enable_sentiment"}:
            to_write[k] = _to_bool_str(v)
        elif k in {"newsapi_key", "finnhub_api_key"}:
            if v is None:
                # None means "don't touch existing"
                continue
            vs = str(v).strip()
            if allow_clear and vs == "":
                to_delete.append(k)
            else:
                to_write[k] = vs
        else:
            # store any additional string fields if provided
            if v is not None:
                to_write[k] = str(v).strip()

    try:
        pipe = r.pipeline()
        if to_write:
            pipe.hset(_hkey(uid), mapping=to_write)
        if to_delete:
            pipe.hdel(_hkey(uid), *to_delete)
        pipe.execute()
        return True
    except Exception:
        return False

# ---------- Convenience helpers (avoid duplicating logic elsewhere) ----------

def is_news_enabled(user_id: str) -> bool:
    return load_providers(user_id).get("enable_news", "false") == "true"

def is_sentiment_enabled(user_id: str) -> bool:
    return load_providers(user_id).get("enable_sentiment", "false") == "true"

def get_provider_key(user_id: str, name: str) -> Optional[str]:
    """
    Fetch a single provider secret (e.g., 'newsapi_key' or 'finnhub_api_key').
    Returns None if not set.
    """
    h = load_providers(user_id)
    v = h.get(name)
    return v if (v and v.strip()) else None
