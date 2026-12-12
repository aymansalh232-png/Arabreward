"""Unified non-repainting liquidity analysis engine."""

from __future__ import annotations

from collections.abc import Mapping, Iterable
from datetime import datetime, timedelta

from supply_demand.liquidity_levels import detect_liquidity_levels
from supply_demand.liquidity_sweep import (
    detect_liquidity_sweeps,
    confirm_liquidity_sweeps,
)
from supply_demand.liquidity_scoring import score_liquidity_sweep


def _parse_time(value):
    if isinstance(value, datetime):
        stamp = value
    else:
        stamp = datetime.fromisoformat(
            str(value).replace("Z", "+00:00")
        )

    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError("Timestamp must be timezone-aware")

    return stamp


def _validate_context(context):
    if context is None:
        return {}

    if not isinstance(context, Mapping):
        raise ValueError("context must be a mapping")

    return dict(context)


def _level_identity(level):
    return (
        str(level.get("type", "UNKNOWN")),
        str(level.get("side", "")),
        round(float(level["level"]), 7),
    )


def _attach_active_levels(rows, max_age=50):
    """Make previously confirmed liquidity levels available
    to subsequent candles, never to their own confirmation candle.
    """

    active_buy = []
    active_sell = []
    prepared = []

    for index, source in enumerate(rows):

        row = dict(source)

        # Remove levels older than the allowed lookback.
        active_buy = [
            item for item in active_buy
            if index - item["index"] <= max_age
        ]

        active_sell = [
            item for item in active_sell
            if index - item["index"] <= max_age
        ]

        current_buy = list(row.get("buy_side_liquidity") or [])
        current_sell = list(row.get("sell_side_liquidity") or [])

        # Add levels confirmed on earlier candles.
        buy_levels = [
            dict(item["level"])
            for item in active_buy
        ]

        sell_levels = [
            dict(item["level"])
            for item in active_sell
        ]

        # Preserve current session PDH/PDL.
        buy_levels.extend(current_buy)
        sell_levels.extend(current_sell)

        # Remove duplicate levels.
        unique_buy = {}
        for level in buy_levels:
            unique_buy[_level_identity(level)] = level

        unique_sell = {}
        for level in sell_levels:
            unique_sell[_level_identity(level)] = level

        row["buy_side_liquidity"] = list(unique_buy.values())
        row["sell_side_liquidity"] = list(unique_sell.values())

        prepared.append(row)

        # Publish newly confirmed levels only AFTER processing
        # the current candle, preventing same-candle lookahead.
        for level in current_buy:
            active_buy.append({
                "index": index,
                "level": dict(level),
            })

        for level in current_sell:
            active_sell.append({
                "index": index,
                "level": dict(level),
            })

    return prepared


def analyze_liquidity(
    m15_rows: Iterable[Mapping],
    m5_rows: Iterable[Mapping],
    *,
    context=None,
    minimum_candidate_score=75,
    pip_size=0.0001,
    buffer_pips=0.5,
    max_confirmation_minutes=60,
):
    """Run the complete non-repainting liquidity pipeline."""

    if (
        isinstance(minimum_candidate_score, bool)
        or not isinstance(minimum_candidate_score, (int, float))
        or not 0 <= minimum_candidate_score <= 100
    ):
        raise ValueError(
            "minimum_candidate_score must be between 0 and 100"
        )

    context = _validate_context(context)

    m15_rows = list(m15_rows)
    m5_rows = list(m5_rows)

    if not m15_rows:
        return []

    # 1. Detect confirmed liquidity levels.
    levels = detect_liquidity_levels(
        m15_rows,
        pip_size=pip_size,
    )

    # 2. Carry previous confirmed levels forward.
    levels = _attach_active_levels(levels)

    # 3. Detect sweeps against active levels.
    detected = detect_liquidity_sweeps(
        levels,
        pip_size=pip_size,
        buffer_pips=buffer_pips,
    )

    # 4. Confirm sweeps using subsequent M5 structure.
    confirmed = confirm_liquidity_sweeps(
        detected,
        m5_rows,
        max_confirmation_minutes=max_confirmation_minutes,
    )

    results = []
    latest_m5_close = None

    if m5_rows:
        latest_m5_close = (
            _parse_time(m5_rows[-1]["timestamp_utc"])
            + timedelta(minutes=5)
        )

    for row in confirmed:

        for sweep in row.get("sweep_detected", []):

            event = dict(sweep)

            result = {
                "timestamp": event["sweep_timestamp"],
                "level": event["level"],
                "level_type": event["type"],
                "sweep_direction": event["sweep_direction"],
                "penetration": event["penetration"],
                "wick_ratio": event["wick_ratio"],
                "close_position": event["close_position"],
                "rejection_valid": event["rejection_valid"],
                "confirmation_status": event["confirmation_status"],
                "confirmation_event": event.get("confirmation_event"),
                "confirmation_timestamp": event.get(
                    "confirmation_timestamp"
                ),
                "score": None,
                "grade": None,
                "components": None,
                "status": None,
            }

            if not event["rejection_valid"]:
                result["status"] = "REJECTION_INVALID"
                results.append(result)
                continue

            if event["confirmation_status"] == "CONFIRMED":

                score_context = dict(context)

                if row.get("atr") is not None:
                    score_context["atr"] = row["atr"]

                scoring_input = {
                    **event,
                    "sweep_detected": True,
                    "rejection_valid": True,
                }

                score = score_liquidity_sweep(
                    scoring_input,
                    score_context,
                )

                result["score"] = score["score"]
                result["grade"] = score["grade"]
                result["components"] = score["components"]

                result["status"] = (
                    "CONFIRMED_CANDIDATE"
                    if score["score"] >= minimum_candidate_score
                    else "CONFIRMED_LOW_SCORE"
                )

                results.append(result)
                continue

            sweep_time = _parse_time(event["sweep_timestamp"])

            deadline = sweep_time + timedelta(
                minutes=15 + max_confirmation_minutes
            )

            if (
                latest_m5_close is None
                or latest_m5_close <= deadline
            ):
                result["status"] = "WAITING_CONFIRMATION"
            else:
                result["status"] = "UNCONFIRMED"

            results.append(result)

    return results
