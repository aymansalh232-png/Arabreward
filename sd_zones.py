"""Utilities for the M15 v2 EURUSD Sniper strategy.

Loads cTrader OHLC CSV/CSV.GZ files and calculates Pine-compatible indicators.
All timestamps are candle OPEN times in UTC.
"""
from __future__ import annotations

import csv
import gzip
from datetime import datetime, timezone
from math import sqrt
from pathlib import Path
from typing import Iterable

PIP_SIZE = 0.0001
TIMEFRAME_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "H1": 3600, "H4": 14400}


def to_epoch(value) -> int:
    """Convert ISO-8601 timestamp (or epoch) to UTC seconds."""
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, datetime):
        dt = value
    else:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.astimezone(timezone.utc).timestamp())


def load_candles_csv(path, timeframe=None):
    """Load OHLC candles; normalize order and discard duplicate timestamps."""
    fp = Path(path)
    if not fp.is_file():
        raise FileNotFoundError(f"File not found: {fp}")

    opener = gzip.open if fp.suffix == ".gz" else open
    rows = []
    with opener(fp, "rt", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        required = {"timestamp_utc", "open", "high", "low", "close"}
        missing = required.difference(reader.fieldnames or [])
        if missing:
            raise ValueError(f"{fp}: missing CSV columns: {sorted(missing)}")

        for line_no, rec in enumerate(reader, start=2):
            try:
                row = {
                    "timestamp_utc": rec["timestamp_utc"].strip(),
                    "open": float(rec["open"]),
                    "high": float(rec["high"]),
                    "low": float(rec["low"]),
                    "close": float(rec["close"]),
                }
                row["_epoch"] = to_epoch(row["timestamp_utc"])
            except (TypeError, ValueError, KeyError) as exc:
                raise ValueError(f"{fp}: invalid row at line {line_no}: {exc}") from exc

            if not all(row[k] > 0 for k in ("open", "high", "low", "close")):
                raise ValueError(f"{fp}: non-positive OHLC at line {line_no}")
            if row["high"] < max(row["open"], row["close"], row["low"]):
                raise ValueError(f"{fp}: invalid high at line {line_no}")
            if row["low"] > min(row["open"], row["close"], row["high"]):
                raise ValueError(f"{fp}: invalid low at line {line_no}")
            rows.append(row)

    rows.sort(key=lambda x: x["_epoch"])
    unique = []
    seen = set()
    for row in rows:
        if row["_epoch"] in seen:
            continue
        seen.add(row["_epoch"])
        unique.append(row)

    if timeframe and timeframe not in TIMEFRAME_SECONDS:
        raise ValueError(f"Unsupported timeframe: {timeframe}")

    for row in unique:
        row.pop("_epoch", None)
    if not unique:
        raise ValueError(f"No candles found in {fp}")
    return unique


def compute_ema(closes, period):
    """TradingView-style recursive EMA, seeded with the first source value."""
    n = len(closes)
    ema = [None] * n
    if n == 0:
        return ema
    alpha = 2.0 / (period + 1.0)
    prev = float(closes[0])
    ema[0] = prev
    for i in range(1, n):
        prev = alpha * float(closes[i]) + (1.0 - alpha) * prev
        ema[i] = prev
    return ema


def compute_rsi(closes, period=14):
    """Wilder RSI, matching ta.rsi's smoothing method."""
    n = len(closes)
    rsi = [None] * n
    if n <= period:
        return rsi

    gains, losses = [], []
    for i in range(1, period + 1):
        change = float(closes[i]) - float(closes[i - 1])
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))

    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period

    def value(gain, loss):
        if gain == 0 and loss == 0:
            return 50.0
        if loss == 0:
            return 100.0
        if gain == 0:
            return 0.0
        rs = gain / loss
        return 100.0 - 100.0 / (1.0 + rs)

    rsi[period] = value(avg_gain, avg_loss)
    for i in range(period + 1, n):
        change = float(closes[i]) - float(closes[i - 1])
        gain = max(change, 0.0)
        loss = max(-change, 0.0)
        avg_gain = ((period - 1) * avg_gain + gain) / period
        avg_loss = ((period - 1) * avg_loss + loss) / period
        rsi[i] = value(avg_gain, avg_loss)
    return rsi


def compute_bollinger(closes, period=20, num_std=2.0):
    """SMA +/- population standard deviation, as ta.stdev's default."""
    n = len(closes)
    upper = [None] * n
    middle = [None] * n
    lower = [None] * n
    if n < period:
        return upper, middle, lower

    for i in range(period - 1, n):
        window = [float(x) for x in closes[i - period + 1:i + 1]]
        mean = sum(window) / period
        variance = sum((x - mean) ** 2 for x in window) / period
        deviation = sqrt(max(variance, 0.0))
        middle[i] = mean
        upper[i] = mean + num_std * deviation
        lower[i] = mean - num_std * deviation
    return upper, middle, lower


def compute_atr(rows, period=14):
    """Wilder ATR; retained for diagnostics, not used by M15 v2 exits."""
    n = len(rows)
    atr = [None] * n
    if n <= period:
        return atr

    true_ranges = []
    for i in range(1, n):
        true_ranges.append(max(
            rows[i]["high"] - rows[i]["low"],
            abs(rows[i]["high"] - rows[i - 1]["close"]),
            abs(rows[i]["low"] - rows[i - 1]["close"]),
        ))

    atr[period] = sum(true_ranges[:period]) / period
    for i in range(period + 1, n):
        atr[i] = (atr[i - 1] * (period - 1) + true_ranges[i - 1]) / period
    return atr


def prepare_timeframe_with_indicators(rows):
    """Add EMA200, RSI14, BB(20,2), ATR14 without using future candles."""
    if not rows:
        return rows
    closes = [r["close"] for r in rows]
    ema200 = compute_ema(closes, 200)
    rsi14 = compute_rsi(closes, 14)
    bb_upper, bb_middle, bb_lower = compute_bollinger(closes, 20, 2.0)
    atr14 = compute_atr(rows, 14)

    for i, row in enumerate(rows):
        row["ema_200"] = ema200[i]
        row["rsi_14"] = rsi14[i]
        row["bb_upper"] = bb_upper[i]
        row["bb_middle"] = bb_middle[i]
        row["bb_lower"] = bb_lower[i]
        row["atr_14"] = atr14[i]
    return rows
