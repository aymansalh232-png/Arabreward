"""Backtest Engine for AYMAN EURUSD Scalping (Fixed Lot 0.1)."""
from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from strategy import StrategyPipeline, StrategyOptions

DEFAULT_SPREAD_PIPS = 1.2
DEFAULT_SLIPPAGE_PIPS = 0.2
PIP_SIZE = 0.0001
FIXED_LOT_SIZE = 0.1
SYMBOLS = ["EURUSD"]  # رجعنا إلى اليورو فقط

class Position:
    def __init__(self, symbol, side, entry_price, sl, tp, entry_time, lot_size):
        self.symbol = symbol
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

def get_session(hour):
    if 0 <= hour < 7: return "ASIA"
    elif 7 <= hour < 12: return "LONDON"
    elif 12 <= hour < 16: return "LONDON_NY_OVERLAP"
    else: return "NEW_YORK"

def process_pair(pipeline, symbol, m1_index, balance, active_positions, pending_signals, stats, spread, slippage):
    if m1_index >= pipeline.m1_count:
        return balance
        
    m1_row = pipeline._tf["M1"].rows[m1_index]
    high, low, close = m1_row["high"], m1_row["low"], m1_row["close"]
    current_time = m1_row["timestamp_utc"]
    
    # 1. تنفيذ الإشارة المعلقة
    if symbol in pending_signals:
        sig = pending_signals[symbol]
        side = sig["signal"]
        atr = sig["atr"]
        sl_dist = atr * 1.0
        
        if side == "BUY":
            entry_price = m1_row["open"] + spread + slippage
            sl = entry_price - sl_dist
            tp = entry_price + (atr * 2.5)
        else:
            entry_price = m1_row["open"] - slippage
            sl = entry_price + sl_dist
            tp = entry_price - (atr * 2.5)
            
        active_positions[symbol] = Position(symbol, side, entry_price, sl, tp, current_time, FIXED_LOT_SIZE)
        del pending_signals[symbol]
        
    # 2. إدارة الصفقة المفتوحة
    if symbol in active_positions:
        pos = active_positions[symbol]
        
        if pos.side == "BUY":
            if low <= pos.sl:
                pos.exit_price = pos.sl - slippage
                pos.exit_reason = "STOP_LOSS"
            elif high >= pos.tp:
                pos.exit_price = pos.tp
                pos.exit_reason = "TAKE_PROFIT"
        else:
            if high >= pos.sl:
                pos.exit_price = pos.sl + spread + slippage
                pos.exit_reason = "STOP_LOSS"
            elif low <= pos.tp:
                pos.exit_price = pos.tp - spread
                pos.exit_reason = "TAKE_PROFIT"
                
        if not pos.exit_reason:
            entry_dt = datetime.fromisoformat(pos.entry_time.replace("Z", "+00:00"))
            curr_dt = datetime.fromisoformat(current_time.replace("Z", "+00:00"))
            if curr_dt - entry_dt >= timedelta(hours=2):
                pos.exit_price = close
                pos.exit_reason = "TIME_EXIT"
                
        if pos.exit_reason:
            pnl = calculate_pnl(pos.side, pos.entry_price, pos.exit_price, pos.lot_size)
            balance += pnl
            
            is_win = pnl > 0
            dt_obj = datetime.fromisoformat(pos.entry_time.replace("Z", "+00:00"))
            session = get_session(dt_obj.hour)
            month_str = dt_obj.strftime("%Y-%m")
            
            for key, val in [("session", session), ("side", pos.side), ("month", month_str)]:
                d = stats[key][val]
                d["n"] += 1
                if is_win: d["w"] += 1; d["gp"] += pnl
                else: d["gl"] += abs(pnl)
                d["pnl"] += pnl
                
            stats["exit_reason"][pos.exit_reason] += 1
            stats["total"]["n"] += 1
            if is_win: stats["total"]["w"] += 1; stats["total"]["gp"] += pnl
            else: stats["total"]["gl"] += abs(pnl)
            stats["total"]["pnl"] += pnl
            
            del active_positions[symbol]

    # 3. البحث عن إشارة جديدة
    if symbol not in active_positions and symbol not in pending_signals and balance > 10:
        res = pipeline.evaluate_m1_index(m1_index)
        if res["evaluated"] and res["signal"] in ("BUY", "SELL"):
            pending_signals[symbol] = {
                "signal": res["signal"],
                "atr": pipeline._tf["M1"].rows[m1_index].get("atr_14", 0.0005)
            }
            
    return balance

def run_backtest(data_dir: Path, spread_pips: float, slippage_pips: float) -> None:
    print(f"Loading data from {data_dir}...")
    options = StrategyOptions(min_score=8)
    
    pipelines = {}
    for sym in SYMBOLS:
        print(f"Loading {sym}...")
        pipelines[sym] = StrategyPipeline.from_csv_directory(data_dir, options, symbol=sym)
    
    balance = 100.0
    peak_balance = 100.0
    max_drawdown = 0.0
    
    stats = {
        "total": {"n": 0, "w": 0, "pnl": 0.0, "gp": 0.0, "gl": 0.0},
        "session": defaultdict(lambda: {"n": 0, "w": 0, "pnl": 0.0, "gp": 0.0, "gl": 0.0}),
        "side": defaultdict(lambda: {"n": 0, "w": 0, "pnl": 0.0, "gp": 0.0, "gl": 0.0}),
        "month": defaultdict(lambda: {"n": 0, "w": 0, "pnl": 0.0, "gp": 0.0, "gl": 0.0}),
        "exit_reason": defaultdict(int)
    }
    
    active_positions = {}
    pending_signals = {}
    spread = spread_pips * PIP_SIZE
    slippage = slippage_pips * PIP_SIZE

    print(f"Running simulation... (Spread: {spread_pips} pips, Fixed Lot: {FIXED_LOT_SIZE})")
    
    max_iterations = min(p.m1_count for p in pipelines.values())
    
    for i in range(max_iterations):
        for sym in SYMBOLS:
            balance = process_pair(
                pipelines[sym], sym, i, balance, 
                active_positions, pending_signals, stats, spread, slippage
            )
            
        if balance > peak_balance: peak_balance = balance
        dd = peak_balance - balance
        if dd > max_drawdown: max_drawdown = dd

    win_rate = (stats["total"]["w"] / stats["total"]["n"] * 100) if stats["total"]["n"] > 0 else 0
    pf = (stats["total"]["gp"] / stats["total"]["gl"]) if stats["total"]["gl"] > 0 else float('inf')
    
    print("\n" + "="*75)
    print(f"BACKTEST RESULTS (Spread: {spread_pips} pips, Fixed Lot: {FIXED_LOT_SIZE})")
    print("="*75)
    print(f"  Trades: {stats['total']['n']}   wins: {stats['total']['w']}   losses: {stats['total']['n'] - stats['total']['w']}")
    print(f"  Win rate: {win_rate:.2f}%")
    print(f"  Net profit: ${stats['total']['pnl']:.2f}   gross profit: ${stats['total']['gp']:.2f}   gross loss: ${stats['total']['gl']:.2f}")
    print(f"  Profit factor: {pf:.4f}")
    print(f"  Balance: $100.00 -> ${balance:.2f} ({(balance-100):+.2f}%)")
    print(f"  Max drawdown: ${max_drawdown:.2f}")
    
    print("\n  By session (UTC entry time):")
    for ses, d in sorted(stats["session"].items()):
        if d["n"] > 0:
            wr = (d["w"]/d["n"])*100
            pf_s = d["gp"]/d["gl"] if d["gl"]>0 else 99.9
            print(f"    {ses:20s} n={d['n']:<4} win%={wr:.1f}   net=${d['pnl']:.2f}   PF={pf_s:.2f}")
            
    print("\n  By side:")
    for sd, d in stats["side"].items():
        wr = (d["w"]/d["n"])*100
        pf_s = d["gp"]/d["gl"] if d["gl"]>0 else 99.9
        print(f"    {sd:20s} n={d['n']:<4} win%={wr:.1f}   net=${d['pnl']:.2f}   PF={pf_s:.2f}")
        
    print("\n  By exit reason:")
    for reason, count in stats["exit_reason"].items():
        print(f"    {reason:20s} n={count}")
        
    print("\n  By month:")
    for m, d in sorted(stats["month"].items()):
        wr = (d["w"]/d["n"])*100
        pf_s = d["gp"]/d["gl"] if d["gl"]>0 else 99.9
        print(f"    {m:20s} n={d['n']:<4} win%={wr:.1f}   net=${d['pnl']:.2f}   PF={pf_s:.2f}")
    print("="*75)

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=str, default="data/raw")
    parser.add_argument("--spread", type=float, default=DEFAULT_SPREAD_PIPS)
    parser.add_argument("--slippage", type=float, default=DEFAULT_SLIPPAGE_PIPS)
    args = parser.parse_args()

    run_backtest(Path(args.data_dir), args.spread, args.slippage)
    return 0

if __name__ == "__main__":
    sys.exit(main())
