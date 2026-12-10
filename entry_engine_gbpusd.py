"""Asian Range Breakout Entry Engine for GBPUSD."""
from __future__ import annotations
from typing import Optional

PIP_SIZE = 0.0001


def is_in_trading_window(hour: int) -> bool:
    """التداول مسموح من 07:00 حتى 15:59 UTC."""
    return 7 <= hour <= 15


def is_valid_range(asian_high: float, asian_low: float, min_pips: float = 10.0, max_pips: float = 60.0) -> bool:
    """يجب أن يكون عرض النطاق معقولاً (ليس صغيراً جداً ولا كبيراً جداً)."""
    if asian_high <= asian_low:
        return False
    range_pips = (asian_high - asian_low) / PIP_SIZE
    return min_pips <= range_pips <= max_pips


def check_breakout(
    *,
    current_close: float,
    asian_high: float,
    asian_low: float,
    current_hour: int,
    spread_pips: float,
) -> dict:
    """فحص وجود إشارة اختراق لنطاق آسيا."""
    
    # 1. فلترة الوقت (جلسة لندن فقط)
    if not is_in_trading_window(current_hour):
        return {"signal": "WAIT", "reason": "OUTSIDE_LONDON_SESSION"}
    
    # 2. فلترة حجم النطاق
    if not is_valid_range(asian_high, asian_low):
        return {"signal": "WAIT", "reason": "INVALID_RANGE_SIZE"}
    
    range_size = asian_high - asian_low
    range_pips = range_size / PIP_SIZE
    
    # 3. فلترة التكاليف (السبريد يجب أن يكون أقل من 20% من النطاق)
    if spread_pips > range_pips * 0.20:
        return {"signal": "WAIT", "reason": "SPREAD_TOO_HIGH_FOR_RANGE"}
    
    # 4. إشارة الشراء (اختراق الأعلى)
    if current_close > asian_high:
        return {
            "signal": "BUY",
            "entry_price": asian_high,
            "stop_loss": asian_low,
            "take_profit": asian_high + (range_size * 1.5),
            "range_size": range_size,
            "range_pips": range_pips,
            "reason": f"Breakout above Asian High ({asian_high:.5f})",
        }
    
    # 5. إشارة البيع (اختراق الأدنى)
    if current_close < asian_low:
        return {
            "signal": "SELL",
            "entry_price": asian_low,
            "stop_loss": asian_high,
            "take_profit": asian_low - (range_size * 1.5),
            "range_size": range_size,
            "range_pips": range_pips,
            "reason": f"Breakout below Asian Low ({asian_low:.5f})",
        }
    
    return {"signal": "WAIT", "reason": "NO_BREAKOUT"}
