"""backtest_sd.py - Supply & Demand Backtest (2 models separate)."""
from __future__ import annotations

import argparse
import csv
import gzip
import sys
from bisect import bisect_right
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from sd_zones import (
    load_candles_csv, compute_atr, prepare_m15_zones, rank_and_select,
    get_state_at, PIP_SIZE,
)
from entry_engine_sd import try_aggressive_entry, try_normal_entry


DEFAULT_SPREAD_PIPS = 1.2
DEFAULT_SLIPPAGE_PIPS = 0.2
MAX_RISK_USD = 5.0
MIN_LOT = 0.01
MAX_LOT = 0.10
MAX_OPEN_POSITIONS = 2
MAX_DAILY_LOSS = 10.0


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
    return (exit_price - entry) * mult if side == "BUY" else (entry - exit_price) * mult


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
    lot = (MAX_RISK_USD / risk_per_lot)
    lot = int(lot * 100) / 100.0
    if lot < MIN_LOT:
        return 0.0
    return min(lot, MAX_LOT)


def get_session(hour):
    if 0 <= hour < 7:
        return "ASIA"
    if 7 <= hour < 12:
        return "LONDON"
    if 12 <= hour < 16:
        return "LONDON_NY_OVERLAP"
    return "NEW_YORK"


def run_model(model_name, m15_rows, m15_zones, m5_rows, m5_atr,
              m15_atr, spread_pips, slippage_pips):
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
        if i < 250:
            continue
        if m15_atr[i] is None:
            continue

        dt = datetime.fromisoformat(m15_row["timestamp_utc"].replace("Z", "+00:00"))
        epoch = int(dt.timestamp()) + 900
        day = dt.strftime("%Y-%m-%d")
        month = dt.strftime("%Y-%m")
        hour = dt.hour
        close = m15_row["close"]

        # Update open positions
        still_open = []
        for pos in open_positions:
            if pos.side == "BUY":
                if m15_row["low"] <= pos.sl:
                    pos.exit_price = pos.sl - slippage
                    pos.exit_reason = "STOP_LOSS"
                elif m15_row["high"] >= pos.tp:
                    pos.exit_price = pos.tp
                    pos.exit_reason = "TAKE_PROFIT"
            else:
                if m15_row["high"] >= pos.sl:
                    pos.exit_price = pos.sl + spread + slippage
                    pos.exit_reason = "STOP_LOSS"
                elif m15_row["low"] <= pos.tp:
                    pos.exit_price = pos.tp - spread
                    pos.exit_reason = "TAKE_PROFIT"

            if pos.exit_reason:
                pnl = calc_pnl(pos.side, pos.entry, pos.exit_price, pos.lot)
                balance += pnl
                is_win = pnl > 0
                daily_loss[day] += min(pnl, 0.0)

                for key, val in [("side", pos.side),
                                 ("session", get_session(hour)),
                                 ("month", month)]:
                    d = stats[key][val]
                    d["n"] += 1
                    if is_win:
                        d["w"] += 1
                        d["gp"] += pnl
                    else:
                        d["gl"] += abs(pnl)
                    d["pnl"] += pnl

                stats["exit_reason"][pos.exit_reason] += 1
                stats["total"]["n"] += 1
                if is_win:
                    stats["total"]["w"] += 1
                    stats["total"]["gp"] += pnl
                else:
                    stats["total"]["gl"] += abs(pnl)
                stats["total"]["pnl"] += pnl

                trades_log.append({
                    "model": model_name, "side": pos.side,
                    "entry_time": pos.entry_time,
                    "entry": pos.entry, "exit": pos.exit_price,
                    "pnl": pnl, "reason": pos.exit_reason,
                    "zone_id": pos.zone_id, "lot": pos.lot,
                })
            else:
                still_open.append(pos)
        open_positions = still_open

        if balance > peak:
            peak = balance
        dd = peak - balance
        if dd > max_dd:
            max_dd = dd

        # Entry checks
        if len(open_positions) >= MAX_OPEN_POSITIONS:
            continue
        if daily_loss[day] <= -MAX_DAILY_LOSS:
            continue

        ranked = rank_and_select(m15_zones, epoch, tf_seconds=900)
        valid_d = ranked["valid_demands"]
        valid_s = ranked["valid_supplies"]
        strongest_d = ranked["strongest_demand"]
        strongest_s = ranked["strongest_supply"]

        m5_idx = bisect_right(m5_epochs, epoch) - 1
        if m5_idx < 5:
            continue
        m5_upto = m5_rows[max(0, m5_idx - 10):m5_idx + 1]
        atr_m5 = m5_atr[m5_idx] if m5_atr[m5_idx] else 0.0005

        sig = None
        if model_name == "AGGRESSIVE":
            sig = try_aggressive_entry(
                price=close, valid_demands=valid_d,
                valid_supplies=valid_s,
                strongest_demand=strongest_d,
                strongest_supply=strongest_s,
                atr_m15=m15_atr[i],
            )
        elif model_name == "NORMAL":
            sig = try_normal_entry(
                price=close, valid_demands=valid_d,
                valid_supplies=valid_s,
                strongest_demand=strongest_d,
                strongest_supply=strongest_s,
                m5_rows_upto=m5_upto, atr_m5=atr_m5,
                atr_m15=m15_atr[i],
            )

        if not sig:
            continue

        # De-duplication: don't re-enter the same zone from the same side
        if sig["zone_id"] == last_zone_id_by_side.get(sig["signal"], -1):
            continue

        lot = calc_lot(sig["entry"], sig["sl"], spread_pips, slippage_pips)
        if lot <= 0:
            continue

        pos = Position(sig["model"], sig["signal"], sig["entry"], sig["sl"],
                       sig["tp"], m15_row["timestamp_utc"], lot, sig["zone_id"])
        open_positions.append(pos)
        last_zone_id_by_side[sig["signal"]] = sig["zone_id"]

    # Report
    wr = (stats["total"]["w"] / stats["total"]["n"] * 100) if stats["total"]["n"] > 0 else 0
    pf = (stats["total"]["gp"] / stats["total"]["gl"]) if stats["total"]["gl"] > 0 else float("inf")

    print(f"\n{'=' * 75}")
    print(f"{model_name} MODEL RESULTS")
    print(f"{'=' * 75}")
    print(f"  Trades: {stats['total']['n']}   wins: {stats['total']['w']}   "
          f"losses: {stats['total']['n'] - stats['total']['w']}")
    print(f"  Win rate: {wr:.2f}%")
    print(f"  Net profit: ${stats['total']['pnl']:.2f}   "
          f"GP: ${stats['total']['gp']:.2f}   GL: ${stats['total']['gl']:.2f}")
    print(f"  Profit factor: {pf:.4f}")
    print(f"  Balance: $100.00 -> ${balance:.2f} ({(balance - 100):+.2f}%)")
    print(f"  Max drawdown: ${max_dd:.2f}")

    print("\n  By side:")
    for sd, d in stats["side"].items():
        w = (d["w"] / d["n"] * 100) if d["n"] > 0 else 0
        p = (d["gp"] / d["gl"]) if d["gl"] > 0 else 99.99
        print(f"    {sd:6s} n={d['n']:<4} win%={w:.1f}   "
              f"net=${d['pnl']:.2f}   PF={p:.2f}")

    print("\n  By session:")
    for ses, d in stats["session"].items():
        w = (d["w"] / d["n"] * 100) if d["n"] > 0 else 0
        p = (d["gp"] / d["gl"]) if d["gl"] > 0 else 99.99
        print(f"    {ses:20s} n={d['n']:<4} win%={w:.1f}   "
              f"net=${d['pnl']:.2f}   PF={p:.2f}")

    print("\n  By exit reason:")
    for r, c in stats["exit_reason"].items():
        print(f"    {r:20s} n={c}")

    print("\n  By month:")
    for m, d in sorted(stats["month"].items()):
        w = (d["w"] / d["n"] * 100) if d["n"] > 0 else 0
        p = (d["gp"] / d["gl"]) if d["gl"] > 0 else 99.99
        print(f"    {m:12s} n={d['n']:<4} win%={w:.1f}   "
              f"net=${d['pnl']:.2f}   PF={p:.2f}")

    return trades_log
                

def save_trades_csv(trades, out_path):
    if not trades:
        print(f"  (no trades to save to {out_path})")
        return
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(trades[0].keys()))
        writer.writeheader()
        writer.writerows(trades)
    print(f"  Saved {len(trades)} trades to {out_path}")


def main():
    parser = argparse.ArgumentParser(description="Supply & Demand Backtest")
    parser.add_argument("--data-dir", default="data/raw")
    parser.add_argument("--spread", type=float, default=DEFAULT_SPREAD_PIPS)
    parser.add_argument("--slippage", type=float, default=DEFAULT_SLIPPAGE_PIPS)
    parser.add_argument("--models", default="aggressive,normal",
                        help="comma-separated: aggressive,normal")
    parser.add_argument("--out-dir", default=".")
    args = parser.parse_args()

    data_path = Path(args.data_dir)
    out_path = Path(args.out_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    print(f"Loading M15 data from {data_path}...")
    m15_file = None
    for c in [data_path / "EURUSD_M15.csv.gz", data_path / "EURUSD_M15.csv"]:
        if c.exists():
            m15_file = c
            break
    if m15_file is None:
        print(f"ERROR: M15 file not found in {data_path}")
        return 1
    m15_rows = load_candles_csv(m15_file, "M15")
    print(f"  M15 candles: {len(m15_rows)}")

    print(f"Loading M5 data from {data_path}...")
    m5_file = None
    for c in [data_path / "EURUSD_M5.csv.gz", data_path / "EURUSD_M5.csv"]:
        if c.exists():
            m5_file = c
            break
    if m5_file is None:
        print(f"ERROR: M5 file not found in {data_path}")
        return 1
    m5_rows = load_candles_csv(m5_file, "M5")
    print(f"  M5 candles: {len(m5_rows)}")

    print("Computing ATRs...")
    m15_atr = compute_atr(m15_rows, 14)
    m5_atr = compute_atr(m5_rows, 14)

    print("Building M15 zones (this may take a minute)...")
    m15_zones = prepare_m15_zones(m15_file)
    print(f"  Zones built: {len(m15_zones)}")
    demand_n = sum(1 for z in m15_zones if z.zone_type == "DEMAND")
    supply_n = sum(1 for z in m15_zones if z.zone_type == "SUPPLY")
    print(f"  Demand zones: {demand_n}, Supply zones: {supply_n}")

    requested = [m.strip().lower() for m in args.models.split(",")]
    all_logs = []

    if "aggressive" in requested:
        logs = run_model("AGGRESSIVE", m15_rows, m15_zones, m5_rows, m5_atr,
                         m15_atr, args.spread, args.slippage)
        save_trades_csv(logs, out_path / "results_aggressive.csv")
        all_logs.extend(logs)

    if "normal" in requested:
        logs = run_model("NORMAL", m15_rows, m15_zones, m5_rows, m5_atr,
                         m15_atr, args.spread, args.slippage)
        save_trades_csv(logs, out_path / "results_normal.csv")
        all_logs.extend(logs)

    print(f"\n{'=' * 75}")
    print(f"TOTAL TRADES (all models): {len(all_logs)}")
    print(f"{'=' * 75}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
                
