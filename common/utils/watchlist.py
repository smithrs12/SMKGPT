# common/utils/watchlist.py
from __future__ import annotations

from typing import List, Tuple, Optional

from common.utils.redis_cache import get_redis_client
from common.utils.key_utils import redis_key
from common.config import config
from common import api_manager

DEFAULT_FALLBACK_UNIVERSE: List[str] = [
    "AAPL", "MSFT", "NVDA", "TSLA", "AMZN",
    "META", "GOOGL", "AMD", "NFLX", "INTC",
]

# -----------------------------
# Helpers
# -----------------------------

def _parse_watchlist_value(v) -> List[str]:
    """
    Accepts list/tuple/str and returns a normalized, de-duplicated symbol list.
    - Uppercases, trims
    - Replaces '.' with '-' (common vendor mapping)
    - Allows only A-Z0-9 and '-' characters
    - Preserves order
    """
    if v is None:
        return []
    parts: List[str] = []
    if isinstance(v, (list, tuple)):
        parts = [str(x) for x in v]
    elif isinstance(v, str):
        parts = [p for p in v.replace("\n", ",").split(",")]
    else:
        return []

    out: List[str] = []
    seen = set()
    for p in parts:
        s = p.strip().upper().replace(".", "-").replace(" ", "")
        if not s:
            continue
        if not all(ch.isalnum() or ch == "-" for ch in s):
            continue
        if s not in seen:
            out.append(s)
            seen.add(s)
    return out[:500]


# -----------------------------
# Public API used by UI/Worker
# -----------------------------

def normalize_tickers(symbols: List[str]) -> List[str]:
    """Normalize + de-duplicate a provided list of symbols."""
    return _parse_watchlist_value(symbols)


def get_user_watchlist(user_id: Optional[str] = None) -> List[str]:
    """
    Load the user's saved watchlist from Redis (canonical key first, then legacy aliases).
    Falls back to config.WATCHLIST/config.TICKERS if nothing is saved.
    """
    uid = user_id or getattr(config, "USER_ID", "default")
    rc = None
    try:
        rc = get_redis_client()
    except Exception:
        rc = None

    # Canonical + legacy keys
    keys = [
        redis_key("WATCHLIST", user_id=uid),
        f"user:{uid}:watchlist",
        f"user:{uid}:WATCHLIST",
    ]

    if rc:
        for k in keys:
            try:
                raw = rc.get(k)
            except Exception:
                raw = None
            wl = _parse_watchlist_value(raw)
            if wl:
                return wl

    # Config fallback
    for attr in ("WATCHLIST", "TICKERS"):
        wl = _parse_watchlist_value(getattr(config, attr, None))
        if wl:
            return wl

    return []


def set_user_watchlist(user_id: str, symbols: List[str]) -> bool:
    """
    Save user's watchlist to Redis (canonical key + a legacy alias for back-compat).
    """
    wl = normalize_tickers(symbols)
    csv_val = ",".join(wl)

    try:
        rc = get_redis_client()
    except Exception:
        rc = None

    if not rc:
        return False

    try:
        rc.set(redis_key("WATCHLIST", user_id=user_id), csv_val)
        rc.set(f"user:{user_id}:watchlist", csv_val)  # legacy alias
        return True
    except Exception:
        return False


def validate_tickers_alpaca(symbols: List[str], client=None) -> Tuple[List[str], List[str]]:
    """
    Best-effort validation against Alpaca /assets.
    Returns (valid, invalid). If the API is unavailable, returns (symbols, []).
    Treats None responses (e.g., rate limit) as valid to avoid punishing users.
    """
    try:
        client = client or api_manager.get_api() or api_manager.initialize_api()
        if not client:
            return symbols, []

        valid: List[str] = []
        invalid: List[str] = []

        for sym in normalize_tickers(symbols)[:200]:  # safety cap
            asset = api_manager.safe_api_call(client.get_asset, sym)
            if asset is None:
                valid.append(sym)
                continue
            tradable = getattr(asset, "tradable", True)
            status = getattr(asset, "status", "active")
            if tradable and str(status).lower() == "active":
                valid.append(sym)
            else:
                invalid.append(sym)
        return valid, invalid
    except Exception:
        return symbols, []


def get_current_universe(user_id: Optional[str] = None) -> List[str]:
    """
    Toggle-aware effective universe:
      - If settings.use_custom_watchlist == true → use user's saved list
      - Else → config.WATCHLIST / config.TICKERS
      - Else → DEFAULT_FALLBACK_UNIVERSE
    """
    uid = user_id or getattr(config, "USER_ID", "default")

    # Read toggle
    use_custom = False
    rc = None
    try:
        rc = get_redis_client()
    except Exception:
        rc = None

    try:
        if rc:
            v = rc.hget(f"user:{uid}:settings", "use_custom_watchlist")
            use_custom = str(v).lower() in ("1", "true", "yes", "on")
    except Exception:
        pass

    if use_custom:
        wl = get_user_watchlist(uid)
        if wl:
            return wl

    # Config fallbacks
    for attr in ("WATCHLIST", "TICKERS"):
        wl = _parse_watchlist_value(getattr(config, attr, None))
        if wl:
            return wl

    return list(DEFAULT_FALLBACK_UNIVERSE)
