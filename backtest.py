"""Backtest Engine for AYMAN EURUSD Scalping (Detailed Analytics)."""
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
RISK_PER_TRADE_PCT = 0.01
MIN_LOT = 0.01
MAX_LOT = 1.0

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

def calculate_lot_size(balance, sl_distance):
    if sl_distance <= 0 or balance <= 0: return MIN_LOT
    risk_amount = balance * RISK_PER_TRADE_PCT
    lot = round(risk_amount / (sl_distance * 100000), 2)
    return max(MIN_LOT, min(lot, MAX_LOT))

def get_session(hour):
    if 0 <= hour < 7: return "ASIA"
    elif 7 <= hour < 12: return "LONDON"
    elif 12 <= hour < 16: return "LONDON_NY_OVERLAP"
    else: return "NEW_YORK"

def run_backtest(data_dir: Path, spread_pips: float, slippage_pips: float) -> None:
    print(f"Loading data from {data_dir}...")
    options = StrategyOptions(min_score=8)
    pipeline = StrategyPipeline.from_csv_directory(data_dir, options)
    
    total_trades = 0
    wins = 0
    losses = 0
    net_profit = 0.0
    gross_profit = 0.0
    gross_loss = 0.0
    max_drawdown = 0.0
    peak_balance = 100.0
    balance = 100.0
    
    # إحصائيات تفصيلية
    stats = {
        "session": defaultdict(lambda: {"n": 0, "w": 0, "pnl": 0.0, "gp": 0.0, "gl": 0.0}),
        "side": defaultdict(lambda: {"n": 0, "w": 0, "pnl": 0.0, "gp": 0.0, "gl": 0.0}),
        "month": defaultdict(lambda: {"n": 0, "w": 0, "pnl": 0.0, "gp": 0.0, "gl": 0.0}),
        "exit_reason": defaultdict(int)
    }
    
    position = None
    pending_signal = None
    spread = spread_pips * PIP_SIZE
    slippage = slippage_pips * PIP_SIZE

    print(f"Running simulation... (Spread: {spread_pips} pips, Risk: 1%)")
    
    for i in range(pipeline.m1_count):
        m1_row = pipeline._tf["M1"].rows[i]
        high, low, close = m1_row["high"], m1_row["low"], m1_row["close"]
        current_time = m1_row["timestamp_utc"]
        
        if pending_signal:
            side = pending_signal["signal"]
            atr = pending_signal["atr"]
            sl_dist = atr * 1.0
            lot_size = calculate_lot_size(balance, sl_dist)
            
            if side == "BUY":
                entry_price = m1_row["open"] + spread + slippage
                sl = entry_price - sl_dist
                tp = entry_price + (atr * 2.0)
            else:
                entry_price = m1_row["open"] - slippage
                sl = entry_price + sl_dist
                tp = entry_price - (atr * 2.0)
                
            position = Position(side, entry_price, sl, tp, current_time, lot_size)
            pending_signal = None
            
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
                    
            if not position.exit_reason:
                entry_dt = datetime.fromisoformat(position.entry_time.replace("Z", "+00:00"))
                curr_dt = datetime.fromisoformat(current_time.replace("Z", "+00:00"))
                if curr_dt - entry_dt >= timedelta(hours=4):
                    position.exit_price = close
                    position.exit_reason = "TIME_EXIT"
                    
            if position.exit_reason:
                pnl = calculate_pnl(position.side, position.entry_price, position.exit_price, position.lot_size)
                total_trades += 1
                balance += pnl
                net_profit += pnl
                
                is_win = pnl > 0
                if is_win: wins += 1; gross_profit += pnl
                else: losses += 1; gross_loss += abs(pnl)
                    
                stats["exit_reason"][position.exit_reason] += 1
                
                # حفظ الإحصائيات حسب الجلسة
                dt_obj = datetime.fromisoformat(position.entry_time.replace("Z", "+00:00"))
                session = get_session(dt_obj.hour)
                s = stats["session"][session]
                s["n"] += 1
                if is_win: s["w"] += 1; s["gp"] += pnl
                else: s["gl"] += abs(pnl)
                s["pnl"] += pnl
                
                # حسب اتجاه الصفقة
                side_stat = stats["side"][position.side]
                side_stat["n"] += 1
                if is_win: side_stat["w"] += 1; side_stat["gp"] += pnl
                else: side_stat["gl"] += abs(pnl)
                side_stat["pnl"] += pnl
                
                # حسب الشهر
                month_str = dt_obj.strftime("%Y-%m")
                m = stats["month"][month_str]
                m["n"] += 1
                if is_win: m["w"] += 1; m["gp"] += pnl
                else: m["gl"] += abs(pnl)
                m["pnl"] += pnl
                
                if balance > peak_balance: peak_balance = balance
                dd = peak_balance - balance
                if dd > max_drawdown: max_drawdown = dd
                    
                position = None

        if not position and not pending_signal and balance > 10:
            res = pipeline.evaluate_m1_index(i)
            if res["evaluated"] and res["signal"] in ("BUY", "SELL"):
                pending_signal = {
                    "signal": res["signal"],
                    "atr": pipeline._tf["M1"].rows[i].get("atr_14", 0.0005)
                }

    # --- طباعة التقرير ---
    win_rate = (wins / total_trades * 100) if total_trades > 0 else 0
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else float('inf')
    
    print("\n" + "="*75)
    print(f"BACKTEST RESULTS (Spread: {spread_pips} pips, Risk: 1%)")
    print("="*75)
    print(f"  Trades: {total_trades}   wins: {wins}   losses: {losses}")
    print(f"  Win rate: {win_rate:.2f}%")
    print(f"  Net profit: ${net_profit:.2f}   gross profit: ${gross_profit:.2f}   gross loss: ${gross_loss:.2f}")
    print(f"  Profit factor: {profit_factor:.4f}")
    print(f"  Balance: $100.00 -> ${balance:.2f} ({(balance-100):+.2f}%)")
    print(f"  Max drawdown: ${max_drawdown:.2f}")
    
    print("\n  By session (UTC entry time):")
    for ses, d in sorted(stats["session"].items()):
        if d["n"] > 0:
            wr = (d["w"]/d["n"])*100
            pf = d["gp"]/d["gl"] if d["gl"]>0 else 99.9
            print(f"    {ses:20s} n={d['n']:<4} win%={wr:.1f}   net=${d['pnl']:.2f}   PF={pf:.2f}")
            
    print("\n  By side:")
    for sd, d in stats["side"].items():
        wr = (d["w"]/d["n"])*100
        pf = d["gp"]/d["gl"] if d["gl"]>0 else 99.9
        print(f"    {sd:20s} n={d['n']:<4} win%={wr:.1f}   net=${d['pnl']:.2f}   PF={pf:.2f}")
        
    print("\n  By exit reason:")
    for reason, count in stats["exit_reason"].items():
        print(f"    {reason:20s} n={count}")
        
    print("\n  By month:")
    for m, d in sorted(stats["month"].items()):
        wr = (d["w"]/d["n"])*100
        pf = d["gp"]/d["gl"] if d["gl"]>0 else 99.9
        print(f"    {m:20s} n={d['n']:<4} win%={wr:.1f}   net=${d['pnl']:.2f}   PF={pf:.2f}")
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
