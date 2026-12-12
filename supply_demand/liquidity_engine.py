"""Unified non-repainting liquidity analysis engine."""

from __future__ import annotations

from collections.abc import Mapping, Iterable
from datetime import datetime, timedelta

from supply_demand.liquidity_levels import (
    detect_liquidity_levels,
)
from supply_demand.liquidity_sweep import (
    detect_liquidity_sweeps,
    confirm_liquidity_sweeps,
)
from supply_demand.liquidity_scoring import (
    score_liquidity_sweep,
)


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
    """Run the complete liquidity analysis pipeline.

    Input:
        M15 rows must contain confirmed market structure.
        M5 rows must contain confirmed BOS/CHOCH events.

    Output:
        One result per detected liquidity sweep.

    This engine never opens or manages trades.
    """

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

    # 1. Detect liquidity levels.
    levels = detect_liquidity_levels(
        m15_rows,
        pip_size=pip_size,
    )

    # 2. Detect sweeps and rejection quality.
    detected = detect_liquidity_sweeps(
        levels,
        pip_size=pip_size,
        buffer_pips=buffer_pips,
    )

    # 3. Confirm valid sweeps using subsequent M5 structure.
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

            timestamp = _parse_time(
                event["sweep_timestamp"]
            )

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
                "confirmation_event": event.get(
                    "confirmation_event"
                ),
                "confirmation_timestamp": event.get(
                    "confirmation_timestamp"
                ),
                "score": None,
                "grade": None,
                "components": None,
                "status": None,
            }

            # Rejection must be valid before M5 confirmation.
            if not event["rejection_valid"]:
                result["status"] = "REJECTION_INVALID"
                results.append(result)
                continue

            # Confirmed M5 structure.
            if event["confirmation_status"] == "CONFIRMED":

                score_context = dict(context)

                # Prefer ATR from the actual M15 sweep candle.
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

                if score["score"] >= minimum_candidate_score:
                    result["status"] = "CONFIRMED_CANDIDATE"
                else:
                    result["status"] = "CONFIRMED_LOW_SCORE"

                results.append(result)
                continue

            # No M5 confirmation yet.
            deadline = timestamp + timedelta(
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
