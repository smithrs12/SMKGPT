# common/api_manager.py
from __future__ import annotations

from typing import Optional, Callable, Any, Dict, Tuple
import os
import json
import time
import random
import logging
import inspect
import requests

# ---- Logging ----
logger = logging.getLogger("BotLogger")

# ---- Globals (module scope) ----
api: Any | None = None  # Alpaca REST client instance
_last_missing_warn_ts = 0.0  # dedupe "missing creds" warnings

# ---- Alpaca imports & compatibility shims ----
try:
    # Most reliable import path across versions
    from alpaca_trade_api.rest import REST as _REST  # type: ignore
except Exception:  # pragma: no cover
    try:
        from alpaca_trade_api import REST as _REST  # type: ignore
    except Exception:
        _REST = None  # type: ignore

# APIError moved around across versions; provide a shim
try:
    from alpaca_trade_api.rest import APIError as _APIError  # type: ignore
except Exception:
    try:
        from alpaca_trade_api.common import APIError as _APIError  # type: ignore
    except Exception:
        class _APIError(Exception):  # type: ignore
            def __init__(self, message: str = "", status_code: Optional[int] = None, *args, **kwargs):
                super().__init__(message)
                self.status_code = status_code

# ---- Project config & Redis (with safe fallbacks) ----
try:
    from common.config import config, set_user_id as _set_user_id  # type: ignore
except Exception:  # pragma: no cover
    class _Dummy:
        USER_ID = os.getenv("USER_ID", "default")
        ALPACA_FEED = os.getenv("ALPACA_FEED", "iex")
        API_MAX_TRIES = int(os.getenv("API_MAX_TRIES", "3") or 3)
        API_BACKOFF_BASE = float(os.getenv("API_BACKOFF_BASE", "1.5") or 1.5)
        API_REQUEST_TIMEOUT = float(os.getenv("API_REQUEST_TIMEOUT", "7.5") or 7.5)
        TRADING_MODE = os.getenv("TRADING_MODE", "paper")
    def _set_user_id(uid: str):  # no-op fallback
        setattr(_Dummy, "USER_ID", uid)
    config = _Dummy()  # type: ignore

try:
    from common.utils.redis_cache import get_redis_client  # type: ignore
except Exception:  # pragma: no cover
    def get_redis_client():
        return None  # fallback: no Redis

# =============================================================================
# Helpers: user/scope resolution, env + redis credentials
# =============================================================================

def _decode_map(m: Dict[Any, Any]) -> Dict[str, str]:
    """Decode bytes→str for Redis maps safely."""
    out: Dict[str, str] = {}
    for k, v in (m or {}).items():
        if isinstance(k, (bytes, bytearray)):
            k = k.decode("utf-8", "ignore")
        if isinstance(v, (bytes, bytearray)):
            v = v.decode("utf-8", "ignore")
        out[str(k)] = str(v)
    return out

def _get_default_feed() -> str:
    """Default market data feed with sensible fallbacks."""
    f = getattr(config, "ALPACA_FEED", None) or os.getenv("ALPACA_FEED")
    return (f or "iex").lower()

def _resolve_user_id(explicit: Optional[str] = None) -> str:
    """
    Single source of truth for USER_ID resolution.
    Order: explicit → config.USER_ID → env USER_ID → 'default'
    """
    if explicit and isinstance(explicit, str):
        return explicit
    try:
        uid = getattr(config, "USER_ID", None)
        if uid:
            return str(uid)
    except Exception:
        pass
    return os.getenv("USER_ID", "default")

def _resolve_scope_from_redis(user_id: str) -> str:
    """
    Read paper/live from Redis at user:{uid}:mode, falling back to env/config (default paper).
    UI writes {"paper": true/false} there.
    """
    scope = None
    try:
        rc = get_redis_client()
        if rc:
            raw = rc.get(f"user:{user_id}:mode") or "{}"
            if isinstance(raw, (bytes, bytearray)):
                raw = raw.decode("utf-8", "ignore")
            data = json.loads(raw)
            if isinstance(data, dict):
                scope = "paper" if bool(data.get("paper", True)) else "live"
    except Exception:
        pass

    if not scope:
        env_mode = os.getenv("TRADING_MODE", "") or getattr(config, "TRADING_MODE", "")
        scope = "live" if str(env_mode).lower().startswith("live") else "paper"
    return scope

def _load_creds_from_env(scope: str) -> Dict[str, str]:
    if scope == "paper":
        key  = os.getenv("ALPACA_PAPER_API_KEY") or os.getenv("ALPACA_API_KEY_PAPER") or os.getenv("ALPACA_API_KEY") or ""
        sec  = os.getenv("ALPACA_PAPER_SECRET_KEY") or os.getenv("ALPACA_SECRET_KEY_PAPER") or os.getenv("ALPACA_SECRET_KEY") or ""
        base = os.getenv("ALPACA_PAPER_BASE_URL", "https://paper-api.alpaca.markets")
    else:
        key  = os.getenv("ALPACA_LIVE_API_KEY") or os.getenv("ALPACA_API_KEY_LIVE") or os.getenv("ALPACA_API_KEY") or ""
        sec  = os.getenv("ALPACA_LIVE_SECRET_KEY") or os.getenv("ALPACA_SECRET_KEY_LIVE") or os.getenv("ALPACA_SECRET_KEY") or ""
        base = os.getenv("ALPACA_LIVE_BASE_URL", "https://api.alpaca.markets")
    return {
        "api_key": key.strip(),
        "secret_key": sec.strip(),
        "base_url": base.strip(),
        "_src": "env",
    }

def _load_creds_from_redis(user_id: str, scope: str) -> Dict[str, str]:
    rc = None
    try:
        rc = get_redis_client()
    except Exception:
        rc = None
    if not rc:
        return {}
    try:
        raw = rc.hgetall(f"user:{user_id}:alpaca") or {}
        h = _decode_map(raw)
        if scope == "paper":
            key = h.get("paper_api_key") or h.get("api_key_paper") or h.get("key_paper") or h.get("api_key") or h.get("key") or ""
            sec = h.get("paper_secret_key") or h.get("secret_key_paper") or h.get("secret_paper") or h.get("secret_key") or h.get("secret") or ""
            base = h.get("paper_base_url") or h.get("base_url_paper") or h.get("base_url") or ""
        else:
            key = h.get("live_api_key") or h.get("api_key_live") or h.get("key_live") or h.get("api_key") or h.get("key") or ""
            sec = h.get("live_secret_key") or h.get("secret_key_live") or h.get("secret_live") or h.get("secret_key") or h.get("secret") or ""
            base = h.get("live_base_url") or h.get("base_url_live") or h.get("base_url") or ""
        out = {
            "api_key": (key or "").strip(),
            "secret_key": (sec or "").strip(),
            "base_url": (base or "").strip(),
            "_src": f"user:{user_id}:alpaca",
        }
        return {k: v for k, v in out.items() if v}
    except Exception:
        return {}

def _merge_creds(primary: Dict[str, str], fallback: Dict[str, str]) -> Dict[str, str]:
    out = dict(fallback or {})
    out.update(primary or {})
    return out

def _log_creds_preview(uid: str, scope: str, creds: Dict[str, str]) -> None:
    key = creds.get("api_key", "")
    shown = f"{key[:4]}…{key[-4:]}" if len(key) >= 8 else ("(missing)" if not key else "••••")
    base = creds.get("base_url", "(missing)")
    src  = creds.get("_src", "?")
    logger.info(f"🔑 Alpaca creds scope={scope} key={shown} base={base} src={src} uid={uid}")

def load_alpaca_credentials(user_id: Optional[str] = None, scope: str = "paper") -> Dict[str, str]:
    """
    Resolve final credentials = Redis (preferred) overlaid on ENV (fallbacks).
    Ensures base_url is set and logs a sanitized preview.
    """
    uid = _resolve_user_id(user_id)
    # keep global config in sync for code that reads config.USER_ID
    try:
        _set_user_id(uid)
    except Exception:
        pass

    env = _load_creds_from_env(scope)
    red = _load_creds_from_redis(uid, scope)
    creds = _merge_creds(red, env)

    # ensure base_url exists even if Redis omitted it
    if "base_url" not in creds or not creds["base_url"]:
        creds["base_url"] = env.get("base_url", "https://paper-api.alpaca.markets" if scope == "paper" else "https://api.alpaca.markets")

    _log_creds_preview(uid, scope, creds)
    return creds

# =============================================================================
# Public: safe_api_call
# =============================================================================

def _is_transient_err(msg: str | None) -> bool:
    """Heuristics for transient network/service errors."""
    if not msg:
        return False
    m = msg.lower()
    return any(p in m for p in (
        "timeout", "timed out", "temporarily", "temporary", "connection",
        "reset by peer", "bad gateway", "service unavailable",
        "too many requests", "rate limit", "429", "503", "504", "dns", "econnreset",
    ))

def _filter_kwargs_for_fn(fn: Callable[..., Any], kwargs: Dict[str, Any]) -> Dict[str, Any]:
    """Drop kwargs that the callable won’t accept (e.g., timeout on older SDKs)."""
    try:
        sig = inspect.signature(fn)
        allowed = set(sig.parameters.keys())
        return {k: v for k, v in kwargs.items()
                if (k in allowed or any(p.kind == p.VAR_KEYWORD for p in sig.parameters.values()))}
    except Exception:
        # If introspection fails, pass nothing extra
        return {}

def safe_api_call(fn: Callable[..., Any], *args, **kwargs) -> Any:
    """
    Retry wrapper with backoff + jitter.
    - Adds `timeout` only if supported by the callable
    - Drops unknown kwargs automatically
    - On 403/subscription messages, retries once with feed='iex'
    """
    max_tries = int(getattr(config, "API_MAX_TRIES", 3))
    base = float(getattr(config, "API_BACKOFF_BASE", 1.5))  # seconds
    default_timeout = float(getattr(config, "API_REQUEST_TIMEOUT", 7.5))

    # Ensure we don't pass unsupported kwargs
    kwargs = _filter_kwargs_for_fn(fn, dict(kwargs))

    # Add timeout only when supported
    try:
        sig = inspect.signature(fn)
        if "timeout" in sig.parameters and "timeout" not in kwargs:
            kwargs["timeout"] = default_timeout
    except Exception:
        pass

    for i in range(max_tries):
        try:
            return fn(*args, **kwargs)

        except _APIError as e:
            msg = str(e)
            code = getattr(e, "status_code", None) or getattr(getattr(e, "response", None), "status_code", None)

            # Subscription/permission → fallback to 'iex' once
            try:
                s = (msg or '').lower()
                wants_fallback = (code == 403) or ('subscription' in s) or ('forbidden' in s) or ('insufficient' in s)
                if wants_fallback:
                    if kwargs.get("feed", None) != "iex":
                        prev = kwargs.get("feed", None)
                        kwargs["feed"] = "iex"
                        kwargs = _filter_kwargs_for_fn(fn, kwargs)
                        logger.info(f"Alpaca {code or '403'}/subscription on feed={prev}; retrying with feed=iex.")
                        continue
            except Exception:
                pass

            if (code in (429, 503, 504)) or _is_transient_err(msg):
                delay = base * (2 ** i) + random.uniform(0, 0.5)
                logger.debug(f"API retry {i+1}/{max_tries} in {delay:.1f}s ({code or 'n/a'}): {msg}")
                time.sleep(delay)
                continue
            raise

        except requests.exceptions.RequestException as e:
            delay = base * (2 ** i) + random.uniform(0, 0.5)
            logger.debug(f"API network error → retry {i+1}/{max_tries} in {delay:.1f}s: {e}")
            time.sleep(delay)
            continue

        except TypeError as e:
            # Self-heal: if we added an unsupported kwarg (e.g., timeout), drop and retry once
            if "unexpected keyword argument 'timeout'" in str(e):
                kwargs.pop("timeout", None)
                kwargs = _filter_kwargs_for_fn(fn, kwargs)
                logger.debug("Removed unsupported kwarg `timeout` and retrying once.")
                continue
            raise

    return None

# =============================================================================
# Public: API lifecycle
# =============================================================================

def get_api(scope: Optional[str] = None, user_id: Optional[str] = None) -> Optional[Any]:
    """
    Return an existing REST client if present; otherwise attempt initialization.
    Backwards-compatible: scope/user_id are optional.
    """
    global api
    if api is not None:
        return api
    s = (scope or _resolve_scope_from_redis(_resolve_user_id(user_id))).lower()
    if s not in ("paper", "live"):
        s = "paper"
    return initialize_api(s, user_id=user_id)

def initialize_api(scope: Optional[str] = None, user_id: Optional[str] = None) -> Optional[Any]:
    """
    Create a singleton Alpaca REST client:
      - scope 'paper' or 'live' (if None, we resolve from Redis/env)
      - reads credentials from Redis first, then env
      - patches key methods to auto-supply feed and go through safe_api_call
    """
    global api, _last_missing_warn_ts

    if api is not None:
        return api

    uid = _resolve_user_id(user_id)
    try:
        _set_user_id(uid)  # keep config.USER_ID aligned
    except Exception:
        pass

    s = (scope or _resolve_scope_from_redis(uid)).lower()
    if s not in ("paper", "live"):
        s = "paper"

    creds = load_alpaca_credentials(uid, s)
    api_key = creds.get("api_key", "")
    secret  = creds.get("secret_key", "")
    base    = creds.get("base_url", "")

    # fail fast if incomplete
    if not api_key or not secret or not base or _REST is None:
        now = time.time()
        if now - _last_missing_warn_ts > 3.0:
            logger.error("❌ Missing Alpaca credentials/base URL in config.")
            _last_missing_warn_ts = now
        return None

    try:
        api_client = _REST(
            key_id=api_key,
            secret_key=secret,
            base_url=base,
        )
        # Patch with feed defaults + safe wrapper (idempotent)
        enable_alpaca_feed_fallback(api_client)

        # smoke-check connectivity (non-fatal)
        try:
            _ = safe_api_call(api_client.get_account)
            logger.info(f"✅ Alpaca API initialized ({'PAPER' if s=='paper' else 'LIVE'})")
            logger.info(f"🔌 Alpaca connected ({'PAPER' if s=='paper' else 'LIVE'})")
        except Exception:
            logger.info(f"✅ Alpaca API initialized ({'PAPER' if s=='paper' else 'LIVE'})")

        api = api_client
        return api
    except Exception as e:
        logger.error(f"❌ Failed to initialize Alpaca API: {e}")
        api = None
        return None

def reinitialize_api(scope: Optional[str] = None, user_id: Optional[str] = None) -> Optional[Any]:
    """Reset and rebuild the REST client."""
    global api
    api = None
    return initialize_api(scope, user_id=user_id)

# =============================================================================
# Public: method wrappers for feed default + fallback
# =============================================================================

def enable_alpaca_feed_fallback(client: Any) -> None:
    """
    Wrap key Alpaca calls to:
      - always provide a default 'feed' kwarg (config/env → 'iex')
      - go through safe_api_call (retries, strip unknown kwargs)
    Idempotent: safe to call multiple times.
    """
    if getattr(client, "_feed_wrapped", False):
        return

    default_feed = _get_default_feed()

    # get_bars(symbol|[symbols], timeframe, **kwargs)
    if hasattr(client, "get_bars"):
        orig_get_bars = client.get_bars

        def get_bars_wrapped(*args, **kwargs):
            kwargs.setdefault("feed", default_feed)
            kwargs = _filter_kwargs_for_fn(orig_get_bars, kwargs)
            return safe_api_call(orig_get_bars, *args, **kwargs)

        client.get_bars = get_bars_wrapped  # type: ignore

    # get_latest_quote(symbol, **kwargs)
    if hasattr(client, "get_latest_quote"):
        orig_get_latest_quote = client.get_latest_quote

        def get_latest_quote_wrapped(*args, **kwargs):
            kwargs.setdefault("feed", default_feed)
            kwargs = _filter_kwargs_for_fn(orig_get_latest_quote, kwargs)
            return safe_api_call(orig_get_latest_quote, *args, **kwargs)

        client.get_latest_quote = get_latest_quote_wrapped  # type: ignore

    # get_latest_trade(symbol, **kwargs) — optional in some SDKs
    if hasattr(client, "get_latest_trade") and callable(getattr(client, "get_latest_trade")):
        orig_get_latest_trade = client.get_latest_trade  # type: ignore

        def get_latest_trade_wrapped(*args, **kwargs):
            kwargs.setdefault("feed", default_feed)
            kwargs = _filter_kwargs_for_fn(orig_get_latest_trade, kwargs)
            return safe_api_call(orig_get_latest_trade, *args, **kwargs)

        client.get_latest_trade = get_latest_trade_wrapped  # type: ignore

    setattr(client, "_feed_wrapped", True)

__all__ = [
    "api",
    "get_api",
    "initialize_api",
    "reinitialize_api",
    "enable_alpaca_feed_fallback",
    "safe_api_call",
    "load_alpaca_credentials",
]
