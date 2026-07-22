# common/utils/redis_cache.py

import os
import json
import hashlib
from typing import Optional

import pandas as pd
import redis
from urllib.parse import urlparse

from common.config import config
from common.api_manager import api
from common.utils.logger import logger

# Unified, cached factory used across the app
_cached_client: Optional[redis.Redis] = None

def get_redis_client() -> Optional[redis.Redis]:
    """
    Lazily create and cache a Redis client that works with redis:// and rediss:// (Upstash).
    Re-pings on each call; if the cached client is dead, it will reconnect.
    """
    global _cached_client
    # Reuse if alive
    if _cached_client is not None:
        try:
            _cached_client.ping()
            return _cached_client
        except Exception:
            _cached_client = None  # force rebuild

    # Build fresh
    client = _build_redis_client()
    _cached_client = client
    return client

def _build_redis_client() -> Optional[redis.Redis]:
    """
    Create a Redis client that works for both redis:// and rediss:// (Upstash).
    This version avoids the `ssl=` kwarg so it's compatible everywhere.
    TLS is enabled automatically when using rediss://.
    Returns None if REDIS_URL is missing or connection fails.
    """
    url = os.getenv("REDIS_URL")
    if not url:
        print("⚠️ REDIS_URL not set.")
        return None
    try:
        client = redis.Redis.from_url(
            url,
            decode_responses=True,
            socket_connect_timeout=5,
            socket_timeout=5,
        )
        client.ping()
        print("✅ Redis connected.")
        return client
    except Exception as e:
        print(f"❌ Redis connection failed: {e}")
        return None

class RedisCache:
    """
    JSON cache wrapper. `get()` returns python objects (via json.loads) or None.
    `set()` stores JSON-serialized values with TTL.
    """

    def __init__(self, redis_client: Optional[redis.Redis]):
        self.client = redis_client
        self.enabled = redis_client is not None

    def make_key(self, prefix: str, payload, user_id: Optional[str] = None) -> str:
        raw = json.dumps(payload, sort_keys=True) if not isinstance(payload, str) else payload
        uid = user_id or getattr(config, "USER_ID", "global")
        digest = hashlib.sha256(raw.encode()).hexdigest()
        return f"{uid}:{prefix}:{digest}"

    def get(self, key: str):
        if not self.enabled:
            return None
        try:
            value = self.client.get(key)
            if value:
                # Debug prints can get noisy in workers—keep short.
                # print(f"📥 Redis HIT: {key}")
                return json.loads(value)
            # print(f"📭 Redis MISS: {key}")
            return None
        except Exception as e:
            print(f"❌ Redis get failed: {e}")
            return None

    def set(self, key: str, value, ttl_seconds: int = 3600) -> None:
        if not self.enabled:
            return
        try:
            self.client.setex(key, ttl_seconds, json.dumps(value))
            # print(f"📤 Redis SET: {key} (TTL: {ttl_seconds}s)")
        except Exception as e:
            print(f"❌ Redis set failed: {e}")

# Global cache instance
_client = get_redis_client()
redis_cache = RedisCache(_client)


# add near top if not present:
import pandas as pd
from common.utils.logger import logger

def get_enhanced_data(symbol: str, limit: int = 500, timeframe: str = "1Min") -> pd.DataFrame:
    """
    Safe market-data accessor for model training / features.
    - Initializes/uses the shared Alpaca client.
    - Returns an empty DataFrame if client is unavailable or API fails.
    - Normalizes columns to: ['timestamp','open','high','low','close','volume'].
    """
    try:
        from common import api_manager
        client = api_manager.get_api() or api_manager.initialize_api()
        if client is None or not hasattr(client, "get_bars"):
            # No client → safe fallback
            return pd.DataFrame()

        resp = api_manager.safe_api_call(client.get_bars, symbol, timeframe, limit=limit)
        if not resp:
            return pd.DataFrame()

        # Normalize to DataFrame
        try:
            df = resp.df if hasattr(resp, "df") else pd.DataFrame(resp)
        except Exception:
            df = pd.DataFrame()

        if df is None or df.empty:
            return pd.DataFrame()

        # If MultiIndex (symbol, timestamp), flatten
        if isinstance(df.index, pd.MultiIndex):
            df = df.reset_index()

        # Standardize columns
        rename_map = {
            "t": "timestamp", "time": "timestamp", "timestamp": "timestamp",
            "o": "open", "open": "open",
            "h": "high", "high": "high",
            "l": "low",  "low": "low",
            "c": "close","close": "close",
            "v": "volume","volume": "volume",
        }
        for src, dst in list(rename_map.items()):
            if src in df.columns and (dst not in df.columns or src == dst):
                df = df.rename(columns={src: dst})

        # Keep only expected cols if they exist
        wanted = ["timestamp", "open", "high", "low", "close", "volume"]
        cols = [c for c in wanted if c in df.columns]
        df = df[cols].copy()

        return df

    except Exception as e:
        logger.warning(f"⚠️ Failed to fetch enhanced data for {symbol}: {e}")
        return pd.DataFrame()
