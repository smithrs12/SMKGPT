# common/utils/finnhub_client.py
import os, json, requests
from urllib.parse import urlencode
from common.utils.redis_cache import get_redis_client
from common.utils.providers import load_providers

DEFAULT_TTL = 300
REQ_TIMEOUT = 8

def _ck(user_id: str, endpoint: str, params: dict) -> str:
    # stable cache key ignoring token
    q = urlencode(sorted((params or {}).items()))
    return f"finnhub:{user_id}:{endpoint}?{q}"

def finnhub_get_json(user_id: str, endpoint: str, params: dict, *, ttl: int = DEFAULT_TTL,
                     base_url: str = "https://finnhub.io/api/v1"):
    """
    Optional Finnhub call with caching. If user disabled or no key, returns None (caller should handle).
    Falls back to env FINNHUB_API_KEY if user didn’t provide one. No retries; serves cache when available.
    """
    r = get_redis_client()
    prov = load_providers(user_id)
    if prov.get("enable_news", "false") != "true" and prov.get("enable_sentiment", "false") != "true":
        # If neither feature that uses Finnhub is enabled, skip calls entirely.
        return None

    token = prov.get("finnhub_api_key") or os.getenv("FINNHUB_API_KEY", "")
    if not token:
        # No key available; try cache or return None
        if r and ttl:
            hit = r.get(_ck(user_id, endpoint, params))
            return json.loads(hit) if hit else None
        return None

    # serve cache
    key = _ck(user_id, endpoint, params)
    if r and ttl:
        hit = r.get(key)
        if hit:
            try:
                return json.loads(hit)
            except Exception:
                pass

    url = f"{base_url.rstrip('/')}/{endpoint.lstrip('/')}"
    q = dict(params or {})
    q["token"] = token
    try:
        resp = requests.get(url, params=q, timeout=REQ_TIMEOUT)
        if resp.status_code == 429:
            # rate-limited -> serve cache if any
            if r and ttl:
                hit = r.get(key)
                return json.loads(hit) if hit else None
            return None
        resp.raise_for_status()
        data = resp.json()
        if r and ttl:
            r.setex(key, ttl, json.dumps(data))
        return data
    except Exception:
        if r and ttl:
            hit = r.get(key)
            return json.loads(hit) if hit else None
        return None
