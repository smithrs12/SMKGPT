# common/utils/news_client.py
import os, json, requests
from urllib.parse import urlencode
from common.utils.redis_cache import get_redis_client
from common.utils.providers import load_providers

DEFAULT_TTL = 600
REQ_TIMEOUT = 8

def _ck(user_id: str, path: str, params: dict) -> str:
    q = urlencode(sorted((params or {}).items()))
    return f"newsapi:{user_id}:{path}?{q}"

def newsapi_get_json(user_id: str, path: str, params: dict, *,
                     ttl: int = DEFAULT_TTL,
                     base_url: str = "https://newsapi.org/v2"):
    """
    Optional NewsAPI (newsapi.org) call with caching.
    Returns None if disabled or no key. Serves cache on 429/errors when possible.
    """
    r = get_redis_client()
    prov = load_providers(user_id)
    if prov.get("enable_news", "false") != "true":
        return None

    token = prov.get("newsapi_key") or os.getenv("NEWS_API_KEY", "")
    if not token:
        if r and ttl:
            hit = r.get(_ck(user_id, path, params))
            return json.loads(hit) if hit else None
        return None

    # serve cache
    key = _ck(user_id, path, params)
    if r and ttl:
        hit = r.get(key)
        if hit:
            try:
                return json.loads(hit)
            except Exception:
                pass

    url = f"{base_url.rstrip('/')}/{path.lstrip('/')}"
    headers = {"X-Api-Key": token}
    try:
        resp = requests.get(url, params=(params or {}), headers=headers, timeout=REQ_TIMEOUT)
        if resp.status_code == 429:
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
