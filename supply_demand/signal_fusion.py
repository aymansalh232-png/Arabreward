"""
AYMAN SIGNAL FUSION ENGINE
Version 1.1

Combines:
- Supply & Demand zones
- Zone lifecycle
- Higher timeframe alignment
- Confirmed liquidity sweeps
- M5 market structure confirmation

This module generates candidates only.
It never executes trades.

All timestamps are timezone-aware.
All candles must be closed.
No lookahead is allowed.
"""

from __future__ import annotations

from collections.abc import Mapping, Iterable
from datetime import datetime, timedelta
from math import isfinite


WEIGHTS = {
    "zone_quality": 25,
    "zone_freshness": 15,
    "htf_alignment": 15,
    "liquidity_quality": 20,
    "structure_confirmation": 15,
    "price_location": 10,
}

MINIMUM_SCORE = 75

VALID_TRENDS = {
    "BULLISH",
    "BEARISH",
    "NEUTRAL",
    "UNKNOWN",
}

VALID_ZONE_STATUSES = {
    "FRESH",
    "TESTED",
    "PARTIALLY_MITIGATED",
    "FULLY_MITIGATED",
    "INVALIDATED",
    "EXPIRED",
}

VALID_STRUCTURE_EVENTS = {
    "BOS_BULL",
    "BOS_BEAR",
    "CHOCH_BULL",
    "CHOCH_BEAR",
}


# =====================================================
# VALIDATION
# =====================================================

def _number(value, name, minimum=None, maximum=None):

    if isinstance(value, bool):
        raise ValueError(f"{name} must be numeric")

    try:
        value = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be numeric")

    if not isfinite(value):
        raise ValueError(f"{name} must be finite")

    if minimum is not None and value < minimum:
        raise ValueError(f"{name} is below minimum")

    if maximum is not None and value > maximum:
        raise ValueError(f"{name} is above maximum")

    return value


def _get(obj, key, default=None):

    if isinstance(obj, Mapping):
        return obj.get(key, default)

    return getattr(obj, key, default)


def _timestamp(value):

    if isinstance(value, datetime):
        stamp = value
    else:
        try:
            stamp = datetime.fromisoformat(
                str(value).replace("Z", "+00:00")
            )
        except (TypeError, ValueError):
            raise ValueError("Invalid timestamp")

    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError("Timestamp must be timezone-aware")

    return stamp


def _trend(value):

    value = str(value or "UNKNOWN").upper().strip()

    if value not in VALID_TRENDS:
        raise ValueError("Invalid trend")

    return value


def _direction(value):

    value = str(value or "").upper().strip()

    if value not in ("BULLISH", "BEARISH"):
        raise ValueError("Invalid direction")

    return value


# =====================================================
# ZONE VALIDATION
# =====================================================

def _validate_zone(zone):

    if not isinstance(zone, Mapping):
        raise ValueError("Zone must be a mapping")

    zone_type = str(
        zone.get("zone_type", "")
    ).upper()

    if zone_type not in ("DEMAND", "SUPPLY"):
        raise ValueError("Invalid zone type")

    zone_low = _number(
        zone.get("zone_low"),
        "zone_low",
    )

    zone_high = _number(
        zone.get("zone_high"),
        "zone_high",
    )

    if zone_low >= zone_high:
        raise ValueError("Invalid zone boundaries")

    status = str(
        zone.get("status", "")
    ).upper()

    if status not in VALID_ZONE_STATUSES:
        raise ValueError("Invalid zone status")

    retest_count = _number(
        zone.get("retest_count", 0),
        "retest_count",
        0,
    )

    if not retest_count.is_integer():
        raise ValueError("retest_count must be an integer")

    return {
        "zone_id": zone.get("zone_id"),
        "zone_type": zone_type,
        "direction": (
            "BULLISH"
            if zone_type == "DEMAND"
            else "BEARISH"
        ),
        "zone_low": zone_low,
        "zone_high": zone_high,
        "status": status,
        "is_fresh": bool(zone.get("is_fresh", False)),
        "retest_count": int(retest_count),
        "mitigation_ratio": _number(
            zone.get("mitigation_ratio", 0),
            "mitigation_ratio",
            0,
            1,
        ),
        "quality_score": _number(
            zone.get(
                "quality_score",
                zone.get("departure_strength", 0),
            ),
            "quality_score",
            0,
            100,
        ),
        "timeframe": str(
            zone.get("timeframe", "M15")
        ).upper(),
    }


# =====================================================
# SCORING
# =====================================================

def _score_zone_quality(zone):
    return zone["quality_score"]


def _score_freshness(zone):

    status = zone["status"]

    if status in (
        "INVALIDATED",
        "EXPIRED",
        "FULLY_MITIGATED",
    ):
        return 0

    if zone["is_fresh"] and zone["retest_count"] == 0:
        return 100

    score = (
        100
        - min(zone["retest_count"], 5) * 12
        - zone["mitigation_ratio"] * 40
    )

    if status == "PARTIALLY_MITIGATED":
        score = min(score, 60)

    return max(0, min(100, score))


def _score_htf(direction, h4_trend, h1_trend):

    score = 0

    if h4_trend == direction:
        score += 50

    if h1_trend == direction:
        score += 50

    return score


def _score_structure(direction, event):

    if event is None:
        return 0

    event = str(event).upper().strip()

    valid = {
        "BULLISH": ("BOS_BULL", "CHOCH_BULL"),
        "BEARISH": ("BOS_BEAR", "CHOCH_BEAR"),
    }

    return 100 if event in valid[direction] else 0


def _score_price_location(zone, current_price):

    low = zone["zone_low"]
    high = zone["zone_high"]

    if not low <= current_price <= high:
        return 0

    position = (current_price - low) / (high - low)

    if zone["zone_type"] == "DEMAND":
        return (1 - position) * 100

    return position * 100


# =====================================================
# STRICT LIQUIDITY VALIDATION
# =====================================================

def _validate_liquidity_event(
    event,
    direction,
    structure_event,
    context,
):
    """
    Validate the actual liquidity event.

    Required:
    - CONFIRMED_CANDIDATE status
    - CONFIRMED confirmation status
    - Correct sweep direction
    - Valid M15 sweep open timestamp
    - Actual M5 confirmation timestamp
    - Matching context M5 timestamp
    - Matching M5 structure event
    - Confirmation strictly after M15 close
    - Confirmation not after evaluation time
    """

    if not isinstance(event, Mapping):
        return False, "INVALID_LIQUIDITY_EVENT"

    if event.get("status") != "CONFIRMED_CANDIDATE":
        return False, "LIQUIDITY_NOT_QUALIFIED"

    if event.get("confirmation_status") != "CONFIRMED":
        return False, "LIQUIDITY_NOT_CONFIRMED"

    if event.get("sweep_direction") != direction:
        return False, "WRONG_LIQUIDITY_DIRECTION"

    event_structure = str(
        event.get("confirmation_event", "")
    ).upper().strip()

    if event_structure not in VALID_STRUCTURE_EVENTS:
        return False, "MISSING_LIQUIDITY_STRUCTURE_EVENT"

    if event_structure != str(
        structure_event or ""
    ).upper().strip():
        return False, "LIQUIDITY_STRUCTURE_MISMATCH"

    try:
        sweep_open = _timestamp(event.get("timestamp"))
        actual_confirmation = _timestamp(
            event.get("confirmation_timestamp")
        )

        context_confirmation = _timestamp(
            context.get("m5_confirmation_timestamp")
        )

        evaluation_time = _timestamp(
            context.get("evaluation_timestamp")
        )

    except ValueError:
        return False, "INVALID_CONFIRMATION_TIMESTAMP"

    # M15 timestamp is candle OPEN time.
    sweep_close = sweep_open + timedelta(minutes=15)

    # Confirmation must occur after M15 candle closes.
    if actual_confirmation <= sweep_close:
        return False, "CONFIRMATION_BEFORE_M15_CLOSE"

    # Context and liquidity engine must report same M5 close.
    if actual_confirmation != context_confirmation:
        return False, "M5_CONFIRMATION_TIMESTAMP_MISMATCH"

    # Confirmation cannot be in the future.
    if actual_confirmation > evaluation_time:
        return False, "FUTURE_M5_CONFIRMATION"

    # The evaluation time cannot precede the M15 close.
    if evaluation_time < sweep_close:
        return False, "INVALID_EVALUATION_TIME"

    return True, None


def _find_valid_liquidity_event(
    events,
    direction,
    structure_event,
    context,
):

    errors = []

    for event in events:

        if not isinstance(event, Mapping):
            continue

        if event.get("sweep_direction") != direction:
            continue

        valid, reason = _validate_liquidity_event(
            event,
            direction,
            structure_event,
            context,
        )

        if valid:
            return event, None

        if reason:
            errors.append(reason)

    if errors:
        return None, errors[0]

    return None, "MISSING_VALID_LIQUIDITY_SWEEP"


# =====================================================
# HARD FILTERS
# =====================================================

def _hard_filters(
    zone,
    direction,
    h4_trend,
    h1_trend,
    structure_event,
    liquidity_event,
    setup_type,
    current_price,
):

    reasons = []

    if zone["status"] in ("INVALIDATED", "EXPIRED"):
        reasons.append("ZONE_NOT_ACTIVE")

    if zone["status"] == "FULLY_MITIGATED":
        reasons.append("ZONE_FULLY_MITIGATED")

    if direction == "BULLISH" and zone["zone_type"] != "DEMAND":
        reasons.append("WRONG_ZONE_TYPE")

    if direction == "BEARISH" and zone["zone_type"] != "SUPPLY":
        reasons.append("WRONG_ZONE_TYPE")

    if not zone["zone_low"] <= current_price <= zone["zone_high"]:
        reasons.append("PRICE_OUTSIDE_ZONE")

    valid_events = {
        "BULLISH": ("BOS_BULL", "CHOCH_BULL"),
        "BEARISH": ("BOS_BEAR", "CHOCH_BEAR"),
    }

    if structure_event is None:
        reasons.append("MISSING_M5_CONFIRMATION")

    elif str(structure_event).upper().strip() not in valid_events[direction]:
        reasons.append("WRONG_M5_DIRECTION")

    if setup_type == "REVERSAL":

        if liquidity_event is None:
            reasons.append("MISSING_VALID_LIQUIDITY_SWEEP")

    elif setup_type == "CONTINUATION":

        if h4_trend != direction:
            reasons.append("H4_NOT_ALIGNED")

        if h1_trend != direction:
            reasons.append("H1_NOT_ALIGNED")

    return reasons


# =====================================================
# MAIN ENGINE
# =====================================================

def evaluate_signal(
    zone,
    context,
    *,
    minimum_score=MINIMUM_SCORE,
):

    if not isinstance(context, Mapping):
        raise ValueError("context must be a mapping")

    minimum_score = _number(
        minimum_score,
        "minimum_score",
        0,
        100,
    )

    normalized_zone = _validate_zone(zone)

    h4_trend = _trend(context.get("h4_trend"))
    h1_trend = _trend(context.get("h1_trend"))

    current_price = _number(
        context.get("current_price"),
        "current_price",
    )

    structure_event = context.get(
        "m5_structure_event"
    )

    setup_type = str(
        context.get("setup_type", "REVERSAL")
    ).upper()

    if setup_type not in ("REVERSAL", "CONTINUATION"):
        raise ValueError("Invalid setup_type")

    direction = normalized_zone["direction"]

    if context.get("candles_closed") is not True:
        raise ValueError("Only closed candles are allowed")

    liquidity_events = context.get("liquidity_events", [])

    if (
        not isinstance(liquidity_events, Iterable)
        or isinstance(liquidity_events, (str, bytes, Mapping))
    ):
        raise ValueError("liquidity_events must be iterable")

    liquidity_event = None
    liquidity_error = None

    if setup_type == "REVERSAL":

        liquidity_event, liquidity_error = (
            _find_valid_liquidity_event(
                liquidity_events,
                direction,
                structure_event,
                context,
            )
        )

    elif setup_type == "CONTINUATION":

        # Continuation still requires a valid closed M5 confirmation
        # and a valid evaluation timestamp.
        try:
            confirmation_time = _timestamp(
                context.get("m5_confirmation_timestamp")
            )
            evaluation_time = _timestamp(
                context.get("evaluation_timestamp")
            )

            if confirmation_time > evaluation_time:
                raise ValueError(
                    "Future M5 confirmation is not allowed"
                )

        except ValueError as exc:
            raise ValueError(
                f"Invalid continuation confirmation: {exc}"
            ) from exc

    components = {
        "zone_quality": _score_zone_quality(
            normalized_zone
        ),
        "zone_freshness": _score_freshness(
            normalized_zone
        ),
        "htf_alignment": _score_htf(
            direction,
            h4_trend,
            h1_trend,
        ),
        "liquidity_quality": (
            _number(
                liquidity_event.get("score"),
                "liquidity score",
                0,
                100,
            )
            if liquidity_event is not None
            else 0
        ),
        "structure_confirmation": _score_structure(
            direction,
            structure_event,
        ),
        "price_location": _score_price_location(
            normalized_zone,
            current_price,
        ),
    }

    total = round(
        sum(
            components[name] * WEIGHTS[name] / 100
            for name in WEIGHTS
        ),
        2,
    )

    reasons = _hard_filters(
        normalized_zone,
        direction,
        h4_trend,
        h1_trend,
        structure_event,
        liquidity_event,
        setup_type,
        current_price,
    )

    if liquidity_error and setup_type == "REVERSAL":
        if liquidity_error not in reasons:
            reasons.append(liquidity_error)

    if total < minimum_score:
        reasons.append("SCORE_BELOW_THRESHOLD")

    qualified = len(reasons) == 0

    if total >= 85:
        grade = "A"
    elif total >= 75:
        grade = "B"
    elif total >= 65:
        grade = "C"
    else:
        grade = "D"

    return {
        "zone_id": normalized_zone["zone_id"],
        "symbol": context.get("symbol", "EURUSD"),
        "setup_type": setup_type,
        "direction": direction,
        "zone_type": normalized_zone["zone_type"],
        "zone_timeframe": normalized_zone["timeframe"],
        "zone_status": normalized_zone["status"],
        "fusion_score": total,
        "grade": grade,
        "components": components,
        "weights": dict(WEIGHTS),
        "h4_trend": h4_trend,
        "h1_trend": h1_trend,
        "liquidity_confirmed": liquidity_event is not None,
        "liquidity_confirmation_timestamp": (
            liquidity_event.get("confirmation_timestamp")
            if liquidity_event is not None
            else None
        ),
        "structure_confirmation": structure_event,
        "hard_filters_passed": not any(
            reason != "SCORE_BELOW_THRESHOLD"
            for reason in reasons
        ),
        "status": (
            "QUALIFIED_CANDIDATE"
            if qualified
            else "REJECTED"
        ),
        "entry_ready": False,
        "reasons": reasons,
        "score_is_probability": False,
    }


# =====================================================
# MULTI-ZONE EVALUATION
# =====================================================

def evaluate_zones(
    zones,
    context,
    *,
    minimum_score=MINIMUM_SCORE,
):

    if not isinstance(zones, Iterable) or isinstance(
        zones, (str, bytes, Mapping)
    ):
        raise ValueError("zones must be iterable")

    results = []

    for zone in zones:
        results.append(
            evaluate_signal(
                zone,
                context,
                minimum_score=minimum_score,
            )
        )

    results.sort(
        key=lambda item: item["fusion_score"],
        reverse=True,
    )

    return results
