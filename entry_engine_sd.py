"""entry_engine_sd.py - Mean Reversion v5 (Correct R:R)."""
from __future__ import annotations
from typing import Optional

PIP_SIZE = 0.0001
RSI_BUY_THRESHOLD = 40.0
RSI_SELL_THRESHOLD = 60.0
SESSION_START_HOUR = 12
SESSION_END_HOUR = 16
MIN_ATR_PIPS = 2.0    # رفض الصفقات إذا كان ATR أقل من نقطتين


def check_entry(
    *, m5_row: dict, h1_row: dict, current_hour: int,
    counters: Optional[dict] = None,
) -> Optional[dict]:
    def bump(key):
        if counters is not None:
            counters[key] = counters.get(key, 0) + 1

    if h1_row is None:
        bump("NO_H1")
        return None
    h1_ema = h1_row.get("ema_200")
    if h1_ema is None:
        bump("H1_WARMUP")
        return None

    if not (SESSION_START_HOUR <= current_hour <= SESSION_END_HOUR):
        bump("OUT_OF_SESSION")
        return None

    rsi = m5_row.get("rsi_14")
    atr = m5_row.get("atr_14")
    bb_u = m5_row.get("bb_upper")
    bb_l = m5_row.get("bb_lower")
    if rsi is None or atr is None or atr <= 0 or bb_u is None or bb_l is None:
        bump("INDICATORS_NONE")
        return None

    # فلتر ATR الأدنى (تكاليف مقبولة)
    if atr < MIN_ATR_PIPS * PIP_SIZE:
        bump("ATR_TOO_SMALL")
        return None

    o, c, h, l = m5_row["open"], m5_row["close"], m5_row["high"], m5_row["low"]
    body = abs(c - o)
    rng = h - l
    if rng <= 0:
        bump("BAD_CANDLE")
        return None
    body_ratio = body / rng

    h1_bull = h1_row["close"] > h1_ema
    h1_bear = h1_row["close"] < h1_ema

    if h1_bull:
        if rsi >= RSI_BUY_THRESHOLD:
            bump("BUY_RSI")
            return None
        if l > bb_l:
            bump("BUY_NO_BB")
            return None
        if c <= o or body_ratio < 0.40:
            bump("BUY_WEAK_CANDLE")
            return None
        bump("BUY_SIGNAL")
        return {
            "signal": "BUY",
            "atr": atr,
            "reason": f"H1 bull, RSI={rsi:.1f}, BB touched, body={body_ratio:.2f}",
        }

    if h1_bear:
        if rsi <= RSI_SELL_THRESHOLD:
            bump("SELL_RSI")
            return None
        if h >= bb_u:
            bump("SELL_NO_BB")
            return None
        if c >= o or body_ratio < 0.40:
            bump("SELL_WEAK_CANDLE")
            return None
        bump("SELL_SIGNAL")
        return {
            "signal": "SELL",
            "atr": atr,
            "reason": f"H1 bear, RSI={rsi:.1f}, BB touched, body={body_ratio:.2f}",
        }

    bump("H1_NEUTRAL")
    return None
