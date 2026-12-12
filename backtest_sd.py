"""Backtest for the supplied M15 v2 EURUSD $300 Sniper v8.7 Pine strategy.

Execution model:
- Signals are calculated only after an M15 candle has closed.
- The next available M1 candle OPEN is used for entry (conservative, no look-ahead).
- cTrader OHLC is treated as BID prices. BUY entries pay spread; SELL exits pay spread.
- SL/TP/BE distances are the supplied fixed pip distances.
- If SL and TP are both touched in one M1 candle, SL is assumed first (conservative).
- Breakeven is activated after a completed M1 candle reaches the trigger; it applies
  from the following M1 candle to avoid inventing intrabar price order.
- EOD: the Pine condition becomes true on the M15 candle opening at 21:45 IST;
  this simulator closes at the first M1 open at/after 22:00 IST.

This is a research simulator, not a broker execution guarantee.
"""
from __future__ import annotations

import argparse
import csv
import math
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from sd_zones import load_candles_csv, prepare_timeframe_with_indicators, to_epoch, PIP_SIZE
from entry_engine_sd import check_entry, IST

SPREAD_PIPS_DEFAULT = 1.2
SLIPPAGE_PIPS_DEFAULT = 0.2
INITIAL_BALANCE_DEFAULT = 150.0
MAX_RISK_USD_DEFAULT = 5.0
MIN_LOT_DEFAULT = 0.01
LOT_STEP = 0.01
TP_PIPS = 35
SL_PIPS = 18
BE_TRIGGER_PIPS = 12
COMMISSION_PER_ORDER_DEFAULT = 0.01  # supplied Pine commission_value


def local_dt(epoch: int) -> datetime:
    return datetime.fromtimestamp(epoch, timezone.utc).astimezone(IST)


def floor_lot(value: float) -> float:
    return math.floor((value + 1e-10) / LOT_STEP) * LOT_STEP


def pip_value_per_lot() -> float:
    # EURUSD in a USD-denominated account: approximately $10 per pip per standard lot.
    return 10.0


def choose_lot(max_risk, spread_pips, slippage_pips, commission_per_order,
               fixed_lot=None):
    """Choose a 0.01-step lot size whose estimated stop loss is <= max_risk."""
    risk_pips = SL_PIPS + spread_pips + slippage_pips
    per_lot_risk = risk_pips * pip_value_per_lot() + 2.0 * commission_per_order
    if per_lot_risk <= 0:
        return 0.0
    if fixed_lot is not None:
        lot = round(float(fixed_lot) / LOT_STEP) * LOT_STEP
        estimated = per_lot_risk * lot
        return lot if lot >= MIN_LOT_DEFAULT and estimated <= max_risk + 1e-9 else 0.0

    lot = floor_lot(max_risk / per_lot_risk)
    return lot if lot >= MIN_LOT_DEFAULT else 0.0


class Position:
    def __init__(self, side, entry, sl, tp, entry_epoch, lot, signal_epoch):
        self.side = side
        self.entry = entry
        self.sl = sl
        self.initial_sl = sl
        self.tp = tp
        self.entry_epoch = entry_epoch
        self.signal_epoch = signal_epoch
        self.lot = lot
        self.be_armed = False
        self.exit_price = None
        self.exit_reason = None
        self.exit_epoch = None


def pnl_usd(side, entry, exit_price, lot, commission_per_order):
    units = 100000.0 * lot
    gross = ((exit_price - entry) * units if side == "BUY"
             else (entry - exit_price) * units)
    return gross - (2.0 * commission_per_order)


def _write_trades(path, trades):
    fields = [
        "side", "signal_time_utc", "entry_time_utc", "exit_time_utc",
        "entry", "initial_sl", "final_sl", "tp", "exit_price", "lot",
        "exit_reason", "pnl_usd",
    ]
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(trades)


def run_backtest(m1_rows, m15_rows, *, initial_balance, spread_pips,
                 slippage_pips, max_risk_usd, commission_per_order,
                 lookback_days, fixed_lot=None, output_csv="m15_v2_trades.csv"):
    if not m1_rows or not m15_rows:
        raise ValueError("M1 and M15 candle data are both required.")

    print("Calculating indicators on M15 candles...")
    prepare_timeframe_with_indicators(m15_rows)

    m1_epochs = [to_epoch(r["timestamp_utc"]) for r in m1_rows]
    m15_epochs = [to_epoch(r["timestamp_utc"]) for r in m15_rows]

    # Validate that data is strictly chronological after loader normalization.
    if any(b <= a for a, b in zip(m1_epochs, m1_epochs[1:])):
        raise ValueError("M1 timestamps are not strictly increasing.")
    if any(b <= a for a, b in zip(m15_epochs, m15_epochs[1:])):
        raise ValueError("M15 timestamps are not strictly increasing.")

    data_end = m1_epochs[-1] + 60
    start_epoch = data_end - lookback_days * 86400
    m1_start_index = next((i for i, t in enumerate(m1_epochs) if t >= start_epoch), 0)

    # Map each completed M15 signal to its close epoch. This avoids using an
    # M15 candle before its close and avoids peeking into the next M15 candle.
    signals_by_close = {}
    counters = defaultdict(int)
    for index, row in enumerate(m15_rows):
        bar_open = m15_epochs[index]
        bar_close = bar_open + 900
        if bar_close < start_epoch or bar_close > data_end:
            continue
        signal = check_entry(m15_row=row, counters=counters)
        if signal is not None:
            signals_by_close[bar_close] = {
                **signal,
                "signal_epoch": bar_close,
                "signal_bar_epoch": bar_open,
            }

    balance = float(initial_balance)
    peak_balance = balance
    max_drawdown = 0.0
    open_position = None
    trades = []
    traded_ist_days = set()
    monthly = defaultdict(lambda: {"trades": 0, "wins": 0, "pnl": 0.0})
    exit_counts = defaultdict(int)
    gross_profit = 0.0
    gross_loss = 0.0
    wins = 0
    skipped_risk = 0
    spread = spread_pips * PIP_SIZE
    slippage = slippage_pips * PIP_SIZE
    half_spread = spread / 2.0
    eod_close_epochs = set()

    print(f"Backtesting {len(m1_rows) - m1_start_index:,} M1 candles "
          f"against {len(m15_rows):,} M15 candles...")

    for i in range(m1_start_index, len(m1_rows)):
        row = m1_rows[i]
        epoch = m1_epochs[i]
        local = local_dt(epoch)
        month_key = local.strftime("%Y-%m")

        # A Pine isEOD bar starts at 21:45 IST and is closed at 22:00 IST.
        if local.hour == 22 and local.minute == 0 and open_position is not None:
            pos = open_position
            # At the 22:00 M1 open, use the bid open for BUY and ask open for SELL.
            exit_price = row["open"] if pos.side == "BUY" else row["open"] + spread
            pos.exit_price = exit_price
            pos.exit_reason = "EOD"
            pos.exit_epoch = epoch
            trade_pnl = pnl_usd(pos.side, pos.entry, exit_price, pos.lot,
                                commission_per_order)
            balance += trade_pnl
            _record_trade(pos, trade_pnl, trades, monthly, exit_counts,
                          month_key, local, gross_profit_loss=None)
            if trade_pnl > 0:
                wins += 1
                gross_profit += trade_pnl
            else:
                gross_loss += abs(trade_pnl)
            open_position = None

        # Manage an existing trade using M1 BID OHLC; spread is added to SELL exits.
        if open_position is not None:
            pos = open_position
            if pos.side == "BUY":
                stop_hit = row["low"] <= pos.sl
                target_hit = row["high"] >= pos.tp
                if stop_hit:  # stop first if both boundaries occur in this M1 candle
                    pos.exit_price = pos.sl - slippage
                    pos.exit_reason = "BREAKEVEN" if pos.be_armed else "STOP_LOSS"
                elif target_hit:
                    pos.exit_price = pos.tp - slippage
                    pos.exit_reason = "TAKE_PROFIT"
                else:
                    if not pos.be_armed and row["high"] >= pos.entry + BE_TRIGGER_PIPS * PIP_SIZE:
                        pos.be_armed = True
                        pos.sl = pos.entry
            else:
                ask_high = row["high"] + spread
                ask_low = row["low"] + spread
                stop_hit = ask_high >= pos.sl
                target_hit = ask_low <= pos.tp
                if stop_hit:
                    pos.exit_price = pos.sl + slippage
                    pos.exit_reason = "BREAKEVEN" if pos.be_armed else "STOP_LOSS"
                elif target_hit:
                    pos.exit_price = pos.tp + slippage
                    pos.exit_reason = "TAKE_PROFIT"
                else:
                    if not pos.be_armed and (pos.entry - ask_low) >= BE_TRIGGER_PIPS * PIP_SIZE:
                        pos.be_armed = True
                        pos.sl = pos.entry

            if pos.exit_reason:
                pos.exit_epoch = epoch
                trade_pnl = pnl_usd(pos.side, pos.entry, pos.exit_price, pos.lot,
                                    commission_per_order)
                balance += trade_pnl
                exit_month = local.strftime("%Y-%m")
                _record_trade(pos, trade_pnl, trades, monthly, exit_counts,
                              exit_month, local, gross_profit_loss=None)
                if trade_pnl > 0:
                    wins += 1
                    gross_profit += trade_pnl
                else:
                    gross_loss += abs(trade_pnl)
                open_position = None

        peak_balance = max(peak_balance, balance)
        max_drawdown = max(max_drawdown, peak_balance - balance)

        # Only act on a signal once the corresponding M15 bar has fully closed.
        if open_position is None and epoch in signals_by_close:
            sig = signals_by_close[epoch]
            signal_local = local_dt(sig["signal_bar_epoch"])
            signal_day = signal_local.date()
            if signal_day not in traded_ist_days:
                lot = choose_lot(
                    max_risk_usd, spread_pips, slippage_pips,
                    commission_per_order, fixed_lot=fixed_lot,
                )
                if lot <= 0:
                    skipped_risk += 1
                else:
                    # M1 OHLC is treated as BID. BUY pays full spread; SELL enters at BID.
                    if sig["signal"] == "BUY":
                        entry = row["open"] + spread + slippage
                        sl = entry - SL_PIPS * PIP_SIZE
                        tp = entry + TP_PIPS * PIP_SIZE
                    else:
                        entry = row["open"] - slippage
                        sl = entry + SL_PIPS * PIP_SIZE
                        tp = entry - TP_PIPS * PIP_SIZE

                    open_position = Position(
                        sig["signal"], entry, sl, tp, epoch, lot, sig["signal_epoch"]
                    )
                    traded_ist_days.add(signal_day)

    # Close any still-open position at the last available M1 close.
    if open_position is not None:
        pos = open_position
        last = m1_rows[-1]
        exit_price = last["close"] if pos.side == "BUY" else last["close"] + spread
        pos.exit_price = exit_price
        pos.exit_reason = "DATA_END"
        pos.exit_epoch = m1_epochs[-1] + 60
        trade_pnl = pnl_usd(pos.side, pos.entry, exit_price, pos.lot,
                            commission_per_order)
        balance += trade_pnl
        last_local = local_dt(pos.exit_epoch)
        _record_trade(pos, trade_pnl, trades, monthly, exit_counts,
                      last_local.strftime("%Y-%m"), last_local, gross_profit_loss=None)
        if trade_pnl > 0:
            wins += 1
            gross_profit += trade_pnl
        else:
            gross_loss += abs(trade_pnl)

    _write_trades(output_csv, trades)
    n = len(trades)
    net = balance - initial_balance
    win_rate = (wins / n * 100.0) if n else 0.0
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (
        float("inf") if gross_profit > 0 else 0.0
    )

    print("\n" + "=" * 68)
    print("M15 v2 EURUSD $300 SNIPER v8.7 — BACKTEST")
    print("=" * 68)
    print(f"Period:          {lookback_days} days (available data permitting)")
    print(f"Initial balance: ${initial_balance:.2f}")
    print(f"Final balance:   ${balance:.2f}")
    print(f"Net P/L:         ${net:+.2f} ({net / initial_balance * 100:+.2f}%)")
    print(f"Trades:          {n} | Wins: {wins} | Losses/BE: {n - wins}")
    print(f"Win rate:        {win_rate:.2f}%")
    print(f"Profit factor:   {profit_factor:.3f}")
    print(f"Max drawdown:    ${max_drawdown:.2f}")
    print(f"Costs: spread={spread_pips:.2f} pips, slippage={slippage_pips:.2f} pips, "
          f"commission=${commission_per_order:.3f}/order")
    print(f"Risk cap:        ${max_risk_usd:.2f} | Lot: "
          f"{'auto' if fixed_lot is None else f'{fixed_lot:.2f} fixed'}")
    print(f"Signals skipped by risk/lot constraints: {skipped_risk}")
    print(f"Trades CSV:      {Path(output_csv).resolve()}")

    print("\nExit reasons:")
    for reason, count in sorted(exit_counts.items()):
        print(f"  {reason:14s} {count}")

    print("\nMonthly results:")
    for month, stats in sorted(monthly.items()):
        print(f"  {month}: trades={stats['trades']:3d}, wins={stats['wins']:3d}, "
              f"net=${stats['pnl']:+.2f}")

    print("\nSignal diagnostics:")
    for key, value in sorted(counters.items()):
        print(f"  {key:24s} {value}")

    return {
        "trades": n, "wins": wins, "net_pnl": net,
        "profit_factor": profit_factor, "max_drawdown": max_drawdown,
        "final_balance": balance,
    }


def _record_trade(pos, trade_pnl, trades, monthly, exit_counts,
                  month_key, exit_local, gross_profit_loss=None):
    signal_time = datetime.fromtimestamp(pos.signal_epoch, timezone.utc).isoformat()
    entry_time = datetime.fromtimestamp(pos.entry_epoch, timezone.utc).isoformat()
    exit_time = datetime.fromtimestamp(pos.exit_epoch, timezone.utc).isoformat()
    trades.append({
        "side": pos.side,
        "signal_time_utc": signal_time,
        "entry_time_utc": entry_time,
        "exit_time_utc": exit_time,
        "entry": f"{pos.entry:.5f}",
        "initial_sl": f"{pos.initial_sl:.5f}",
        "final_sl": f"{pos.sl:.5f}",
        "tp": f"{pos.tp:.5f}",
        "exit_price": f"{pos.exit_price:.5f}",
        "lot": f"{pos.lot:.2f}",
        "exit_reason": pos.exit_reason,
        "pnl_usd": f"{trade_pnl:.4f}",
    })
    monthly[month_key]["trades"] += 1
    monthly[month_key]["pnl"] += trade_pnl
    if trade_pnl > 0:
        monthly[month_key]["wins"] += 1
    exit_counts[pos.exit_reason] += 1


def main():
    parser = argparse.ArgumentParser(
        description="Backtest the supplied M15 v2 EURUSD Sniper strategy."
    )
    parser.add_argument("--data-dir", default="data/raw")
    parser.add_argument("--initial-balance", type=float, default=INITIAL_BALANCE_DEFAULT)
    parser.add_argument("--lookback-days", type=int, default=730,
                        help="Use 730 to test approximately two years (Pine default is 90).")
    parser.add_argument("--spread", type=float, default=SPREAD_PIPS_DEFAULT)
    parser.add_argument("--slippage", type=float, default=SLIPPAGE_PIPS_DEFAULT)
    parser.add_argument("--max-risk", type=float, default=MAX_RISK_USD_DEFAULT)
    parser.add_argument("--commission-per-order", type=float,
                        default=COMMISSION_PER_ORDER_DEFAULT)
    parser.add_argument("--lot", type=float, default=None,
                        help="Optional fixed lot; rejected if estimated stop risk exceeds max-risk.")
    parser.add_argument("--output", default="m15_v2_trades.csv")
    args = parser.parse_args()

    if args.initial_balance <= 0 or args.lookback_days <= 0:
        parser.error("initial-balance and lookback-days must be positive.")
    if min(args.spread, args.slippage, args.max_risk, args.commission_per_order) < 0:
        parser.error("spread, slippage, max-risk and commission cannot be negative.")
    if args.max_risk <= 0:
        parser.error("--max-risk must be greater than zero.")

    data_dir = Path(args.data_dir)
    print(f"Loading data from {data_dir}...")
    m1 = load_candles_csv(data_dir / "EURUSD_M1.csv.gz", "M1")
    m15 = load_candles_csv(data_dir / "EURUSD_M15.csv.gz", "M15")
    print(f"Loaded M1={len(m1):,}; M15={len(m15):,}")
    run_backtest(
        m1, m15,
        initial_balance=args.initial_balance,
        spread_pips=args.spread,
        slippage_pips=args.slippage,
        max_risk_usd=args.max_risk,
        commission_per_order=args.commission_per_order,
        lookback_days=args.lookback_days,
        fixed_lot=args.lot,
        output_csv=args.output,
    )


if __name__ == "__main__":
    main()
