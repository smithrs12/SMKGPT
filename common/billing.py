# common/billing.py
from __future__ import annotations

import os
import uuid
from typing import Optional, Tuple
import stripe

STRIPE_PRICE_ID = os.getenv("STRIPE_PRICE_ID", "")
STRIPE_SUCCESS_URL = os.getenv("STRIPE_SUCCESS_URL", "")
STRIPE_CANCEL_URL = os.getenv("STRIPE_CANCEL_URL", "")

# common/billing.py
from urllib.parse import urlencode

def build_stripe_payment_link(user_id: str, email: str | None = None) -> str:
    """
    Returns a Stripe Payment Link URL with your user_id attached so the webhook
    can map the purchase back to the user. Optionally pre-fills email.
    Requires STRIPE_PAYMENT_LINK in env (your Payment Link URL).
    """
    base = os.getenv("STRIPE_PAYMENT_LINK", "").strip()
    if not base:
        # You can default to your hardcoded link if you want:
        base = "https://buy.stripe.com/dRmaEXctG63ib7P7vw3AY00"

    params = {"client_reference_id": user_id}
    if email:
        params["prefilled_email"] = email
    sep = "&" if "?" in base else "?"
    return f"{base}{sep}{urlencode(params)}"

def create_checkout_session(user_id: str) -> str | None:
    """
    Create a Stripe Checkout Session for a subscription.
    Returns the session.url or None.
    """
    try:
        session = stripe.checkout.Session.create(
            mode="subscription",
            line_items=[{"price": STRIPE_PRICE_ID, "quantity": 1}],
            success_url=STRIPE_SUCCESS_URL,
            cancel_url=STRIPE_CANCEL_URL,
            client_reference_id=user_id,           # <— critical for webhook user mapping
            metadata={"user_id": user_id},         # <— fallback mapping
            allow_promotion_codes=True,
        )
        return session.url
    except Exception as e:
        print(f"❌ Failed to create checkout session: {e}")
        return None
        
    # Ensure the success_url includes the placeholder for verification later
    if "{CHECKOUT_SESSION_ID}" not in success_url:
        success_url = (
            f"{success_url}&session_id={{CHECKOUT_SESSION_ID}}"
            if "?" in success_url
            else f"{success_url}?session_id={{CHECKOUT_SESSION_ID}}"
        )

    try:
        idem_key = f"checkout:{user_id}:{price_id}:{uuid.uuid4()}"
        params = {
            "mode": "subscription",
            "line_items": [{"price": price_id, "quantity": 1}],
            "metadata": {"user_id": user_id},
            "success_url": success_url,
            "cancel_url": cancel_url,
            "client_reference_id": user_id,
        }

        if allow_promotion_codes:
            params["allow_promotion_codes"] = True

        if customer_id:
            params["customer"] = customer_id
        else:
            params["customer_creation"] = "always"

        # If a code was supplied in-app, try to pre-apply it
        if promotion_code:
            try:
                pcs = stripe.PromotionCode.list(code=promotion_code, active=True, limit=1)
                if pcs and pcs.get("data"):
                    params["discounts"] = [{"promotion_code": pcs["data"][0]["id"]}]
            except Exception as e:
                # Don’t fail the session if lookup fails — user can still enter it at checkout
                print(f"⚠️ Could not pre-apply promo code '{promotion_code}': {e}")

        session = stripe.checkout.Session.create(
            **params,
            idempotency_key=idem_key,
        )
        return session.id, session.url

    except stripe.error.StripeError as e:
        print(f"❌ Stripe error: {getattr(e, 'user_message', str(e))}")
        return None
    except Exception as e:
        print(f"❌ Failed to create Stripe session: {e}")
        return None

def create_billing_portal_session(customer_id: str, return_url: str | None = None) -> str | None:
    """
    Create a Stripe Billing Portal session and return its URL.
    """
    try:
        import stripe
    except Exception:
        return None

    stripe.api_key = os.getenv("STRIPE_SECRET_KEY", "")
    if not stripe.api_key or not customer_id:
        return None

    if not return_url:
        return_url = (
            os.getenv("STRIPE_PORTAL_RETURN_URL")
            or os.getenv("APP_URL")
            or os.getenv("APP_BASE_URL")
            or "https://example.com"
        )

    try:
        sess = stripe.billing_portal.Session.create(customer=customer_id, return_url=return_url)
        return sess.url
    except Exception:
        return None
