# services/web/dashboard_data.py
from __future__ import annotations
from typing import List, Dict
import pandas as pd
import streamlit as st

# Real sources
from common.trading_state import trading_state
from common.config import config
from common import api_manager  # has api_manager.api + safe_api_call
from common.model_training import ensemble_model  # for confidence (if trained)


def _get_alpaca_api():
    """Prefer the session client; fallback to global api_manager.api."""
    api = None
    try:
        api = st.session_state.get("alpaca_api")
    except Exception:
        pass
    return api or getattr(api_manager, "api", None)


# ---------------------------
# Account / PnL / Positions
# ---------------------------

def get_live_pnl() -> float:
    """
    Real PnL = equity - cash (unrealized). Falls back to 0 if unavailable.
    """
    api = _get_alpaca_api()
    if not api:
        return 0.0
    try:
        account = api_manager.safe_api_call(api.get_account)
        if not account:
            return 0.0
        pnl = float(account.equity) - float(account.cash)
        return round(pnl, 2)
    except Exception as e:
        print(f"⚠️ Error fetching PnL: {e}")
        return 0.0


def get_open_positions() -> pd.DataFrame:
    """
    Real open positions from Alpaca. Adds a Sector column using a simple mapping.
    """
    cols = ["Symbol", "Qty", "Avg Entry", "Current Price", "Unrealized PnL", "Market Value", "Sector"]
    api = _get_alpaca_api()
    if not api:
        return pd.DataFrame(columns=cols)

    try:
        positions = api_manager.safe_api_call(api.list_positions) or []
        if not positions:
            return pd.DataFrame(columns=cols)

        rows = []
        for p in positions:
            rows.append({
                "Symbol": p.symbol,
                "Qty": int(float(p.qty)),
                "Avg Entry": round(float(p.avg_entry_price), 2),
                "Current Price": round(float(p.current_price), 2),
                "Unrealized PnL": round(float(p.unrealized_pl), 2),
                "Market Value": round(float(p.market_value), 2),
            })
        df = pd.DataFrame(rows)

        # Simple sector mapping (expand/replace with a real lookup if you have one)
        sector_mapping = {
            "AAPL": "Technology", "MSFT": "Technology", "GOOG": "Technology", "GOOGL": "Technology",
            "AMZN": "Consumer Discretionary", "TSLA": "Consumer Discretionary",
            "NVDA": "Technology", "AMD": "Technology", "INTC": "Technology",
            "META": "Communication Services", "NFLX": "Communication Services",
        }
        df["Sector"] = df["Symbol"].map(sector_mapping).fillna("Other")
        return df[cols]
    except Exception as e:
        print(f"⚠️ Error fetching positions: {e}")
        return pd.DataFrame(columns=cols)


# ---------------------------
# Watchlist & Signals
# ---------------------------

def _signal_from_confidence(conf: float, thr: float) -> str:
    """
    BUY if conf >= thr; SELL if conf <= 1-thr; else HOLD.
    """
    if conf >= thr:
        return "BUY"
    if conf <= (1.0 - thr):
        return "SELL"
    return "HOLD"


def get_watchlist() -> pd.DataFrame:
    """
    Real watchlist from trading_state.current_watchlist.
    Confidence via ensemble_model if available, else ~0.5.
    """
    tickers = trading_state.current_watchlist or []
    if not tickers:
        return pd.DataFrame(columns=["Ticker", "Signal", "Confidence"])

    rows = []
    thr = float(getattr(config, "ENSEMBLE_CONFIDENCE_THRESHOLD", 0.65))

    for t in tickers:
        # Try ensemble model confidence; if not trained, default 0.5
        try:
            # If you have a convenience method like ensemble_model.predict_weighted_proba(t)
            if hasattr(ensemble_model, "predict_weighted_proba"):
                conf = float(ensemble_model.predict_weighted_proba(t))
            else:
                conf = 0.5
        except Exception:
            conf = 0.5

        signal = _signal_from_confidence(conf, thr)
        rows.append({"Ticker": t, "Signal": signal, "Confidence": round(conf, 3)})

    df = pd.DataFrame(rows)
    return df.sort_values(["Signal", "Confidence"], ascending=[True, False]).reset_index(drop=True)


# ---------------------------
# Trade logs & Equity curve
# ---------------------------

def get_trade_logs(user_id: str, limit: int = 200) -> pd.DataFrame:
    try:
        from common.utils.telemetry import fetch_trade_logs
        rows: List[Dict] = fetch_trade_logs(user_id, limit=limit)
        if not rows:
            return pd.DataFrame(columns=["ts","symbol","side","qty","price","tp","sl","order_id"])
        df = pd.DataFrame(rows)
        df["ts"] = pd.to_datetime(df["ts"], errors="coerce")
        df.sort_values("ts", ascending=False, inplace=True)
        return df
    except Exception:
        return pd.DataFrame(columns=["ts","symbol","side","qty","price","tp","sl","order_id"])


def normalize_trade_log_df(df: pd.DataFrame, tz: str = "America/New_York") -> pd.DataFrame:
    """Return a copy of *df* with Day Trader UI schema and localized timestamps."""
    if df is None or df.empty:
        return pd.DataFrame(columns=["Time", "Symbol", "Side", "Qty", "Price", "TP", "SL", "order_id"]) if df is None else df

    out = df.copy()
    rename_map = {
        "ts": "Time",
        "Timestamp": "Time",
        "symbol": "Symbol",
        "Ticker": "Symbol",
        "side": "Side",
        "Action": "Side",
        "qty": "Qty",
        "shares": "Qty",
        "price": "Price",
        "avg_price": "Price",
        "tp": "TP",
        "sl": "SL",
    }
    out = out.rename(columns={k: v for k, v in rename_map.items() if k in out.columns})

    for col, default in [("Symbol", ""), ("Side", ""), ("Qty", 0), ("Price", 0.0), ("Time", pd.NaT)]:
        if col not in out.columns:
            out[col] = default

    try:
        parsed = pd.to_datetime(out["Time"], utc=True, errors="coerce")
        if tz:
            out["Time"] = parsed.dt.tz_convert(tz)
        else:
            out["Time"] = parsed
    except Exception:
        pass

    cols_order = ["Time", "Symbol", "Side", "Qty", "Price", "TP", "SL"]
    existing = [c for c in cols_order if c in out.columns]
    remainder = [c for c in out.columns if c not in existing]
    return out[existing + remainder]

def get_equity_curve(user_id: str, limit: int = 500) -> pd.DataFrame:
    try:
        from common.utils.telemetry import get_equity_curve as _gec
        pts = _gec(user_id, limit=limit)
        if not pts:
            return pd.DataFrame(columns=["ts","equity"])
        df = pd.DataFrame(pts)
        df["ts"] = pd.to_datetime(df["ts"], errors="coerce")
        df.sort_values("ts", inplace=True)
        return df
    except Exception:
        return pd.DataFrame(columns=["ts","equity"])

# ---------------------------
# Account / Market status
# ---------------------------

def get_account_summary() -> dict:
    api = _get_alpaca_api()
    if not api:
        # If you want to hide data when not connected, return zeros
        return {
            "equity": 0.0,
            "cash": 0.0,
            "buying_power": 0.0,
            "day_trade_count": 0,
            "pattern_day_trader": False,
        }

    try:
        account = api_manager.safe_api_call(api.get_account)
        if not account:
            return {
                "equity": 0.0,
                "cash": 0.0,
                "buying_power": 0.0,
                "day_trade_count": 0,
                "pattern_day_trader": False,
            }
        return {
            "equity": float(account.equity),
            "cash": float(account.cash),
            "buying_power": float(account.buying_power),
            "day_trade_count": int(getattr(account, "daytrade_count", 0)),
            "pattern_day_trader": bool(getattr(account, "pattern_day_trader", False)),
        }
    except Exception as e:
        print(f"⚠️ Error fetching account summary: {e}")
        return {
            "equity": 0.0,
            "cash": 0.0,
            "buying_power": 0.0,
            "day_trade_count": 0,
            "pattern_day_trader": False,
        }


def get_market_status() -> dict:
    api = _get_alpaca_api()
    if not api:
        return {"is_open": False, "next_open": None, "next_close": None}
    try:
        clock = api_manager.safe_api_call(api.get_clock)
        if not clock:
            return {"is_open": False, "next_open": None, "next_close": None}

        # clock.next_open/next_close are datetimes on Alpaca v2
        nxt_open = getattr(clock, "next_open", None)
        nxt_close = getattr(clock, "next_close", None)

        return {
            "is_open": bool(clock.is_open),
            "next_open": nxt_open.strftime("%H:%M") if hasattr(nxt_open, "strftime") else None,
            "next_close": nxt_close.strftime("%H:%M") if hasattr(nxt_close, "strftime") else None,
        }
    except Exception as e:
        print(f"⚠️ Error fetching market status: {e}")
        return {"is_open": False, "next_open": None, "next_close": None}


# ---------------------------
# Performance / Risk / Allocation
# ---------------------------

def get_performance_metrics() -> dict:
    """
    Pulls from trading_state.risk_metrics when available; otherwise minimal fields.
    """
    m = trading_state.risk_metrics or {}
    return {
        "total_return": float(m.get("total_return", 0.0)),
        "sharpe_ratio": float(m.get("sharpe_ratio", 0.0)),
        "max_drawdown": float(m.get("max_drawdown", 0.0)),
        "win_rate": float(m.get("win_rate", 0.0)),
        "avg_trade_duration": int(m.get("avg_trade_duration", 0)),
        "total_trades": int(m.get("total_trades", len(trading_state.trade_outcomes or []))),
    }


def get_sector_allocation() -> pd.DataFrame:
    """
    Allocation from current positions (real).
    """
    pos = get_open_positions()
    if pos.empty or "Market Value" not in pos.columns:
        return pd.DataFrame(columns=["Sector", "Allocation %", "Value"])

    # Ensure Sector exists
    if "Sector" not in pos.columns:
        pos["Sector"] = "Other"

    sector_val = pos.groupby("Sector")["Market Value"].sum().reset_index()
    total = float(sector_val["Market Value"].sum() or 0.0)
    sector_val.rename(columns={"Market Value": "Value"}, inplace=True)
    sector_val["Allocation %"] = (sector_val["Value"] / total * 100).round(2) if total > 0 else 0.0
    return sector_val.sort_values("Allocation %", ascending=False)


def get_risk_metrics() -> dict:
    """
    Uses trading_state.risk_metrics if populated; otherwise computes a couple from open positions.
    """
    metrics = dict(trading_state.risk_metrics or {})
    if metrics:
        # Normalize types
        out = {}
        out["portfolio_beta"] = float(metrics.get("portfolio_beta", 1.0))
        out["volatility"] = float(metrics.get("volatility", 0.0))
        out["var_95"] = float(metrics.get("var_95", 0.0))
        out["concentration"] = float(metrics.get("concentration", 0.0))
        return out

    # Compute a minimal set from open positions
    pos = get_open_positions()
    if pos.empty or "Market Value" not in pos.columns:
        return {"portfolio_beta": 1.0, "volatility": 0.0, "var_95": 0.0, "concentration": 0.0}

    total = float(pos["Market Value"].sum() or 0.0)
    max_pos = float(pos["Market Value"].max() or 0.0)
    concentration = (max_pos / total) if total > 0 else 0.0
    return {"portfolio_beta": 1.0, "volatility": 0.0, "var_95": 0.0, "concentration": round(concentration, 4)}
