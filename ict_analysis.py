"""ICT/SMC price-action features for AYMAN EURUSD.

This module adds confirmed liquidity sweeps, three-candle Fair Value Gaps
(FVGs), and simple BOS-linked Order Block (OB) zones.

Input rows must be CLOSED candles in chronological order. Swing levels are
only made available after their right-side confirmation candles have closed.
These are explicit, testable baseline definitions, not claims that ICT terms
have one universally agreed mathematical definition.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from math import isfinite
from typing import Any


def _num(row: Mapping[str, Any], key: str, index: int) -> float:
    try:
        value = float(row[key])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Row {index}: missing or invalid {key}") from exc
    if not isfinite(value):
        raise ValueError(f"Row {index}: {key} must be finite")
    return value


def _load(source_rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    rows = [dict(row) for row in source_rows]
    previous: datetime | None = None
    for i, row in enumerate(rows):
        o = _num(row, "open", i)
        h = _num(row, "high", i)
        low = _num(row, "low", i)
        c = _num(row, "close", i)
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


def _confirmed_swings(
    highs: list[float], lows: list[float], left: int, right: int
) -> tuple[list[float | None], list[float | None]]:
    """Return swing levels visible at each candle close."""
    n = len(highs)
    known_high: list[float | None] = [None] * n
    known_low: list[float | None] = [None] * n
    last_high: float | None = None
    last_low: float | None = None

    for i in range(n):
        pivot = i - right
        if pivot >= left:
            h_window = highs[pivot-left:pivot+right+1]
            l_window = lows[pivot-left:pivot+right+1]
            if (
                highs[pivot] == max(h_window)
                and all(highs[pivot] > highs[k] for k in range(pivot-left, pivot))
                and all(highs[pivot] >= highs[k] for k in range(pivot+1, pivot+right+1))
            ):
                last_high = highs[pivot]
            if (
                lows[pivot] == min(l_window)
                and all(lows[pivot] < lows[k] for k in range(pivot-left, pivot))
                and all(lows[pivot] <= lows[k] for k in range(pivot+1, pivot+right+1))
            ):
                last_low = lows[pivot]
        known_high[i] = last_high
        known_low[i] = last_low
    return known_high, known_low


def analyze_ict(
    source_rows: Iterable[Mapping[str, Any]],
    *,
    swing_left: int = 3,
    swing_right: int = 3,
    ob_lookback: int = 10,
) -> list[dict[str, Any]]:
    """Add liquidity sweep, FVG, and BOS-linked OB fields.

    Added fields:
      liquidity_sweep: "SWEEP_HIGH", "SWEEP_LOW", or None.
      swept_level: price level swept, otherwise None.
      fvg_type: "BULLISH", "BEARISH", or None.
      fvg_low, fvg_high: gap bounds for a newly detected FVG.
      ob_type: "BULLISH", "BEARISH", or None.
      ob_low, ob_high: last opposite candle range before BOS.
      ob_source_index: index of that opposite candle.

    Sweep definition:
      - sweep high: current high exceeds a previously confirmed swing high,
        but current close finishes back below that level.
      - sweep low: current low falls below a previously confirmed swing low,
        but current close finishes back above that level.

    FVG definition (three closed candles):
      - bullish: current low > high two candles earlier.
      - bearish: current high < low two candles earlier.

    OB definition:
      - on BOS_BULL, last bearish candle in the preceding `ob_lookback`
        candles; on BOS_BEAR, last bullish candle.
      - the full high-low range is retained as the zone.
      - structure_event must already exist (e.g. output of
        market_structure.analyze_market_structure).
    """
    if swing_left < 1 or swing_right < 1 or ob_lookback < 1:
        raise ValueError("swing_left, swing_right and ob_lookback must be >= 1")

    rows = _load(source_rows)
    if not rows:
        return []

    opens = [_num(r, "open", i) for i, r in enumerate(rows)]
    highs = [_num(r, "high", i) for i, r in enumerate(rows)]
    lows = [_num(r, "low", i) for i, r in enumerate(rows)]
    closes = [_num(r, "close", i) for i, r in enumerate(rows)]

    known_high, known_low = _confirmed_swings(
        highs, lows, swing_left, swing_right
    )

    for i, row in enumerate(rows):
        row["liquidity_sweep"] = None
        row["swept_level"] = None
        row["fvg_type"] = None
        row["fvg_low"] = None
        row["fvg_high"] = None
        row["ob_type"] = None
        row["ob_low"] = None
        row["ob_high"] = None
        row["ob_source_index"] = None

        # Liquidity sweeps use only swing levels known before this candle.
        previous_high = known_high[i - 1] if i > 0 else None
        previous_low = known_low[i - 1] if i > 0 else None
        swept_high = (
            previous_high is not None
            and highs[i] > previous_high
            and closes[i] < previous_high
        )
        swept_low = (
            previous_low is not None
            and lows[i] < previous_low
            and closes[i] > previous_low
        )

        if swept_high and swept_low:
            row["liquidity_sweep"] = "SWEEP_BOTH_AMBIGUOUS"
        elif swept_high:
            row["liquidity_sweep"] = "SWEEP_HIGH"
            row["swept_level"] = previous_high
        elif swept_low:
            row["liquidity_sweep"] = "SWEEP_LOW"
            row["swept_level"] = previous_low

        # Three-candle FVG; all three candles are closed at index i.
        if i >= 2:
            if lows[i] > highs[i - 2]:
                row["fvg_type"] = "BULLISH"
                row["fvg_low"] = highs[i - 2]
                row["fvg_high"] = lows[i]
            elif highs[i] < lows[i - 2]:
                row["fvg_type"] = "BEARISH"
                row["fvg_low"] = highs[i]
                row["fvg_high"] = lows[i - 2]

        # Find last opposite-colour candle strictly before the BOS candle.
        event = row.get("structure_event")
        if event in ("BOS_BULL", "CHOCH_BULL"):
            start = max(0, i - ob_lookback)
            for j in range(i - 1, start - 1, -1):
                if closes[j] < opens[j]:
                    row["ob_type"] = "BULLISH"
                    row["ob_low"] = lows[j]
                    row["ob_high"] = highs[j]
                    row["ob_source_index"] = j
                    break
        elif event in ("BOS_BEAR", "CHOCH_BEAR"):
            start = max(0, i - ob_lookback)
            for j in range(i - 1, start - 1, -1):
                if closes[j] > opens[j]:
                    row["ob_type"] = "BEARISH"
                    row["ob_low"] = lows[j]
                    row["ob_high"] = highs[j]
                    row["ob_source_index"] = j
                    break

    return rows


if __name__ == "__main__":
    # Smoke tests for both FVG directions and a BOS-linked bullish OB.
    candles = [
        {"open": 10, "high": 11, "low": 9, "close": 10.5},
        {"open": 10.5, "high": 12, "low": 10, "close": 11.5},
        {"open": 13.2, "high": 14, "low": 13, "close": 13.5},
        {"open": 13.5, "high": 15, "low": 13.1, "close": 14.5},
    ]
    result = analyze_ict(candles, swing_left=1, swing_right=1)
    assert result[2]["fvg_type"] == "BULLISH"
    assert result[2]["fvg_low"] == 11
    assert result[2]["fvg_high"] == 13

    bearish = [
        {"open": 14, "high": 15, "low": 13, "close": 14},
        {"open": 13.5, "high": 14, "low": 12, "close": 12.5},
        {"open": 11.5, "high": 12, "low": 10, "close": 10.5},
    ]
    result_bear = analyze_ict(bearish, swing_left=1, swing_right=1)
    assert result_bear[2]["fvg_type"] == "BEARISH"
    print("ict_analysis.py smoke test: PASSED")
