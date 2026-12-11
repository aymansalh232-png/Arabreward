"""entry_engine_sd.py - Mean Reversion Scalping (3 indicators only).

BUY conditions (all must be true):
  - H1 close above EMA 200 (trend filter)
  - M5 RSI(14) < RSI_BUY_THRESHOLD
  - M5 price touched lower Bollinger Band
  - M5 candle closes bullish (confirmation)
  - Within active session hour range

SELL conditions: mirror.
"""
from __future__ import annotations
from typing import Optional

PIP_SIZE = 0.0001

# Tunable parameters (start here, we test and adjust)
RSI_BUY_THRESHOLD = 35.0
RSI_SELL_THRESHOLD = 65.0
SESSION_START_HOUR = 10      # UTC
SESSION_END_HOUR = 16        # UTC
SL_ATR_MULT = 1.5
TP_ATR_MULT = 2.5
MIN_RR = 1.4


def is_session_active(hour: int) -> bool:
    return SESSION_START_HOUR <= hour <= SESSION_END_HOUR


def check_entry(
    *, m5_row: dict, prev_m5_row: dict,
    h1_ema200: Optional[float],
    current_hour: int,
) -> Optional[dict]:
    if h1_ema200 is None:
        return None
    if not is_session_active(current_hour):
        return None

    rsi = m5_row.get("rsi_14")
    atr = m5_row.get("atr_14")
    bb_u = m5_row.get("bb_upper")
    bb_l = m5_row.get("bb_lower")
    if rsi is None or atr is None or atr <= 0 or bb_u is None or bb_l is None:
        return None

    o = m5_row["open"]
    c = m5_row["close"]
    h = m5_row["high"]
    l = m5_row["low"]

    h1_bull = c > h1_ema200
    h1_bear = c < h1_ema200

    # BUY
    if h1_bull and rsi < RSI_BUY_THRESHOLD and l <= bb_l and c > o:
        sl = l - SL_ATR_MULT * atr
        risk = c - sl
        if risk <= 0:
            return None
        tp = c + TP_ATR_MULT * atr
        rr = (tp - c) / risk
        if rr < MIN_RR:
            return None
        return {
            "signal": "BUY", "entry": c, "sl": sl, "tp": tp,
            "risk": risk, "rr": rr, "atr": atr,
            "reason": f"BUY: H1>EMA200, RSI={rsi:.1f}, BB touched, bullish",
        }

    # SELL
    if h1_bear and rsi > RSI_SELL_THRESHOLD and h >= bb_u and c < o:
        sl = h + SL_ATR_MULT * atr
        risk = sl - c
        if risk <= 0:
            return None
        tp = c - TP_ATR_MULT * atr
        rr = (c - tp) / risk
        if rr < MIN_RR:
            return None
        return {
            "signal": "SELL", "entry": c, "sl": sl, "tp": tp,
            "risk": risk, "rr": rr, "atr": atr,
            "reason": f"SELL: H1<EMA200, RSI={rsi:.1f}, BB touched, bearish",
        }

    return None
