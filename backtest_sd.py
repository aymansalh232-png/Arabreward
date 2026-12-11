"""backtest_sd.py - Mean Reversion Backtest (EURUSD M5 + H1 filter)."""
from __future__ import annotations

import argparse
import sys
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from sd_zones import (
    load_candles_csv, prepare_timeframe_with_indicators, PIP_SIZE,
)
from entry_engine_sd import check_entry


SPREAD_PIPS = 1.2
SLIPPAGE_PIPS = 0.2
MAX_RISK_USD = 5.0
MIN_LOT = 0.01
MAX_LOT = 0.10
MAX_TRADES_PER_DAY = 2
COMMISSION_PER_LOT = 6.0
MAX_OPEN = 1


class Position:
    def __init__(self, side, entry, sl, tp, entry_time, lot):
        self.side = side
        self.entry = entry
        self.sl = sl
        self.tp = tp
        self.entry_time = entry_time
        self.lot = lot
        self.exit_price = None
        self.exit_reason = None
        self.pnl = 0.0


def calc_pnl(side, entry, exit_price, lot):
    mult = 100000 * lot
    gross = (exit_price - entry) * mult if side == "BUY" else (entry - exit_price) * mult
    return gross - COMMISSION_PER_LOT * lot


def calc_lot(entry, sl, spread, slippage):
    risk_price = abs(entry - sl)
    if risk_price <= 0:
        return 0.0
    risk_pips = risk_price / PIP_SIZE + spread + slippage
    if risk_pips > 60:
        return 0.0
    rpl = risk_pips * 10.0
    lot = MAX_RISK_USD / rpl
    lot = int(lot * 100) / 100.0
    if lot < MIN_LOT:
        return 0.0
    return min(lot, MAX_LOT)


def get_session(hour):
    if 0 <= hour < 7: return "ASIA"
    if 7 <= hour < 12: return "LONDON"
    if 12 <= hour < 16: return "LONDON_NY_OVERLAP"
    return "NEW_YORK"


def run_backtest(m5_rows, h1_rows, m1_rows):
    spread = SPREAD_PIPS * PIP_SIZE
    slippage = SLIPPAGE_PIPS * PIP_SIZE

    print("Computing indicators...")
    prepare_timeframe_with_indicators(m5_rows)
    prepare_timeframe_with_indicators(h1_rows)

    h1_epochs = []
    for r in h1_rows:
        h1_epochs.append(int(datetime.fromisoformat(
            r["timestamp_utc"].replace("Z", "+00:00")).timestamp()) + 3600)

    m1_epochs = []
    for r in m1_rows:
        m1_epochs.append(int(datetime.fromisoformat(
            r["timestamp_utc"].replace("Z", "+00:00")).timestamp()) + 60)

    balance = 100.0
    peak = 100.0
    max_dd = 0.0
    open_pos = None
    trades_today = defaultdict(int)
    daily_pnl = defaultdict(float)

    stats = {
        "total": {"n": 0, "w": 0, "pnl": 0.0, "gp": 0.0, "gl": 0.0},
        "side": defaultdict(lambda: {"n": 0, "w": 0, "pnl": 0.0, "gp": 0.0, "gl": 0.0}),
        "session": defaultdict(lambda: {"n": 0, "w": 0, "pnl": 0.0, "gp": 0.0, "gl": 0.0}),
        "month": defaultdict(lambda: {"n": 0, "w": 0, "pnl": 0.0, "gp": 0.0, "gl": 0.0}),
        "exit_reason": defaultdict(int),
    }

    for i, m5_row in enumerate(m5_rows):
        if i % 10000 == 0 and i > 0:
            print(f"  ... candle {i}/{len(m5_rows)} ...")
        if i < 250:
            continue
        if m5_row.get("ema_200") is None or m5_row.get("atr_14") is None:
            continue

        dt = datetime.fromisoformat(m5_row["timestamp_utc"].replace("Z", "+00:00"))
        epoch = int(dt.timestamp()) + 300
        day = dt.strftime("%Y-%m-%d")
        month = dt.strftime("%Y-%m")
        hour = dt.hour
        close = m5_row["close"]

        if balance < 20.0:
            print("  Balance too low, stopping.")
            break

        # --- manage open position via M1 ---
        if open_pos is not None:
            m5_start = epoch - 300
            i_s = bisect_left(m1_epochs, m5_start)
            i_e = bisect_right(m1_epochs, epoch)
            for k in range(i_s, i_e):
                m1r = m1_rows[k]
                if open_pos.side == "BUY":
                    if m1r["low"] <= open_pos.sl:
                        open_pos.exit_price = open_pos.sl - slippage
                        open_pos.exit_reason = "STOP_LOSS"
                        break
                    if m1r["high"] >= open_pos.tp:
                        open_pos.exit_price = open_pos.tp
                        open_pos.exit_reason = "TAKE_PROFIT"
                        break
                else:
                    if m1r["high"] >= open_pos.sl:
                        open_pos.exit_price = open_pos.sl + spread + slippage
                        open_pos.exit_reason = "STOP_LOSS"
                        break
                    if m1r["low"] <= open_pos.tp:
                        open_pos.exit_price = open_pos.tp - spread
                        open_pos.exit_reason = "TAKE_PROFIT"
                        break

            if not open_pos.exit_reason and hour >= 17:
                open_pos.exit_price = close
                open_pos.exit_reason = "TIME_EXIT"

            if open_pos.exit_reason:
                pnl = calc_pnl(open_pos.side, open_pos.entry,
                               open_pos.exit_price, open_pos.lot)
                balance += pnl
                daily_pnl[day] += pnl
                is_win = pnl > 0
                for key, val in [("side", open_pos.side),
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
                stats["exit_reason"][open_pos.exit_reason] += 1
                stats["total"]["n"] += 1
                if is_win:
                    stats["total"]["w"] += 1
                    stats["total"]["gp"] += pnl
                else:
                    stats["total"]["gl"] += abs(pnl)
                stats["total"]["pnl"] += pnl
                open_pos = None

        if balance > peak:
            peak = balance
        dd = peak - balance
        if dd > max_dd:
            max_dd = dd

        # --- entry logic ---
        if open_pos is not None:
            continue
        if trades_today[day] >= MAX_TRADES_PER_DAY:
            continue
        if daily_pnl[day] <= -MAX_RISK_USD * 2:
            continue

        h1_idx = bisect_right(h1_epochs, epoch) - 1
        if h1_idx < 0:
            continue
        h1_ema = h1_rows[h1_idx].get("ema_200")
        if h1_ema is None:
            continue

        sig = check_entry(
            m5_row=m5_row, prev_m5_row=m5_rows[i - 1],
            h1_ema200=h1_ema, current_hour=hour,
        )
        if sig is None:
            continue

        lot = calc_lot(sig["entry"], sig["sl"], SPREAD_PIPS, SLIPPAGE_PIPS)
        if lot <= 0:
            continue

        if sig["signal"] == "BUY":
            entry_adj = sig["entry"] + spread + slippage
        else:
            entry_adj = sig["entry"] - slippage

        open_pos = Position(
            sig["signal"], entry_adj, sig["sl"], sig["tp"],
            m5_row["timestamp_utc"], lot,
        )
        trades_today[day] += 1

    n = stats["total"]["n"]
    w = stats["total"]["w"]
    wr = (w / n * 100) if n > 0 else 0
    pf = (stats["total"]["gp"] / stats["total"]["gl"]) if stats["total"]["gl"] > 0 else float("inf")

    print("\n" + "=" * 75)
    print("MEAN REVERSION SCALPING (3 Indicators) - BACKTEST RESULTS")
    print("=" * 75)
    print(f"  Trades: {n}   wins: {w}   losses: {n - w}")
    print(f"  Win rate: {wr:.2f}%")
    print(f"  Net profit: ${stats['total']['pnl']:.2f}   "
          f"GP: ${stats['total']['gp']:.2f}   GL: ${stats['total']['gl']:.2f}")
    print(f"  Profit factor: {pf:.4f}")
    print(f"  Balance: $100.00 -> ${balance:.2f} ({(balance - 100):+.2f}%)")
    print(f"  Max drawdown: ${max_dd:.2f}")

    print("\n  By side:")
    for sd, d in stats["side"].items():
        ww = (d["w"] / d["n"] * 100) if d["n"] > 0 else 0
        pp = (d["gp"] / d["gl"]) if d["gl"] > 0 else 99.99
        print(f"    {sd:6s} n={d['n']:<4} win%={ww:.1f}   net=${d['pnl']:.2f}   PF={pp:.2f}")

    print("\n  By session:")
    for ses, d in stats["session"].items():
        ww = (d["w"] / d["n"] * 100) if d["n"] > 0 else 0
        pp = (d["gp"] / d["gl"]) if d["gl"] > 0 else 99.99
        print(f"    {ses:20s} n={d['n']:<4} win%={ww:.1f}   net=${d['pnl']:.2f}   PF={pp:.2f}")

    print("\n  By exit reason:")
    for r, c in stats["exit_reason"].items():
        print(f"    {r:20s} n={c}")

    print("\n  By month:")
    for m, d in sorted(stats["month"].items()):
        ww = (d["w"] / d["n"] * 100) if d["n"] > 0 else 0
        pp = (d["gp"] / d["gl"]) if d["gl"] > 0 else 99.99
        print(f"    {m:12s} n={d['n']:<4} win%={ww:.1f}   net=${d['pnl']:.2f}   PF={pp:.2f}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", default="data/raw")
    parser.add_argument("--models", default="")  # accepted for compatibility
    parser.add_argument("--spread", type=float, default=SPREAD_PIPS)
    parser.add_argument("--slippage", type=float, default=SLIPPAGE_PIPS)
    args = parser.parse_args()

    data_path = Path(args.data_dir)
    print(f"Loading data from {data_path}...")
    m5_rows = load_candles_csv(data_path / "EURUSD_M5.csv.gz", "M5")
    h1_rows = load_candles_csv(data_path / "EURUSD_H1.csv.gz", "H1")
    m1_rows = load_candles_csv(data_path / "EURUSD_M1.csv.gz", "M1")
    print(f"  M5: {len(m5_rows)}, H1: {len(h1_rows)}, M1: {len(m1_rows)}")

    run_backtest(m5_rows, h1_rows, m1_rows)
    return 0


if __name__ == "__main__":
    sys.exit(main())
