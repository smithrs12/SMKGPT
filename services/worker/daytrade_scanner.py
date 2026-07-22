# services/worker/daytrade_scanner.py
from __future__ import annotations
import math
from typing import List, Tuple, Optional
from datetime import datetime, timedelta, timezone  # noqa: F401  (timezone kept for future use)

from common import api_manager
from common.utils.logger import logger

# A liquid core universe (mega caps + active ETFs + popular movers).
CORE_UNIVERSE = [
    "SPY","QQQ","IWM","DIA","TQQQ","SQQQ","SOXL","SOXS",
    "AAPL","MSFT","NVDA","TSLA","AMZN","META","GOOGL","AMD","INTC","MU","SMCI","TSM",
    "NFLX","AVGO","CRM","PLTR","COIN","AFRM","ROKU","SNAP","PINS","SHOP",
    "UBER","LYFT","DKNG","NKE","BA","RIVN","LCID","NIO","XPEV","LI",
    "GME","AMC","CVNA","SOFI","F","GM","PFE","MRNA","NVAX",
    "JPM","BAC","WFC","C","T","VZ",
]

def _safe(v, default=None):
    return default if v is None else v

def _pct(a, b) -> float:
    try:
        if b is None or b == 0 or a is None:
            return 0.0
        return (a - b) / b
    except Exception:
        return 0.0

def _score(gap: float, mom5: float, dollar_vol5: float) -> float:
    # Composite of |gap| + |5m momentum| + a light liquidity term
    return (abs(gap) * 0.5) + (abs(mom5) * 0.4) + (math.log10(max(dollar_vol5, 1.0)) * 0.1)

def _latest_price(client, sym: str) -> Optional[float]:
    """Try quote → last 1Min bar. (Uses feed-fallback wrapped methods)."""
    try:
        q = api_manager.safe_api_call(client.get_latest_quote, sym)
        # safe_api_call returns a string sentinel on SIP errors; treat as missing
        if q and not isinstance(q, str):
            ap = _safe(getattr(q, "ap", None), _safe(getattr(q, "ask_price", None), None))
            bp = _safe(getattr(q, "bp", None), _safe(getattr(q, "bid_price", None), None))
            if ap and bp:
                return (float(ap) + float(bp)) / 2.0
            if ap:
                return float(ap)
            if bp:
                return float(bp)
    except Exception:
        pass
    try:
        bars = api_manager.safe_api_call(client.get_bars, sym, "1Min", limit=1)
        # Handle SIP sentinel or empty
        if not bars or isinstance(bars, str):
            return None
        # listlike or BarSet; try both
        try:
            b = list(bars)[0]
        except Exception:
            b = bars[-1] if hasattr(bars, "__getitem__") else None
        if b is not None:
            return float(_safe(getattr(b, "c", None), _safe(getattr(b, "close", None), None)) or 0.0)
    except Exception:
        pass
    return None

def _prev_close(client, sym: str) -> Optional[float]:
    """Previous daily close via daily bars (IEX-safe)."""
    try:
        bars = api_manager.safe_api_call(client.get_bars, sym, "1Day", limit=2)
        if not bars or isinstance(bars, str):
            return None
        seq = list(bars)
        if len(seq) >= 2:
            prev = seq[-2]
            return float(_safe(getattr(prev, "c", None), getattr(prev, "close", None)) or 0.0)
        elif len(seq) == 1:
            b = seq[0]
            return float(_safe(getattr(b, "c", None), getattr(b, "close", None)) or 0.0)
    except Exception:
        pass
    return None

def _last_six_minutes(client, sym: str):
    """Return a list of the last 6 1-minute bars (or [])."""
    try:
        bars = api_manager.safe_api_call(client.get_bars, sym, "1Min", limit=6)
        return list(bars) if (bars and not isinstance(bars, str)) else []
    except Exception:
        return []

def scan_daytrade_candidates(api=None, cfg=None, limit: int = 30) -> List[str]:
    """
    Build a dynamic intraday watchlist using only IEX-safe endpoints:
      - latest quote (mid/ask/bid) for price
      - 1Min bars for intraday stats
      - 1Day bars for previous close

    Filters:
      - Price within [DAY_PRICE_MIN, DAY_PRICE_MAX]
      - Gap from previous close >= DAY_GAP_MIN (abs)
      - Last-minute volume spike ratio >= DAY_RVOL_MIN (min_bar.v / avg of prior 5)
      - 5-min dollar volume >= DAY_MIN_DOLLAR_VOL

    Returns tickers sorted by a composite score.
    """
    # Ensure the REST client exists and feed fallback wrappers are installed
    client = api or api_manager.get_api() or api_manager.initialize_api()
    try:
        api_manager.enable_alpaca_feed_fallback()
    except Exception:
        pass

    if client is None or not hasattr(client, "get_bars"):
        logger.deduped_log("warning", "daytrade_scanner: Alpaca client not ready", cooldown_sec=60)
        return []

    # Tunables
    price_min = getattr(cfg, "DAY_PRICE_MIN", 2.0)
    price_max = getattr(cfg, "DAY_PRICE_MAX", 150.0)
    gap_min   = getattr(cfg, "DAY_GAP_MIN", 0.02)
    rvol_min  = getattr(cfg, "DAY_RVOL_MIN", 1.5)
    min_dv    = getattr(cfg, "DAY_MIN_DOLLAR_VOL", 5_000_000)

    scored: List[Tuple[str, float]] = []

    for sym in CORE_UNIVERSE:
        try:
            price = _latest_price(client, sym)
            prev_close = _prev_close(client, sym)
            if not price or not prev_close:
                continue
            if price < price_min or price > price_max:
                continue

            gap = abs(_pct(price, prev_close))
            if gap < gap_min:
                continue

            bars = _last_six_minutes(client, sym)
            if len(bars) < 6:
                # accept on gap alone if very early / data light; low score
                scored.append((sym, _score(gap, 0.0, 1.0)))
                continue

            last = bars[-1]
            prior5 = bars[-6:-1]

            # 5-min momentum (% change from open of first prior bar to close of last prior bar)
            try:
                o0 = float(_safe(getattr(prior5[0], "o", None), getattr(prior5[0], "open", None)) or 0.0)
                c4 = float(_safe(getattr(prior5[-1], "c", None), getattr(prior5[-1], "close", None)) or 0.0)
                mom5 = _pct(c4, o0)
            except Exception:
                mom5 = 0.0

            # Volume spike ratio (last minute vs avg prior 5)
            vols = []
            for b in prior5:
                vols.append(float(_safe(getattr(b, "v", None), getattr(b, "volume", None)) or 0.0))
            avg_prior_vol = max(sum(vols) / 5.0, 1.0)
            last_vol = float(_safe(getattr(last, "v", None), getattr(last, "volume", None)) or 0.0)
            spike_ratio = last_vol / avg_prior_vol if avg_prior_vol > 0 else 0.0

            # 5-min dollar volume (approx: vol * vw or vol * last close)
            price_ref = float(_safe(getattr(last, "c", None), getattr(last, "close", None)) or price)
            dv5 = 0.0
            for b in prior5:
                v = float(_safe(getattr(b, "v", None), getattr(b, "volume", None)) or 0.0)
                vw = _safe(getattr(b, "vw", None), None)
                p = float(vw) if vw is not None else price_ref
                dv5 += v * p

            if spike_ratio < rvol_min:
                continue
            if dv5 < min_dv:
                continue

            scored.append((sym, _score(gap, mom5, dv5)))
        except Exception:
            continue

    scored.sort(key=lambda x: x[1], reverse=True)
    return [s for s, _ in scored[: max(1, int(limit))]]
