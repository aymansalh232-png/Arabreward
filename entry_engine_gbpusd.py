"""Asian Range Breakout Entry Engine v2 for GBPUSD (with Trend Filter)."""
from __future__ import annotations
from typing import Optional

PIP_SIZE = 0.0001
CONFIRMATION_PIPS = 5.0   # يجب أن يخترق السعر بـ 5 نقاط على الأقل
SL_PIPS = 10.0            # وقف الخسارة الثابت
TP_PIPS = 15.0            # الهدف الثابت (R:R = 1.5)
MIN_RANGE_PIPS = 15.0     # أدنى حجم للنطاق
MAX_RANGE_PIPS = 40.0     # أقصى حجم للنطاق


def is_in_trading_window(hour: int) -> bool:
    """التداول مسموح فقط في جلسة لندن (07:00 - 15:59 UTC)."""
    return 7 <= hour <= 15


def is_valid_range(asian_high: float, asian_low: float) -> bool:
    """يجب أن يكون عرض نطاق آسيا بين 15 و 40 نقطة."""
    if asian_high <= asian_low:
        return False
    range_pips = (asian_high - asian_low) / PIP_SIZE
    return MIN_RANGE_PIPS <= range_pips <= MAX_RANGE_PIPS


def check_breakout(
    *,
    current_close: float,
    asian_high: float,
    asian_low: float,
    current_hour: int,
    spread_pips: float,
    h1_ema200: Optional[float],
) -> dict:
    """فحص وجود إشارة اختراق مع فلترة الاتجاه وتأكيد الاختراق."""
    
    # 1. فلترة الوقت
    if not is_in_trading_window(current_hour):
        return {"signal": "WAIT", "reason": "OUTSIDE_LONDON_SESSION"}
    
    # 2. فلترة حجم النطاق
    if not is_valid_range(asian_high, asian_low):
        return {"signal": "WAIT", "reason": "INVALID_RANGE_SIZE"}
    
    range_size = asian_high - asian_low
    range_pips = range_size / PIP_SIZE
    
    # 3. فلترة التكاليف (السبريد يجب أن يكون أقل من 25% من النطاق)
    if spread_pips > range_pips * 0.25:
        return {"signal": "WAIT", "reason": "SPREAD_TOO_HIGH_FOR_RANGE"}
    
    # 4. فلترة الاتجاه (نحتاج EMA 200 على H1)
    if h1_ema200 is None:
        return {"signal": "WAIT", "reason": "EMA_WARMUP"}
    
    confirmation = CONFIRMATION_PIPS * PIP_SIZE
    
    # 5. إشارة الشراء: اختراق أعلى نطاق آسيا + تأكيد + السعر فوق EMA 200
    if current_close > (asian_high + confirmation) and current_close > h1_ema200:
        sl = current_close - (SL_PIPS * PIP_SIZE)
        tp = current_close + (TP_PIPS * PIP_SIZE)
        return {
            "signal": "BUY",
            "entry_price": current_close,
            "stop_loss": sl,
            "take_profit": tp,
            "range_pips": range_pips,
            "reason": f"BUY breakout above {asian_high:.5f} (Trend up, R:R=1.5)",
        }
    
    # 6. إشارة البيع: كسر أدنى نطاق آسيا + تأكيد + السعر تحت EMA 200
    if current_close < (asian_low - confirmation) and current_close < h1_ema200:
        sl = current_close + (SL_PIPS * PIP_SIZE)
        tp = current_close - (TP_PIPS * PIP_SIZE)
        return {
            "signal": "SELL",
            "entry_price": current_close,
            "stop_loss": sl,
            "take_profit": tp,
            "range_pips": range_pips,
            "reason": f"SELL breakout below {asian_low:.5f} (Trend down, R:R=1.5)",
        }
    
    return {"signal": "WAIT", "reason": "NO_BREAKOUT"}
