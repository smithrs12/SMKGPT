# common/risk_management.py

from __future__ import annotations
from datetime import datetime
from typing import Optional, List, Dict

from common.config import config
from common.trading_state import trading_state
from common.utils.logger import logger

# Optional RiskGovernor (drawdown halts)
try:
    from common.risk_governor import RiskGovernor  # type: ignore
except Exception:
    RiskGovernor = None  # type: ignore


def _now() -> datetime:
    return datetime.now()


def _today_eq_points() -> List[Dict]:
    """Equity points from today only (based on trading_state.equity_curve)."""
    curve = getattr(trading_state, "equity_curve", []) or []
    today = _now().date()
    pts = []
    for p in curve:
        t = p.get("time")
        e = p.get("equity")
        if t is None or e is None:
            continue
        try:
            if getattr(t, "date")() == today:
                pts.append({"time": t, "equity": float(e)})
        except Exception:
            # time might be str; ignore if unparsable
            continue
    return pts


def _last_equity() -> Optional[float]:
    pts = getattr(trading_state, "equity_curve", []) or []
    if pts:
        try:
            return float(pts[-1].get("equity"))
        except Exception:
            pass
    # Fallback: try broker (safe_api_call)
    try:
        from common import api_manager
        acct = api_manager.safe_api_call(api_manager.api.get_account)
        if acct and hasattr(acct, "equity"):
            return float(acct.equity)
    except Exception:
        pass
    return None


def _day_open_equity() -> Optional[float]:
    pts = _today_eq_points()
    if pts:
        return float(pts[0]["equity"])
    return None


def _intraday_drawdown_bps() -> int:
    """Peak-to-valley drawdown in basis points for TODAY's equity curve."""
    pts = _today_eq_points()
    if len(pts) < 2:
        return 0
    peak = float(pts[0]["equity"])
    worst_dd_bps = 0
    for p in pts:
        e = float(p["equity"])
        if e > peak:
            peak = e
        if peak > 0:
            dd_bps = int(10000 * (peak - e) / peak)
            if dd_bps > worst_dd_bps:
                worst_dd_bps = dd_bps
    return worst_dd_bps


class RiskManager:
    def __init__(self):
        # Configurable thresholds (with safe defaults)
        self.max_drawdown_bps = int(getattr(config, "MAX_DRAWDOWN_BPS", 300))     # 3%
        self.max_daily_loss_bps = int(getattr(config, "MAX_DAILY_LOSS_BPS", 200)) # 2%
        self.recent_pnl_window = int(getattr(config, "RECENT_PNL_WINDOW", 10))
        self.enable_governor = bool(getattr(config, "RISK_GOVERNOR_ENABLED", True))

    # ---- Hard checks that can block trading ----

    def check_governor_halt(self) -> bool:
        """Honor RiskGovernor (if available)."""
        if not self.enable_governor or not RiskGovernor:
            return False
        try:
            rg = RiskGovernor.for_user(getattr(config, "USER_ID", "default"))
            if rg.is_halted():
                logger.warning("⛔ RiskGovernor: halted by drawdown governor")
                return True
        except Exception:
            pass
        return False

    def check_max_drawdown(self) -> bool:
        """
        Intraday drawdown guard using equity curve (preferred).
        Returns True if trading should be paused.
        """
        try:
            dd_bps = _intraday_drawdown_bps()
            if dd_bps >= self.max_drawdown_bps:
                logger.warning(f"⚠️ Intraday drawdown hit: {dd_bps} bps ≥ {self.max_drawdown_bps} bps")
                return True
        except Exception as e:
            logger.error(f"❌ Drawdown check failed: {e}")
        return False

    def check_daily_loss_limit(self) -> bool:
        """
        Daily loss relative to today's open equity.
        Returns True if the daily loss limit is breached.
        """
        try:
            e0 = _day_open_equity()
            e1 = _last_equity()
            if e0 and e1:
                loss_bps = int(10000 * (e1 - e0) / e0)
                if loss_bps <= -self.max_daily_loss_bps:
                    logger.warning(f"⚠️ Daily loss limit hit: {loss_bps} bps ≤ -{self.max_daily_loss_bps} bps")
                    return True
        except Exception as e:
            logger.error(f"❌ Daily loss check failed: {e}")
        return False

    def block_trades_if_risky(self) -> bool:
        """
        Wrapper check for all risk controls.
        Returns True if trade activity should be paused.
        """
        if self.check_governor_halt():
            return True
        if self.check_max_drawdown():
            return True
        if self.check_daily_loss_limit():
            return True
        return False

    # ---- Metrics (for UI/analytics) ----

    def update_risk_metrics(self):
        """
        Recalculate and store risk metrics for reporting.
        - sharpe_ratio: based on simple returns from equity curve (intraday)
        - volatility: std dev of returns
        - intraday_drawdown_bps
        - daily_pnl (if equity curve present)
        """
        try:
            pts = _today_eq_points()
            if len(pts) >= 2:
                rets = []
                for i in range(1, len(pts)):
                    e_prev = float(pts[i - 1]["equity"])
                    e_curr = float(pts[i]["equity"])
                    if e_prev > 0:
                        rets.append((e_curr - e_prev) / e_prev)
                if rets:
                    avg = sum(rets) / len(rets)
                    var = sum((r - avg) ** 2 for r in rets) / len(rets)
                    vol = var ** 0.5
                    sharpe = (avg / vol) if vol > 0 else 0.0
                    trading_state.risk_metrics["sharpe_ratio"] = round(sharpe, 3)
                    trading_state.risk_metrics["volatility"] = round(vol, 6)

                # Daily PnL from first to last equity
                e0 = float(pts[0]["equity"])
                e1 = float(pts[-1]["equity"])
                trading_state.risk_metrics["daily_pnl"] = round(e1 - e0, 2)

            # Always include current intraday drawdown
            dd_bps = _intraday_drawdown_bps()
            trading_state.risk_metrics["intraday_drawdown_bps"] = int(dd_bps)

        except Exception as e:
            logger.error(f"❌ Risk metric update failed: {e}")


risk_manager = RiskManager()
