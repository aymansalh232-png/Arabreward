"""Entry rules for M15 v2 EURUSD $300 Sniper v8.7.

The signal conditions below reproduce the supplied Pine Script:
  BUY: low <= lower Bollinger, close > EMA200, RSI < 45
  SELL: high >= upper Bollinger, close < EMA200, RSI > 55

The session is evaluated using the candle OPEN time in Asia/Kolkata.
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Optional

IST = ZoneInfo("Asia/Kolkata")
PIP_SIZE = 0.0001
SESSION_START_MINUTE = 11 * 60 + 30
SESSION_END_MINUTE = 22 * 60


def _as_datetime(value) -> datetime:
    if isinstance(value, datetime):
        dt = value
    else:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        from datetime import timezone
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def is_in_trading_session(timestamp_utc) -> bool:
    local = _as_datetime(timestamp_utc).astimezone(IST)
    minute_of_day = local.hour * 60 + local.minute
    # Pine session "1130-2200": start inclusive, end exclusive.
    return SESSION_START_MINUTE <= minute_of_day < SESSION_END_MINUTE


def check_entry(*, m15_row: dict, counters: Optional[dict] = None) -> Optional[dict]:
    """Evaluate one fully closed M15 candle; no M1/M5/H1 substitute."""
    def bump(key):
        if counters is not None:
            counters[key] = counters.get(key, 0) + 1

    if not is_in_trading_session(m15_row["timestamp_utc"]):
        bump("OUT_OF_SESSION")
        return None

    close = m15_row.get("close")
    low = m15_row.get("low")
    high = m15_row.get("high")
    ema = m15_row.get("ema_200")
    rsi = m15_row.get("rsi_14")
    bb_upper = m15_row.get("bb_upper")
    bb_lower = m15_row.get("bb_lower")

    if any(value is None for value in (close, low, high, ema, rsi, bb_upper, bb_lower)):
        bump("INDICATOR_WARMUP")
        return None

    # Exact Pine conditions; intentionally no extra filters.
    if low <= bb_lower and close > ema and rsi < 45.0:
        bump("BUY_SIGNAL")
        return {
            "signal": "BUY",
            "reason": "M15 low <= BB lower; close > EMA200; RSI < 45",
        }

    if high >= bb_upper and close < ema and rsi > 55.0:
        bump("SELL_SIGNAL")
        return {
            "signal": "SELL",
            "reason": "M15 high >= BB upper; close < EMA200; RSI > 55",
        }

    bump("NO_ENTRY_CONDITION")
    return None
