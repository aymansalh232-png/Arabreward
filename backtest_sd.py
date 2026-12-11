"""backtest_sd.py - Supply & Demand Backtest v2 (M1 accurate, Commissions, H4 Trend)."""
from __future__ import annotations

import argparse
import csv
import sys
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from sd_zones import (
    load_candles_csv, compute_atr, prepare_m15_zones, rank_and_select, PIP_SIZE,
)
from entry_engine_sd import try_aggressive_entry, try_normal_entry

DEFAULT_SPREAD_PIPS = 1.2
DEFAULT_SLIPPAGE_PIPS = 0.2
MAX_RISK_USD = 5.0
MIN_LOT = 0.01
MAX_LOT = 0.10
MAX_OPEN_POSITIONS = 2
MAX_DAILY_LOSS = 10.0
COMMISSION_PER_LOT = 6.0  # عمولة ذهاب وعودة للوت القياسي


class Position:
    def __init__(self, model, side, entry, sl, tp, entry_time, lot, zone_id):
        self.model = model
        self.side = side
        self.entry = entry
        self.sl = sl
        self.tp = tp
        self.entry_time = entry_time
        self.lot = lot
        self.zone_id = zone_id
        self.exit_price = None
        self.exit_reason = None
        self.pnl = 0.0


def calc_pnl(side, entry, exit_price, lot):
    mult = 100000 * lot
    gross = (exit_price - entry) * mult if side == "BUY" else (entry - exit_price) * mult
    commission = COMMISSION_PER_LOT * lot
    return gross - commission


def calc_lot(entry, sl, spread, slippage):
    risk_price = abs(entry - sl)
    if risk_price <= 0:
        return 0.0
    risk_pips = risk_price / PIP_SIZE + spread + slippage
    if risk_pips > 50:
        return 0.0
    risk_per_lot = risk_pips * 10.0
    if risk_per_lot <= 0:
        return 0.0
    lot = MAX_RISK_USD / risk_per_lot
    lot = int(lot * 100) / 100.0
    if lot < MIN_LOT:
        return 0.0
    return min(lot, MAX_LOT)


def get_session(hour):
    if 0 <= hour < 7: return "ASIA"
    if 7 <= hour < 12: return "LONDON"
    if 12 <= hour < 16: return "LONDON_NY_OVERLAP"
    return "NEW_YORK"


def compute_ema(rows, period=200):
    ema = [None] * len(rows)
    if len(rows) < period: return ema
    seed = sum(r["close"] for r in rows[:period]) / period
    ema[period - 1] = seed
    alpha = 2.0 / (period + 1.0)
    prev = seed
    for i in range(period, len(rows)):
        prev = alpha * rows[i]["close"] + (1 - alpha) * prev
        ema[i] = prev
    return ema


def run_model(model_name, m15_rows, m15_zones, m5_rows, m5_atr, m15_atr, 
              m1_rows, m1_epochs, h4_epochs, h4_ema, spread_pips, slippage_pips):
    print(f"\n>>> Running {model_name} model ...")
    spread = spread_pips * PIP_SIZE
    slippage = slippage_pips * PIP_SIZE

    balance = 100.0
    peak = 100.0
    max_dd = 0.0
    open_positions = []
    last_zone_id_by_side = {"BUY": -1, "SELL": -1}
    daily_loss = defaultdict(float)

    stats = {
        "total": {"n": 0, "w": 0, "pnl": 0.0, "gp": 0.0, "gl": 0.0},
        "side": defaultdict(lambda: {"n": 0, "w": 0, "pnl": 0.0, "gp": 0.0, "gl": 0.0}),
        "session": defaultdict(lambda: {"n": 0, "w": 0, "pnl": 0.0, "gp": 0.0, "gl": 0.0}),
        "month": defaultdict(lambda: {"n": 0, "w": 0, "pnl": 0.0, "gp": 0.0, "gl": 0.0}),
        "exit_reason": defaultdict(int),
    }

    m5_epochs = []
    for r in m5_rows:
        dt = datetime.fromisoformat(r["timestamp_utc"].replace("Z", "+00:00"))
        m5_epochs.append(int(dt.timestamp()) + 300)

    trades_log = []

    for i, m15_row in enumerate(m15_rows):
        if i % 10000 == 0 and i > 0:
            print(f"  ... processing candle {i}/{len(m15_rows)} ...")
            
        if i < 250 or m15_atr[i] is None:
            continue

        dt = datetime.fromisoformat(m15_row["timestamp_utc"].replace("Z", "+00:00"))
        epoch = int(dt.timestamp()) + 900
        day = dt.strftime("%Y-%m-%d")
        month = dt.strftime("%Y-%m")
        hour = dt.hour
        close = m15_row["close"]

        if balance < 20.0:
            break  # حماية من الإفلاس

        # H4 Trend Filter
        h4_idx = bisect_right(h4_epochs, epoch) - 1
        h4_trend = "NEUTRAL"
        if h4_idx >= 0 and h4_ema[h4_idx] is not None:
            if close > h4_ema[h4_idx]: h4_trend = "BULL"
            elif close < h4_ema[h4_idx]: h4_trend = "BEAR"

        # Update open positions (M1 Accurate Simulation)
        still_open = []
        for pos in open_positions:
            if not pos.exit_reason:
                # M1 simulation
                m15_start = epoch - 900
                idx_start = bisect_left(m1_epochs, m15_start)
                idx_end = bisect_right(m1_epochs, epoch)
                
                for m1_i in range(idx_start, idx_end):
                    m1_r = m1_rows[m1_i]
                    if pos.side == "BUY":
                        if m1_r["low"] <= pos.sl:
                            pos.exit_price = pos.sl - slippage
                            pos.exit_reason = "STOP_LOSS"
                            break
                        elif m1_r["high"] >= pos.tp:
                            pos.exit_price = pos.tp
                            pos.exit_reason = "TAKE_PROFIT"
                            break
                    else:
                        if m1_r["high"] >= pos.sl:
                            pos.exit_price = pos.sl + spread + slippage
                            pos.exit_reason = "STOP_LOSS"
                            break
                        elif m1_r["low"] <= pos.tp:
                            pos.exit_price = pos.tp - spread
                            pos.exit_reason = "TAKE_PROFIT"
                            break

            # Time exit (end of day)
            if not pos.exit_reason:
                entry_dt = datetime.fromisoformat(pos.entry_time.replace("Z", "+00:00"))
                if dt.strftime("%Y-%m-%d") != entry_dt.strftime("%Y-%m-%d"):
                    pos.exit_price = close
                    pos.exit_reason = "TIME_EXIT"

            if pos.exit_reason:
                pnl = calc_pnl(pos.side, pos.entry, pos.exit_price, pos.lot)
                balance += pnl
                is_win = pnl > 0
                daily_loss[day] += min(pnl, 0.0)

                for key, val in [("side", pos.side), ("session", get_session(hour)), ("month", month)]:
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

                trades_log.append({
                    "model": model_name, "side": pos.side, "entry_time": pos.entry_time,
                    "entry": pos.entry, "exit": pos.exit_price, "pnl": pnl, 
                    "reason": pos.exit_reason, "zone_id": pos.zone_id, "lot": pos.lot,
                })
            else:
                still_open.append(pos)
        open_positions = still_open

        if balance > peak: peak = balance
        dd = peak - balance
        if dd > max_dd: max_dd = dd

        if len(open_positions) >= MAX_OPEN_POSITIONS: continue
        if daily_loss[day] <= -MAX_DAILY_LOSS: continue

        ranked = rank_and_select(m15_zones, epoch, tf_seconds=900)
        valid_d = ranked["valid_demands"]
        valid_s = ranked["valid_supplies"]
        strongest_d = ranked["strongest_demand"]
        strongest_s = ranked["strongest_supply"]

        m5_idx = bisect_right(m5_epochs, epoch) - 1
        if m5_idx < 5: continue
        m5_upto = m5_rows[max(0, m5_idx - 10):m5_idx + 1]
        atr_m5 = m5_atr[m5_idx] if m5_atr[m5_idx] else 0.0005

        sig = None
        if model_name == "AGGRESSIVE":
            sig = try_aggressive_entry(
                price=close, valid_demands=valid_d, valid_supplies=valid_s,
                strongest_demand=strongest_d, strongest_supply=strongest_s,
                atr_m15=m15_atr[i], h4_trend=h4_trend,
            )
        elif model_name == "NORMAL":
            sig = try_normal_entry(
                price=close, valid_demands=valid_d, valid_supplies=valid_s,
                strongest_demand=strongest_d, strongest_supply=strongest_s,
                m5_rows_upto=m5_upto, atr_m5=atr_m5, atr_m15=m15_atr[i], h4_trend=h4_trend,
            )

        if not sig or sig["zone_id"] == last_zone_id_by_side.get(sig["signal"], -1): continue

        lot = calc_lot(sig["entry"], sig["sl"], spread_pips, slippage_pips)
        if lot <= 0: continue

        pos = Position(sig["model"], sig["signal"], sig["entry"], sig["sl"],
                       sig["tp"], m15_row["timestamp_utc"], lot, sig["zone_id"])
        open_positions.append(pos)
        last_zone_id_by_side[sig["signal"]] = sig["zone_id"]

    wr = (stats["total"]["w"] / stats["total"]["n"] * 100) if stats["total"]["n"] > 0 else 0
    pf = (stats["total"]["gp"] / stats["total"]["gl"]) if stats["total"]["gl"] > 0 else float("inf")

    print(f"\n{'=' * 75}")
    print(f"{model_name} MODEL RESULTS (v2 Strict)")
    print(f"{'=' * 75}")
    print(f"  Trades: {stats['total']['n']}   wins: {stats['total']['w']}   losses: {stats['total']['n'] - stats['total']['w']}")
    print(f"  Win rate: {wr:.2f}%")
    print(f"  Net profit: ${stats['total']['pnl']:.2f}   GP: ${stats['total']['gp']:.2f}   GL: ${stats['total']['gl']:.2f}")
    print(f"  Profit factor: {pf:.4f}")
    print(f"  Balance: $100.00 -> ${balance:.2f} ({(balance - 100):+.2f}%)")
    print(f"  Max drawdown: ${max_dd:.2f}")
    
    return trades_log


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", default="data/raw")
    parser.add_argument("--spread", type=float, default=DEFAULT_SPREAD_PIPS)
    parser.add_argument("--slippage", type=float, default=DEFAULT_SLIPPAGE_PIPS)
    parser.add_argument("--models", default="aggressive,normal")
    args = parser.parse_args()

    data_path = Path(args.data_dir)
    
    print("Loading data (M1, M5, M15, H4)...")
    m15_rows = load_candles_csv(data_path / "EURUSD_M15.csv.gz", "M15")
    m5_rows = load_candles_csv(data_path / "EURUSD_M5.csv.gz", "M5")
    m1_rows = load_candles_csv(data_path / "EURUSD_M1.csv.gz", "M1")
    h4_rows = load_candles_csv(data_path / "EURUSD_H4.csv.gz", "H4")
    
    print("Computing ATRs and EMA...")
    m15_atr = compute_atr(m15_rows, 14)
    m5_atr = compute_atr(m5_rows, 14)
    h4_ema = compute_ema(h4_rows, 200)
    
    m1_epochs = []
    for r in m1_rows:
        m1_epochs.append(int(datetime.fromisoformat(r["timestamp_utc"].replace("Z", "+00:00")).timestamp()) + 60)
        
    h4_epochs = []
    for r in h4_rows:
        h4_epochs.append(int(datetime.fromisoformat(r["timestamp_utc"].replace("Z", "+00:00")).timestamp()) + 14400)

    print("Building M15 zones (this may take a minute)...")
    m15_zones = prepare_m15_zones(data_path / "EURUSD_M15.csv.gz")
    
    requested = [m.strip().lower() for m in args.models.split(",")]

    if "aggressive" in requested:
        run_model("AGGRESSIVE", m15_rows, m15_zones, m5_rows, m5_atr, m15_atr, 
                  m1_rows, m1_epochs, h4_epochs, h4_ema, args.spread, args.slippage)

    if "normal" in requested:
        run_model("NORMAL", m15_rows, m15_zones, m5_rows, m5_atr, m15_atr, 
                  m1_rows, m1_epochs, h4_epochs, h4_ema, args.spread, args.slippage)

    return 0


if __name__ == "__main__":
    sys.exit(main())
