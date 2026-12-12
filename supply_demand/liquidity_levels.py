"""Liquidity level detection for AYMAN EURUSD.

Detects:
- Equal Highs
- Equal Lows
- Previous Forex Trading Day High
- Previous Forex Trading Day Low
- Confirmed swing liquidity

The module is non-repainting and uses confirmed swings only.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime, time, timedelta
from math import isfinite
from zoneinfo import ZoneInfo
from typing import Any


NEW_YORK = ZoneInfo("America/New_York")


def _number(row, key, index):

    try:
        value = float(row[key])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(
            f"Row {index}: invalid {key}"
        ) from exc

    if not isfinite(value):
        raise ValueError(
            f"Row {index}: {key} must be finite"
        )

    return value


def _parse_timestamp(value, index):

    try:
        if isinstance(value, datetime):
            stamp = value
        else:
            stamp = datetime.fromisoformat(
                str(value).replace("Z", "+00:00")
            )

    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"Row {index}: invalid timestamp_utc"
        ) from exc

    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError(
            f"Row {index}: timestamp must be timezone-aware"
        )

    return stamp


def _prepare_rows(source_rows):

    rows = [dict(row) for row in source_rows]

    previous_timestamp = None

    for i, row in enumerate(rows):

        for key in ("open", "high", "low", "close"):
            _number(row, key, i)

        o = float(row["open"])
        h = float(row["high"])
        low = float(row["low"])
        c = float(row["close"])

        if (
            low > min(o, c)
            or h < max(o, c)
            or low > h
        ):
            raise ValueError(
                f"Row {i}: invalid OHLC relationship"
            )

        timestamp = row.get("timestamp_utc")

        if timestamp is not None:

            parsed = _parse_timestamp(timestamp, i)

            if previous_timestamp is not None:

                if parsed <= previous_timestamp:
                    raise ValueError(
                        "Rows must be strictly chronological"
                    )

            previous_timestamp = parsed

            row["_timestamp"] = parsed

        else:
            raise ValueError(
                f"Row {i}: timestamp_utc is required"
            )

    return rows


def _trading_session_date(timestamp):

    local = timestamp.astimezone(NEW_YORK)

    # Forex trading day starts at 17:00 New York time.
    session_date = local.date()

    if local.time() >= time(17, 0):
        session_date += timedelta(days=1)

    return session_date


def _get_tolerance(
    row,
    pip_size,
    min_tolerance_pips,
    atr_key,
    atr_multiplier,
    index,
):

    minimum = pip_size * min_tolerance_pips

    atr_value = row.get(atr_key)

    if atr_value is None:
        return minimum

    try:
        atr_value = float(atr_value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"Row {index}: invalid {atr_key}"
        ) from exc

    if not isfinite(atr_value) or atr_value < 0:
        raise ValueError(
            f"Row {index}: {atr_key} must be finite and non-negative"
        )

    return max(
        minimum,
        atr_value * atr_multiplier,
    )


def _find_equal_level(
    current_price,
    previous_swings,
    tolerance,
    min_separation,
    max_distance,
    current_index,
):

    matches = []

    for swing in previous_swings:

        distance = current_index - swing["confirmation_index"]

        if distance < min_separation:
            continue

        if distance > max_distance:
            continue

        if abs(
            current_price - swing["price"]
        ) <= tolerance:

            matches.append(swing)

    return matches


def _build_equal_level(
    current_swing,
    matches,
    side,
):

    members = matches + [current_swing]

    prices = [
        item["price"]
        for item in members
    ]

    level = sum(prices) / len(prices)

    return {
        "type": (
            "EQUAL_HIGHS"
            if side == "high"
            else "EQUAL_LOWS"
        ),
        "side": (
            "BUY_SIDE"
            if side == "high"
            else "SELL_SIDE"
        ),
        "level": level,
        "touch_count": len(members),
        "members": [
            {
                "price": item["price"],
                "pivot_index": item["pivot_index"],
                "confirmation_index": item["confirmation_index"],
                "pivot_timestamp": item["pivot_timestamp"],
                "confirmation_timestamp": item["confirmation_timestamp"],
            }
            for item in members
        ],
        "first_confirmation_index": min(
            item["confirmation_index"]
            for item in members
        ),
        "last_confirmation_index": current_swing[
            "confirmation_index"
        ],
    }


def detect_liquidity_levels(
    source_rows: Iterable[Mapping[str, Any]],
    *,
    pip_size: float = 0.0001,
    min_tolerance_pips: float = 1.5,
    atr_key: str = "atr",
    atr_multiplier: float = 0.10,
    min_swing_separation: int = 3,
    max_swing_distance: int = 50,
) -> list[dict[str, Any]]:
    """Detect liquidity levels without future-data leakage.

    Input rows should already contain confirmed swing fields
    generated by market_structure.py.

    Required swing fields:
        swing_high
        swing_low
        swing_high_pivot_index
        swing_low_pivot_index

    Optional:
        swing_high_pivot_timestamp
        swing_low_pivot_timestamp
        swing_high_confirmation_candle_timestamp
        swing_low_confirmation_candle_timestamp
        atr

    ATR must be calculated using closed candles only.

    Equal-level events are published on the confirmation candle
    of the newest swing participating in the level.

    Previous day levels are based on completed New York
    Forex sessions beginning at 17:00.
    """

    if (
        isinstance(pip_size, bool)
        or not isinstance(pip_size, (int, float))
        or not isfinite(pip_size)
        or pip_size <= 0
    ):
        raise ValueError("pip_size must be positive and finite")

    if (
        isinstance(min_tolerance_pips, bool)
        or not isinstance(min_tolerance_pips, (int, float))
        or not isfinite(min_tolerance_pips)
        or min_tolerance_pips <= 0
    ):
        raise ValueError(
            "min_tolerance_pips must be positive and finite"
        )

    if (
        isinstance(atr_multiplier, bool)
        or not isinstance(atr_multiplier, (int, float))
        or not isfinite(atr_multiplier)
        or atr_multiplier < 0
    ):
        raise ValueError(
            "atr_multiplier must be non-negative and finite"
        )

    if (
        isinstance(min_swing_separation, bool)
        or not isinstance(min_swing_separation, int)
        or min_swing_separation < 1
    ):
        raise ValueError(
            "min_swing_separation must be a positive integer"
        )

    if (
        isinstance(max_swing_distance, bool)
        or not isinstance(max_swing_distance, int)
        or max_swing_distance < min_swing_separation
    ):
        raise ValueError(
            "max_swing_distance must be >= min_swing_separation"
        )

    rows = _prepare_rows(source_rows)

    if not rows:
        return []

    previous_high_swings = []
    previous_low_swings = []

    current_session_date = None
    current_session_high = None
    current_session_low = None

    previous_session_high = None
    previous_session_low = None
    previous_session_date = None

    results = []

    for i, row in enumerate(rows):

        timestamp = row["_timestamp"]

        # -----------------------------------------
        # Forex trading day
        # -----------------------------------------

        session_date = _trading_session_date(timestamp)

        if current_session_date is None:

            current_session_date = session_date

            current_session_high = float(row["high"])
            current_session_low = float(row["low"])

        elif session_date != current_session_date:

            previous_session_high = current_session_high
            previous_session_low = current_session_low

            previous_session_date = current_session_date

            current_session_date = session_date

            current_session_high = float(row["high"])
            current_session_low = float(row["low"])

        else:

            current_session_high = max(
                current_session_high,
                float(row["high"]),
            )

            current_session_low = min(
                current_session_low,
                float(row["low"]),
            )

        # -----------------------------------------
        # Prepare current output
        # -----------------------------------------

        row["equal_highs"] = []
        row["equal_lows"] = []

        row["buy_side_liquidity"] = []
        row["sell_side_liquidity"] = []

        row["previous_day_high"] = previous_session_high
        row["previous_day_low"] = previous_session_low

        row["previous_day_session"] = (
            previous_session_date.isoformat()
            if previous_session_date is not None
            else None
        )

        # -----------------------------------------
        # Equal Highs
        # -----------------------------------------

        high = row.get("swing_high")

        if high is not None:

            price = float(high)

            if not isfinite(price):
                raise ValueError(
                    f"Row {i}: swing_high must be finite"
                )

            pivot_index = row.get(
                "swing_high_pivot_index"
            )

            if (
                isinstance(pivot_index, bool)
                or not isinstance(pivot_index, int)
                or pivot_index < 0
                or pivot_index > i
            ):
                raise ValueError(
                    f"Row {i}: invalid swing_high_pivot_index"
                )

            current_swing = {
                "price": price,
                "pivot_index": pivot_index,
                "confirmation_index": i,
                "pivot_timestamp": row.get(
                    "swing_high_pivot_timestamp"
                ),
                "confirmation_timestamp": row.get(
                    "swing_high_confirmation_candle_timestamp",
                    row.get("timestamp_utc"),
                ),
            }

            tolerance = _get_tolerance(
                row,
                pip_size,
                min_tolerance_pips,
                atr_key,
                atr_multiplier,
                i,
            )

            matches = _find_equal_level(
                price,
                previous_high_swings,
                tolerance,
                min_swing_separation,
                max_swing_distance,
                i,
            )

            if matches:

                level = _build_equal_level(
                    current_swing,
                    matches,
                    "high",
                )

                row["equal_highs"].append(level)
                row["buy_side_liquidity"].append(level)

            previous_high_swings.append(
                current_swing
            )

        # -----------------------------------------
        # Equal Lows
        # -----------------------------------------

        low = row.get("swing_low")

        if low is not None:

            price = float(low)

            if not isfinite(price):
                raise ValueError(
                    f"Row {i}: swing_low must be finite"
                )

            pivot_index = row.get(
                "swing_low_pivot_index"
            )

            if (
                isinstance(pivot_index, bool)
                or not isinstance(pivot_index, int)
                or pivot_index < 0
                or pivot_index > i
            ):
                raise ValueError(
                    f"Row {i}: invalid swing_low_pivot_index"
                )

            current_swing = {
                "price": price,
                "pivot_index": pivot_index,
                "confirmation_index": i,
                "pivot_timestamp": row.get(
                    "swing_low_pivot_timestamp"
                ),
                "confirmation_timestamp": row.get(
                    "swing_low_confirmation_candle_timestamp",
                    row.get("timestamp_utc"),
                ),
            }

            tolerance = _get_tolerance(
                row,
                pip_size,
                min_tolerance_pips,
                atr_key,
                atr_multiplier,
                i,
            )

            matches = _find_equal_level(
                price,
                previous_low_swings,
                tolerance,
                min_swing_separation,
                max_swing_distance,
                i,
            )

            if matches:

                level = _build_equal_level(
                    current_swing,
                    matches,
                    "low",
                )

                row["equal_lows"].append(level)
                row["sell_side_liquidity"].append(level)

            previous_low_swings.append(
                current_swing
            )

        # -----------------------------------------
        # Confirmed swing liquidity
        # -----------------------------------------

        if high is not None:

            row["buy_side_liquidity"].append({
                "type": "SWING_HIGH",
                "side": "BUY_SIDE",
                "level": float(high),
                "pivot_index": row[
                    "swing_high_pivot_index"
                ],
                "confirmation_index": i,
            })

        if low is not None:

            row["sell_side_liquidity"].append({
                "type": "SWING_LOW",
                "side": "SELL_SIDE",
                "level": float(low),
                "pivot_index": row[
                    "swing_low_pivot_index"
                ],
                "confirmation_index": i,
            })

        row.pop("_timestamp", None)

        results.append(row)

    return results
