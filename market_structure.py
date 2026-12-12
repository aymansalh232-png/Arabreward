"""Non-repainting market-structure analysis for AYMAN EURUSD.

The caller must provide CLOSED candles in strictly chronological order.
A swing at candle j is only published after `right_bars` later candles
have closed. This confirmation delay prevents future-data leakage.

Expected input fields:
    timestamp_utc (optional), open, high, low, close.

Timestamps are interpreted as candle OPEN timestamps.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from math import isfinite
from typing import Any


def _finite_number(
    row: Mapping[str, Any],
    key: str,
    index: int,
) -> float:
    try:
        value = float(row[key])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(
            f"Row {index}: missing or invalid {key}"
        ) from exc

    if not isfinite(value):
        raise ValueError(
            f"Row {index}: {key} must be finite"
        )

    return value


def _parse_timestamp(
    stamp: Any,
    index: int,
) -> datetime:
    try:
        if isinstance(stamp, datetime):
            return stamp

        return datetime.fromisoformat(
            str(stamp).replace("Z", "+00:00")
        )

    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"Row {index}: invalid timestamp_utc"
        ) from exc


def _prepare_rows(
    source_rows: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:

    rows = [dict(row) for row in source_rows]

    previous: datetime | None = None

    for i, row in enumerate(rows):

        o = _finite_number(row, "open", i)
        h = _finite_number(row, "high", i)
        low = _finite_number(row, "low", i)
        c = _finite_number(row, "close", i)

        if low > min(o, c) or h < max(o, c) or low > h:
            raise ValueError(
                f"Row {i}: invalid OHLC relationship"
            )

        stamp = row.get("timestamp_utc")

        parsed_timestamp = None

        if stamp is not None:

            parsed_timestamp = _parse_timestamp(
                stamp,
                i,
            )

            if previous is not None:

                try:
                    chronological = (
                        parsed_timestamp > previous
                    )

                except TypeError as exc:
                    raise ValueError(
                        "All timestamps must use compatible "
                        "timezone information"
                    ) from exc

                if not chronological:
                    raise ValueError(
                        "Rows must be strictly chronological"
                    )

            previous = parsed_timestamp

        row["_parsed_timestamp"] = parsed_timestamp

    return rows


def _is_swing_high(
    highs: list[float],
    pivot: int,
    left: int,
    right: int,
) -> bool:

    value = highs[pivot]

    window = highs[
        pivot - left:pivot + right + 1
    ]

    return (
        value == max(window)
        and all(
            value > highs[k]
            for k in range(pivot - left, pivot)
        )
        and all(
            value >= highs[k]
            for k in range(pivot + 1, pivot + right + 1)
        )
    )


def _is_swing_low(
    lows: list[float],
    pivot: int,
    left: int,
    right: int,
) -> bool:

    value = lows[pivot]

    window = lows[
        pivot - left:pivot + right + 1
    ]

    return (
        value == min(window)
        and all(
            value < lows[k]
            for k in range(pivot - left, pivot)
        )
        and all(
            value <= lows[k]
            for k in range(pivot + 1, pivot + right + 1)
        )
    )


def _timestamp_string(
    value: datetime | None,
) -> str | None:

    if value is None:
        return None

    return value.isoformat()


def analyze_market_structure(
    source_rows: Iterable[Mapping[str, Any]],
    *,
    left_bars: int = 3,
    right_bars: int = 3,
    timeframe_seconds: int | None = None,
) -> list[dict[str, Any]]:
    """Add confirmed swings and BOS/CHOCH events.

    Additional swing metadata:

        swing_high_pivot_timestamp
        swing_low_pivot_timestamp

        swing_high_confirmation_index
        swing_low_confirmation_index

        swing_high_confirmation_candle_timestamp
        swing_low_confirmation_candle_timestamp

        swing_high_confirmation_timestamp
        swing_low_confirmation_timestamp

    Timestamp definitions:

        pivot_timestamp:
            Opening timestamp of the original pivot candle.

        confirmation_candle_timestamp:
            Opening timestamp of the candle that confirms the pivot.

        confirmation_timestamp:
            Closing timestamp of the confirmation candle.
            Available only when timeframe_seconds is provided.

    The caller must provide CLOSED candles.
    """

    if (
        isinstance(left_bars, bool)
        or isinstance(right_bars, bool)
        or not isinstance(left_bars, int)
        or not isinstance(right_bars, int)
    ):
        raise TypeError(
            "left_bars and right_bars must be integers"
        )

    if left_bars < 1 or right_bars < 1:
        raise ValueError(
            "left_bars and right_bars must be at least 1"
        )

    if timeframe_seconds is not None:

        if (
            isinstance(timeframe_seconds, bool)
            or not isinstance(timeframe_seconds, int)
        ):
            raise TypeError(
                "timeframe_seconds must be an integer"
            )

        if timeframe_seconds <= 0:
            raise ValueError(
                "timeframe_seconds must be greater than zero"
            )

    rows = _prepare_rows(source_rows)

    if not rows:
        return []

    highs = [
        float(row["high"])
        for row in rows
    ]

    lows = [
        float(row["low"])
        for row in rows
    ]

    closes = [
        float(row["close"])
        for row in rows
    ]

    last_high: float | None = None
    last_low: float | None = None

    last_high_pivot: int | None = None
    last_low_pivot: int | None = None

    broken_high_pivot: int | None = None
    broken_low_pivot: int | None = None

    last_high_pivot_timestamp = None
    last_low_pivot_timestamp = None

    last_high_confirmation_index = None
    last_low_confirmation_index = None

    last_high_confirmation_candle_timestamp = None
    last_low_confirmation_candle_timestamp = None

    last_high_confirmation_timestamp = None
    last_low_confirmation_timestamp = None

    trend = "unknown"

    for i, row in enumerate(rows):

        current_timestamp = row["_parsed_timestamp"]

        confirmation_close_timestamp = None

        if (
            current_timestamp is not None
            and timeframe_seconds is not None
        ):
            confirmation_close_timestamp = (
                current_timestamp
                + timedelta(seconds=timeframe_seconds)
            )

        # Default event fields.
        row["swing_high"] = None
        row["swing_low"] = None

        row["swing_high_pivot_index"] = None
        row["swing_low_pivot_index"] = None

        row["swing_high_pivot_timestamp"] = None
        row["swing_low_pivot_timestamp"] = None

        row["swing_high_confirmation_index"] = None
        row["swing_low_confirmation_index"] = None

        row["swing_high_confirmation_candle_timestamp"] = None
        row["swing_low_confirmation_candle_timestamp"] = None

        row["swing_high_confirmation_timestamp"] = None
        row["swing_low_confirmation_timestamp"] = None

        row["structure_event"] = None
        row["broken_level"] = None

        # -------------------------------------------------
        # 1. Evaluate breaks using previously confirmed levels
        # -------------------------------------------------

        broke_high = (
            last_high is not None
            and last_high_pivot is not None
            and broken_high_pivot != last_high_pivot
            and closes[i] > last_high
        )

        broke_low = (
            last_low is not None
            and last_low_pivot is not None
            and broken_low_pivot != last_low_pivot
            and closes[i] < last_low
        )

        if broke_high and broke_low:

            row["structure_event"] = "BREAK_AMBIGUOUS"

            broken_high_pivot = last_high_pivot
            broken_low_pivot = last_low_pivot

        elif broke_high:

            row["structure_event"] = (
                "BOS_BULL"
                if trend in ("bullish", "unknown")
                else "CHOCH_BULL"
            )

            row["broken_level"] = last_high

            broken_high_pivot = last_high_pivot

            trend = "bullish"

        elif broke_low:

            row["structure_event"] = (
                "BOS_BEAR"
                if trend in ("bearish", "unknown")
                else "CHOCH_BEAR"
            )

            row["broken_level"] = last_low

            broken_low_pivot = last_low_pivot

            trend = "bearish"

        # -------------------------------------------------
        # 2. Confirm new swing only after right bars close
        # -------------------------------------------------

        pivot = i - right_bars

        if pivot >= left_bars:

            pivot_timestamp = rows[pivot]["_parsed_timestamp"]

            if _is_swing_high(
                highs,
                pivot,
                left_bars,
                right_bars,
            ):

                last_high = highs[pivot]
                last_high_pivot = pivot

                last_high_pivot_timestamp = (
                    _timestamp_string(pivot_timestamp)
                )

                last_high_confirmation_index = i

                last_high_confirmation_candle_timestamp = (
                    _timestamp_string(current_timestamp)
                )

                last_high_confirmation_timestamp = (
                    _timestamp_string(
                        confirmation_close_timestamp
                    )
                )

                row["swing_high"] = last_high

                row["swing_high_pivot_index"] = pivot

                row["swing_high_pivot_timestamp"] = (
                    last_high_pivot_timestamp
                )

                row["swing_high_confirmation_index"] = i

                row[
                    "swing_high_confirmation_candle_timestamp"
                ] = last_high_confirmation_candle_timestamp

                row[
                    "swing_high_confirmation_timestamp"
                ] = last_high_confirmation_timestamp

            if _is_swing_low(
                lows,
                pivot,
                left_bars,
                right_bars,
            ):

                last_low = lows[pivot]
                last_low_pivot = pivot

                last_low_pivot_timestamp = (
                    _timestamp_string(pivot_timestamp)
                )

                last_low_confirmation_index = i

                last_low_confirmation_candle_timestamp = (
                    _timestamp_string(current_timestamp)
                )

                last_low_confirmation_timestamp = (
                    _timestamp_string(
                        confirmation_close_timestamp
                    )
                )

                row["swing_low"] = last_low

                row["swing_low_pivot_index"] = pivot

                row["swing_low_pivot_timestamp"] = (
                    last_low_pivot_timestamp
                )

                row["swing_low_confirmation_index"] = i

                row[
                    "swing_low_confirmation_candle_timestamp"
                ] = last_low_confirmation_candle_timestamp

                row[
                    "swing_low_confirmation_timestamp"
                ] = last_low_confirmation_timestamp

        # -------------------------------------------------
        # 3. Publish latest confirmed structure
        # -------------------------------------------------

        row["last_swing_high"] = last_high
        row["last_swing_low"] = last_low

        row["last_swing_high_pivot_index"] = last_high_pivot
        row["last_swing_low_pivot_index"] = last_low_pivot

        row["last_swing_high_pivot_timestamp"] = (
            last_high_pivot_timestamp
        )

        row["last_swing_low_pivot_timestamp"] = (
            last_low_pivot_timestamp
        )

        row["last_swing_high_confirmation_index"] = (
            last_high_confirmation_index
        )

        row["last_swing_low_confirmation_index"] = (
            last_low_confirmation_index
        )

        row[
            "last_swing_high_confirmation_candle_timestamp"
        ] = last_high_confirmation_candle_timestamp

        row[
            "last_swing_low_confirmation_candle_timestamp"
        ] = last_low_confirmation_candle_timestamp

        row[
            "last_swing_high_confirmation_timestamp"
        ] = last_high_confirmation_timestamp

        row[
            "last_swing_low_confirmation_timestamp"
        ] = last_low_confirmation_timestamp

        row["market_trend"] = trend

    # Internal parsing field must never leak to the caller.
    for row in rows:
        row.pop("_parsed_timestamp", None)

    return rows


if __name__ == "__main__":

    sample = []

    highs = [
        10, 11, 12, 15, 13, 12,
        11, 14, 16, 17, 18, 19,
    ]

    lows = [
        8, 9, 10, 11, 10, 9,
        8, 10, 11, 12, 13, 14,
    ]

    closes = [
        9, 10, 11, 13, 12, 10,
        9, 12, 15, 16, 17, 18,
    ]

    for i, (h, low, close) in enumerate(
        zip(highs, lows, closes)
    ):

        sample.append({
            "timestamp_utc": (
                f"2026-01-01T00:{i:02d}:00+00:00"
            ),
            "open": close - 0.2,
            "high": h,
            "low": low,
            "close": close,
        })

    result = analyze_market_structure(
        sample,
        left_bars=2,
        right_bars=2,
        timeframe_seconds=60,
    )

    assert result[5]["swing_high"] == 15
    assert result[9]["structure_event"] == "BOS_BULL"
    assert result[9]["market_trend"] == "bullish"
    assert result[0]["swing_high"] is None

    print("market_structure.py smoke test: PASSED")
