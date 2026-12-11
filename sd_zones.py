"""sd_zones.py - Indicator utilities for Mean Reversion Scalping.
Replaces the failed Supply & Demand zone detection.
"""
from __future__ import annotations

import csv
import gzip
from datetime import datetime, timezone
from math import sqrt
from pathlib import Path

PIP_SIZE = 0.0001
TIMEFRAME_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "H1": 3600, "H4": 14400}


def _to_epoch(v) -> int:
    if isinstance(v, (int, float)):
        return int(v)
    if isinstance(v, datetime):
        m = v
    else:
        text = str(v).strip().replace("Z", "+00:00")
        m = datetime.fromisoformat(text)
    if m.tzinfo is None:
        m = m.replace(tzinfo=timezone.utc)
    return int(m.astimezone(timezone.utc).timestamp())


def load_candles_csv(path, timeframe=None):
    fp = Path(path)
    if not fp.is_file():
        raise FileNotFoundError(f"File not found: {fp}")
    opener = gzip.open if fp.suffix == ".gz" else open
    rows = []
    with opener(fp, "rt", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for rec in reader:
            rows.append({
                "timestamp_utc": rec["timestamp_utc"].strip(),
                "open": float(rec["open"]),
                "high": float(rec["high"]),
                "low": float(rec["low"]),
                "close": float(rec["close"]),
            })
    return rows


def compute_atr(rows, period=14):
    n = len(rows)
    atr = [None] * n
    if n <= period:
        return atr
    trs = []
    for i in range(1, n):
        tr = max(rows[i]["high"] - rows[i]["low"],
                 abs(rows[i]["high"] - rows[i - 1]["close"]),
                 abs(rows[i]["low"] - rows[i - 1]["close"]))
        trs.append(tr)
    atr[period] = sum(trs[:period]) / period
    for i in range(period + 1, n):
        atr[i] = (atr[i - 1] * (period - 1) + trs[i - 1]) / period
    return atr


def compute_ema(closes, period):
    n = len(closes)
    ema = [None] * n
    if n < period:
        return ema
    seed = sum(closes[:period]) / period
    ema[period - 1] = seed
    alpha = 2.0 / (period + 1.0)
    prev = seed
    for i in range(period, n):
        prev = alpha * closes[i] + (1 - alpha) * prev
        ema[i] = prev
    return ema


def compute_rsi(closes, period=14):
    n = len(closes)
    rsi = [None] * n
    if n <= period:
        return rsi
    gains, losses = [], []
    for i in range(1, period + 1):
        ch = closes[i] - closes[i - 1]
        gains.append(max(ch, 0.0))
        losses.append(max(-ch, 0.0))
    avg_g = sum(gains) / period
    avg_l = sum(losses) / period

    def _v(g, l):
        if g == 0 and l == 0:
            return 50.0
        if l == 0:
            return 100.0
        if g == 0:
            return 0.0
        rs = g / l
        return 100.0 - (100.0 / (1.0 + rs))

    rsi[period] = _v(avg_g, avg_l)
    for i in range(period + 1, n):
        ch = closes[i] - closes[i - 1]
        g = max(ch, 0.0)
        l = max(-ch, 0.0)
        avg_g = ((period - 1) * avg_g + g) / period
        avg_l = ((period - 1) * avg_l + l) / period
        rsi[i] = _v(avg_g, avg_l)
    return rsi


def compute_bollinger(closes, period=20, num_std=2.0):
    n = len(closes)
    upper = [None] * n
    middle = [None] * n
    lower = [None] * n
    if n < period:
        return upper, middle, lower
    for i in range(period - 1, n):
        window = closes[i - period + 1:i + 1]
        sma = sum(window) / period
        var = sum((x - sma) ** 2 for x in window) / period
        sd = sqrt(var)
        middle[i] = sma
        upper[i] = sma + num_std * sd
        lower[i] = sma - num_std * sd
    return upper, middle, lower


def prepare_timeframe_with_indicators(rows):
    """Add EMA200, RSI14, BB(20,2), ATR14 to every row (causal)."""
    closes = [r["close"] for r in rows]
    ema200 = compute_ema(closes, 200)
    rsi14 = compute_rsi(closes, 14)
    bb_u, bb_m, bb_l = compute_bollinger(closes, 20, 2.0)
    atr14 = compute_atr(rows, 14)
    for i, r in enumerate(rows):
        r["ema_200"] = ema200[i]
        r["rsi_14"] = rsi14[i]
        r["bb_upper"] = bb_u[i]
        r["bb_middle"] = bb_m[i]
        r["bb_lower"] = bb_l[i]
        r["atr_14"] = atr14[i]
    return rows
