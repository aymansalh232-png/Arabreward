"""entry_engine_sd.py - Mean Reversion v4 (FIXED H1 trend bug)."""
from __future__ import annotations
from typing import Optional

PIP_SIZE = 0.0001
RSI_BUY_THRESHOLD = 40.0
RSI_SELL_THRESHOLD = 60.0
SESSION_START_HOUR = 8
SESSION_END_HOUR = 17
SL_ATR_MULT = 1.0
TP_ATR_MULT = 2.0
MIN_RR = 1.4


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
        bump("M5_INDICATORS_NONE")
        return None

    o, c, h, l = m5_row["open"], m5_row["close"], m5_row["high"], m5_row["low"]

    # ✅ الإصلاح الرئيسي: نستخدم إغلاق H1 نفسه مقارنة بـ H1 EMA
    h1_bull = h1_row["close"] > h1_ema
    h1_bear = h1_row["close"] < h1_ema

    if h1_bull:
        if rsi >= RSI_BUY_THRESHOLD:
            bump("BUY_RSI_NOT_LOW")
            return None
        if l > bb_l:
            bump("BUY_NO_BB_TOUCH")
            return None
        if c <= o:
            bump("BUY_NOT_BULLISH_CANDLE")
            return None
        sl = l - SL_ATR_MULT * atr
        risk = c - sl
        if risk <= 0:
            bump("BUY_BAD_RISK")
            return None
        tp = c + TP_ATR_MULT * atr
        rr = (tp - c) / risk
        if rr < MIN_RR:
            bump("BUY_RR_TOO_LOW")
            return None
        bump("BUY_SIGNAL")
        return {
            "signal": "BUY", "entry": c, "sl": sl, "tp": tp,
            "risk": risk, "rr": rr,
            "reason": f"H1 bull, RSI={rsi:.1f}, BB touched",
        }

    if h1_bear:
        if rsi <= RSI_SELL_THRESHOLD:
            bump("SELL_RSI_NOT_HIGH")
            return None
        if h >= bb_u:
            bump("SELL_NO_BB_TOUCH")
            return None
        if c >= o:
            bump("SELL_NOT_BEARISH_CANDLE")
            return None
        sl = h + SL_ATR_MULT * atr
        risk = sl - c
        if risk <= 0:
            bump("SELL_BAD_RISK")
            return None
        tp = c - TP_ATR_MULT * atr
        rr = (c - tp) / risk
        if rr < MIN_RR:
            bump("SELL_RR_TOO_LOW")
            return None
        bump("SELL_SIGNAL")
        return {
            "signal": "SELL", "entry": c, "sl": sl, "tp": tp,
            "risk": risk, "rr": rr,
            "reason": f"H1 bear, RSI={rsi:.1f}, BB touched",
        }

    bump("H1_NEUTRAL")
    return None
