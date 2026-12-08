"""Risk calculations for AYMAN EURUSD V1.

This module DOES NOT place, modify, or close orders.
All monetary conversion and trading-cost inputs must come from the broker/account
symbol specifications or verified account data. Do not use the test values below
for live trading.
"""

from __future__ import annotations

import math
from typing import Any, Dict, Optional


MAX_ALLOWED_LOSS_USD = 5.0
MIN_REWARD_RISK = 1.5


def _positive_number(name: str, value: Any, *, allow_zero: bool = False) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number")
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")
    if number < 0 or (number == 0 and not allow_zero):
        qualifier = "zero or greater" if allow_zero else "greater than zero"
        raise ValueError(f"{name} must be {qualifier}")
    return number


def _floor_to_step(value: float, step: float) -> float:
    # Small epsilon avoids losing a valid step due to binary floating-point noise.
    return math.floor((value + step * 1e-10) / step) * step


def calculate_trade_risk(
    *,
    side: str,
    entry_price: float,
    invalidation_price: float,
    target_price: float,
    stop_buffer_price: float,
    price_value_per_lot_per_price_unit: float,
    spread_price: float,
    slippage_per_side_price: float,
    commission_per_lot_per_side_usd: float,
    min_lot: float,
    lot_step: float,
    max_lot: float,
    max_loss_usd: float = MAX_ALLOWED_LOSS_USD,
    min_reward_risk: float = MIN_REWARD_RISK,
) -> Dict[str, Any]:
    """Calculate a technically placed stop and the largest safe lot size.

    `price_value_per_lot_per_price_unit` means USD P/L for a 1.0 price-unit
    movement on 1.0 lot. Obtain it from verified broker/account contract specs.

    Costs:
      * spread_price: full spread in EURUSD price units for the round trip
      * slippage_per_side_price: adverse slippage per side, in price units
      * commission_per_lot_per_side_usd: commission for one side, per lot

    `stop_buffer_price` is an explicit price distance added beyond the technical
    invalidation level. It must be selected by the strategy layer; this module
    does not invent a technical stop or infer broker specifications.
    """

    direction = str(side).strip().upper()
    if direction not in {"BUY", "SELL"}:
        raise ValueError("side must be BUY or SELL")

    entry = _positive_number("entry_price", entry_price)
    invalidation = _positive_number("invalidation_price", invalidation_price)
    target = _positive_number("target_price", target_price)
    buffer = _positive_number("stop_buffer_price", stop_buffer_price, allow_zero=True)
    value_per_price_unit = _positive_number(
        "price_value_per_lot_per_price_unit",
        price_value_per_lot_per_price_unit,
    )
    spread = _positive_number("spread_price", spread_price, allow_zero=True)
    slippage = _positive_number(
        "slippage_per_side_price", slippage_per_side_price, allow_zero=True
    )
    commission = _positive_number(
        "commission_per_lot_per_side_usd",
        commission_per_lot_per_side_usd,
        allow_zero=True,
    )
    minimum = _positive_number("min_lot", min_lot)
    step = _positive_number("lot_step", lot_step)
    maximum = _positive_number("max_lot", max_lot)
    loss_cap = _positive_number("max_loss_usd", max_loss_usd)
    rr_required = _positive_number("min_reward_risk", min_reward_risk)

    if minimum > maximum:
        raise ValueError("min_lot cannot exceed max_lot")
    if loss_cap > MAX_ALLOWED_LOSS_USD + 1e-9:
        raise ValueError(
            f"max_loss_usd cannot exceed the strategy hard cap of "
            f"{MAX_ALLOWED_LOSS_USD:.2f} USD"
        )

    if direction == "BUY":
        if not invalidation < entry:
            raise ValueError("For BUY, invalidation_price must be below entry_price")
        if not target > entry:
            raise ValueError("For BUY, target_price must be above entry_price")
        stop = invalidation - buffer
        gross_loss_distance = entry - stop
        gross_reward_distance = target - entry
    else:
        if not invalidation > entry:
            raise ValueError("For SELL, invalidation_price must be above entry_price")
        if not target < entry:
            raise ValueError("For SELL, target_price must be below entry_price")
        stop = invalidation + buffer
        gross_loss_distance = stop - entry
        gross_reward_distance = entry - target

    if stop <= 0:
        raise ValueError("Calculated stop price must be greater than zero")

    # Round-trip spread + adverse slippage on entry and exit, expressed in price.
    total_adverse_cost_price = spread + (2.0 * slippage)
    risk_cost_per_lot = (
        (gross_loss_distance + total_adverse_cost_price)
        * value_per_price_unit
        + (2.0 * commission)
    )
    reward_cost_per_lot = (
        total_adverse_cost_price * value_per_price_unit
        + (2.0 * commission)
    )
    gross_reward_per_lot = gross_reward_distance * value_per_price_unit
    net_reward_per_lot = gross_reward_per_lot - reward_cost_per_lot

    if risk_cost_per_lot <= 0:
        raise ValueError("Calculated risk per lot is invalid")

    raw_lots = loss_cap / risk_cost_per_lot
    capped_lots = min(raw_lots, maximum)
    lots = _floor_to_step(capped_lots, step)
    # Normalize floating-point representation for readable output.
    lots = round(lots, 8)

    base = {
        "side": direction,
        "entry_price": entry,
        "invalidation_price": invalidation,
        "stop_loss_price": stop,
        "target_price": target,
        "stop_buffer_price": buffer,
        "gross_stop_distance_price": gross_loss_distance,
        "gross_target_distance_price": gross_reward_distance,
        "spread_price": spread,
        "slippage_per_side_price": slippage,
        "commission_per_lot_per_side_usd": commission,
        "risk_per_lot_usd": risk_cost_per_lot,
        "net_reward_per_lot_usd": net_reward_per_lot,
        "max_loss_usd": loss_cap,
        "minimum_reward_risk": rr_required,
    }

    if lots + 1e-10 < minimum:
        min_lot_risk = risk_cost_per_lot * minimum
        return {
            **base,
            "approved": False,
            "reason": "MINIMUM_LOT_EXCEEDS_MAX_LOSS",
            "lot_size": 0.0,
            "estimated_max_loss_usd": min_lot_risk,
            "minimum_lot": minimum,
            "message": (
                f"Rejected: minimum lot {minimum:g} would risk "
                f"${min_lot_risk:.2f}, above the ${loss_cap:.2f} limit."
            ),
        }

    estimated_loss = risk_cost_per_lot * lots
    estimated_net_reward = net_reward_per_lot * lots

    if net_reward_per_lot <= 0:
        reward_risk = 0.0
    else:
        reward_risk = net_reward_per_lot / risk_cost_per_lot

    if estimated_loss > loss_cap + 1e-8:
        # Defensive guard against rounding or unexpected numeric behavior.
        return {
            **base,
            "approved": False,
            "reason": "LOSS_CAP_EXCEEDED_AFTER_ROUNDING",
            "lot_size": 0.0,
            "estimated_max_loss_usd": estimated_loss,
        }

    if reward_risk + 1e-12 < rr_required:
        return {
            **base,
            "approved": False,
            "reason": "NET_REWARD_RISK_TOO_LOW",
            "lot_size": lots,
            "estimated_max_loss_usd": estimated_loss,
            "estimated_net_reward_usd": estimated_net_reward,
            "net_reward_risk_ratio": reward_risk,
            "message": (
                f"Rejected: net reward/risk {reward_risk:.2f} is below "
                f"the required {rr_required:.2f}."
            ),
        }

    return {
        **base,
        "approved": True,
        "reason": "RISK_CHECK_PASSED",
        "lot_size": lots,
        "estimated_max_loss_usd": estimated_loss,
        "estimated_net_reward_usd": estimated_net_reward,
        "net_reward_risk_ratio": reward_risk,
        "remaining_loss_budget_usd": max(0.0, loss_cap - estimated_loss),
        "message": "Risk checks passed. This is a calculation only; no order was placed.",
    }


def run_smoke_tests() -> None:
    """Small synthetic tests only; values are not broker/live specifications."""
    common = dict(
        entry_price=1.1000,
        invalidation_price=1.0990,
        target_price=1.1025,
        stop_buffer_price=0.0001,
        price_value_per_lot_per_price_unit=100000.0,  # TEST ONLY
        spread_price=0.00010,                         # TEST ONLY
        slippage_per_side_price=0.00002,              # TEST ONLY
        commission_per_lot_per_side_usd=0.0,          # TEST ONLY
        min_lot=0.01,
        lot_step=0.01,
        max_lot=100.0,
    )

    buy = calculate_trade_risk(side="BUY", **common)
    assert buy["approved"] is True, buy
    assert buy["stop_loss_price"] < buy["invalidation_price"]
    assert buy["estimated_max_loss_usd"] <= 5.0 + 1e-8

    sell = calculate_trade_risk(
        side="SELL",
        entry_price=1.1000,
        invalidation_price=1.1010,
        target_price=1.0975,
        stop_buffer_price=0.0001,
        price_value_per_lot_per_price_unit=100000.0,  # TEST ONLY
        spread_price=0.00010,
        slippage_per_side_price=0.00002,
        commission_per_lot_per_side_usd=0.0,
        min_lot=0.01,
        lot_step=0.01,
        max_lot=100.0,
    )
    assert sell["approved"] is True, sell
    assert sell["stop_loss_price"] > sell["invalidation_price"]

    rejected = calculate_trade_risk(
        side="BUY",
        entry_price=1.1000,
        invalidation_price=1.0900,
        target_price=1.1200,
        stop_buffer_price=0.0001,
        price_value_per_lot_per_price_unit=100000.0,
        spread_price=0.00010,
        slippage_per_side_price=0.00002,
        commission_per_lot_per_side_usd=0.0,
        min_lot=0.01,
        lot_step=0.01,
        max_lot=100.0,
    )
    assert rejected["approved"] is False
    assert rejected["reason"] == "MINIMUM_LOT_EXCEEDS_MAX_LOSS"

    try:
        calculate_trade_risk(side="BUY", **{**common, "max_loss_usd": 5.01})
    except ValueError:
        pass
    else:
        raise AssertionError("Hard cap test failed")


if __name__ == "__main__":
    run_smoke_tests()
    print("risk_manager.py smoke tests: PASSED")
