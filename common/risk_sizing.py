from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Dict


@dataclass(frozen=True)
class PositionSize:
    qty: int
    risk_per_share: float
    risk_dollars: float
    notional: float
    max_notional: float
    reason: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def calculate_position_size(
    *,
    equity: float,
    buying_power: float,
    price: float,
    stop_price: float,
    risk_pct: float = 0.0025,
    max_notional_pct: float = 0.10,
    max_trade_amount: float = 5_000.0,
    max_qty: int = 10_000,
) -> PositionSize:
    """Size by dollars at risk, then cap by notional and buying power.

    This deliberately does not force a minimum share. If the account cannot
    afford one share while respecting the risk budget, qty is zero.
    """

    equity = max(0.0, float(equity or 0.0))
    buying_power = max(0.0, float(buying_power or 0.0))
    price = float(price or 0.0)
    stop_price = float(stop_price or 0.0)
    risk_pct = max(0.0, min(float(risk_pct or 0.0), 0.05))
    max_notional_pct = max(0.0, min(float(max_notional_pct or 0.0), 1.0))
    max_trade_amount = max(0.0, float(max_trade_amount or 0.0))
    max_qty = max(0, int(max_qty or 0))

    if price <= 0 or stop_price <= 0:
        return PositionSize(0, 0.0, 0.0, 0.0, 0.0, "Invalid price or stop")

    risk_per_share = abs(price - stop_price)
    if risk_per_share <= 0:
        return PositionSize(0, 0.0, 0.0, 0.0, 0.0, "Stop does not create measurable risk")

    if equity <= 0:
        return PositionSize(0, risk_per_share, 0.0, 0.0, 0.0, "Account equity unavailable")

    risk_budget = equity * risk_pct
    notional_cap = min(
        equity * max_notional_pct if max_notional_pct > 0 else float("inf"),
        max_trade_amount if max_trade_amount > 0 else float("inf"),
        buying_power if buying_power > 0 else float("inf"),
    )

    if notional_cap <= 0 or risk_budget <= 0:
        return PositionSize(0, risk_per_share, risk_budget, 0.0, max(0.0, notional_cap), "No usable risk or notional budget")

    qty_by_risk = int(risk_budget // risk_per_share)
    qty_by_notional = int(notional_cap // price)
    qty = min(qty_by_risk, qty_by_notional, max_qty if max_qty > 0 else qty_by_notional)

    if qty <= 0:
        return PositionSize(
            0,
            round(risk_per_share, 6),
            round(risk_budget, 2),
            0.0,
            round(notional_cap, 2),
            "Risk controls do not permit one share",
        )

    actual_risk = qty * risk_per_share
    actual_notional = qty * price
    return PositionSize(
        qty=qty,
        risk_per_share=round(risk_per_share, 6),
        risk_dollars=round(actual_risk, 2),
        notional=round(actual_notional, 2),
        max_notional=round(notional_cap, 2),
        reason="Sized by stop risk and capped by notional",
    )
