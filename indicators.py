"""Technical indicators for AYMAN EURUSD."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from math import isfinite, sqrt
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
                raise ValueError(f"Rows must be strictly chronological; problem at row {i}")
            previous_timestamp = parsed


def _ema(values: list[float], period: int) -> list[float | None]:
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
        if gain == 0.0 and loss == 0.0: return 50.0
        if loss == 0.0: return 100.0
        if gain == 0.0: return 0.0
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


def _atr_wilder(highs: list[float], lows: list[float], closes: list[float], period: int) -> list[float | None]:
    output: list[float | None] = [None] * len(closes)
    if period <= 0:
        raise ValueError("ATR period must be positive")
    if len(closes) <= period:
        return output

    true_ranges: list[float] = []
    for i in range(1, len(closes)):
        true_ranges.append(max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1])))

    atr = sum(true_ranges[:period]) / period
    output[period] = atr

    for i in range(period + 1, len(closes)):
        tr = true_ranges[i - 1]
        atr = ((period - 1) * atr + tr) / period
        output[i] = atr
    return output


def _bollinger_bands(closes: list[float], period: int = 20, num_std: float = 2.0) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """حساب البولينجر باند (SMA + 2 Standard Deviations)"""
    upper = [None] * len(closes)
    middle = [None] * len(closes)
    lower = [None] * len(closes)
    
    if len(closes) < period:
        return upper, middle, lower

    for i in range(period - 1, len(closes)):
        window = closes[i - period + 1 : i + 1]
        sma = sum(window) / period
        variance = sum((x - sma) ** 2 for x in window) / period
        std_dev = sqrt(variance)
        
        middle[i] = sma
        upper[i] = sma + (num_std * std_dev)
        lower[i] = sma - (num_std * std_dev)
        
    return upper, middle, lower


def calculate_indicators(
    source_rows: Iterable[Mapping[str, Any]],
    *,
    ema_fast_period: int = 50,
    ema_slow_period: int = 200,
    rsi_period: int = 14,
    atr_period: int = 14,
) -> list[dict[str, Any]]:
    """Return copied rows with EMA, RSI, ATR, and Bollinger Bands columns added."""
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
    bb_upper, bb_middle, bb_lower = _bollinger_bands(closes, 20, 2.0)

    for i, row in enumerate(rows):
        row[f"ema_{ema_fast_period}"] = fast[i]
        row[f"ema_{ema_slow_period}"] = slow[i]
        row[f"rsi_{rsi_period}"] = rsi[i]
        row[f"atr_{atr_period}"] = atr[i]
        row["bb_upper"] = bb_upper[i]
        row["bb_middle"] = bb_middle[i]
        row["bb_lower"] = bb_lower[i]

    return rows
