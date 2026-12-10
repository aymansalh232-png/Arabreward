"""Backtest Engine v2 for GBPUSD Asian Range Breakout."""
from __future__ import annotations

import argparse
import sys
from bisect import bisect_right
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Optional

from strategy import load_candles_csv
from entry_engine_gbpusd import check_breakout, PIP_SIZE

FIXED_LOT_SIZE = 0.02
DEFAULT_SPREAD_PIPS = 1.5
DEFAULT_SLIPPAGE_PIPS = 0.2
EMA_PERIOD = 200
H1_SECONDS = 3600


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


def compute_ema(values, period):
    """حساب EMA (بدون مكتبات خارجية)."""
    ema = [None] * len(values)
    if len(values) < period:
        return ema
    seed = sum(values[:period]) / period
    ema[period - 1] = seed
    alpha = 2.0 / (period + 1.0)
    prev = seed
    for i in range(period, len(values)):
        prev = alpha * values[i] + (1.0 - alpha) * prev
        ema[i] = prev
    return ema


def prepare_h1_ema(h1_rows):
    """إرجاع قائمة (close_epoch, ema_value) لسلسلة H1."""
    closes = [r['close'] for r in h1_rows]
    ema_values = compute_ema(closes, EMA_PERIOD)
    result = []
    for i, row in enumerate(h1_rows):
        dt = datetime.fromisoformat(row['timestamp_utc'].replace('Z', '+00:00'))
        close_epoch = int(dt.timestamp()) + H1_SECONDS
        result.append((close_epoch, ema_values[i]))
    return result


def find_h1_ema_at(close_epochs, ema_values, t_epoch):
    """إيجاد EMA 200 الخاص بآخر شمعة H1 مغلقة عند الزمن t."""
    idx = bisect_right(close_epochs, t_epoch) - 1
    if idx < 0:
        return None
    return ema_values[idx]
    

def run_backtest(data_dir, spread_pips, slippage_pips):
    print(f"Loading GBPUSD data from {data_dir}...")
    data_path = Path(data_dir)
    
    # تحميل M1
    m1_file = None
    for candidate in [data_path / "GBPUSD_M1.csv.gz", data_path / "GBPUSD_M1.csv"]:
        if candidate.exists():
            m1_file = candidate
            break
    if m1_file is None:
        raise FileNotFoundError(f"No GBPUSD M1 data found in {data_dir}")
    m1_rows = load_candles_csv(m1_file, "M1")
    print(f"Loaded {len(m1_rows)} M1 candles.")
    
    # تحميل H1 (لحساب EMA 200)
    h1_file = None
    for candidate in [data_path / "GBPUSD_H1.csv.gz", data_path / "GBPUSD_H1.csv"]:
        if candidate.exists():
            h1_file = candidate
            break
    if h1_file is None:
        raise FileNotFoundError(f"No GBPUSD H1 data found in {data_dir}")
    h1_rows = load_candles_csv(h1_file, "H1")
    print(f"Loaded {len(h1_rows)} H1 candles.")
    
    # حساب نطاقات آسيا
    print("Pre-computing Asian ranges...")
    asian_ranges = compute_asian_ranges(m1_rows)
    print(f"Computed {len(asian_ranges)} Asian ranges.")
    
    # حساب EMA 200 على H1
    print("Computing H1 EMA 200...")
    h1_ema_data = prepare_h1_ema(h1_rows)
    h1_close_epochs = [x[0] for x in h1_ema_data]
    h1_ema_values = [x[1] for x in h1_ema_data]
    
    # متغيرات المحاكاة
    balance = 100.0
    peak_balance = 100.0
    max_drawdown = 0.0
    position = None
    last_traded_date = None
    
    stats = {
        "total": {"n": 0, "w": 0, "pnl": 0.0, "gp": 0.0, "gl": 0.0},
        "side": defaultdict(lambda: {"n": 0, "w": 0, "pnl": 0.0, "gp": 0.0, "gl": 0.0}),
        "month": defaultdict(lambda: {"n": 0, "w": 0, "pnl": 0.0, "gp": 0.0, "gl": 0.0}),
        "exit_reason": defaultdict(int)
    }
    
    spread = spread_pips * PIP_SIZE
    slippage = slippage_pips * PIP_SIZE
    rejected_reasons = defaultdict(int)
    
    print(f"Running simulation... (Spread: {spread_pips} pips, Lot: {FIXED_LOT_SIZE}, SL: 10 pips, TP: 15 pips)")
    
    for row in m1_rows:
        dt = datetime.fromisoformat(row['timestamp_utc'].replace('Z', '+00:00'))
        date_str = dt.strftime('%Y-%m-%d')
        hour = dt.hour
        current_time = row['timestamp_utc']
        high = row['high']
        low = row['low']
        close = row['close']
        
        # --- إدارة الصفقة المفتوحة ---
        if position:
            if position.side == "BUY":
                if low <= position.sl:
                    position.exit_price = position.sl - slippage
                    position.exit_reason = "STOP_LOSS"
                elif high >= position.tp:
                    position.exit_price = position.tp
                    position.exit_reason = "TAKE_PROFIT"
            else:
                if high >= position.sl:
                    position.exit_price = position.sl + spread + slippage
                    position.exit_reason = "STOP_LOSS"
                elif low <= position.tp:
                    position.exit_price = position.tp - spread
                    position.exit_reason = "TAKE_PROFIT"
            
            # الخروج بالوقت (نهاية اليوم أو الساعة 16)
            if not position.exit_reason:
                entry_dt = datetime.fromisoformat(position.entry_time.replace('Z', '+00:00'))
                if dt.strftime('%Y-%m-%d') != entry_dt.strftime('%Y-%m-%d'):
                    position.exit_price = close
                    position.exit_reason = "TIME_EXIT"
                elif dt.hour >= 16:
                    position.exit_price = close
                    position.exit_reason = "TIME_EXIT"
            
            if position.exit_reason:
                pnl = calculate_pnl(position.side, position.entry_price, position.exit_price, position.lot_size)
                balance += pnl
                is_win = pnl > 0
                month_str = dt.strftime('%Y-%m')
                
                for key, val in [("side", position.side), ("month", month_str)]:
                    d = stats[key][val]
                    d["n"] += 1
                    if is_win:
                        d["w"] += 1
                        d["gp"] += pnl
                    else:
                        d["gl"] += abs(pnl)
                    d["pnl"] += pnl
                
                stats["exit_reason"][position.exit_reason] += 1
                stats["total"]["n"] += 1
                if is_win:
                    stats["total"]["w"] += 1
                    stats["total"]["gp"] += pnl
                else:
                    stats["total"]["gl"] += abs(pnl)
                stats["total"]["pnl"] += pnl
                
                position = None
        
        # --- فحص إشارة جديدة ---
        if not position and date_str != last_traded_date and balance > 20:
            if not (7 <= hour <= 15):
                continue
            
            if date_str not in asian_ranges:
                rejected_reasons["NO_ASIAN_RANGE"] += 1
                continue
            
            asian_high, asian_low = asian_ranges[date_str]
            
            # الحصول على EMA 200 لآخر شمعة H1 مغلقة
            t_epoch = int(dt.timestamp())
            h1_ema = find_h1_ema_at(h1_close_epochs, h1_ema_values, t_epoch)
            
            result = check_breakout(
                current_close=close,
                asian_high=asian_high,
                asian_low=asian_low,
                current_hour=hour,
                spread_pips=spread_pips,
                h1_ema200=h1_ema,
            )
            
            if result["signal"] in ("BUY", "SELL"):
                side = result["signal"]
                if side == "BUY":
                    entry_price = result["entry_price"] + spread + slippage
                    sl = entry_price - (10.0 * PIP_SIZE)
                    tp = entry_price + (15.0 * PIP_SIZE)
                else:
                    entry_price = result["entry_price"] - slippage
                    sl = entry_price + (10.0 * PIP_SIZE)
                    tp = entry_price - (15.0 * PIP_SIZE)
                
                position = Position(side, entry_price, sl, tp, current_time, FIXED_LOT_SIZE)
                last_traded_date = date_str
            else:
                rejected_reasons[result["reason"]] += 1
        
        # تتبع أقصى تراجع
        if balance > peak_balance:
            peak_balance = balance
        dd = peak_balance - balance
        if dd > max_drawdown:
            max_drawdown = dd
    
    # طباعة التقرير
    win_rate = (stats["total"]["w"] / stats["total"]["n"] * 100) if stats["total"]["n"] > 0 else 0
    pf = (stats["total"]["gp"] / stats["total"]["gl"]) if stats["total"]["gl"] > 0 else float('inf')
    
    print("\n" + "="*75)
    print(f"GBPUSD ASIAN BREAKOUT v2 (Spread: {spread_pips}, Lot: {FIXED_LOT_SIZE}, SL: 10, TP: 15)")
    print("="*75)
    print(f"  Trades: {stats['total']['n']}   wins: {stats['total']['w']}   losses: {stats['total']['n'] - stats['total']['w']}")
    print(f"  Win rate: {win_rate:.2f}%")
    print(f"  Net profit: ${stats['total']['pnl']:.2f}   gross profit: ${stats['total']['gp']:.2f}   gross loss: ${stats['total']['gl']:.2f}")
    print(f"  Profit factor: {pf:.4f}")
    print(f"  Balance: $100.00 -> ${balance:.2f} ({(balance-100):+.2f}%)")
    print(f"  Max drawdown: ${max_drawdown:.2f}")
    
    print("\n  By side:")
    for sd, d in stats["side"].items():
        wr = (d["w"]/d["n"])*100 if d["n"] > 0 else 0
        pf_s = d["gp"]/d["gl"] if d["gl"]>0 else 99.9
        print(f"    {sd:10s} n={d['n']:<4} win%={wr:.1f}   net=${d['pnl']:.2f}   PF={pf_s:.2f}")
    
    print("\n  By exit reason:")
    for reason, count in stats["exit_reason"].items():
        print(f"    {reason:20s} n={count}")
    
    print("\n  By month:")
    for m, d in sorted(stats["month"].items()):
        wr = (d["w"]/d["n"])*100 if d["n"] > 0 else 0
        pf_s = d["gp"]/d["gl"] if d["gl"]>0 else 99.9
        print(f"    {m:12s} n={d['n']:<4} win%={wr:.1f}   net=${d['pnl']:.2f}   PF={pf_s:.2f}")
    
    print("\n  Top rejected signals:")
    for reason, count in sorted(rejected_reasons.items(), key=lambda x: x[1], reverse=True)[:8]:
        print(f"    {reason:30s} n={count}")
    
    print("="*75)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=str, default="data/raw")
    parser.add_argument("--spread", type=float, default=DEFAULT_SPREAD_PIPS)
    parser.add_argument("--slippage", type=float, default=DEFAULT_SLIPPAGE_PIPS)
    args = parser.parse_args()
    run_backtest(args.data_dir, args.spread, args.slippage)
    return 0


if __name__ == "__main__":
    sys.exit(main())
