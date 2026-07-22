# common/trading_state.py

from datetime import datetime
import os
from urllib.parse import urlparse

import redis

from common.config import config
from common import api_manager


class TradingState:
    def __init__(self):
        self.reset_all_state()

    def reset_all_state(self):
        self.open_positions = []  # [{ticker, entry_price, qty, ...}]
        self.qualified_watchlist = []
        self.current_watchlist = [
            "AAPL", "MSFT", "NVDA", "TSLA", "AMZN", "META", "GOOGL", "AMD", "NFLX", "INTC",
        ]
        self.cooldown_map = {}  # {ticker: datetime}
        self.positions_by_ticker = {}
        self.trade_outcomes = []  # Trade logs
        self.sentiment_cache = {}  # {ticker: {score, timestamp}}
        self.model_accuracy = {}  # {ticker: float}
        self.model_sample_count = {}  # {ticker: int} (if you use it elsewhere)
        self.watchlist_performance = {}  # {ticker: float}
        self.risk_metrics = {}  # Sharpe, drawdown, etc.
        self.models_trained = False
        self.eod_liquidation_triggered = False
        self.eod_liquidation_at = None
        self.daily_reset_time = datetime.now().date()
        self.last_watchlist_optimization = datetime.min
        self.last_model_retrain = datetime.min
        self.sector_allocations = {}  # {ticker: sector}
        self.equity_curve = []  # [{time, equity}]
        self.model_confidence_snapshot = {}  # {ticker: {"short_term": x, "medium_term": y}}
        self.day_rot_offset = 0
        self.cycle_offset = 0
        self.scan_offset = 0

        # === SaaS session-aware state ===
        self.market_regime = "neutral"
        self.daily_trade_count = 0
        self.model_predictions = {}

        # === Trading control flags ===
        self.trading_disabled = False
        self.disabled_reason = None
        self.meta_model_approved = False  # <-- this belonged on the state

        print(f"📂 Initialized trading state for USER_ID = {config.USER_ID}")

    def reset_daily(self):
        print(f"🔁 Resetting daily state for USER_ID = {config.USER_ID}")
        self.open_positions.clear()
        self.cooldown_map.clear()
        self.positions_by_ticker.clear()
        self.trade_outcomes.clear()
        self.sentiment_cache.clear()
        self.eod_liquidation_triggered = False
        self.eod_liquidation_at = None
        self.models_trained = False
        self.daily_trade_count = 0
        self.daily_reset_time = datetime.now().date()
        self.day_rot_offset = 0
        self.cycle_offset = 0

    def update_ultra_advanced_risk_metrics(self):
        # TODO: add drawdown, Sharpe ratio, volatility etc.
        pass

    def log_equity_curve(self):
        try:
            account = api_manager.safe_api_call(api_manager.api.get_account)
            if account:
                self.equity_curve.append({
                    "time": datetime.now(),
                    "equity": float(account.equity),
                })
                print(f"📈 Equity curve updated: ${float(account.equity):,.2f}")
        except Exception as e:
            print(f"⚠️ Equity curve logging failed: {e}")

    def disable_due_to_sip(self):
        if not self.trading_disabled:
            print(f"🚫 SIP subscription unavailable. Disabling trading for user {config.USER_ID}")
        self.trading_disabled = True
        self.disabled_reason = "SIP subscription required"

    def check_and_enable_trading(self):
        """
        Check subscription flag in Redis and toggle trading.
        Returns True if trading is (or becomes) enabled.
        """
        try:
            redis_url = os.getenv("REDIS_URL")
            if not redis_url:
                # No Redis configured → allow trading
                if self.trading_disabled:
                    print(f"✅ No Redis available. Enabling trading for user {config.USER_ID}")
                    self.trading_disabled = False
                    self.disabled_reason = None
                return True

            r = redis.Redis.from_url(
                url,
                decode_responses=True,
            )

            active = r.get(f"user:{config.USER_ID}:active")

            if active == "true":
                if self.trading_disabled:
                    print(f"✅ Trading criteria met. Enabling trading for user {config.USER_ID}")
                    self.trading_disabled = False
                    self.disabled_reason = None
                return True

            # Not subscribed
            if not self.trading_disabled:
                print(f"🚫 Trading criteria not met. Disabling trading for user {config.USER_ID}")
            self.trading_disabled = True
            self.disabled_reason = "No active subscription"
            return False

        except Exception as e:
            print(f"⚠️ Error checking trading criteria: {e}")
            return False


# === Instantiate session-aware trading state ===
trading_state = TradingState()
