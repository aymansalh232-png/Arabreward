"""
AYMAN SIGNAL FUSION ENGINE
Version 1.0

Combines:
- Supply & Demand zones
- Zone lifecycle
- Higher timeframe alignment
- Liquidity sweep analysis
- M5 market structure confirmation

This module generates qualified candidates only.
It does NOT execute trades.

All input candles must be CLOSED candles.
No future data is allowed.
"""

from __future__ import annotations

from collections.abc import Mapping, Iterable
from datetime import datetime
from math import isfinite


# =====================================================
# CONFIGURATION
# =====================================================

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
        if not hasattr(zone, "zone_type"):
            raise ValueError("Invalid zone object")

    zone_type = str(
        _get(zone, "zone_type", "")
    ).upper()

    if zone_type not in ("DEMAND", "SUPPLY"):
        raise ValueError("Invalid zone type")

    zone_low = _number(
        _get(zone, "zone_low"),
        "zone_low",
    )

    zone_high = _number(
        _get(zone, "zone_high"),
        "zone_high",
    )

    if zone_low >= zone_high:
        raise ValueError("Invalid zone boundaries")

    status = str(
        _get(zone, "status", "")
    ).upper()

    if status not in VALID_ZONE_STATUSES:
        raise ValueError("Invalid zone status")

    direction = (
        "BULLISH"
        if zone_type == "DEMAND"
        else "BEARISH"
    )

    return {
        "zone_id": _get(zone, "zone_id"),
        "zone_type": zone_type,
        "direction": direction,
        "zone_low": zone_low,
        "zone_high": zone_high,
        "status": status,
        "is_fresh": bool(
            _get(zone, "is_fresh", False)
        ),
        "retest_count": int(
            _get(zone, "retest_count", 0) or 0
        ),
        "mitigation_ratio": _number(
            _get(zone, "mitigation_ratio", 0),
            "mitigation_ratio",
            0,
            1,
        ),
        "quality_score": _number(
            _get(
                zone,
                "quality_score",
                _get(zone, "departure_strength", 0),
            ),
            "quality_score",
            0,
            100,
        ),
        "timeframe": str(
            _get(zone, "timeframe", "M15")
        ).upper(),
    }


# =====================================================
# ZONE SCORING
# =====================================================

def _score_zone_quality(zone):

    return zone["quality_score"]


def _score_freshness(zone):

    status = zone["status"]

    if status in ("INVALIDATED", "EXPIRED"):
        return 0

    if status == "FULLY_MITIGATED":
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


# =====================================================
# HIGHER TIMEFRAME ALIGNMENT
# =====================================================

def _score_htf(direction, h4_trend, h1_trend):

    score = 0

    if h4_trend == direction:
        score += 50

    if h1_trend == direction:
        score += 50

    return score


# =====================================================
# LIQUIDITY QUALITY
# =====================================================

def _find_liquidity_event(events, direction):

    for event in events:

        if not isinstance(event, Mapping):
            continue

        status = event.get("status")

        if status != "CONFIRMED_CANDIDATE":
            continue

        sweep_direction = event.get("sweep_direction")

        if sweep_direction == direction:
            return event

    return None


def _score_liquidity(event):

    if event is None:
        return 0

    score = event.get("score")

    if score is None:
        return 0

    return _number(
        score,
        "liquidity score",
        0,
        100,
    )


# =====================================================
# STRUCTURE CONFIRMATION
# =====================================================

def _score_structure(direction, event):

    if event is None:
        return 0

    event = str(event).upper().strip()

    if event not in VALID_STRUCTURE_EVENTS:
        return 0

    valid = {
        "BULLISH": ("BOS_BULL", "CHOCH_BULL"),
        "BEARISH": ("BOS_BEAR", "CHOCH_BEAR"),
    }

    return 100 if event in valid[direction] else 0


# =====================================================
# PRICE LOCATION
# =====================================================

def _score_price_location(zone, current_price):

    low = zone["zone_low"]
    high = zone["zone_high"]

    if current_price < low or current_price > high:
        return 0

    height = high - low

    if height <= 0:
        return 0

    position = (current_price - low) / height

    # Demand: deeper inside the zone is preferred.
    if zone["zone_type"] == "DEMAND":
        return max(0, min(100, (1 - position) * 100))

    # Supply: deeper inside the zone is preferred.
    return max(0, min(100, position * 100))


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

    if current_price < zone["zone_low"] or current_price > zone["zone_high"]:
        reasons.append("PRICE_OUTSIDE_ZONE")

    if structure_event is None:
        reasons.append("MISSING_M5_CONFIRMATION")
    else:
        valid_events = {
            "BULLISH": ("BOS_BULL", "CHOCH_BULL"),
            "BEARISH": ("BOS_BEAR", "CHOCH_BEAR"),
        }

        if str(structure_event).upper() not in valid_events[direction]:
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
# MAIN FUSION ENGINE
# =====================================================

def evaluate_signal(
    zone,
    context,
    *,
    minimum_score=MINIMUM_SCORE,
):
    """
    Evaluate one zone and produce a qualified candidate.

    Required context:
        h4_trend
        h1_trend
        current_price
        m5_structure_event

    Optional:
        setup_type: REVERSAL or CONTINUATION
        liquidity_events: list from analyze_liquidity()
        evaluation_timestamp: timezone-aware timestamp
        m5_confirmation_timestamp: timestamp of M5 candle close
        m15_sweep_close_timestamp: timestamp of M15 sweep candle close
        candles_closed: bool

    This function never executes a trade.
    """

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

    liquidity_events = context.get(
        "liquidity_events",
        [],
    )

    if not isinstance(liquidity_events, Iterable) or isinstance(
        liquidity_events, (str, bytes, Mapping)
    ):
        raise ValueError("liquidity_events must be iterable")

    liquidity_event = _find_liquidity_event(
        liquidity_events,
        direction,
    )

    # -------------------------------------------------
    # Closed candle and timestamp checks
    # -------------------------------------------------

    if context.get("candles_closed") is not True:
        raise ValueError("Only closed candles are allowed")

    confirmation_time = context.get(
        "m5_confirmation_timestamp"
    )

    if confirmation_time is not None:
        confirmation_time = _timestamp(confirmation_time)

    sweep_close = None

    if liquidity_event is not None:

        sweep_timestamp = liquidity_event.get("timestamp")

        if sweep_timestamp is not None:
            sweep_close = _timestamp(sweep_timestamp)

            # Liquidity timestamps refer to M15 candle OPEN.
            from datetime import timedelta

            sweep_close = sweep_close + timedelta(minutes=15)

    if (
        confirmation_time is not None
        and sweep_close is not None
        and confirmation_time <= sweep_close
    ):
        liquidity_event = None

    evaluation_timestamp = context.get(
        "evaluation_timestamp"
    )

    if evaluation_timestamp is not None:
        evaluation_timestamp = _timestamp(
            evaluation_timestamp
        )

        if (
            confirmation_time is not None
            and confirmation_time > evaluation_timestamp
        ):
            raise ValueError(
                "Future M5 confirmation is not allowed"
            )

    # -------------------------------------------------
    # Score components
    # -------------------------------------------------

    zone_quality = _score_zone_quality(
        normalized_zone
    )

    freshness = _score_freshness(
        normalized_zone
    )

    htf_alignment = _score_htf(
        direction,
        h4_trend,
        h1_trend,
    )

    liquidity_quality = _score_liquidity(
        liquidity_event
    )

    structure_confirmation = _score_structure(
        direction,
        structure_event,
    )

    price_location = _score_price_location(
        normalized_zone,
        current_price,
    )

    components = {
        "zone_quality": zone_quality,
        "zone_freshness": freshness,
        "htf_alignment": htf_alignment,
        "liquidity_quality": liquidity_quality,
        "structure_confirmation": structure_confirmation,
        "price_location": price_location,
    }

    total = sum(
        components[name] * WEIGHTS[name] / 100
        for name in WEIGHTS
    )

    total = round(total, 2)

    # -------------------------------------------------
    # Mandatory filters
    # -------------------------------------------------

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

    if total < minimum_score:
        reasons.append("SCORE_BELOW_THRESHOLD")

    qualified = len(reasons) == 0

    # -------------------------------------------------
    # Result
    # -------------------------------------------------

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

        "structure_confirmation": structure_event,

        "hard_filters_passed": len(
            [
                reason for reason in reasons
                if reason != "SCORE_BELOW_THRESHOLD"
            ]
        ) == 0,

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
    """
    Evaluate multiple zones.

    Returns candidates sorted by score.
    """

    if not isinstance(zones, Iterable) or isinstance(
        zones, (str, bytes, Mapping)
    ):
        raise ValueError("zones must be iterable")

    results = []

    for zone in zones:

        result = evaluate_signal(
            zone,
            context,
            minimum_score=minimum_score,
        )

        results.append(result)

    results.sort(
        key=lambda item: item["fusion_score"],
        reverse=True,
    )

    return results
