# services/web/auth.py

import os
import json
import uuid
from datetime import datetime, timezone

import bcrypt
import streamlit as st

# 🔗 Use the SAME Redis client factory as the rest of the app
from common.utils.redis_cache import get_redis_client as _shared_get_redis_client

_r = None
_last_auth_error = None

def _get_redis_client():
    """
    Use the shared get_redis_client() from common/utils/redis_cache.py,
    cache the handle, and ensure it's alive via PING.
    """
    global _r, _last_auth_error
    try:
        if _r is None:
            _r = _shared_get_redis_client()
        if _r is None:
            _last_auth_error = "get_redis_client() returned None"
            return None
        _r.ping()
        return _r
    except Exception as e:
        _last_auth_error = f"{type(e).__name__}: {e}"
        _r = None
        return None

# Back-compat wrapper for older call sites
def _ensure_redis():
    return _get_redis_client()

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()

def _normalize_username(username: str) -> str:
    return (username or "").strip().lower()

def _user_key(username: str) -> str:
    return f"user:{_normalize_username(username)}"

def _session_key(session_id: str) -> str:
    return f"session:{session_id}"

# ===============================
# Subscription helpers
# ===============================
def is_subscribed(username: str) -> bool:
    """
    Read-only check. Prefer the subscription_manager so UI and worker
    use the same logic. Fallback to Redis keys if the manager import fails.
    """
    u = _normalize_username(username)
    try:
        from common.subscription_manager import subscription_manager
        return bool(subscription_manager.check_user_subscription(u))
    except Exception:
        r = _ensure_redis()
        if r is None:
            return False
        try:
            return (
                r.get(f"user:{u}:active") == "true"
                or r.sismember("subs:active", u)
            )
        except Exception:
            return False

# auth.py
from common.subscription_manager import subscription_manager

def set_subscription(username: str, active: bool) -> bool:
    """
    Admin/debug helper.
    - Activation is handled EXCLUSIVELY by Stripe webhooks.
    - This function only supports manual DEactivation.
    """
    try:
        u = _normalize_username(username)
        if active:
            # Block activation from app code
            return False  # or raise ValueError("Activation is webhook-only")
        # Delegate to the manager so keys + sets stay consistent
        return subscription_manager.set_user_subscription(u, False)
    except Exception:
        return False

# ===============================
# Create / Authenticate (with reasons)
# ===============================
def create_user_with_reason(username: str, password: str) -> tuple[bool, str]:
    """
    Returns (ok, reason) where reason ∈ {"ok","server_unavailable","invalid_input","exists","store_error"}
    """
    username = _normalize_username(username)
    if not username or not password:
        return False, "invalid_input"

    r = _ensure_redis()
    if r is None:
        return False, "server_unavailable"

    try:
        key = _user_key(username)
        if r.exists(key):
            return False, "exists"

        hashed_pw = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
        user_data = {"username": username, "password": hashed_pw, "created_at": _now_iso()}

        r.set(key, json.dumps(user_data))
        r.set(f"user:{username}:active", "false")  # start inactive
        return True, "ok"
    except Exception:
        return False, "store_error"

def authenticate_user_with_reason(username: str, password: str) -> tuple[bool, str]:
    """
    Returns (ok, reason) where reason ∈ {"ok","server_unavailable","invalid_input","not_found","bad_password","error"}
    """
    username = _normalize_username(username)
    if not username or not password:
        return False, "invalid_input"

    r = _ensure_redis()
    if r is None:
        return False, "server_unavailable"

    try:
        raw = r.get(_user_key(username))
        if not raw:
            return False, "not_found"
        user = json.loads(raw)
        stored_hash = user.get("password")
        if not stored_hash:
            return False, "not_found"
        if bcrypt.checkpw(password.encode(), stored_hash.encode()):
            return True, "ok"
        return False, "bad_password"
    except Exception:
        return False, "error"

# Thin wrappers to preserve existing imports elsewhere
def create_user(username: str, password: str) -> bool:
    ok, _ = create_user_with_reason(username, password)
    return ok

def authenticate_user(username: str, password: str) -> bool:
    ok, _ = authenticate_user_with_reason(username, password)
    return ok

# ===============================
# Sessions
# ===============================
def create_user_session(username: str) -> str:
    username = _normalize_username(username)
    r = _ensure_redis()
    if r is None:
        return ""
    try:
        sid = str(uuid.uuid4())
        r.set(_session_key(sid), json.dumps({"user_id": username, "created_at": _now_iso(), "active": "true"}), ex=86400)
        r.set(f"user:{username}:session", sid, ex=86400)
        return sid
    except Exception:
        return ""

def validate_session(session_id: str):
    r = _ensure_redis()
    if r is None:
        return None
    try:
        raw = r.get(_session_key(session_id))
        if not raw:
            return None
        session = json.loads(raw)
        return session.get("user_id") if session.get("active") == "true" else None
    except Exception:
        return None

def invalidate_session(session_id: str):
    r = _ensure_redis()
    if r is None:
        return
    try:
        r.delete(_session_key(session_id))
    except Exception:
        pass

# ===============================
# Streamlit session utilities
# ===============================
def get_current_user_id():
    return st.session_state.get("user_id")

def is_user_logged_in() -> bool:
    return bool(st.session_state.get("logged_in", False))

def login_user(username: str) -> bool:
    try:
        uid = _normalize_username(username)
        st.session_state["user_id"] = uid
        st.session_state["logged_in"] = True
        st.session_state["session_id"] = create_user_session(uid)
        return bool(st.session_state.get("session_id"))
    except Exception:
        return False

def logout_user():
    try:
        sid = st.session_state.get("session_id")
        if sid:
            invalidate_session(sid)
        for k in ("user_id", "logged_in", "session_id", "alpaca_configured"):
            st.session_state.pop(k, None)
    except Exception:
        pass

# ===============================
# User management
# ===============================
def get_user_data(username: str) -> dict:
    r = _ensure_redis()
    if r is None:
        return {}
    try:
        raw = r.get(_user_key(username))
        return json.loads(raw) if raw else {}
    except Exception:
        return {}

def update_user_data(username: str, data: dict) -> bool:
    r = _ensure_redis()
    if r is None:
        return False
    try:
        key = _user_key(username)
        current = get_user_data(username)
        current.update(data or {})
        r.set(key, json.dumps(current))
        return True
    except Exception:
        return False

def delete_user(username: str) -> bool:
    r = _ensure_redis()
    if r is None:
        return False
    try:
        uname = _normalize_username(username)
        r.delete(_user_key(uname))
        r.delete(f"user:{uname}:active")
        r.delete(f"user:{uname}:session")
        r.srem("subs:active", uname)   # <— ensure they’re out of the active set
        return True
    except Exception:
        return False

# ===============================
# Health + diagnostics
# ===============================
def check_auth_health() -> bool:
    client = _get_redis_client()
    if client is None:
        return False
    try:
        client.ping()
        return True
    except Exception as e:
        print(f"Auth health check failed: {e}")
        return False

def auth_health_details() -> dict:
    """Optional: call from UI to see why auth thinks Redis is down."""
    red = os.getenv("REDIS_URL")
    return {
        "has_client": _r is not None,
        "last_error": _last_auth_error,
        "env_REDISSAMPLE": (red[:12] + "…") if red else None,
    }

# ===============================
# Optional Streamlit Forms
# ===============================
def login_form():
    st.subheader("🔐 Login")
    with st.form("login_form"):
        username = st.text_input("Username")
        password = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Login")

    if submitted:
        ok, reason = authenticate_user_with_reason(username, password)
        if ok and login_user(username):
            st.success("✅ Logged in successfully.")
            st.rerun()
        else:
            msg = {
                "server_unavailable": "❌ Auth server unavailable. Check REDIS_URL and network.",
                "invalid_input": "❌ Please enter both username and password.",
                "not_found": "❌ Username not found.",
                "bad_password": "❌ Invalid password.",
                "error": "❌ Unexpected error during login.",
            }.get(reason, "❌ Invalid username or password.")
            st.error(msg)

def signup_form():
    st.subheader("📝 Create Account")
    with st.form("signup_form"):
        username = st.text_input("Choose a username")
        password = st.text_input("Choose a password", type="password")
        submitted = st.form_submit_button("Sign Up")

    if submitted:
        ok, reason = create_user_with_reason(username, password)
        if ok:
            st.success("✅ Account created. Please log in.")
        else:
            msg = {
                "server_unavailable": "❌ Auth server unavailable. Check REDIS_URL and network.",
                "invalid_input": "❌ Please provide a username and password.",
                "exists": "❌ Username already exists.",
                "store_error": "❌ Could not save your account. Try again.",
            }.get(reason, "❌ Sign-up failed.")
            st.error(msg)

def logout_button():
    if st.session_state.get("user_id"):
        if st.button("Logout"):
            logout_user()
            st.success("✅ Logged out.")
            st.rerun()
