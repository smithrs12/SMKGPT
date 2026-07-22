# common/market_status_manager.py

from datetime import datetime, timedelta
import pytz

from common.utils.logger import logger
from common.config import config
from common import api_manager
from common.utils.redis_cache import redis_cache
from common.utils.key_utils import redis_key


class MarketStatusManager:
    def __init__(self):
        self.market_timezone = pytz.timezone("US/Eastern")

    def _cache_get(self, key):
        try:
            if redis_cache:
                return redis_cache.get(key)
        except Exception:
            pass
        return None

    def _cache_set(self, key, value, ttl=60):
        try:
            if redis_cache:
                redis_cache.set(key, value, ttl_seconds=ttl)
        except Exception:
            pass

    def is_market_open(self) -> bool:
        """
        Prefer Alpaca clock. Cache for 60s in Redis.
        Fallback: weekday 9:30–16:00 US/Eastern.
        """
        try:
            cache_key = redis_key("MARKET_OPEN", user_id=config.USER_ID)
            cached = self._cache_get(cache_key)
            if cached is not None:
                return bool(cached)

            now = datetime.now(self.market_timezone)

            # Primary: Alpaca clock
            if getattr(api_manager, "api", None):
                clock = api_manager.safe_api_call(api_manager.api.get_clock)
                if clock is not None:
                    is_open = bool(getattr(clock, "is_open", False))
                    self._cache_set(cache_key, is_open, ttl=60)
                    return is_open

            # Fallback: simple calendar window on trading days
            if now.weekday() >= 5:  # Sat/Sun
                self._cache_set(cache_key, False, ttl=60)
                return False

            market_open = now.replace(hour=9, minute=30, second=0, microsecond=0)
            market_close = now.replace(hour=16, minute=0, second=0, microsecond=0)
            is_open = market_open <= now <= market_close
            self._cache_set(cache_key, is_open, ttl=60)
            return is_open

        except Exception as e:
            logger.error(f"Market open check failed: {e}")
            return False

    def is_in_trading_window(self) -> bool:
        """
        Narrower intraday window: 10:00–15:45 ET when market is open.
        """
        try:
            if not self.is_market_open():
                return False
            now = datetime.now(self.market_timezone)
            start = now.replace(hour=10, minute=0, second=0, microsecond=0)
            end = now.replace(hour=15, minute=45, second=0, microsecond=0)
            return start <= now <= end
        except Exception as e:
            logger.error(f"Trading window check failed: {e}")
            return False

    def is_near_eod(self) -> bool:
        """
        Within 15 minutes of 16:00 ET on an open market day.
        """
        try:
            now = datetime.now(self.market_timezone)
            close = now.replace(hour=16, minute=0, second=0, microsecond=0)
            return self.is_market_open() and (close - now <= timedelta(minutes=15))
        except Exception as e:
            logger.error(f"EOD check failed: {e}")
            return False

    def get_time_until_market_open(self) -> timedelta:
        """
        Time delta until next 9:30 ET on a weekday.
        Uses simple weekday logic; you can enhance with holiday calendars later.
        """
        try:
            now = datetime.now(self.market_timezone)

            # If already open, zero
            if self.is_market_open():
                return timedelta(0)

            # Compute next 9:30 ET candidate
            today_open = now.replace(hour=9, minute=30, second=0, microsecond=0)
            if now < today_open and now.weekday() < 5:
                next_open = today_open
            else:
                # Move to next weekday at 9:30
                next_open = (now + timedelta(days=1)).replace(hour=9, minute=30, second=0, microsecond=0)
                while next_open.weekday() >= 5:  # skip Sat/Sun
                    next_open = next_open + timedelta(days=1)

            return max(next_open - now, timedelta(0))
        except Exception as e:
            logger.error(f"Market open timing failed: {e}")
            return timedelta(hours=1)
