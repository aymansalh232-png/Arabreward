"""Backtest Engine for AYMAN EURUSD Scalping Strategy (With Risk Management)."""
from __future__ import annotations

import argparse
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict

import strategy_config as cfg
from strategy import StrategyPipeline, StrategyOptions

DEFAULT_SPREAD_PIPS = 1.2
DEFAULT_SLIPPAGE_PIPS = 0.2
PIP_SIZE = 0.0001
RISK_PER_TRADE_PCT = 0.01  # 1% من الحساب في كل صفقة
MIN_LOT = 0.01
MAX_LOT = 1.0

class Position:
    def __init__(self, side: str, entry_price: float, sl: float, tp: float, entry_time: str, lot_size: float):
        self.side = side
        self.entry_price = entry_price
        self.sl = sl
        self.tp = tp
        self.entry_time = entry_time
        self.lot_size = lot_size
        self.exit_price = None
        self.exit_reason = None
        self.pnl = 0.0

def calculate_pnl(side: str, entry_price: float, exit_price: float, lot_size: float) -> float:
    if side == "BUY":
        return (exit_price - entry_price) * 100000 * lot_size
    else:
        return (entry_price - exit_price) * 100000 * lot_size

def calculate_lot_size(balance: float, sl_distance: float) -> float:
    """حساب حجم العقد بناءً على 1% مخاطرة من الرصيد الحالي."""
    if sl_distance <= 0 or balance <= 0:
        return MIN_LOT
    risk_amount = balance * RISK_PER_TRADE_PCT
    lot = risk_amount / (sl_distance * 100000)
    lot = round(lot, 2)
    return max(MIN_LOT, min(lot, MAX_LOT))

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
    
    rejected_reasons = {}
    exit_reasons = {"TAKE_PROFIT": 0, "STOP_LOSS": 0, "TIME_EXIT": 0}
    
    position = None
    pending_signal = None
    spread = spread_pips * PIP_SIZE
    slippage = slippage_pips * PIP_SIZE

    print(f"Running simulation... (Spread: {spread_pips} pips, Slippage: {slippage_pips} pips, Risk: {RISK_PER_TRADE_PCT*100}%)")
    
    for i in range(pipeline.m1_count):
        m1_row = pipeline._tf["M1"].rows[i]
        high, low, close = m1_row["high"], m1_row["low"], m1_row["close"]
        current_time = m1_row["timestamp_utc"]
        
        if pending_signal:
            side = pending_signal["signal"]
            atr = pending_signal["atr"]
            
            # حساب حجم العقد قبل الدخول
            sl_dist = atr * 1.0
            lot_size = calculate_lot_size(balance, sl_dist)
            
            if side == "BUY":
                entry_price = m1_row["open"] + spread + slippage
                sl = entry_price - sl_dist
                tp = entry_price + (atr * 2.0)  # رفعنا الهدف ليكون ضعف الوقف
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
                
                if pnl > 0:
                    wins += 1
                    gross_profit += pnl
                elif pnl < 0:
                    losses += 1
                    gross_loss += abs(pnl)
                    
                exit_reasons[position.exit_reason] += 1
                
                if balance > peak_balance:
                    peak_balance = balance
                dd = peak_balance - balance
                if dd > max_drawdown:
                    max_drawdown = dd
                    
                position = None

        if not position and not pending_signal and balance > 10:
            res = pipeline.evaluate_m1_index(i)
            if res["evaluated"]:
                if res["signal"] in ("BUY", "SELL"):
                    pending_signal = {
                        "signal": res["signal"],
                        "atr": pipeline._tf["M1"].rows[i].get("atr_14", 0.0005)
                    }
                else:
                    reason = res.get("entry_distance_check", "UNKNOWN")
                    rejected_reasons[reason] = rejected_reasons.get(reason, 0) + 1

    win_rate = (wins / total_trades * 100) if total_trades > 0 else 0
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else float('inf')
    
    print("\n" + "="*70)
    print(f"BACKTEST RESULTS (Spread: {spread_pips} pips, Risk: {RISK_PER_TRADE_PCT*100}%)")
    print("="*70)
    print(f"  Trades: {total_trades}   wins: {wins}   losses: {losses}")
    print(f"  Win rate: {win_rate:.2f}%")
    print(f"  Net profit: ${net_profit:.2f}   gross profit: ${gross_profit:.2f}   gross loss: ${gross_loss:.2f}")
    print(f"  Profit factor: {profit_factor:.4f}")
    print(f"  Balance: $100.00 -> ${balance:.2f} ({(balance-100):+.2f}%)")
    print(f"  Max drawdown: ${max_drawdown:.2f}")
    print("\n  By exit reason:")
    for reason, count in exit_reasons.items():
        if count > 0:
            print(f"    {reason:20s} n={count}")
    print("\n  Top Rejected Signals:")
    for reason, count in sorted(rejected_reasons.items(), key=lambda x: x[1], reverse=True)[:5]:
        print(f"    {reason:30s} n={count}")
    print("="*70)

def run_self_tests() -> None:
    print("[1] Basic PnL math...")
    assert calculate_pnl("BUY", 1.1000, 1.1050, 0.01) == 0.5
    assert calculate_pnl("SELL", 1.1050, 1.1000, 0.01) == 0.5
    print("  PASSED")
    
    print("[2] Lot size calculation...")
    # رصيد 100، وقف 5 نقاط (0.0005). مخاطرة 1% = 1$. اللوت = 1 / (0.0005 * 100000) = 0.02
    assert calculate_lot_size(100.0, 0.0005) == 0.02
    print("  PASSED")
    
    print("Self-tests PASSED successfully.")

def main() -> int:
    parser = argparse.ArgumentParser(description="Backtest AYMAN EURUSD Scalping")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--data-dir", type=str, default="data/raw")
    parser.add_argument("--spread", type=float, default=DEFAULT_SPREAD_PIPS)
    parser.add_argument("--slippage", type=float, default=DEFAULT_SLIPPAGE_PIPS)
    args = parser.parse_args()

    if args.self_test:
        run_self_tests()
        return 0

    data_path = Path(args.data_dir)
    if not data_path.exists():
        print(f"Error: Data directory '{data_path}' not found.")
        return 1

    run_backtest(data_path, args.spread, args.slippage)
    return 0

if __name__ == "__main__":
    sys.exit(main())
