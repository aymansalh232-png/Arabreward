"""Technical indicators for AYMAN EURUSD.

Input rows use the historical-data schema:
timestamp_utc, open, high, low, close, tick_volume, symbol, symbol_id, timeframe

All indicators are calculated using the current and earlier candles only.
The caller must pass CLOSED candles in chronological order.
No pandas/numpy dependency is required.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from math import isfinite
from typing import Any


REQUIRED_PRICE_FIELDS = ("open", "high", "low", "close")


def _number(value: Any, field: str, index: int) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Row {index}: {field} is not numeric: {value!r}") from exc
    if not isfinite(result):
        raise ValueError(f"Row {index}: {field} is not finite: {value!r}")
    return result


def _validate_rows(rows: list[dict[str, Any]]) -> None:
    previous_timestamp: datetime | None = None

    for i, row in enumerate(rows):
        missing = [field for field in REQUIRED_PRICE_FIELDS if field not in row]
        if missing:
            raise ValueError(f"Row {i}: missing required fields: {', '.join(missing)}")

        o = _number(row["open"], "open", i)
        h = _number(row["high"], "high", i)
        low = _number(row["low"], "low", i)
        c = _number(row["close"], "close", i)

        if low > min(o, c) or h < max(o, c) or low > h:
            raise ValueError(f"Row {i}: invalid OHLC relationship")

        stamp = row.get("timestamp_utc")
        if stamp is not None:
            try:
                parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError(f"Row {i}: invalid timestamp_utc: {stamp!r}") from exc
            if previous_timestamp is not None and parsed <= previous_timestamp:
                raise ValueError(
                    f"Rows must be strictly chronological; problem at row {i}"
                )
            previous_timestamp = parsed


def _ema(values: list[float], period: int) -> list[float | None]:
    """EMA seeded with the first complete SMA; no look-ahead."""
    output: list[float | None] = [None] * len(values)
    if period <= 0:
        raise ValueError("EMA period must be positive")
    if len(values) < period:
        return output

    seed = sum(values[:period]) / period
    output[period - 1] = seed
    alpha = 2.0 / (period + 1.0)
    previous = seed

    for i in range(period, len(values)):
        previous = alpha * values[i] + (1.0 - alpha) * previous
        output[i] = previous
    return output


def _rsi_wilder(closes: list[float], period: int) -> list[float | None]:
    """Wilder RSI. Flat markets return 50; no gain-only returns 100."""
    output: list[float | None] = [None] * len(closes)
    if period <= 0:
        raise ValueError("RSI period must be positive")
    if len(closes) <= period:
        return output

    gains: list[float] = []
    losses: list[float] = []
    for i in range(1, period + 1):
        change = closes[i] - closes[i - 1]
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))

    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period

    def value(gain: float, loss: float) -> float:
        if gain == 0.0 and loss == 0.0:
            return 50.0
        if loss == 0.0:
            return 100.0
        if gain == 0.0:
            return 0.0
        rs = gain / loss
        return 100.0 - (100.0 / (1.0 + rs))

    output[period] = value(avg_gain, avg_loss)

    for i in range(period + 1, len(closes)):
        change = closes[i] - closes[i - 1]
        gain = max(change, 0.0)
        loss = max(-change, 0.0)
        avg_gain = ((period - 1) * avg_gain + gain) / period
        avg_loss = ((period - 1) * avg_loss + loss) / period
        output[i] = value(avg_gain, avg_loss)

    return output


def _atr_wilder(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    period: int,
) -> list[float | None]:
    """Wilder ATR, seeded by the SMA of the first `period` true ranges."""
    output: list[float | None] = [None] * len(closes)
    if period <= 0:
        raise ValueError("ATR period must be positive")
    if len(closes) <= period:
        return output

    true_ranges: list[float] = []
    for i in range(1, len(closes)):
        true_ranges.append(
            max(
                highs[i] - lows[i],
                abs(highs[i] - closes[i - 1]),
                abs(lows[i] - closes[i - 1]),
            )
        )

    atr = sum(true_ranges[:period]) / period
    output[period] = atr

    for i in range(period + 1, len(closes)):
        tr = true_ranges[i - 1]
        atr = ((period - 1) * atr + tr) / period
        output[i] = atr

    return output


def calculate_indicators(
    source_rows: Iterable[Mapping[str, Any]],
    *,
    ema_fast_period: int = 50,
    ema_slow_period: int = 200,
    rsi_period: int = 14,
    atr_period: int = 14,
) -> list[dict[str, Any]]:
    """Return copied rows with EMA, RSI and ATR columns added.

    Added fields:
      ema_50, ema_200, rsi_14, atr_14

    Values are None during each indicator's warm-up period.
    The input is not modified.
    """
    rows = [dict(row) for row in source_rows]
    if not rows:
        return []

    _validate_rows(rows)

    opens = [_number(row["open"], "open", i) for i, row in enumerate(rows)]
    highs = [_number(row["high"], "high", i) for i, row in enumerate(rows)]
    lows = [_number(row["low"], "low", i) for i, row in enumerate(rows)]
    closes = [_number(row["close"], "close", i) for i, row in enumerate(rows)]

    fast = _ema(closes, ema_fast_period)
    slow = _ema(closes, ema_slow_period)
    rsi = _rsi_wilder(closes, rsi_period)
    atr = _atr_wilder(highs, lows, closes, atr_period)

    for i, row in enumerate(rows):
        row[f"ema_{ema_fast_period}"] = fast[i]
        row[f"ema_{ema_slow_period}"] = slow[i]
        row[f"rsi_{rsi_period}"] = rsi[i]
        row[f"atr_{atr_period}"] = atr[i]

    return rows


if __name__ == "__main__":
    # Small deterministic smoke test; real market data is tested separately.
    sample = []
    price = 1.05000
    for i in range(250):
        close = price + (i * 0.00001)
        sample.append({
            "timestamp_utc": f"2026-01-01T00:{i % 60:02d}:00+00:00"
            if i < 60 else f"2026-01-{1 + i // 1440:02d}T{(i // 60) % 24:02d}:{i % 60:02d}:00+00:00",
            "open": price,
            "high": max(price, close) + 0.00005,
            "low": min(price, close) - 0.00005,
            "close": close,
            "tick_volume": 10,
            "symbol": "EURUSD",
            "symbol_id": 1,
            "timeframe": "M1",
        })
        price = close

    result = calculate_indicators(sample)
    assert result[-1]["ema_50"] is not None
    assert result[-1]["ema_200"] is not None
    assert result[-1]["rsi_14"] is not None
    assert result[-1]["atr_14"] is not None
    assert result[0]["ema_50"] is None
    print("indicators.py smoke test: PASSED")
