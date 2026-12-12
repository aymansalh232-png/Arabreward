"""
AYMAN ENTRY ENGINE
Version 1.2

Purpose:
- Convert qualified Signal Fusion candidates into entry candidates.
- Require M5 zone rejection and structure confirmation.
- Require M1 price-action trigger.
- Calculate technical invalidation and reward target.
- Reject late entries.

Safety:
- Closed candles only.
- Timezone-aware timestamps.
- No lookahead.
- No order execution.
- No final risk approval.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from math import isfinite


VALID_DIRECTIONS = {"BULLISH", "BEARISH"}

VALID_STRUCTURE = {
    "BULLISH": {"BOS_BULL", "CHOCH_BULL"},
    "BEARISH": {"BOS_BEAR", "CHOCH_BEAR"},
}

DEFAULT_CONFIG = {
    "reward_risk": 2.0,
    "max_entry_distance_atr": 0.35,
    "stop_buffer_atr": 0.10,
    "minimum_m5_body_ratio": 0.35,
    "minimum_m1_body_ratio": 0.35,
    "require_m1_break": True,
}


def _number(value, name, minimum=None):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be numeric")

    try:
        result = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be numeric")

    if not isfinite(result):
        raise ValueError(f"{name} must be finite")

    if minimum is not None and result < minimum:
        raise ValueError(f"{name} is below minimum")

    return result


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


def _validate_candle(candle, timeframe_seconds):
    if not isinstance(candle, Mapping):
        raise ValueError("Candle must be a mapping")

    values = {}

    for key in ("open", "high", "low", "close"):
        values[key] = _number(candle.get(key), key)

    o = values["open"]
    h = values["high"]
    low = values["low"]
    c = values["close"]

    if low > min(o, c) or h < max(o, c) or low > h:
        raise ValueError("Invalid OHLC relationship")

    if candle.get("closed") is not True:
        raise ValueError("Only closed candles are allowed")

    stamp = _timestamp(candle.get("timestamp_utc"))

    values["timestamp"] = stamp
    values["close_timestamp"] = (
        stamp + timedelta(seconds=timeframe_seconds)
    )

    values["body"] = abs(c - o)
    values["range"] = h - low

    values["body_ratio"] = (
        values["body"] / values["range"]
        if values["range"] > 0
        else 0.0
    )

    # Preserve market structure metadata.
    if "structure_event" in candle:
        event = candle["structure_event"]

        if event is not None:
            values["structure_event"] = str(event).upper()

    return values


def _prepare_candles(candles, timeframe_seconds, minimum=2):
    if (
        not isinstance(candles, Sequence)
        or isinstance(candles, (str, bytes))
    ):
        raise ValueError("Candles must be a sequence")

    if len(candles) < minimum:
        raise ValueError("Not enough candles")

    prepared = [
        _validate_candle(c, timeframe_seconds)
        for c in candles
    ]

    for previous, current in zip(prepared, prepared[1:]):
        if current["timestamp"] <= previous["timestamp"]:
            raise ValueError("Candles must be chronological")

        if current["timestamp"] < previous["close_timestamp"]:
            raise ValueError("Overlapping candles are not allowed")

    return prepared


def _validate_candidate(candidate, zone):
    if not isinstance(candidate, Mapping):
        raise ValueError("Candidate must be a mapping")

    if candidate.get("status") != "QUALIFIED_CANDIDATE":
        raise ValueError("Signal Fusion candidate is not qualified")

    if candidate.get("entry_ready") is not False:
        raise ValueError("Unexpected Signal Fusion entry state")

    direction = str(candidate.get("direction", "")).upper()

    if direction not in VALID_DIRECTIONS:
        raise ValueError("Invalid candidate direction")

    if not isinstance(zone, Mapping):
        raise ValueError("Zone must be a mapping")

    zone_type = str(zone.get("zone_type", "")).upper()

    expected_type = (
        "DEMAND" if direction == "BULLISH" else "SUPPLY"
    )

    if zone_type != expected_type:
        raise ValueError("Zone direction mismatch")

    if str(zone.get("status", "")).upper() not in {
        "FRESH",
        "TESTED",
        "PARTIALLY_MITIGATED",
    }:
        raise ValueError("Zone is not active")

    low = _number(zone.get("zone_low"), "zone_low")
    high = _number(zone.get("zone_high"), "zone_high")

    if low >= high:
        raise ValueError("Invalid zone boundaries")

    if candidate.get("zone_id") != zone.get("zone_id"):
        raise ValueError("Candidate and zone ID mismatch")

    return direction, low, high


def _find_rejection(candles, direction, zone_low, zone_high, config):
    """
    Find the latest valid M5 zone rejection.

    Rejection candle must:
    - Touch the zone.
    - Close outside the zone in the expected direction.
    - Have sufficient directional body strength.
    """

    valid = []

    for index, candle in enumerate(candles):
        touched = (
            candle["low"] <= zone_high
            and candle["high"] >= zone_low
        )

        if not touched:
            continue

        bullish = candle["close"] > candle["open"]
        bearish = candle["close"] < candle["open"]

        if direction == "BULLISH":
            rejected = bullish and candle["close"] > zone_high
        else:
            rejected = bearish and candle["close"] < zone_low

        if not rejected:
            continue

        if candle["body_ratio"] < config["minimum_m5_body_ratio"]:
            continue

        valid.append((index, candle))

    if not valid:
        return None

    return valid[-1]


def _validate_structure(candle, direction):
    event = candle.get("structure_event", "")
    return event in VALID_STRUCTURE[direction]


def _validate_m1_trigger(
    candles,
    direction,
    minimum_body_ratio,
    require_m1_break=True,
):
    previous = candles[-2]
    current = candles[-1]

    # 1. Check candle direction first.
    if direction == "BULLISH":
        if current["close"] <= current["open"]:
            return False, "M1_NOT_BULLISH"

        # 2. Check structural price break.
        if (
            require_m1_break
            and current["close"] <= previous["high"]
        ):
            return False, "M1_BREAK_NOT_CONFIRMED"

    else:
        if current["close"] >= current["open"]:
            return False, "M1_NOT_BEARISH"

        # 2. Check structural price break.
        if (
            require_m1_break
            and current["close"] >= previous["low"]
        ):
            return False, "M1_BREAK_NOT_CONFIRMED"

    # 3. Check candle strength after direction and break.
    if current["body_ratio"] < minimum_body_ratio:
        return False, "WEAK_M1_BODY"

    return True, None


def _wait(reason, direction):
    return {
        "status": "WAIT",
        "entry_ready": False,
        "risk_approved": False,
        "execution_enabled": False,
        "reason": reason,
        "direction": direction,
    }


def _rejected(reason, **extra):
    result = {
        "status": "REJECTED",
        "entry_ready": False,
        "risk_approved": False,
        "execution_enabled": False,
        "reason": reason,
    }

    result.update(extra)
    return result


def evaluate_entry(
    candidate,
    zone,
    m5_candles,
    m1_candles,
    *,
    evaluation_timestamp,
    atr_m1,
    config=None,
):
    """
    Generate a preliminary entry candidate.

    Candle timestamps are candle OPEN timestamps.
    evaluation_timestamp is the decision time.

    This function does not execute trades.
    It does not approve monetary risk.
    """

    settings = dict(DEFAULT_CONFIG)

    if config is not None:
        if not isinstance(config, Mapping):
            raise ValueError("config must be a mapping")

        settings.update(config)

    settings["reward_risk"] = _number(
        settings["reward_risk"],
        "reward_risk",
        0.1,
    )

    settings["max_entry_distance_atr"] = _number(
        settings["max_entry_distance_atr"],
        "max_entry_distance_atr",
        0,
    )

    settings["stop_buffer_atr"] = _number(
        settings["stop_buffer_atr"],
        "stop_buffer_atr",
        0,
    )

    settings["minimum_m5_body_ratio"] = _number(
        settings["minimum_m5_body_ratio"],
        "minimum_m5_body_ratio",
        0,
    )

    settings["minimum_m1_body_ratio"] = _number(
        settings["minimum_m1_body_ratio"],
        "minimum_m1_body_ratio",
        0,
    )

    if settings["minimum_m5_body_ratio"] > 1:
        raise ValueError("M5 body ratio cannot exceed 1")

    if settings["minimum_m1_body_ratio"] > 1:
        raise ValueError("M1 body ratio cannot exceed 1")

    if not isinstance(settings["require_m1_break"], bool):
        raise ValueError("require_m1_break must be boolean")

    direction, zone_low, zone_high = _validate_candidate(
        candidate,
        zone,
    )

    evaluation_time = _timestamp(evaluation_timestamp)

    atr = _number(atr_m1, "atr_m1", 0)

    if atr <= 0:
        raise ValueError("atr_m1 must be greater than zero")

    m5 = _prepare_candles(
        m5_candles,
        300,
        minimum=2,
    )

    m1 = _prepare_candles(
        m1_candles,
        60,
        minimum=2,
    )

    # Reject future candles.
    if m5[-1]["close_timestamp"] > evaluation_time:
        raise ValueError("Future M5 candle")

    if m1[-1]["close_timestamp"] > evaluation_time:
        raise ValueError("Future M1 candle")

    # M1 data must reach at least the latest M5 close.
    if m1[-1]["close_timestamp"] < m5[-1]["close_timestamp"]:
        raise ValueError("M1 data is stale")

    # Step 1: Find M5 rejection.
    rejection_result = _find_rejection(
        m5,
        direction,
        zone_low,
        zone_high,
        settings,
    )

    if rejection_result is None:
        return _wait(
            "NO_VALID_M5_ZONE_REJECTION",
            direction,
        )

    rejection_index, rejection = rejection_result

    # Step 2: Find structure confirmation after rejection.
    confirmation = None

    for candle in m5[rejection_index + 1:]:
        if _validate_structure(candle, direction):
            confirmation = candle
            break

    if confirmation is None:
        return _wait(
            "MISSING_POST_REJECTION_M5_STRUCTURE",
            direction,
        )

    # Step 3: M1 trigger must follow M5 confirmation.
    if confirmation["close_timestamp"] > m1[-1]["close_timestamp"]:
        return _wait(
            "M1_TRIGGER_PRECEDES_M5_CONFIRMATION",
            direction,
        )

    trigger_ok, trigger_reason = _validate_m1_trigger(
        m1,
        direction,
        settings["minimum_m1_body_ratio"],
        settings["require_m1_break"],
    )

    if not trigger_ok:
        return _wait(trigger_reason, direction)

    # Step 4: Calculate entry.
    entry = m1[-1]["close"]

    maximum_distance = (
        atr * settings["max_entry_distance_atr"]
    )

    # Step 5: Technical invalidation and target.
    if direction == "BULLISH":
        distance = max(0.0, entry - zone_high)

        invalidation = rejection["low"] - (
            atr * settings["stop_buffer_atr"]
        )

        if invalidation >= entry:
            return _rejected("INVALID_BUY_STOP")

        risk_distance = entry - invalidation

        target = entry + (
            risk_distance * settings["reward_risk"]
        )

    else:
        distance = max(0.0, zone_low - entry)

        invalidation = rejection["high"] + (
            atr * settings["stop_buffer_atr"]
        )

        if invalidation <= entry:
            return _rejected("INVALID_SELL_STOP")

        risk_distance = invalidation - entry

        target = entry - (
            risk_distance * settings["reward_risk"]
        )

    # Step 6: Reject late entries.
    if distance > maximum_distance:
        return _rejected(
            "ENTRY_TOO_FAR_FROM_ZONE",
            distance_atr=round(distance / atr, 4),
            maximum_distance_atr=settings[
                "max_entry_distance_atr"
            ],
        )

    if target <= 0:
        return _rejected("INVALID_TARGET_PRICE")

    # Step 7: Return candidate only.
    return {
        "status": "ENTRY_CANDIDATE",
        "entry_ready": False,
        "risk_approved": False,
        "execution_enabled": False,

        "symbol": candidate.get("symbol", "EURUSD"),
        "zone_id": candidate.get("zone_id"),

        "direction": direction,
        "side": "BUY" if direction == "BULLISH" else "SELL",

        "setup_type": candidate.get("setup_type"),
        "fusion_score": candidate.get("fusion_score"),

        "entry_price": entry,
        "invalidation_price": invalidation,
        "target_price": target,

        "reward_risk": settings["reward_risk"],
        "atr_m1": atr,

        "entry_distance_atr": round(distance / atr, 4),

        "rejection_timestamp": (
            rejection["timestamp"].isoformat()
        ),

        "m5_confirmation_timestamp": (
            confirmation["close_timestamp"].isoformat()
        ),

        "m1_trigger_timestamp": (
            m1[-1]["close_timestamp"].isoformat()
        ),

        "reasons": [],
    }
