"""Non-repainting market-structure analysis for AYMAN EURUSD.

The caller must provide CLOSED candles in strictly chronological order.
A swing at candle j is only published after `right_bars` later candles
have closed. This confirmation delay prevents future-data leakage.

Expected input fields: timestamp_utc (optional), open, high, low, close.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from math import isfinite
from typing import Any


def _finite_number(row: Mapping[str, Any], key: str, index: int) -> float:
    try:
        value = float(row[key])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Row {index}: missing or invalid {key}") from exc
    if not isfinite(value):
        raise ValueError(f"Row {index}: {key} must be finite")
    return value


def _prepare_rows(source_rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    rows = [dict(row) for row in source_rows]
    previous: datetime | None = None

    for i, row in enumerate(rows):
        o = _finite_number(row, "open", i)
        h = _finite_number(row, "high", i)
        low = _finite_number(row, "low", i)
        c = _finite_number(row, "close", i)

        if low > min(o, c) or h < max(o, c) or low > h:
            raise ValueError(f"Row {i}: invalid OHLC relationship")

        stamp = row.get("timestamp_utc")
        if stamp is not None:
            try:
                current = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError(f"Row {i}: invalid timestamp_utc") from exc
            if previous is not None and current <= previous:
                raise ValueError("Rows must be strictly chronological")
            previous = current

    return rows


def _is_swing_high(highs: list[float], pivot: int, left: int, right: int) -> bool:
    value = highs[pivot]
    window = highs[pivot - left : pivot + right + 1]
    # Strictly greater than at least one neighbour and never lower than any.
    # Ties are resolved consistently in favour of the earliest equal high.
    return (
        value == max(window)
        and all(value > highs[k] for k in range(pivot - left, pivot))
        and all(value >= highs[k] for k in range(pivot + 1, pivot + right + 1))
    )


def _is_swing_low(lows: list[float], pivot: int, left: int, right: int) -> bool:
    value = lows[pivot]
    window = lows[pivot - left : pivot + right + 1]
    return (
        value == min(window)
        and all(value < lows[k] for k in range(pivot - left, pivot))
        and all(value <= lows[k] for k in range(pivot + 1, pivot + right + 1))
    )


def analyze_market_structure(
    source_rows: Iterable[Mapping[str, Any]],
    *,
    left_bars: int = 3,
    right_bars: int = 3,
) -> list[dict[str, Any]]:
    """Add confirmed swing points and BOS/CHOCH events to candle rows.

    Added fields:
      swing_high, swing_low:
          Pivot price first becomes visible on its confirmation candle.
      swing_high_pivot_index, swing_low_pivot_index:
          Original pivot candle index, for audit/debugging.
      last_swing_high, last_swing_low:
          Most recently confirmed levels known at that candle.
      market_trend:
          "bullish", "bearish", or "unknown".
      structure_event:
          "BOS_BULL", "BOS_BEAR", "CHOCH_BULL", "CHOCH_BEAR", or None.
      broken_level:
          Level broken by the event, otherwise None.

    A break is confirmed by candle CLOSE beyond a confirmed swing level.
    Each swing level can trigger at most one event. The function does not
    create entries, stops, targets, or infer unconfirmed pivots.
    """
    if not isinstance(left_bars, int) or not isinstance(right_bars, int):
        raise TypeError("left_bars and right_bars must be integers")
    if left_bars < 1 or right_bars < 1:
        raise ValueError("left_bars and right_bars must be at least 1")

    rows = _prepare_rows(source_rows)
    if not rows:
        return []

    highs = [float(row["high"]) for row in rows]
    lows = [float(row["low"]) for row in rows]
    closes = [float(row["close"]) for row in rows]

    last_high: float | None = None
    last_low: float | None = None
    last_high_pivot: int | None = None
    last_low_pivot: int | None = None
    broken_high_pivot: int | None = None
    broken_low_pivot: int | None = None
    trend = "unknown"

    for i, row in enumerate(rows):
        row["swing_high"] = None
        row["swing_low"] = None
        row["swing_high_pivot_index"] = None
        row["swing_low_pivot_index"] = None
        row["structure_event"] = None
        row["broken_level"] = None

        pivot = i - right_bars
        if pivot >= left_bars:
            if _is_swing_high(highs, pivot, left_bars, right_bars):
                last_high = highs[pivot]
                last_high_pivot = pivot
                row["swing_high"] = last_high
                row["swing_high_pivot_index"] = pivot

            if _is_swing_low(lows, pivot, left_bars, right_bars):
                last_low = lows[pivot]
                last_low_pivot = pivot
                row["swing_low"] = last_low
                row["swing_low_pivot_index"] = pivot

        row["last_swing_high"] = last_high
        row["last_swing_low"] = last_low

        # A close-through is required. Wicks alone do not trigger a break.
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

        # A single candle can theoretically close beyond both levels in a
        # very large range. Mark it ambiguous rather than inventing direction.
        if broke_high and broke_low:
            row["structure_event"] = "BREAK_AMBIGUOUS"
            row["broken_level"] = None
            broken_high_pivot = last_high_pivot
            broken_low_pivot = last_low_pivot
        elif broke_high:
            row["structure_event"] = (
                "BOS_BULL" if trend in ("bullish", "unknown") else "CHOCH_BULL"
            )
            row["broken_level"] = last_high
            broken_high_pivot = last_high_pivot
            trend = "bullish"
        elif broke_low:
            row["structure_event"] = (
                "BOS_BEAR" if trend in ("bearish", "unknown") else "CHOCH_BEAR"
            )
            row["broken_level"] = last_low
            broken_low_pivot = last_low_pivot
            trend = "bearish"

        row["market_trend"] = trend

    return rows


if __name__ == "__main__":
    # Deterministic smoke test: a confirmed swing high is broken by a later close.
    sample = []
    highs = [10, 11, 12, 15, 13, 12, 11, 14, 16, 17, 18, 19]
    lows =  [8,  9, 10, 11, 10,  9,  8, 10, 11, 12, 13, 14]
    closes = [9, 10, 11, 13, 12, 10, 9, 12, 15, 16, 17, 18]
    for i, (h, low, close) in enumerate(zip(highs, lows, closes)):
        sample.append({
            "timestamp_utc": f"2026-01-01T00:{i:02d}:00+00:00",
            "open": close - 0.2,
            "high": h,
            "low": low,
            "close": close,
        })

    result = analyze_market_structure(sample, left_bars=2, right_bars=2)
    assert result[5]["swing_high"] == 15
    assert result[9]["structure_event"] == "BOS_BULL"
    assert result[9]["market_trend"] == "bullish"
    assert result[0]["swing_high"] is None
    print("market_structure.py smoke test: PASSED")
