# common/user_credentials.py

import os
import json
from urllib.parse import urlparse

import redis


def _get_redis_client():
    """Return a Redis client or None. Handles redis:// and rediss://."""
    url = os.getenv("REDIS_URL")
    if not url:
        return None
    try:
        parsed = urlparse(url)
        r = redis.Redis.from_url(url, decode_responses=True)
        r.ping()
        return r
    except Exception:
        return None


def get_user_alpaca_keys(user_id: str, mode: str = "paper"):
    """
    Retrieve Alpaca credentials for a specific user.

    Priority:
      1) Redis hash:  user:{user_id}:alpaca
         fields: api_key_paper, secret_key_paper, api_key_live, secret_key_live
      2) Environment variables (PAPER or LIVE)

    mode: "paper" | "live"
    Returns: (api_key, secret_key, base_url) or (None, None, None) if unavailable.
    """
    mode = (mode or "paper").lower()
    r = _get_redis_client()

    # --- Try consolidated Redis hash first ---
    if r:
        try:
            h = r.hgetall(f"user:{user_id}:alpaca") or {}
            if mode == "paper":
                api_key = (h.get("api_key_paper") or "").strip()
                secret_key = (h.get("secret_key_paper") or "").strip()
                base_url = "https://paper-api.alpaca.markets"
            else:
                api_key = (h.get("api_key_live") or "").strip()
                secret_key = (h.get("secret_key_live") or "").strip()
                base_url = "https://api.alpaca.markets"

            if api_key and secret_key:
                return api_key, secret_key, base_url
        except Exception:
            # fall through to env
            pass

        # --- Legacy per-key layout support (optional) ---
        try:
            # e.g. ALPACA_API_KEY:{user_id}, etc. (your older pattern)
            api_key = r.get(f"ALPACA_API_KEY:{user_id}")
            secret_key = r.get(f"ALPACA_SECRET_KEY:{user_id}")
            base_url = r.get(f"ALPACA_BASE_URL:{user_id}")
            if api_key and secret_key and base_url:
                return api_key, secret_key, base_url
        except Exception:
            pass

    # --- Environment fallback ---
    if mode == "paper":
        api_key = os.getenv("ALPACA_PAPER_API_KEY")
        secret_key = os.getenv("ALPACA_PAPER_SECRET_KEY")
        base_url = os.getenv("ALPACA_PAPER_BASE_URL", "https://paper-api.alpaca.markets")
    else:
        api_key = os.getenv("ALPACA_LIVE_API_KEY")
        secret_key = os.getenv("ALPACA_LIVE_SECRET_KEY")
        base_url = os.getenv("ALPACA_LIVE_BASE_URL", "https://api.alpaca.markets")

    if api_key and secret_key and base_url:
        return api_key, secret_key, base_url

    # Nothing found
    print(f"❌ Missing Alpaca credentials for user '{user_id}' (mode={mode}).")
    return None, None, None


def set_user_alpaca_keys(user_id: str, *, api_key_paper=None, secret_key_paper=None,
                         api_key_live=None, secret_key_live=None):
    """
    Optional helper to persist creds into the consolidated Redis hash:
      user:{user_id}:alpaca
    """
    r = _get_redis_client()
    if not r:
        print("⚠️ No Redis available; cannot persist user alpaca keys.")
        return False

    payload = {}
    if api_key_paper is not None:
        payload["api_key_paper"] = api_key_paper
    if secret_key_paper is not None:
        payload["secret_key_paper"] = secret_key_paper
    if api_key_live is not None:
        payload["api_key_live"] = api_key_live
    if secret_key_live is not None:
        payload["secret_key_live"] = secret_key_live

    if not payload:
        return True  # nothing to write

    try:
        r.hset(f"user:{user_id}:alpaca", mapping=payload)
        return True
    except Exception as e:
        print(f"❌ Failed to save Alpaca keys for {user_id}: {e}")
        return False
