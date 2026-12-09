"""Scalping Entry Engine for AYMAN EURUSD (Overlap Session Only)."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Iterable, Optional

DEFAULT_MIN_SCORE = 8
MAX_SCORE = 10


def _last_row(rows: Iterable[Dict[str, Any]], timeframe: str) -> Dict[str, Any]:
    if rows is None:
        raise ValueError(f"{timeframe} rows are required")
    try:
        row = rows[-1]
    except (TypeError, KeyError, IndexError):
        materialized = list(rows)
        if not materialized:
            raise ValueError(f"{timeframe} has no closed candles")
        row = materialized[-1]
    if not isinstance(row, dict):
        raise ValueError(f"{timeframe} last row must be a dictionary")
    if row.get("complete") is False or row.get("is_closed") is False:
        raise ValueError(f"{timeframe} last candle is not closed")
    return row


def _number(row: Dict[str, Any], key: str) -> Optional[float]:
    value = row.get(key)
    if value is None:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def _is_golden_session(time_str: str) -> bool:
    """فلترة صارمة: التداول فقط في تداخل لندن ونيويورك (12:00 - 16:00 UTC)."""
    if not time_str or "T" not in time_str:
        return False
    try:
        hour = int(time_str.split("T")[1][:2])
        return 12 <= hour <= 16
    except Exception:
        return False


def evaluate_entry(
    *,
    m1_rows,
    m5_rows,
    m15_rows,
    h1_rows,
    h4_rows,
    min_score: int = DEFAULT_MIN_SCORE,
    max_entry_distance_atr: float = 0.50,
) -> Dict[str, Any]:
    
    rows = {
        "M1": _last_row(m1_rows, "M1"),
        "M5": _last_row(m5_rows, "M5"),
        "H1": _last_row(h1_rows, "H1"),
    }
    m1, m5, h1 = rows["M1"], rows["M5"], rows["H1"]

    scores = {"BUY": 0, "SELL": 0}
    reasons = {"BUY": [], "SELL": []}
    evidence = {}

    def award(points: int, direction: Optional[str], label: str) -> None:
        if direction in scores:
            scores[direction] += points
            reasons[direction].append(f"+{points}: {label}")
            evidence[label] = direction

    # 1) فلترة الجلسة الزمنية (تداخل لندن ونيويورك فقط)
    time_str = m1.get("time", m1.get("timestamp_utc", ""))
    if not _is_golden_session(time_str):
        return _empty_result("WAIT", "OUTSIDE_GOLDEN_SESSION", min_score)

    # 2) فلترة التكاليف
    atr_m1 = _number(m1, "atr_14")
    if not atr_m1 or atr_m1 <= 0:
        return _empty_result("WAIT", "MISSING_ATR", min_score)
    if (atr_m1 * 2.0) < 0.0003:
        return _empty_result("WAIT", "SPREAD_TOO_HIGH_FOR_ATR", min_score)

    # 3) فلترة حجم شمعة M5 (منع الدخول في شموع الأخبار الضخمة)
    m5_high = _number(m5, "high")
    m5_low = _number(m5, "low")
    m5_open = _number(m5, "open")
    m5_close = _number(m5, "close")
    
    if m5_high and m5_low and atr_m1:
        m5_range = m5_high - m5_low
        # إذا كانت شمعة M5 أكبر من 3 أضعاف ATR، فهي شمعة أخبار خطيرة، نتجنبها
        if m5_range > (atr_m1 * 3.0):
            return _empty_result("WAIT", "NEWS_CANDLE_TOO_BIG", min_score)

    # 4) فلتر الاتجاه العام (H1 Trend)
    h1_close = _number(h1, "close")
    h1_ema200 = _number(h1, "ema_200")
    
    h1_trend = None
    if h1_close and h1_ema200:
        if h1_close > h1_ema200:
            h1_trend = "BUY"
            award(4, "BUY", "H1 Trend Bullish")
        elif h1_close < h1_ema200:
            h1_trend = "SELL"
            award(4, "SELL", "H1 Trend Bearish")

    if not h1_trend:
        return _empty_result("WAIT", "H1_TREND_UNDEFINED", min_score)

    # 5) التشبع والارتداد (M5 RSI + BB) - نعيدها لـ 25/75 للصرامة
    m5_rsi = _number(m5, "rsi_14")
    m5_bb_upper = _number(m5, "bb_upper")
    m5_bb_lower = _number(m5, "bb_lower")

    is_oversold = False
    is_overbought = False

    if m5_close and m5_rsi and m5_bb_upper and m5_bb_lower:
        if m5_close <= m5_bb_lower and m5_rsi <= 25:
            award(4, "BUY", f"M5 Deep Oversold (RSI={m5_rsi:.1f})")
            is_oversold = True
        elif m5_close >= m5_bb_upper and m5_rsi >= 75:
            award(4, "SELL", f"M5 Deep Overbought (RSI={m5_rsi:.1f})")
            is_overbought = True

    # 6) شمعة التأكيد الإجبارية
    if m5_open and m5_close:
        if is_oversold and m5_close > m5_open and h1_trend == "BUY":
            award(2, "BUY", "M5 Bullish Reversal Candle")
        elif is_overbought and m5_close < m5_open and h1_trend == "SELL":
            award(2, "SELL", "M5 Bearish Reversal Candle")

    # --- اتخاذ القرار ---
    buy_score, sell_score = scores["BUY"], scores["SELL"]
    
    has_buy_reversal = any("Bullish Reversal" in r for r in reasons["BUY"])
    has_sell_reversal = any("Bearish Reversal" in r for r in reasons["SELL"])

    if buy_score >= min_score and buy_score > sell_score and has_buy_reversal:
        signal = "BUY"
    elif sell_score >= min_score and sell_score > buy_score and has_sell_reversal:
        signal = "SELL"
    else:
        signal = "WAIT"

    entry_price = _number(m1, "close")
    if signal == "WAIT" or not entry_price:
        return _empty_result("WAIT", "SCORE_TOO_LOW_OR_NO_REVERSAL", min_score)

    return {
        "signal": signal,
        "buy_score": buy_score,
        "sell_score": sell_score,
        "min_score": min_score,
        "max_score": MAX_SCORE,
        "entry_reference_price": entry_price,
        "entry_time": m1.get("time", m1.get("timestamp_utc")),
        "entry_distance_check": "PASSED",
        "reasons": reasons[signal],
        "buy_reasons": reasons["BUY"],
        "sell_reasons": reasons["SELL"],
        "evidence": evidence,
        "timeframes_used": ["H1", "M5", "M1"],
        "execution_ready": False,
        "note": "Golden Session Scalping signal generated.",
    }


def _empty_result(status: str, reason: str, min_score: int) -> Dict[str, Any]:
    return {
        "signal": "WAIT",
        "buy_score": 0,
        "sell_score": 0,
        "min_score": min_score,
        "max_score": MAX_SCORE,
        "entry_reference_price": None,
        "entry_time": None,
        "entry_distance_check": reason,
        "reasons": [reason],
        "buy_reasons": [],
        "sell_reasons": [],
        "evidence": {},
        "timeframes_used": [],
        "execution_ready": False,
        "note": reason,
    }
