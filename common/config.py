# common/config.py
import os
import json
try:
    import redis
except Exception:  # lightweight unit-test / diagnostics environments
    redis = None
from urllib.parse import urlparse
from common.utils.key_utils import redis_key

def _env_user_id():
    # Prefer explicit session id; fall back to USER_ID; default if missing
    return os.getenv("USER_SESSION_ID") or os.getenv("USER_ID") or "default_user"

USER_ID = _env_user_id()

class Config:
    def _get_redis_client(self):
        """Return a Redis client (handles redis:// and rediss://) without using the ssl kwarg."""
        redis_url = getattr(self, "REDIS_URL", None) or os.getenv("REDIS_URL")
        if not redis_url or redis is None:
            return None
        try:
            # single-line call to avoid indentation/syntax glitches
            return redis.Redis.from_url(redis_url, decode_responses=True, socket_connect_timeout=5, socket_timeout=5)
        except Exception:
            return None

    def get_alpaca_credentials(self):
        if self.TRADING_MODE == "live":
            return self.ALPACA_LIVE_API_KEY, self.ALPACA_LIVE_SECRET_KEY, self.ALPACA_LIVE_BASE_URL
        else:
            return self.ALPACA_PAPER_API_KEY, self.ALPACA_PAPER_SECRET_KEY, self.ALPACA_PAPER_BASE_URL

    @staticmethod
    def _to_int(v, default):
        try:
            return int(float(v))
        except Exception:
            return default

    @staticmethod
    def _to_float(v, default):
        try:
            return float(v)
        except Exception:
            return default

    @staticmethod
    def _to_bool(v, default):
        if isinstance(v, bool):
            return v
        if isinstance(v, str):
            s = v.strip().lower()
            if s in {"1", "true", "yes", "y"}:
                return True
            if s in {"0", "false", "no", "n"}:
                return False
        return default

    def reload_user_settings(self) -> bool:
        """
        Reload settings from Redis and apply to config fields.
        Returns True if any setting was applied.
        """
        r = self._get_redis_client()
        if not r:
            return False

        try:
            s = r.hgetall(f"user:{self.USER_ID}:settings") or {}
        except Exception:
            return False

        if not s:
            return False

        # Optional: allow switching Paper/Live from settings (if you save it there)
        mode_label = (s.get("trading_mode") or "").strip().lower()
        if mode_label:
            want_paper = mode_label in {"paper", "paper trading", "paper_trading", "paper-mode"}
            if bool(want_paper) != bool(self.PAPER_TRADING_MODE):
                self.PAPER_TRADING_MODE = want_paper
                self._load_keys()  # refresh ALPACA_* creds for the new mode

        # Coerce & apply when present
        if "max_positions" in s:
            self.MAX_POSITIONS = self._to_int(s["max_positions"], self.MAX_POSITIONS)

        if "confidence_threshold" in s:
            self.ENSEMBLE_CONFIDENCE_THRESHOLD = self._to_float(
                s["confidence_threshold"], self.ENSEMBLE_CONFIDENCE_THRESHOLD
            )

        if "rsi_min" in s:
            self.RSI_MIN = self._to_int(s["rsi_min"], self.RSI_MIN)

        if "rsi_max" in s:
            self.RSI_MAX = self._to_int(s["rsi_max"], self.RSI_MAX)

        # Guard: keep RSI_MIN <= RSI_MAX
        if self.RSI_MIN > self.RSI_MAX:
            self.RSI_MIN, self.RSI_MAX = self.RSI_MAX, self.RSI_MIN

        if "max_trade_amount" in s:
            self.MAX_TRADE_AMOUNT = self._to_int(s["max_trade_amount"], self.MAX_TRADE_AMOUNT)

        if "execution_mode" in s:
            mode = str(s["execution_mode"] or "shadow").strip().lower()
            self.EXECUTION_MODE = mode if mode in {"shadow", "paper", "live"} else "shadow"
        if "min_setup_score" in s:
            self.MIN_SETUP_SCORE = self._to_float(s["min_setup_score"], self.MIN_SETUP_SCORE)
        if "min_model_probability" in s:
            self.MIN_MODEL_PROBABILITY = self._to_float(s["min_model_probability"], self.MIN_MODEL_PROBABILITY)
        if "day_risk_pct" in s:
            self.DAY_RISK_PCT = self._to_float(s["day_risk_pct"], self.DAY_RISK_PCT)
        if "day_max_notional_pct" in s:
            self.DAY_MAX_NOTIONAL_PCT = self._to_float(s["day_max_notional_pct"], self.DAY_MAX_NOTIONAL_PCT)

        # Optional knobs used in other modules (only if present in the hash)
        if "sentiment_threshold" in s:
            self.SENTIMENT_THRESHOLD = self._to_float(
                s["sentiment_threshold"], getattr(self, "SENTIMENT_THRESHOLD", 0.10)
            )

        if "price_momentum_min" in s:
            self.PRICE_MOMENTUM_MIN = self._to_float(
                s["price_momentum_min"], getattr(self, "PRICE_MOMENTUM_MIN", 0.01)
            )

        if "adx_min_threshold" in s:
            self.ADX_MIN_THRESHOLD = self._to_float(
                s["adx_min_threshold"], getattr(self, "ADX_MIN_THRESHOLD", 25.0)
            )

        if "enforce_regime_filter" in s:
            self.ENFORCE_REGIME_FILTER = self._to_bool(
                s["enforce_regime_filter"], getattr(self, "ENFORCE_REGIME_FILTER", False)
            )

        if "position_sizing_mode" in s:
            self.POSITION_SIZING_MODE = s["position_sizing_mode"] or self.POSITION_SIZING_MODE

        if "fixed_trade_amount" in s:
            self.FIXED_TRADE_AMOUNT = self._to_int(s["fixed_trade_amount"], self.FIXED_TRADE_AMOUNT)

        if "max_portfolio_risk" in s:
            self.MAX_PORTFOLIO_RISK = self._to_float(s["max_portfolio_risk"], self.MAX_PORTFOLIO_RISK)

        if "kelly_multiplier" in s:
            self.KELLY_MULTIPLIER = self._to_float(s["kelly_multiplier"], self.KELLY_MULTIPLIER)

        return True

    def __init__(self):
        self.USER_ID = USER_ID
        self.REDIS_URL = self._get("REDIS_URL", required=False)
        self.PAPER_TRADING_MODE = True  # default

        # Try Redis override for mode
        self._load_trading_mode_from_redis()

        # Then load correct key set
        self._load_keys()

        # === Additional config values ===
        self.EOD_LIQUIDATION_ENABLED = self._get("EOD_LIQUIDATION_ENABLED", default="False").lower() == "true"
        self.MULTI_INSTANCE_MONITORING = self._get("MULTI_INSTANCE_MONITORING", default="False").lower() == "true"
        self.DEBUG = self._get("DEBUG", default="False").lower() == "true"
        self.Q_LEARNING_EPSILON = float(self._get("Q_LEARNING_EPSILON", default="0.1"))
        self.Q_LEARNING_GAMMA = float(self._get("Q_LEARNING_GAMMA", default="0.95"))
        self.Q_LEARNING_LR = float(self._get("Q_LEARNING_LR", default="0.001"))
        self.Q_LEARNING_EPSILON_DECAY = float(self._get("Q_LEARNING_EPSILON_DECAY", default="0.995"))
        self.Q_LEARNING_MIN_EPSILON = float(self._get("Q_LEARNING_MIN_EPSILON", default="0.01"))
        self.REGIME_DETECTION_WINDOW = int(self._get("REGIME_DETECTION_WINDOW", default="20"))
        self.BULL_MARKET_THRESHOLD = float(self._get("BULL_MARKET_THRESHOLD", default="0.02"))
        self.META_MODEL_MIN_ACCURACY = float(self._get("META_MODEL_MIN_ACCURACY", default="0.60"))
        self.META_MODEL_MIN_TRADES = int(self._get("META_MODEL_MIN_TRADES", default="100"))
        self.DAY_TRADE_MODE = self._to_bool(self._get("DAY_TRADE_MODE", default="True", required=False), True)
        self.DAY_WATCHLIST_SIZE = self._to_int(self._get("DAY_WATCHLIST_SIZE", default="50", required=False), 50)
        self.DAY_MIN_CANDIDATES = self._to_int(self._get("DAY_MIN_CANDIDATES", default="20", required=False), 20)
        self.DAY_ROTATION_STEP = self._to_int(self._get("DAY_ROTATION_STEP", default="25", required=False), 25)
        self.WATCHLIST_REFRESH_SECONDS = self._to_int(self._get("WATCHLIST_REFRESH_SECONDS", default="60", required=False), 60)
        self.MAX_TRADES_PER_CYCLE = self._to_int(self._get("MAX_TRADES_PER_CYCLE", default="3", required=False), 3)
        self.MODEL_RETRAIN_FREQUENCY_HOURS = self._to_int(self._get("MODEL_RETRAIN_FREQUENCY_HOURS", default="24", required=False), 24)
        self.DYNAMIC_WATCHLIST_REFRESH_HOURS = int(self._get("DYNAMIC_WATCHLIST_REFRESH_HOURS", default="6"))
        self.MAX_PER_SECTOR_WATCHLIST = int(self._get("MAX_PER_SECTOR_WATCHLIST", default="3"))
        self.WATCHLIST_LIMIT = int(self._get("WATCHLIST_LIMIT", default="20"))
        self.BACKTEST_MODE = self._get("BACKTEST_MODE", default="False").lower() == "true"
        self.MARKET_OPEN_WAIT_MINUTES = int(self._get("MARKET_OPEN_WAIT_MINUTES", default="15"))
        self.EOD_LIQUIDATION_TIME = self._get("EOD_LIQUIDATION_TIME", default="15:45")
        self.FINBERT_MODEL_NAME = self._get("FINBERT_MODEL_NAME", default="ProsusAI/finbert")
        self.MAX_POSITIONS = int(self._get("MAX_POSITIONS", default="10"))
        self.TRADE_COOLDOWN_MINUTES = int(self._get("TRADE_COOLDOWN_MINUTES", default="30"))
        self.ENSEMBLE_CONFIDENCE_THRESHOLD = float(self._get("ENSEMBLE_CONFIDENCE_THRESHOLD", default="0.65"))
        self.POSITION_SIZING_MODE = self._get("POSITION_SIZING_MODE", default="Kelly Criterion")
        self.FIXED_TRADE_AMOUNT = int(self._get("FIXED_TRADE_AMOUNT", default="1000"))
        self.MAX_PORTFOLIO_RISK = float(self._get("MAX_PORTFOLIO_RISK", default="0.25"))
        self.KELLY_MULTIPLIER = float(self._get("KELLY_MULTIPLIER", default="0.5"))
        self.RSI_MIN = int(self._get("RSI_MIN", default="30"))
        self.RSI_MAX = int(self._get("RSI_MAX", default="70"))
        self.MAX_HOLD_DURATION_MINUTES = int(self._get("MAX_HOLD_DURATION_MINUTES", default="180"))
        self.MAX_SECTOR_ALLOCATION = int(self._get("MAX_SECTOR_ALLOCATION", default="2"))
        self.MIN_PRICE = float(self._get("MIN_PRICE", default="1"))
        self.MAX_PRICE = float(self._get("MAX_PRICE", default="1000"))
        self.MIN_AVG_VOLUME = float(self._get("MIN_AVG_VOLUME", default="100000"))
        self.MAX_SPREAD = float(self._get("MAX_SPREAD", default="0.03"))
        self.MAX_TRADE_AMOUNT = int(self._get("MAX_TRADE_AMOUNT", default="10000"))
        self.DAY_FAILOPEN_N = self._to_int(self._get("DAY_FAILOPEN_N", default="0", required=False), 0)

        # V2 safety + confidence controls. Execution defaults to shadow mode so
        # signals can be observed and validated before any broker orders are sent.
        self.EXECUTION_MODE = str(self._get("EXECUTION_MODE", default="shadow", required=False)).strip().lower()
        if self.EXECUTION_MODE not in {"shadow", "paper", "live"}:
            self.EXECUTION_MODE = "shadow"
        self.ENABLE_LIVE_AUTOTRADE = self._to_bool(
            self._get("ENABLE_LIVE_AUTOTRADE", default="False", required=False), False
        )
        self.REQUIRE_ACTIVE_SUBSCRIPTION = self._to_bool(
            self._get("REQUIRE_ACTIVE_SUBSCRIPTION", default="True", required=False), True
        )
        self.MIN_SETUP_SCORE = self._to_float(self._get("MIN_SETUP_SCORE", default="70", required=False), 70.0)
        self.MIN_MODEL_PROBABILITY = self._to_float(
            self._get("MIN_MODEL_PROBABILITY", default="0.60", required=False), 0.60
        )
        self.MODEL_MIN_SAMPLES = self._to_int(self._get("MODEL_MIN_SAMPLES", default="220", required=False), 220)
        self.MODEL_MIN_SESSIONS = self._to_int(self._get("MODEL_MIN_SESSIONS", default="8", required=False), 8)
        self.MODEL_TRAIN_BARS = self._to_int(self._get("MODEL_TRAIN_BARS", default="5000", required=False), 5000)
        self.MODEL_MIN_TEST_SAMPLES = self._to_int(
            self._get("MODEL_MIN_TEST_SAMPLES", default="40", required=False), 40
        )
        self.MODEL_HORIZON_BARS = self._to_int(self._get("MODEL_HORIZON_BARS", default="5", required=False), 5)
        self.MODEL_LABEL_THRESHOLD_BPS = self._to_float(
            self._get("MODEL_LABEL_THRESHOLD_BPS", default="12", required=False), 12.0
        )
        self.MODEL_MIN_BALANCED_ACCURACY = self._to_float(
            self._get("MODEL_MIN_BALANCED_ACCURACY", default="0.52", required=False), 0.52
        )
        self.MODEL_MIN_PRECISION = self._to_float(
            self._get("MODEL_MIN_PRECISION", default="0.50", required=False), 0.50
        )
        self.MODEL_MAX_BRIER = self._to_float(
            self._get("MODEL_MAX_BRIER", default="0.255", required=False), 0.255
        )
        self.MODEL_MIN_QUALITY_WEIGHT = self._to_float(
            self._get("MODEL_MIN_QUALITY_WEIGHT", default="0.12", required=False), 0.12
        )
        self.DAY_RISK_PCT = self._to_float(self._get("DAY_RISK_PCT", default="0.0025", required=False), 0.0025)
        self.DAY_MAX_NOTIONAL_PCT = self._to_float(
            self._get("DAY_MAX_NOTIONAL_PCT", default="0.10", required=False), 0.10
        )
        self.DAY_MIN_RR = self._to_float(self._get("DAY_MIN_RR", default="2.0", required=False), 2.0)
        self.DAY_USE_BRACKET = self._to_bool(self._get("DAY_USE_BRACKET", default="True", required=False), True)
        self.DAY_MIN_BARS = self._to_int(self._get("DAY_MIN_BARS", default="45", required=False), 45)
        self.DAY_MAX_SNAPSHOT_AGE_SEC = self._to_int(
            self._get("DAY_MAX_SNAPSHOT_AGE_SEC", default="180", required=False), 180
        )
        self.SHADOW_OUTCOME_HORIZONS_MIN = str(
            self._get("SHADOW_OUTCOME_HORIZONS_MIN", default="15,30,60", required=False)
        )
        self.ENABLE_LEGACY_SWING_EXECUTION = self._to_bool(
            self._get("ENABLE_LEGACY_SWING_EXECUTION", default="False", required=False), False
        )

        self._load_user_settings_from_redis()

    def _load_trading_mode_from_redis(self):
        """Attempt to load PAPER_TRADING_MODE from Redis if available"""
        if not self.REDIS_URL or redis is None:
            self._fallback_trading_mode()
            return

        try:
            r = redis.Redis.from_url(
                self.REDIS_URL,
                decode_responses=True,
                socket_connect_timeout=5,
                socket_timeout=5,
            )
            key = redis_key("mode")
            raw = r.get(key)
            if raw:
                mode_data = json.loads(raw)
                self.PAPER_TRADING_MODE = mode_data.get("paper", True)
                return
        except Exception as e:
            print(f"⚠️ Redis mode load failed: {e}")
        self._fallback_trading_mode()

    def _load_user_settings_from_redis(self):
        """
        Pull user-adjustable settings (saved by the Settings page) from Redis and
        apply them to this Config instance. Safe to call repeatedly.
        """
        if not self.REDIS_URL or redis is None or not getattr(self, "USER_ID", None):
            return

        try:
            r = redis.Redis.from_url(
                self.REDIS_URL,
                decode_responses=True,
                socket_connect_timeout=5,
                socket_timeout=5,
            )
            s = r.hgetall(f"user:{self.USER_ID}:settings") or {}

            # Coerce and apply if present
            if "max_positions" in s:
                self.MAX_POSITIONS = int(s["max_positions"])
            if "confidence_threshold" in s:
                self.ENSEMBLE_CONFIDENCE_THRESHOLD = float(s["confidence_threshold"])
            if "rsi_min" in s:
                self.RSI_MIN = int(s["rsi_min"])
            if "rsi_max" in s:
                self.RSI_MAX = int(s["rsi_max"])
            if "max_trade_amount" in s:
                self.MAX_TRADE_AMOUNT = int(s["max_trade_amount"])
            if "execution_mode" in s:
                mode = str(s["execution_mode"] or "shadow").strip().lower()
                self.EXECUTION_MODE = mode if mode in {"shadow", "paper", "live"} else "shadow"
            if "min_setup_score" in s:
                self.MIN_SETUP_SCORE = float(s["min_setup_score"])
            if "min_model_probability" in s:
                self.MIN_MODEL_PROBABILITY = float(s["min_model_probability"])
            if "day_risk_pct" in s:
                self.DAY_RISK_PCT = float(s["day_risk_pct"])
            if "day_max_notional_pct" in s:
                self.DAY_MAX_NOTIONAL_PCT = float(s["day_max_notional_pct"])
        except Exception as e:
            print(f"⚠️ Redis settings load failed: {e}")

    def _fallback_trading_mode(self):
        """Fallback if Redis fails"""
        mode_env = os.getenv("TRADING_MODE", "paper").lower()
        if mode_env == "live":
            self.PAPER_TRADING_MODE = False
        else:
            self.PAPER_TRADING_MODE = os.getenv("PAPER_TRADING_MODE", "true").lower() == "true"

    def _load_keys(self):
        """Load correct key set depending on mode"""
        # Keep a simple label for external callers
        self.TRADING_MODE = "paper" if self.PAPER_TRADING_MODE else "live"

        if self.PAPER_TRADING_MODE:
            self.ALPACA_PAPER_API_KEY = os.getenv("ALPACA_PAPER_API_KEY")
            self.ALPACA_PAPER_SECRET_KEY = os.getenv("ALPACA_PAPER_SECRET_KEY")
            self.ALPACA_PAPER_BASE_URL = os.getenv("ALPACA_PAPER_BASE_URL", "https://paper-api.alpaca.markets")
            # still expose both sets for self.get_alpaca_credentials()
            self.ALPACA_LIVE_API_KEY = os.getenv("ALPACA_LIVE_API_KEY")
            self.ALPACA_LIVE_SECRET_KEY = os.getenv("ALPACA_LIVE_SECRET_KEY")
            self.ALPACA_LIVE_BASE_URL = os.getenv("ALPACA_LIVE_BASE_URL", "https://api.alpaca.markets")
        else:
            self.ALPACA_LIVE_API_KEY = os.getenv("ALPACA_LIVE_API_KEY")
            self.ALPACA_LIVE_SECRET_KEY = os.getenv("ALPACA_LIVE_SECRET_KEY")
            self.ALPACA_LIVE_BASE_URL = os.getenv("ALPACA_LIVE_BASE_URL", "https://api.alpaca.markets")
            self.ALPACA_PAPER_API_KEY = os.getenv("ALPACA_PAPER_API_KEY")
            self.ALPACA_PAPER_SECRET_KEY = os.getenv("ALPACA_PAPER_SECRET_KEY")
            self.ALPACA_PAPER_BASE_URL = os.getenv("ALPACA_PAPER_BASE_URL", "https://paper-api.alpaca.markets")

    def _get(self, var, default=None, required=True):
        value = os.getenv(var, default)
        if required and value is None:
            raise EnvironmentError(f"Missing required environment variable: {var}")
        return value

    ENTRY_SLIP_EPS = float(os.getenv("ENTRY_SLIP_EPS", "0.002"))  # 0.20%
    EXIT_SLIP_EPS  = float(os.getenv("EXIT_SLIP_EPS",  "0.002"))  # 0.20%
    MAX_SPREAD_PCT = float(os.getenv("MAX_SPREAD_PCT", "0.005"))  # 0.50%
    LIMIT_TIF      = os.getenv("LIMIT_TIF", "day") 

config = Config()


def set_user_id(user_id):
    config.USER_ID = user_id


# Make missing-key handling service-aware and non-fatal by default.
SERVICE_TYPE = os.getenv("SERVICE_TYPE", "web").lower()  # "web" or "worker"

# Keys typically needed by BOTH
_base_required = [
    "ALPACA_PAPER_API_KEY", "ALPACA_PAPER_SECRET_KEY", "ALPACA_PAPER_BASE_URL",
    "ALPACA_LIVE_API_KEY",  "ALPACA_LIVE_SECRET_KEY",  "ALPACA_LIVE_BASE_URL",
    "REDIS_URL"
]

# Extra keys the WEB may use
_web_optional = ["NEWS_API_KEY", "FINNHUB_API_KEY", "STRIPE_PUBLISHABLE_KEY"]

# Extra keys the WORKER may use
_worker_optional = ["NEWS_API_KEY", "FINNHUB_API_KEY", "STRIPE_SECRET_KEY"]

missing = [k for k in _base_required if not getattr(config, k, None)]
if SERVICE_TYPE == "worker":
    strict_required = _base_required + ["STRIPE_SECRET_KEY"]
    missing = [k for k in strict_required if not getattr(config, k, None)]

if missing:
    print(f"⚠️ Missing config keys: {', '.join(missing)}")
