# common/globals.py
import os
import redis
from urllib.parse import urlparse

from common.utils.redis_cache import RedisCache
from common.utils.key_utils import redis_key


# --- Redis Client ---
def get_redis_client():
    redis_url = os.getenv("REDIS_URL")
    if not redis_url:
        return None
    try:
        parsed = urlparse(redis_url)
        client = redis.Redis(
            host=parsed.hostname,
            port=parsed.port,
            password=parsed.password,
            ssl=use_ssl,
            # Upstash and some hosted Redis instances can need these:
            ssl_cert_reqs=None if use_ssl else None,
            decode_responses=True,
            socket_connect_timeout=5,
            socket_timeout=5,
        )
        client.ping()
        return client
    except Exception:
        return None


client = get_redis_client()
redis_cache = RedisCache(client)

# --- Lazy Imports (avoid circulars) ---
def get_config():
    from common.config import config
    return config

def get_trading_state():
    from common.trading_state import trading_state
    return trading_state

def get_market_status():
    from common.market_status_manager import MarketStatusManager
    return MarketStatusManager()

# --- Singletons ---
config = get_config()
trading_state = get_trading_state()
market_status = get_market_status()
