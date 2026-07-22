# common/subscription_manager.py
from __future__ import annotations

from typing import Tuple, Dict, Any
from alpaca_trade_api.rest import REST
from common.utils.redis_cache import get_redis_client


class SubscriptionManager:
    def __init__(self, rc=None):
        # Lazily resolve Redis so imports don’t explode in worker/UI differences
        self.rc = rc or get_redis_client()

    # -----------------------------
    # App subscription (billing)
    # -----------------------------
    def check_user_subscription(self, uid: str) -> bool:
        """
        Return True only if Redis explicitly marks the user active.
        Missing keys or any error -> False (inactive by default).
        """
        if not self.rc:
            return False
        try:
            return (
                self.rc.get(f"user:{uid}:active") == "true"
                or self.rc.sismember("subs:active", uid)
            )
        except Exception:
            return False

    # -----------------------------
    # Alpaca SIP / credentials
    # -----------------------------
    def check_alpaca_subscription(self, api: REST) -> Tuple[bool, str]:
        """
        Check if Alpaca account is reachable and whether SIP data can be accessed.
        Returns (ok, message).
        ok == True means API works; SIP may still be unavailable (then message says so).
        """
        try:
            if not api:
                return False, "No API credentials provided"

            # Basic auth sanity
            _ = api.get_account()

            # Try a quote to infer SIP availability
            try:
                api.get_latest_quote("AAPL")
                return True, "SIP subscription active"
            except Exception as e:
                msg = str(e)
                if ("403" in msg) or ("permission" in msg.lower()) or ("subscription" in msg.lower()):
                    return False, "SIP subscription required"
                return True, "API access available (SIP uncertain)"
        except Exception as e:
            return False, f"API connection error: {e}"

    # -----------------------------
    # Combined status helpers
    # -----------------------------
    def get_subscription_status(self, user_id: str, api: REST) -> Dict[str, Any]:
        user_subscribed = self.check_user_subscription(user_id)
        alpaca_subscribed, alpaca_msg = self.check_alpaca_subscription(api)
        return {
            "user_subscribed": user_subscribed,
            "alpaca_subscribed": alpaca_subscribed,
            "alpaca_message": alpaca_msg,
            "all_subscribed": user_subscribed and alpaca_subscribed,
        }

    def display_subscription_status(self, user_id: str, api: REST) -> bool:
        """
        Streamlit-friendly status block. Returns True if everything is OK.
        Safe in worker (no Streamlit) because import is inside the function.
        """
        status = self.get_subscription_status(user_id, api)

        # If we're in a non-UI environment (e.g., worker), just return the boolean
        try:
            import streamlit as st  # local import so worker doesn't require streamlit
        except Exception:
            return bool(status.get("all_subscribed", False))

        if not status.get("user_subscribed", False):
            st.error("🚫 App subscription inactive. Please subscribe on the Subscription page.")
        if not status.get("alpaca_subscribed", False):
            st.warning(f"⚠️ {status.get('alpaca_message', 'Alpaca not ready')}")

        if status.get("all_subscribed", False):
            st.success("✅ All subscription requirements satisfied.")
            return True
        return False

    @staticmethod
    def get_subscription_requirements():
        return [
            {
                "name": "Alpaca SIP Subscription",
                "description": "Required for real-time market data access",
                "url": "https://alpaca.markets/docs/market-data/getting-started/",
                "cost": "Free tier available with limitations",
            },
            {
                "name": "Alpaca Trading Account",
                "description": "Paper or live trading account",
                "url": "https://alpaca.markets/",
                "cost": "Free for paper trading",
            },
            {
                "name": "Valid API Credentials",
                "description": "API key and secret for Alpaca",
                "url": "https://alpaca.markets/docs/get-started-with-alpaca/",
                "cost": "Free",
            },
        ]


# Global singleton
subscription_manager = SubscriptionManager()


# Optional convenience helper if your UI calls this directly
def user_has_active_subscription(user_id: str) -> bool:
    return subscription_manager.check_user_subscription(user_id)
