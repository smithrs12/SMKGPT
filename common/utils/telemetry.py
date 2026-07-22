# common/utils/telemetry.py
from __future__ import annotations
from typing import Any, Dict, List, Optional
from datetime import datetime, timezone
import json

try:
    from common.utils.redis_cache import get_redis_client
except Exception:
    def get_redis_client():
        return None

def _ts() -> str:
    return datetime.now(timezone.utc).isoformat()

def write_trade_log(
    user_id: str,
    *,
    symbol: str,
    side: str,
    qty: float,
    approx_price: float | None = None,
    take_profit: float | None = None,
    stop_loss: float | None = None,
    order_id: str | None = None,
    meta: Optional[Dict[str, Any]] = None,
    keep: int = 1000,
) -> None:
    rc = get_redis_client()
    if not rc: return
    key = f"user:{user_id}:trades"
    rec = {
        "ts": _ts(),
        "symbol": symbol,
        "side": side,
        "qty": qty,
        "price": approx_price,
        "tp": take_profit,
        "sl": stop_loss,
        "order_id": order_id,
        "meta": meta or {}
    }
    try:
        rc.lpush(key, json.dumps(rec))
        rc.ltrim(key, 0, keep - 1)
    except Exception:
        pass

def fetch_trade_logs(user_id: str, limit: int = 200) -> List[Dict[str, Any]]:
    rc = get_redis_client()
    if not rc: return []
    key = f"user:{user_id}:trades"
    try:
        raw = rc.lrange(key, 0, max(0, limit - 1)) or []
        out = []
        for b in raw:
            try:
                s = b.decode("utf-8") if isinstance(b, (bytes, bytearray)) else str(b)
                out.append(json.loads(s))
            except Exception:
                continue
        return out
    except Exception:
        return []

# BEGIN PATCH: Longer equity retention + minimum sampling interval
def push_equity_snapshot(
    user_id: str,
    equity: float,
    *,
    keep: int = 10000,
    min_interval_seconds: int = 300,
) -> None:
    rc = get_redis_client()
    if not rc:
        return

    key = f"user:{user_id}:equity_curve"
    now = datetime.now(timezone.utc)
    rec = {"ts": now.isoformat(), "equity": float(equity)}

    try:
        # Throttle writes so we can retain weeks of history without huge Redis growth.
        if min_interval_seconds and min_interval_seconds > 0:
            last = rc.lindex(key, 0)
            if last:
                try:
                    s = last.decode("utf-8") if isinstance(last, (bytes, bytearray)) else str(last)
                    last_obj = json.loads(s)
                    last_ts = last_obj.get("ts") or last_obj.get("t") or last_obj.get("time")
                    if isinstance(last_ts, str) and last_ts:
                        # Handle "Z" suffix if present
                        last_ts_norm = last_ts.replace("Z", "+00:00")
                        last_dt = datetime.fromisoformat(last_ts_norm)
                        if last_dt.tzinfo is None:
                            last_dt = last_dt.replace(tzinfo=timezone.utc)
                        if (now - last_dt).total_seconds() < float(min_interval_seconds):
                            return
                except Exception:
                    # If parsing fails, fall through and write a fresh point.
                    pass

        rc.lpush(key, json.dumps(rec))
        rc.ltrim(key, 0, keep - 1)
    except Exception:
        pass
# END PATCH

def get_equity_curve(user_id: str, limit: int = 500) -> List[Dict[str, Any]]:
    rc = get_redis_client()
    if not rc: return []
    key = f"user:{user_id}:equity_curve"
    try:
        raw = rc.lrange(key, 0, max(0, limit - 1)) or []
        out = []
        for b in reversed(raw):  # oldest→newest
            try:
                s = b.decode("utf-8") if isinstance(b, (bytes, bytearray)) else str(b)
                out.append(json.loads(s))
            except Exception:
                continue
        return out
    except Exception:
        return []


def write_decision_log(
    user_id: str,
    *,
    symbol: str,
    status: str,
    setup_score: float | None = None,
    model_probability: float | None = None,
    approved: bool = False,
    reasons: Optional[List[str]] = None,
    metrics: Optional[Dict[str, Any]] = None,
    execution_mode: str | None = None,
    keep: int = 2000,
) -> None:
    """Persist a complete decision trail, including rejected setups.

    Trade logs alone create survivorship bias because they omit everything the
    engine considered but declined. Decision logs are the raw material needed to
    validate thresholds and improve model confidence honestly.
    """
    rc = get_redis_client()
    if not rc:
        return
    rec = {
        "ts": _ts(),
        "symbol": str(symbol or "").upper(),
        "status": str(status or "unknown"),
        "approved": bool(approved),
        "setup_score": setup_score,
        "model_probability": model_probability,
        "reasons": list(reasons or []),
        "metrics": metrics or {},
        "execution_mode": execution_mode,
    }
    key = f"user:{user_id}:decisions"
    try:
        rc.lpush(key, json.dumps(rec, separators=(",", ":"), default=str))
        rc.ltrim(key, 0, keep - 1)
        rc.set(f"user:{user_id}:last_decision", json.dumps(rec, separators=(",", ":"), default=str), ex=86400)
    except Exception:
        pass


def fetch_decision_logs(user_id: str, limit: int = 200) -> List[Dict[str, Any]]:
    rc = get_redis_client()
    if not rc:
        return []
    key = f"user:{user_id}:decisions"
    try:
        raw = rc.lrange(key, 0, max(0, limit - 1)) or []
        out: List[Dict[str, Any]] = []
        for item in raw:
            try:
                text = item.decode("utf-8") if isinstance(item, (bytes, bytearray)) else str(item)
                out.append(json.loads(text))
            except Exception:
                continue
        return out
    except Exception:
        return []


def queue_signal_outcomes(
    user_id: str,
    *,
    symbol: str,
    entry_price: float,
    setup_score: float | None,
    model_probability: float | None,
    signal_ts: str | None = None,
    horizons_minutes: Optional[List[int]] = None,
    keep_pending: int = 1000,
) -> int:
    """Queue shadow-signal checkpoints for later MFE/MAE validation."""
    rc = get_redis_client()
    if not rc:
        return 0
    symbol = str(symbol or "").upper().strip()
    try:
        entry_price = float(entry_price)
    except Exception:
        return 0
    if not symbol or entry_price <= 0:
        return 0

    signal_ts = signal_ts or _ts()
    horizons = sorted({int(h) for h in (horizons_minutes or [15, 30, 60]) if int(h) > 0})
    queued = 0
    key = f"user:{user_id}:pending_signal_outcomes"
    for horizon in horizons:
        identity = f"{symbol}:{signal_ts}:{horizon}"
        marker = f"user:{user_id}:signal_outcome_pending:{identity}"
        try:
            created = rc.set(marker, "1", nx=True, ex=max(86400, horizon * 120))
            if not created:
                continue
        except Exception:
            # Older/mocked Redis clients may not support NX. Duplicate checkpoints
            # are preferable to losing the entire validation record.
            pass
        record = {
            "id": identity,
            "symbol": symbol,
            "signal_ts": signal_ts,
            "due_ts": (
                datetime.fromisoformat(signal_ts.replace("Z", "+00:00"))
                .astimezone(timezone.utc)
                .timestamp()
                + horizon * 60
            ),
            "horizon_minutes": horizon,
            "entry_price": entry_price,
            "setup_score": setup_score,
            "model_probability": model_probability,
        }
        try:
            rc.lpush(key, json.dumps(record, separators=(",", ":"), default=str))
            queued += 1
        except Exception:
            continue
    try:
        rc.ltrim(key, 0, max(0, keep_pending - 1))
    except Exception:
        pass
    return queued


def fetch_pending_signal_outcomes(user_id: str, limit: int = 1000) -> List[Dict[str, Any]]:
    rc = get_redis_client()
    if not rc:
        return []
    try:
        raw = rc.lrange(f"user:{user_id}:pending_signal_outcomes", 0, max(0, limit - 1)) or []
        out = []
        for item in raw:
            try:
                text = item.decode("utf-8") if isinstance(item, (bytes, bytearray)) else str(item)
                out.append(json.loads(text))
            except Exception:
                continue
        return out
    except Exception:
        return []


def replace_pending_signal_outcomes(user_id: str, records: List[Dict[str, Any]]) -> None:
    rc = get_redis_client()
    if not rc:
        return
    key = f"user:{user_id}:pending_signal_outcomes"
    try:
        pipe = rc.pipeline()
        pipe.delete(key)
        for record in reversed(records):
            pipe.lpush(key, json.dumps(record, separators=(",", ":"), default=str))
        pipe.execute()
    except Exception:
        # Fallback for lightweight Redis clients without pipelines.
        try:
            rc.delete(key)
            for record in reversed(records):
                rc.lpush(key, json.dumps(record, separators=(",", ":"), default=str))
        except Exception:
            pass


def write_signal_outcome(
    user_id: str,
    record: Dict[str, Any],
    *,
    keep: int = 3000,
) -> None:
    rc = get_redis_client()
    if not rc:
        return
    payload = {"resolved_ts": _ts(), **dict(record or {})}
    key = f"user:{user_id}:signal_outcomes"
    try:
        rc.lpush(key, json.dumps(payload, separators=(",", ":"), default=str))
        rc.ltrim(key, 0, keep - 1)
    except Exception:
        pass


def fetch_signal_outcomes(user_id: str, limit: int = 1000) -> List[Dict[str, Any]]:
    rc = get_redis_client()
    if not rc:
        return []
    try:
        raw = rc.lrange(f"user:{user_id}:signal_outcomes", 0, max(0, limit - 1)) or []
        out = []
        for item in raw:
            try:
                text = item.decode("utf-8") if isinstance(item, (bytes, bytearray)) else str(item)
                out.append(json.loads(text))
            except Exception:
                continue
        return out
    except Exception:
        return []


def mark_bot_position(
    user_id: str,
    *,
    symbol: str,
    order_id: str | None = None,
    meta: Optional[Dict[str, Any]] = None,
) -> None:
    """Record that a position was opened by the canonical SMKGPT executor.

    Broker accounts aggregate positions by symbol, so this ownership registry is
    deliberately conservative: EOD automation may act only on symbols present
    here. Use a dedicated Alpaca account for the bot if manual and automated
    trading could overlap in the same symbol.
    """
    rc = get_redis_client()
    if not rc:
        return
    symbol = str(symbol or "").upper().strip()
    if not symbol:
        return
    payload = {
        "symbol": symbol,
        "opened_ts": _ts(),
        "order_id": order_id,
        "meta": meta or {},
    }
    try:
        rc.hset(
            f"user:{user_id}:bot_positions",
            symbol,
            json.dumps(payload, separators=(",", ":"), default=str),
        )
    except Exception:
        pass


def fetch_bot_positions(user_id: str) -> Dict[str, Dict[str, Any]]:
    """Return the canonical executor's Redis-backed position ownership map."""
    rc = get_redis_client()
    if not rc:
        return {}
    try:
        raw = rc.hgetall(f"user:{user_id}:bot_positions") or {}
    except Exception:
        return {}

    out: Dict[str, Dict[str, Any]] = {}
    for raw_symbol, raw_payload in raw.items():
        try:
            symbol = (
                raw_symbol.decode("utf-8")
                if isinstance(raw_symbol, (bytes, bytearray))
                else str(raw_symbol)
            ).upper().strip()
            text = (
                raw_payload.decode("utf-8")
                if isinstance(raw_payload, (bytes, bytearray))
                else str(raw_payload)
            )
            payload = json.loads(text) if text else {}
            out[symbol] = payload if isinstance(payload, dict) else {"symbol": symbol}
        except Exception:
            continue
    return out


def clear_bot_position(user_id: str, symbol: str) -> None:
    rc = get_redis_client()
    if not rc:
        return
    symbol = str(symbol or "").upper().strip()
    if not symbol:
        return
    try:
        rc.hdel(f"user:{user_id}:bot_positions", symbol)
    except Exception:
        pass
