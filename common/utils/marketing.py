# common/utils/marketing.py
import os
import requests
from datetime import datetime

_K_API = os.getenv("KLAVIYO_PRIVATE_KEY", "").strip()

def klaviyo_track(metric_name: str, email: str, properties: dict | None = None) -> bool:
    """
    Send an event to Klaviyo (V2 Events API).
    Requires env: KLAVIYO_PRIVATE_KEY
    """
    if not _K_API or not email or not metric_name:
        return False

    headers = {
        "Authorization": f"Bearer {_K_API}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    payload = {
        "data": {
            "type": "event",
            "attributes": {
                "profile": {"email": email},
                "metric": {"name": metric_name},
                "properties": properties or {},
                "time": datetime.utcnow().isoformat(),
            },
        }
    }
    try:
        r = requests.post("https://a.klaviyo.com/api/events/", headers=headers, json=payload, timeout=8)
        return r.ok
    except Exception:
        return False


def klaviyo_identify(email: str, properties: dict | None = None) -> bool:
    """
    Create/update a Klaviyo profile with basic attributes (V2 Profiles API).
    Accepts keys like first_name, last_name, full_name, etc.
    """
    if not _K_API or not email:
        return False

    headers = {
        "Authorization": f"Bearer {_K_API}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    attrs = {"email": email}
    if properties:
        # Map common fields if provided
        if "first_name" in properties: attrs["first_name"] = properties["first_name"]
        if "last_name" in properties:  attrs["last_name"]  = properties["last_name"]
        # You can attach arbitrary custom properties under "properties"
        custom = {k: v for k, v in properties.items() if k not in ("first_name", "last_name")}
        if custom:
            attrs["properties"] = custom

    payload = {
        "data": {
            "type": "profile",
            "attributes": attrs,
        }
    }

    try:
        r = requests.post("https://a.klaviyo.com/api/profiles/", headers=headers, json=payload, timeout=8)
        # 201 Created or 202 Accepted are typical; treat any 2xx as success
        return 200 <= r.status_code < 300
    except Exception:
        return False
