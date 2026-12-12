"""Liquidity sweep quality scoring.

The score is a technical quality score, NOT a probability of profit.
"""

from collections.abc import Mapping
from math import isfinite


WEIGHTS = {
    "level_quality": 20,
    "equal_touches": 15,
    "penetration_strength": 15,
    "rejection_strength": 20,
    "structure_confirmation": 20,
    "htf_alignment": 10,
}


LEVEL_SCORES = {
    "EQUAL_HIGH": 20,
    "EQUAL_LOW": 20,
    "PREVIOUS_DAY_HIGH": 18,
    "PREVIOUS_DAY_LOW": 18,
    "SWING_HIGH": 15,
    "SWING_LOW": 15,
    "UNKNOWN": 8,
}


def _number(value, name, minimum=None, maximum=None):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not isfinite(value)
    ):
        raise ValueError(f"{name} must be a finite number")

    value = float(value)

    if minimum is not None and value < minimum:
        raise ValueError(f"{name} is below minimum")

    if maximum is not None and value > maximum:
        raise ValueError(f"{name} is above maximum")

    return value


def _normalize_level_type(value):
    if not isinstance(value, str):
        return "UNKNOWN"

    value = value.upper().strip()

    aliases = {
        "EQUAL_HIGHS": "EQUAL_HIGH",
        "EQUAL_LOWS": "EQUAL_LOW",
        "PDH": "PREVIOUS_DAY_HIGH",
        "PDL": "PREVIOUS_DAY_LOW",
    }

    return aliases.get(value, value)


def _score_level_quality(sweep):
    level_type = _normalize_level_type(
        sweep.get("type", "UNKNOWN")
    )

    return LEVEL_SCORES.get(level_type, 8)


def _score_equal_touches(sweep):
    level_type = _normalize_level_type(
        sweep.get("type", "UNKNOWN")
    )

    if level_type not in ("EQUAL_HIGH", "EQUAL_LOW"):
        return 0

    touches = sweep.get("touch_count", 2)

    if (
        isinstance(touches, bool)
        or not isinstance(touches, int)
        or touches < 1
    ):
        raise ValueError("touch_count must be a positive integer")

    if touches < 2:
        return 0

    # Two touches = 8 points.
    # Three touches = 12 points.
    # Four or more = 15 points.
    return min(15, 8 + (touches - 2) * 4)


def _score_penetration(sweep, context):
    penetration = _number(
        sweep.get("penetration", 0),
        "penetration",
        minimum=0,
    )

    atr = context.get("atr")

    if atr is None:
        return 0

    atr = _number(atr, "atr", minimum=0)

    if atr == 0:
        return 0

    ratio = penetration / atr

    # A penetration between 0.10 and 0.50 ATR
    # receives progressively higher quality.
    score = (ratio / 0.50) * 15

    return round(min(15, max(0, score)), 2)


def _score_rejection(sweep):
    wick_ratio = _number(
        sweep.get("wick_ratio", 0),
        "wick_ratio",
        minimum=0,
        maximum=1,
    )

    close_position = _number(
        sweep.get("close_position", 0.5),
        "close_position",
        minimum=0,
        maximum=1,
    )

    direction = sweep.get("sweep_direction")

    if direction == "BEARISH":
        close_quality = max(
            0,
            min(1, (0.50 - close_position) / 0.50),
        )

    elif direction == "BULLISH":
        close_quality = max(
            0,
            min(1, (close_position - 0.50) / 0.50),
        )

    else:
        raise ValueError("Invalid sweep_direction")

    wick_quality = min(1, wick_ratio / 0.60)

    score = (
        wick_quality * 10
        + close_quality * 10
    )

    return round(score, 2)


def _score_structure(sweep):
    if sweep.get("confirmation_status") != "CONFIRMED":
        return 0

    event = sweep.get("confirmation_event")

    direction = sweep.get("sweep_direction")

    valid_events = {
        "BEARISH": ("BOS_BEAR", "CHOCH_BEAR"),
        "BULLISH": ("BOS_BULL", "CHOCH_BULL"),
    }

    if event not in valid_events.get(direction, ()):
        return 0

    # Both valid BOS and CHOCH confirmations receive
    # the full structural confirmation weight.
    return 20


def _score_htf_alignment(sweep, context):
    direction = sweep.get("sweep_direction")
    trend = context.get("htf_trend")

    if trend is None:
        return 0

    trend = str(trend).upper().strip()

    # A bearish liquidity sweep should align with
    # bearish higher-timeframe context.
    if direction == "BEARISH":
        return 10 if trend == "BEARISH" else 0

    if direction == "BULLISH":
        return 10 if trend == "BULLISH" else 0

    raise ValueError("Invalid sweep_direction")


def score_liquidity_sweep(
    sweep,
    context=None,
):
    """Return a transparent liquidity quality score.

    Parameters
    ----------
    sweep:
        One sweep event returned by liquidity_sweep.py.

    context:
        Optional dictionary containing:
            atr: ATR value from the sweep timeframe.
            htf_trend: BULLISH, BEARISH or NEUTRAL.

    Returns
    -------
    dict:
        Component scores and total score from 0 to 100.
    """

    if not isinstance(sweep, Mapping):
        raise ValueError("sweep must be a mapping")

    if context is None:
        context = {}

    if not isinstance(context, Mapping):
        raise ValueError("context must be a mapping")

    if sweep.get("sweep_detected") is not True:
        raise ValueError("Input is not a detected liquidity sweep")

    if sweep.get("rejection_valid") is not True:
        raise ValueError("Sweep rejection is not valid")

    if sweep.get("sweep_direction") not in (
        "BULLISH",
        "BEARISH",
    ):
        raise ValueError("Invalid sweep direction")

    components = {
        "level_quality": _score_level_quality(sweep),
        "equal_touches": _score_equal_touches(sweep),
        "penetration_strength": _score_penetration(
            sweep,
            context,
        ),
        "rejection_strength": _score_rejection(sweep),
        "structure_confirmation": _score_structure(sweep),
        "htf_alignment": _score_htf_alignment(
            sweep,
            context,
        ),
    }

    total = round(sum(components.values()), 2)

    if not 0 <= total <= 100:
        raise RuntimeError("Scoring result is outside valid range")

    if total >= 80:
        grade = "A"
    elif total >= 65:
        grade = "B"
    elif total >= 50:
        grade = "C"
    else:
        grade = "D"

    return {
        "score": total,
        "grade": grade,
        "components": components,
        "weights": dict(WEIGHTS),
        "is_probability": False,
        "structure_confirmed": (
            components["structure_confirmation"] == 20
        ),
        "htf_aligned": (
            components["htf_alignment"] == 10
        ),
  }
