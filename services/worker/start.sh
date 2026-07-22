#!/usr/bin/env bash
set -euo pipefail

echo "🏁 Worker booting..."

# Optional smoke check (non-fatal is usually nicer in prod; keep exit 1 if you want hard fail)
if [ -f services/worker/smoke_check.py ]; then
  echo "🔎 Running smoke check..."
  python services/worker/smoke_check.py || echo "⚠️ Smoke check failed (continuing)"
fi

# Choose your main entry
exec python services/worker/trading_worker.py
# Or:
# exec python services/worker/main_user_isolated.py
