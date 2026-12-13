"""
AYMAN Risk Gate V1.0

Connects preliminary entry candidates to the risk manager.

Safety:
- No order execution.
- No modification of existing strategy engines.
- Technical invalidation is already calculated by entry_engine.
- No second stop buffer is added.
- Maximum loss is capped at $5.
- Minimum net reward/risk is 1.5.
"""

from __future__ import annotations

from collections.abc import Mapping
from math import isfinite

from risk_manager import calculate_trade_risk


MAX_LOSS_USD = 5.0
MIN_REWARD_RISK = 1.5


def _number(value, name):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be numeric")

    try:
        result = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be numeric")

    if not isfinite(result):
        raise ValueError(f"{name} must be finite")

    return result


def _reject(reason, **extra):
    return {
        "status": "RISK_REJECTED",
        "approved": False,
        "risk_approved": False,
        "entry_ready": False,
        "execution_enabled": False,
        "reason": reason,
        **extra,
    }


def evaluate_risk(
    candidate,
    broker_specs,
    *,
    max_loss_usd=MAX_LOSS_USD,
    min_reward_risk=MIN_REWARD_RISK,
):
    """
    Evaluate an ENTRY_CANDIDATE using verified broker specifications.

    broker_specs required fields:
        price_value_per_lot_per_price_unit
        spread_price
        slippage_per_side_price
        commission_per_lot_per_side_usd
        min_lot
        lot_step
        max_lot

    The candidate's invalidation_price already includes the technical
    ATR buffer from the entry engine. Therefore stop_buffer_price is zero.
    """

    if not isinstance(candidate, Mapping):
        return _reject("INVALID_CANDIDATE")

    if not isinstance(broker_specs, Mapping):
        return _reject("INVALID_BROKER_SPECS")

    if candidate.get("status") != "ENTRY_CANDIDATE":
        return _reject("ENTRY_CANDIDATE_REQUIRED")

    if candidate.get("risk_approved") is not False:
        return _reject("INVALID_INITIAL_RISK_STATE")

    if candidate.get("execution_enabled") is not False:
        return _reject("EXECUTION_MUST_REMAIN_DISABLED")

    side = str(candidate.get("side", "")).upper()

    direction = str(candidate.get("direction", "")).upper()

    if side not in {"BUY", "SELL"}:
        return _reject("INVALID_SIDE")

    expected_direction = {
        "BUY": "BULLISH",
        "SELL": "BEARISH",
    }[side]

    if direction != expected_direction:
        return _reject("DIRECTION_SIDE_MISMATCH")

    required_candidate_fields = (
        "entry_price",
        "invalidation_price",
        "target_price",
    )

    try:
        prices = {
            key: _number(candidate.get(key), key)
            for key in required_candidate_fields
        }

        required_specs = (
            "price_value_per_lot_per_price_unit",
            "spread_price",
            "slippage_per_side_price",
            "commission_per_lot_per_side_usd",
            "min_lot",
            "lot_step",
            "max_lot",
        )

        specs = {
            key: _number(broker_specs.get(key), key)
            for key in required_specs
        }

        loss_limit = _number(max_loss_usd, "max_loss_usd")
        rr_limit = _number(min_reward_risk, "min_reward_risk")

        if loss_limit <= 0 or loss_limit > MAX_LOSS_USD:
            return _reject("INVALID_LOSS_LIMIT")

        if rr_limit < MIN_REWARD_RISK:
            return _reject("INVALID_REWARD_RISK_LIMIT")

        # Entry engine already placed the technical ATR buffer.
        # Do not add a second buffer here.
        risk = calculate_trade_risk(
            side=side,
            entry_price=prices["entry_price"],
            invalidation_price=prices["invalidation_price"],
            target_price=prices["target_price"],
            stop_buffer_price=0.0,
            price_value_per_lot_per_price_unit=(
                specs["price_value_per_lot_per_price_unit"]
            ),
            spread_price=specs["spread_price"],
            slippage_per_side_price=(
                specs["slippage_per_side_price"]
            ),
            commission_per_lot_per_side_usd=(
                specs["commission_per_lot_per_side_usd"]
            ),
            min_lot=specs["min_lot"],
            lot_step=specs["lot_step"],
            max_lot=specs["max_lot"],
            max_loss_usd=loss_limit,
            min_reward_risk=rr_limit,
        )

    except (TypeError, ValueError) as exc:
        return _reject(
            "RISK_INPUT_VALIDATION_FAILED",
            details=str(exc),
        )

    if not risk["approved"]:
        return _reject(
            risk["reason"],
            risk=risk,
            message=risk.get("message", "Risk check failed."),
        )

    return {
        "status": "RISK_APPROVED",
        "approved": True,
        "risk_approved": True,

        # Risk approval is NOT execution authorization.
        "entry_ready": False,
        "execution_enabled": False,

        "reason": "ALL_RISK_CHECKS_PASSED",

        "symbol": candidate.get("symbol", "EURUSD"),
        "zone_id": candidate.get("zone_id"),
        "side": side,
        "direction": direction,

        "entry_price": risk["entry_price"],
        "stop_loss_price": risk["stop_loss_price"],
        "invalidation_price": risk["invalidation_price"],
        "target_price": risk["target_price"],

        "lot_size": risk["lot_size"],
        "estimated_max_loss_usd": (
            risk["estimated_max_loss_usd"]
        ),
        "estimated_net_reward_usd": (
            risk["estimated_net_reward_usd"]
        ),
        "net_reward_risk_ratio": (
            risk["net_reward_risk_ratio"]
        ),

        "risk_details": risk,
        "message": (
            "Risk approved. Execution remains disabled."
        ),
  }
