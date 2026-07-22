# common/alpaca_utils.py
from alpaca_trade_api.rest import REST
from common.utils.redis_cache import get_redis_client
from common import api_manager

ALPACA_PAPER_BASE = "https://paper-api.alpaca.markets"
ALPACA_LIVE_BASE  = "https://api.alpaca.markets"

def load_alpaca_credentials(user_id: str) -> dict:
    rc = get_redis_client()
    if not rc:
        return {}
    try:
        data = rc.hgetall(f"user:{user_id}:alpaca") or {}
        # return only non-empty keys
        return {k: v for k, v in data.items() if v}
    except Exception:
        return {}

def save_alpaca_credentials(user_id: str, **kwargs) -> bool:
    rc = get_redis_client()
    if not rc:
        return False
    try:
        mapping = {k: v for k, v in kwargs.items() if v is not None}
        if not mapping:
            return True
        rc.hset(f"user:{user_id}:alpaca", mapping=mapping)
        return True
    except Exception:
        return False

def initialize_alpaca_api(key: str, sec: str, base: str) -> bool:
    try:
        client = REST(key_id=key, secret_key=sec, base_url=base, api_version="v2")
        client.get_account()  # sanity check
    except Exception as e:
        import logging
        logging.getLogger(__name__).error(f"Alpaca init failed: {e}")
        return False
    # store client globally and in session (if Streamlit context)
    try:
        api_manager.api = client
    except Exception:
        pass
    try:
        import streamlit as st
        st.session_state["alpaca_api"] = client
    except Exception:
        pass
    return True

def initialize_alpaca_for_mode(user_id: str, mode: str) -> bool:
    creds = load_alpaca_credentials(user_id) or {}
    paper = "paper" in (mode or "").lower()
    if paper:
        key = creds.get("api_key_paper")
        sec = creds.get("secret_key_paper")
        base = ALPACA_PAPER_BASE
    else:
        key = creds.get("api_key_live")
        sec = creds.get("secret_key_live")
        base = ALPACA_LIVE_BASE
    if not key or not sec:
        return False
    return initialize_alpaca_api(key, sec, base)
