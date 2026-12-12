"""Non-repainting liquidity sweep detection and confirmation."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from math import isfinite
from typing import Any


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


def _timestamp(value, index):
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

    previous = None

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

        if "timestamp_utc" not in row:
            raise ValueError(
                f"Row {i}: timestamp_utc is required"
            )

        stamp = _timestamp(
            row["timestamp_utc"],
            i,
        )

        if previous is not None:
            try:
                valid = stamp > previous
            except TypeError as exc:
                raise ValueError(
                    "Incompatible timestamp timezones"
                ) from exc

            if not valid:
                raise ValueError(
                    "Rows must be strictly chronological"
                )

        previous = stamp
        row["_parsed_timestamp"] = stamp

    return rows


def _collect_levels(row, side):
    if side == "BUY_SIDE":
        key = "buy_side_liquidity"
        previous_key = "previous_day_high"
    else:
        key = "sell_side_liquidity"
        previous_key = "previous_day_low"

    levels = list(row.get(key) or [])

    previous_level = row.get(previous_key)

    if previous_level is not None:
        levels.append({
            "type": (
                "PREVIOUS_DAY_HIGH"
                if side == "BUY_SIDE"
                else "PREVIOUS_DAY_LOW"
            ),
            "side": side,
            "level": previous_level,
        })

    unique = {}
    for item in levels:
        if not isinstance(item, Mapping):
            raise ValueError("Liquidity level must be a mapping")

        try:
            price = float(item["level"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Invalid liquidity level") from exc

        if not isfinite(price):
            raise ValueError("Liquidity level must be finite")

        level_type = str(item.get("type", "UNKNOWN"))

        identity = (level_type, price)

        unique[identity] = {
            "type": level_type,
            "side": side,
            "level": price,
            "touch_count": item.get("touch_count", 1),
        }

    return list(unique.values())


def _validate_positive(value, name, allow_zero=False):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not isfinite(value)
        or (value < 0 if allow_zero else value <= 0)
    ):
        raise ValueError(f"{name} has an invalid value")


def detect_liquidity_sweeps(
    source_rows: Iterable[Mapping[str, Any]],
    *,
    pip_size: float = 0.0001,
    buffer_pips: float = 0.5,
    min_wick_ratio: float = 0.35,
    close_location_threshold: float = 0.40,
) -> list[dict[str, Any]]:
    """Detect liquidity sweeps on closed candles.

    BUY_SIDE liquidity:
        High must exceed the level + buffer.
        Close must return below the level.

    SELL_SIDE liquidity:
        Low must exceed the level - buffer.
        Close must return above the level.

    Rejection quality is evaluated separately.

    No future candle is used.
    """

    _validate_positive(pip_size, "pip_size")
    _validate_positive(buffer_pips, "buffer_pips", allow_zero=True)

    if not (
        isinstance(min_wick_ratio, (int, float))
        and not isinstance(min_wick_ratio, bool)
        and isfinite(min_wick_ratio)
        and 0 <= min_wick_ratio <= 1
    ):
        raise ValueError("min_wick_ratio must be between 0 and 1")

    if not (
        isinstance(close_location_threshold, (int, float))
        and not isinstance(close_location_threshold, bool)
        and isfinite(close_location_threshold)
        and 0 < close_location_threshold <= 0.5
    ):
        raise ValueError(
            "close_location_threshold must be between 0 and 0.5"
        )

    rows = _prepare_rows(source_rows)

    buffer = pip_size * buffer_pips

    results = []

    for i, row in enumerate(rows):
        o = float(row["open"])
        h = float(row["high"])
        low = float(row["low"])
        c = float(row["close"])

        candle_range = h - low

        row["sweep_detected"] = []
        row["sweep_confirmed"] = []
        row["sweep_rejection_valid"] = []

        if candle_range <= 0:
            row.pop("_parsed_timestamp", None)
            results.append(row)
            continue

        upper_wick = h - max(o, c)
        lower_wick = min(o, c) - low

        upper_ratio = upper_wick / candle_range
        lower_ratio = lower_wick / candle_range

        close_position = (c - low) / candle_range

        # -------------------------------------
        # Buy-side liquidity sweep
        # -------------------------------------

        for level in _collect_levels(row, "BUY_SIDE"):
            price = level["level"]

            penetrated = h > price + buffer
            returned_inside = c < price

            if not (penetrated and returned_inside):
                continue

            valid_rejection = (
                upper_ratio >= min_wick_ratio
                and close_position <= close_location_threshold
            )

            event = {
                **level,
                "sweep_direction": "BEARISH",
                "sweep_detected": True,
                "rejection_valid": valid_rejection,
                "sweep_candle_index": i,
                "sweep_timestamp": row["timestamp_utc"],
                "penetration": h - price,
                "wick_ratio": upper_ratio,
                "close_position": close_position,
                "confirmation_status": "PENDING",
            }

            row["sweep_detected"].append(event)

            if valid_rejection:
                row["sweep_rejection_valid"].append(event)

        # -------------------------------------
        # Sell-side liquidity sweep
        # -------------------------------------

        for level in _collect_levels(row, "SELL_SIDE"):
            price = level["level"]

            penetrated = low < price - buffer
            returned_inside = c > price

            if not (penetrated and returned_inside):
                continue

            valid_rejection = (
                lower_ratio >= min_wick_ratio
                and close_position >= (
                    1 - close_location_threshold
                )
            )

            event = {
                **level,
                "sweep_direction": "BULLISH",
                "sweep_detected": True,
                "rejection_valid": valid_rejection,
                "sweep_candle_index": i,
                "sweep_timestamp": row["timestamp_utc"],
                "penetration": price - low,
                "wick_ratio": lower_ratio,
                "close_position": close_position,
                "confirmation_status": "PENDING",
            }

            row["sweep_detected"].append(event)

            if valid_rejection:
                row["sweep_rejection_valid"].append(event)

        row.pop("_parsed_timestamp", None)
        results.append(row)

    return results


def confirm_liquidity_sweeps(
    sweep_rows: Iterable[Mapping[str, Any]],
    m5_rows: Iterable[Mapping[str, Any]],
    *,
    m15_seconds: int = 900,
    m5_seconds: int = 300,
    max_confirmation_minutes: int = 60,
) -> list[dict[str, Any]]:
    """Confirm valid M15 sweeps using subsequent M5 BOS/CHOCH.

    Bearish sweep requires:
        BOS_BEAR or CHOCH_BEAR.

    Bullish sweep requires:
        BOS_BULL or CHOCH_BULL.

    The M5 confirmation candle must close after the M15
    sweep candle has closed.
    """

    for value, name in (
        (m15_seconds, "m15_seconds"),
        (m5_seconds, "m5_seconds"),
        (max_confirmation_minutes, "max_confirmation_minutes"),
    ):
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or value <= 0
        ):
            raise ValueError(f"{name} must be a positive integer")

    sweeps = _prepare_rows(sweep_rows)
    m5 = _prepare_rows(m5_rows)

    confirmation_events = []

    for i, row in enumerate(m5):
        event = row.get("structure_event")

        if event not in (
            "BOS_BULL",
            "BOS_BEAR",
            "CHOCH_BULL",
            "CHOCH_BEAR",
        ):
            continue

        confirmation_events.append({
            "direction": (
                "BULLISH"
                if event.endswith("BULL")
                else "BEARISH"
            ),
            "event": event,
            "index": i,
            "timestamp": row["_parsed_timestamp"],
            "close_timestamp": (
                row["_parsed_timestamp"]
                + timedelta(seconds=m5_seconds)
            ),
            "broken_level": row.get("broken_level"),
        })

    for row in sweeps:
        stamp = row["_parsed_timestamp"]

        row["sweep_confirmed"] = []

        for sweep in row.get("sweep_rejection_valid", []):
            sweep_close = stamp + timedelta(seconds=m15_seconds)

            deadline = sweep_close + timedelta(
                minutes=max_confirmation_minutes
            )

            matched = None

            for event in confirmation_events:
                if event["direction"] != sweep["sweep_direction"]:
                    continue

                if event["close_timestamp"] <= sweep_close:
                    continue

                if event["close_timestamp"] > deadline:
                    continue

                matched = event
                break

            if matched is None:
                sweep["confirmation_status"] = "UNCONFIRMED"
                continue

            sweep["confirmation_status"] = "CONFIRMED"

            sweep["confirmation_event"] = matched["event"]
            sweep["confirmation_timestamp"] = (
                matched["close_timestamp"].isoformat()
            )
            sweep["confirmation_index"] = matched["index"]
            sweep["broken_level"] = matched["broken_level"]

            row["sweep_confirmed"].append(sweep)

    for row in sweeps:
        row.pop("_parsed_timestamp", None)

    return sweeps
