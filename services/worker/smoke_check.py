# services/worker/smoke_check.py
import os
import sys


def _is_multi_tenant() -> bool:
    return os.getenv("MULTI_TENANT", "0").strip().lower() in ("1", "true", "yes")


def main():
    # ===== Import sanity =====
    __import__("common.config")
    __import__("common.trading_state")
    __import__("common.market_regime")
    __import__("common.model_training")
    __import__("common.execution_manager")
    __import__("common.utils.redis_cache")

    # ===== Mode-aware config warnings =====
    if _is_multi_tenant():
        print("ℹ️ Multi-tenant mode detected: skipping env key checks (per-user creds live in Redis).")
    else:
        missing = [
            k for k in (
                "ALPACA_PAPER_API_KEY",
                "ALPACA_PAPER_SECRET_KEY",
                "ALPACA_LIVE_API_KEY",
                "ALPACA_LIVE_SECRET_KEY",
            )
            if not os.getenv(k)
        ]
        if missing:
            print(f"⚠️ Missing config keys: {', '.join(missing)}")

        user_id = os.getenv("USER_SESSION_ID") or os.getenv("USER_ID") or "default_user"
        print(f"📂 Initialized trading state for USER_ID = {user_id}")

    # ===== Redis sanity =====
    from common.utils.redis_cache import get_redis_client
    rc = get_redis_client()
    if rc is None:
        print("⚠️ REDIS_URL not set or Redis unavailable — continuing, but caching disabled.")
    else:
        rc.ping()
        print("✅ Redis ping OK")

    print("✅ Smoke check passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
