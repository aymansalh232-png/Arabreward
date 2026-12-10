"""Backtest Engine for GBPUSD Asian Range Breakout Strategy."""
from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from strategy import load_candles_csv
from entry_engine_gbpusd import check_breakout

PIP_SIZE = 0.0001
FIXED_LOT_SIZE = 0.05
DEFAULT_SPREAD_PIPS = 1.5
DEFAULT_SLIPPAGE_PIPS = 0.2


class Position:
    def __init__(self, side, entry_price, sl, tp, entry_time, lot_size):
        self.side = side
        self.entry_price = entry_price
        self.sl = sl
        self.tp = tp
        self.entry_time = entry_time
        self.lot_size = lot_size
        self.exit_price = None
        self.exit_reason = None
        self.pnl = 0.0


def calculate_pnl(side, entry_price, exit_price, lot_size):
    multiplier = 100000 * lot_size
    if side == "BUY":
        return (exit_price - entry_price) * multiplier
    else:
        return (entry_price - exit_price) * multiplier


def compute_asian_ranges(m1_rows):
    """حساب نطاق آسيا (00:00 - 06:59 UTC) لكل يوم."""
    ranges = {}
    current_date = None
    day_high = -1.0
    day_low = float('inf')
    
    for row in m1_rows:
        dt = datetime.fromisoformat(row['timestamp_utc'].replace('Z', '+00:00'))
        date_str = dt.strftime('%Y-%m-%d')
        hour = dt.hour
        
        if 0 <= hour <= 6:
            if date_str != current_date:
                if current_date and day_high > day_low:
                    ranges[current_date] = (day_high, day_low)
                current_date = date_str
                day_high = row['high']
                day_low = row['low']
            else:
                day_high = max(day_high, row['high'])
                day_low = min(day_low, row['low'])
    
    if current_date and day_high > day_low:
        ranges[current_date] = (day_high, day_low)
    
    return ranges
