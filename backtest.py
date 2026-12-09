"""AYMAN EURUSD V1 - historical backtest engine.

Flow for every closed M1 candle k while NO trade is open:
    1. strategy.StrategyPipeline.evaluate_m1_index(k)  -> BUY / SELL / WAIT
       (uses only candles fully closed at the close of M1 candle k)
    2. On BUY/SELL the trade is PLANNED from structure known at that moment
       and checked by risk_manager.calculate_trade_risk
       (technical stop, USD loss cap, net reward:risk after costs).
    3. If approved, the order is filled at the OPEN of M1 candle k+1 (never at
       the signal candle's own prices) and simulated candle by candle.

Price model (important)
-----------------------
* The candles are treated as BID prices (the cTrader trend-bar convention is
  to be confirmed from data_utils.py; keep this in mind when reading results).
  ASK = BID + spread. The spread is a constant chosen by the caller; the data
  contains no historical spread, so several scenarios should always be run.
* BUY  : enters at ask (open + spread + slippage). Stop triggers when BID low
         <= stop. Target triggers when BID high >= target.
* SELL : enters at bid (open - slippage). Stop triggers when ASK high
         (high + spread) >= stop. Target triggers when ASK low (low + spread)
         <= target.
* Slippage is charged against the trader on EVERY fill (entry, stop, target,
  time exit), matching the cost model inside risk_manager.
* If stop and target are both touched inside the same M1 candle, the STOP is
  assumed to have happened first (conservative).
* If a candle opens beyond the stop (gap), the fill is at that open (worse than
  the stop), not at the stop.
* A target is never filled at a better price than the target.
* Exit by time after MAX_HOLDING_MINUTES (strategy_config) at the next candle open.
* Market-close protection: a break of at least session_break_minutes between two
  consecutive M1 candles (weekend, holiday, data outage) ends a trading session.
  The schedule of such breaks is public calendar information, so using it is not
  look-ahead (it uses candle times only, never prices). No trade is opened if less
  than max_holding_minutes + close_buffer_minutes remain in the session, and a
  trade still open on the last candle of a session is closed there (SESSION_END).
  This stops positions from being carried across the weekend gap.
* Only one trade at a time. The next signal can be evaluated at the close of
  the candle in which the previous trade exited.
* Not modelled: swap/rollover, margin and leverage limits, requotes, partial
  fills, and variable spread. Commission is whatever BacktestConfig says
  (0.0 matches the account description given by the user; verify it).

Stop and target selection (a first testable design, not a proven edge)
----------------------------------------------------------------------
* Invalidation (stop reference): BUY -> M15 last confirmed swing low (or the
  M15 sweep candle's low if the last M15 candle swept a low, whichever is
  lower); SELL mirrored. A buffer of stop_buffer_atr_mult x M15 ATR(14) is
  added beyond it. The stop is never tightened to fit the USD cap; if the
  technical stop needs more than the cap at the minimum lot, the trade is
  rejected.
* Target candidates: nearest M15 and H1 confirmed swing level beyond entry
  (liquidity / structure). With target_selection="first_valid" the nearest
  candidate that passes the risk checks is used; with "nearest" only the
  nearest is tried.
* The lot size comes from risk_manager (largest safe size up to max_lot).
  max_lot defaults to 0.01 because the capital is small and margin/leverage
  are not modelled; raise it only after checking margin on the real account.

This module is a research tool. Nothing here places a real order, and a
backtest result is not a claim of profitability.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import sys
import tempfile
from bisect import bisect_left, bisect_right
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

import strategy_config as cfg
from risk_manager import MAX_ALLOWED_LOSS_USD, calculate_trade_risk
from strategy import (
    TIMEFRAME_SECONDS,
    StrategyOptions,
    StrategyPipeline,
    _iso,
    _synthetic_candles,
    _to_epoch,
)

M1_SECONDS = TIMEFRAME_SECONDS["M1"]
_TARGET_SELECTIONS = ("first_valid", "nearest")

TRADE_FIELDS = (
    "trade_id", "side", "signal_time_utc", "entry_time_utc", "entry_reference_price",
    "entry_price", "stop_price", "invalidation_price", "target_price", "target_source",
    "lots", "units", "exit_time_utc", "exit_price", "exit_reason", "exit_gap",
    "holding_minutes", "planned_risk_usd", "planned_net_reward_risk",
    "gross_pnl_usd", "cost_usd", "net_pnl_usd", "r_multiple", "balance_after_usd",
    "signal_score", "spread_pips", "slippage_pips", "reasons",
)


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class BacktestConfig:
    """Trading-cost and execution settings.

    spread_pips has NO default on purpose: the data has no spread history and
    a zero-cost backtest is forbidden by the project rules, so the caller must
    state the value being tested.
    """

    spread_pips: float
    slippage_per_side_pips: float = 0.2      # conservative placeholder, not a broker value
    commission_per_lot_per_side_usd: float = 0.0
    units_per_lot: int = 100_000             # 0.01 lot = 1,000 units (confirmed by the user)
    pip_size: float = 0.0001
    min_lot: float = cfg.MIN_LOT_SIZE
    lot_step: float = 0.01
    max_lot: float = 0.01
    max_loss_usd: float = cfg.MAX_LOSS_USD_PER_TRADE
    min_net_reward_risk: float = cfg.MIN_NET_REWARD_RISK
    stop_buffer_atr_mult: float = 0.20       # of M15 ATR(14); untested starting value
    max_holding_minutes: int = cfg.MAX_HOLDING_MINUTES
    max_entry_distance_atr: float = 0.50     # of M1 ATR(14), reference close vs real fill
    starting_balance_usd: float = 100.0      # low end of the 100-150 USD target
    target_selection: str = "first_valid"
    session_break_minutes: int = 60           # gap between M1 candles that ends a session
    close_buffer_minutes: int = 5             # extra margin before the session end

    def __post_init__(self) -> None:
        if not cfg.REQUIRE_TRADING_COST_MODEL:
            raise RuntimeError("strategy_config.REQUIRE_TRADING_COST_MODEL must stay True")
        if not self.spread_pips > 0:
            raise ValueError("spread_pips must be > 0 (a zero-spread backtest is not allowed)")
        if self.slippage_per_side_pips < 0:
            raise ValueError("slippage_per_side_pips cannot be negative")
        if self.commission_per_lot_per_side_usd < 0:
            raise ValueError("commission_per_lot_per_side_usd cannot be negative")
        if self.units_per_lot <= 0 or self.pip_size <= 0:
            raise ValueError("units_per_lot and pip_size must be > 0")
        if self.min_lot <= 0 or self.lot_step <= 0 or self.max_lot < self.min_lot:
            raise ValueError("lot settings are invalid")
        if not 0 < self.max_loss_usd <= MAX_ALLOWED_LOSS_USD:
            raise ValueError(f"max_loss_usd must be in (0, {MAX_ALLOWED_LOSS_USD}]")
        if self.min_net_reward_risk <= 0:
            raise ValueError("min_net_reward_risk must be > 0")
        if self.stop_buffer_atr_mult < 0 or self.max_entry_distance_atr < 0:
            raise ValueError("ATR multipliers cannot be negative")
        if isinstance(self.max_holding_minutes, bool) or not isinstance(self.max_holding_minutes, int) \
                or self.max_holding_minutes < 1:
            raise ValueError("max_holding_minutes must be an integer >= 1")
        if self.starting_balance_usd <= 0:
            raise ValueError("starting_balance_usd must be > 0")
        for name in ("session_break_minutes", "close_buffer_minutes"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be an integer >= 0")
        if self.session_break_minutes < 1:
            raise ValueError("session_break_minutes must be >= 1")
        if self.target_selection not in _TARGET_SELECTIONS:
            raise ValueError(f"target_selection must be one of {_TARGET_SELECTIONS}")

    @property
    def spread_price(self) -> float:
        return self.spread_pips * self.pip_size

    @property
    def slippage_price(self) -> float:
        return self.slippage_per_side_pips * self.pip_size


# --------------------------------------------------------------------------
# Trade simulation (pure function, no strategy logic)
# --------------------------------------------------------------------------
def simulate_trade(
    *,
    side: str,
    rows: Sequence[Mapping[str, Any]],
    open_epochs: Sequence[int],
    entry_index: int,
    last_index: int,
    stop_price: float,
    target_price: float,
    lots: float,
    config: BacktestConfig,
    session_end_epoch: int | None = None,
) -> dict[str, Any]:
    """Simulate one trade on M1 bid candles, entering at the OPEN of rows[entry_index].

    If session_end_epoch is given, a trade still open on the candle that closes at
    that time is closed there at its close (SESSION_END), after stop/target checks.
    """
    direction = side.upper()
    if direction not in ("BUY", "SELL"):
        raise ValueError("side must be BUY or SELL")
    if not 0 <= entry_index <= last_index < len(rows):
        raise ValueError("entry_index/last_index are out of range")
    buy = direction == "BUY"
    spread = config.spread_price
    slip = config.slippage_price
    units = lots * config.units_per_lot

    entry_open = float(rows[entry_index]["open"])
    entry_fill = entry_open + spread + slip if buy else entry_open - slip
    time_limit = open_epochs[entry_index] + config.max_holding_minutes * 60

    def finish(index: int, epoch: int, reason: str, fill: float, gap: bool) -> dict[str, Any]:
        price_pnl = (fill - entry_fill) * units if buy else (entry_fill - fill) * units
        commission = 2.0 * lots * config.commission_per_lot_per_side_usd
        cost = units * (spread + 2.0 * slip) + commission
        net = price_pnl - commission
        return {
            "entry_fill": entry_fill,
            "exit_fill": fill,
            "exit_index": index,
            "exit_epoch": epoch,
            "exit_reason": reason,
            "exit_gap": gap,
            "net_pnl_usd": net,
            "cost_usd": cost,
            "gross_pnl_usd": net + cost,
            "entry_epoch": open_epochs[entry_index],
        }

    for i in range(entry_index, last_index + 1):
        row = rows[i]
        o, h, low = float(row["open"]), float(row["high"]), float(row["low"])
        opened = open_epochs[i]

        if i > entry_index:
            if buy:
                gap_stop = o <= stop_price
                open_fill = o - slip
            else:
                gap_stop = o + spread >= stop_price
                open_fill = o + spread + slip
            if gap_stop:
                return finish(i, opened, "STOP_LOSS", open_fill, True)
            if opened >= time_limit:
                return finish(i, opened, "TIME_EXIT", open_fill, False)

        if buy:
            if low <= stop_price:
                return finish(i, opened + M1_SECONDS, "STOP_LOSS", stop_price - slip, False)
            if h >= target_price:
                return finish(i, opened + M1_SECONDS, "TAKE_PROFIT", target_price - slip, False)
        else:
            if h + spread >= stop_price:
                return finish(i, opened + M1_SECONDS, "STOP_LOSS", stop_price + slip, False)
            if low + spread <= target_price:
                return finish(i, opened + M1_SECONDS, "TAKE_PROFIT", target_price + slip, False)
        if session_end_epoch is not None and opened + M1_SECONDS >= session_end_epoch:
            close_price = float(row["close"])
            session_fill = close_price - slip if buy else close_price + spread + slip
            return finish(i, opened + M1_SECONDS, "SESSION_END", session_fill, False)

    close = float(rows[last_index]["close"])
    fill = close - slip if buy else close + spread + slip
    return finish(last_index, open_epochs[last_index] + M1_SECONDS, "END_OF_PERIOD", fill, False)


# --------------------------------------------------------------------------
# Trade planning (stop / target from structure known at signal time)
# --------------------------------------------------------------------------
def _num(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _plan_entry(
    *,
    side: str,
    entry_bid: float,
    reference_price: float,
    m1_atr: float | None,
    m15_row: Mapping[str, Any],
    h1_row: Mapping[str, Any],
    config: BacktestConfig,
) -> tuple[dict[str, Any] | None, str | None]:
    """Return (plan, None) when approved, otherwise (None, rejection_reason)."""
    atr15 = _num(m15_row.get("atr_14"))
    if atr15 is None or atr15 <= 0:
        return None, "NO_M15_ATR"
    if m1_atr is None or m1_atr <= 0:
        return None, "NO_M1_ATR"
    if abs(entry_bid - reference_price) > config.max_entry_distance_atr * m1_atr:
        return None, "ENTRY_MOVED_AWAY"

    sweep = str(m15_row.get("liquidity_sweep") or "").upper()
    m15_low, m15_high = _num(m15_row.get("low")), _num(m15_row.get("high"))
    if side == "BUY":
        invalidation = _num(m15_row.get("last_swing_low"))
        if sweep == "SWEEP_LOW" and m15_low is not None:
            invalidation = m15_low if invalidation is None else min(invalidation, m15_low)
        raw = [(_num(m15_row.get("last_swing_high")), "M15_SWING_HIGH"),
               (_num(h1_row.get("last_swing_high")), "H1_SWING_HIGH")]
        candidates = sorted({lvl: lab for lvl, lab in reversed(raw)
                             if lvl is not None and lvl > entry_bid}.items())
    else:
        invalidation = _num(m15_row.get("last_swing_high"))
        if sweep == "SWEEP_HIGH" and m15_high is not None:
            invalidation = m15_high if invalidation is None else max(invalidation, m15_high)
        raw = [(_num(m15_row.get("last_swing_low")), "M15_SWING_LOW"),
               (_num(h1_row.get("last_swing_low")), "H1_SWING_LOW")]
        candidates = sorted({lvl: lab for lvl, lab in reversed(raw)
                             if lvl is not None and lvl < entry_bid}.items(), reverse=True)

    if invalidation is None:
        return None, "NO_STOP_LEVEL"
    if not candidates:
        return None, "NO_TARGET_LEVEL"

    buffer = config.stop_buffer_atr_mult * atr15
    tried = candidates if config.target_selection == "first_valid" else candidates[:1]
    last_reason = "NO_TARGET_LEVEL"
    for level, label in tried:
        try:
            risk = calculate_trade_risk(
                side=side,
                entry_price=entry_bid,
                invalidation_price=invalidation,
                target_price=level,
                stop_buffer_price=buffer,
                price_value_per_lot_per_price_unit=float(config.units_per_lot),
                spread_price=config.spread_price,
                slippage_per_side_price=config.slippage_price,
                commission_per_lot_per_side_usd=config.commission_per_lot_per_side_usd,
                min_lot=config.min_lot,
                lot_step=config.lot_step,
                max_lot=config.max_lot,
                max_loss_usd=config.max_loss_usd,
                min_reward_risk=config.min_net_reward_risk,
            )
        except ValueError:
            last_reason = "INVALID_LEVELS"
            continue
        if risk["approved"]:
            return {"risk": risk, "target_source": label}, None
        last_reason = f"RISK_{risk['reason']}"
        if risk["reason"] in ("MINIMUM_LOT_EXCEEDS_MAX_LOSS", "LOSS_CAP_EXCEEDED_AFTER_ROUNDING"):
            break  # depends only on the stop, so another target cannot help
    return None, last_reason


# --------------------------------------------------------------------------
# Backtest loop
# --------------------------------------------------------------------------
def run_backtest(
    pipeline: StrategyPipeline,
    config: BacktestConfig,
    *,
    start: Any = None,
    end: Any = None,
) -> dict[str, Any]:
    """Run the backtest over M1 candles whose CLOSE is in [start, end].

    Indicators and structure are causal, so computing them over the whole data
    and then restricting the evaluation window does not leak the future. A
    trade still open at `end` is closed at the last candle (END_OF_PERIOD).
    """
    # The pipeline keeps its analysed M1 rows internally; this engine reads them directly.
    rows = pipeline._tf["M1"].rows
    n = len(rows)
    closes = [pipeline.m1_close_time(i) for i in range(n)]
    opens = [c - M1_SECONDS for c in closes]

    # End of the trading session that contains each candle (calendar information only).
    break_seconds = config.session_break_minutes * 60
    session_end = [0] * n
    if n:
        session_end[n - 1] = closes[n - 1]
        for i in range(n - 2, -1, -1):
            session_end[i] = closes[i] if opens[i + 1] - closes[i] >= break_seconds \
                else session_end[i + 1]
    cutoff_seconds = (config.max_holding_minutes + config.close_buffer_minutes) * 60

    first = 0 if start is None else bisect_left(closes, _to_epoch(start))
    stop_exclusive = n if end is None else bisect_right(closes, _to_epoch(end))
    last_index = stop_exclusive - 1

    stats: dict[str, Any] = {
        "evaluations": 0, "blocked": {}, "signals": 0, "rejected": {}, "trades": 0,
    }
    trades: list[dict[str, Any]] = []
    balance = config.starting_balance_usd

    k = first
    while k < last_index:  # a signal at k needs candle k+1 to enter on
        result = pipeline.evaluate_m1_index(k)
        stats["evaluations"] += 1
        if result["data_status"] != "OK":
            status = result["data_status"]
            stats["blocked"][status] = stats["blocked"].get(status, 0) + 1
            k += 1
            continue
        side = result["signal"]
        if side not in ("BUY", "SELL"):
            k += 1
            continue
        stats["signals"] += 1

        def reject(reason: str) -> None:
            stats["rejected"][reason] = stats["rejected"].get(reason, 0) + 1

        entry_index = k + 1
        if opens[entry_index] != closes[k]:
            reject("ENTRY_CANDLE_NOT_ADJACENT")
            k += 1
            continue

        if session_end[entry_index] - opens[entry_index] < cutoff_seconds:
            reject("TOO_CLOSE_TO_SESSION_END")
            k += 1
            continue

        used = result["candles_used"]
        plan, reason = _plan_entry(
            side=side,
            entry_bid=float(rows[entry_index]["open"]),
            reference_price=float(result["entry_reference_price"]),
            m1_atr=_num(rows[k].get("atr_14")),
            m15_row=pipeline._tf["M15"].rows[used["M15"]["index"]],
            h1_row=pipeline._tf["H1"].rows[used["H1"]["index"]],
            config=config,
        )
        if plan is None:
            reject(str(reason))
            k += 1
            continue

        risk = plan["risk"]
        sim = simulate_trade(
            side=side, rows=rows, open_epochs=opens, entry_index=entry_index,
            last_index=last_index, stop_price=risk["stop_loss_price"],
            target_price=risk["target_price"], lots=risk["lot_size"], config=config,
            session_end_epoch=session_end[entry_index],
        )
        balance += sim["net_pnl_usd"]
        planned_risk = risk["estimated_max_loss_usd"]
        trades.append({
            "trade_id": len(trades) + 1,
            "side": side,
            "signal_time_utc": result["signal_time_utc"],
            "entry_time_utc": _iso(sim["entry_epoch"]),
            "entry_reference_price": float(result["entry_reference_price"]),
            "entry_price": round(sim["entry_fill"], 6),
            "stop_price": round(risk["stop_loss_price"], 6),
            "invalidation_price": round(risk["invalidation_price"], 6),
            "target_price": round(risk["target_price"], 6),
            "target_source": plan["target_source"],
            "lots": risk["lot_size"],
            "units": round(risk["lot_size"] * config.units_per_lot),
            "exit_time_utc": _iso(sim["exit_epoch"]),
            "exit_price": round(sim["exit_fill"], 6),
            "exit_reason": sim["exit_reason"],
            "exit_gap": sim["exit_gap"],
            "holding_minutes": round((sim["exit_epoch"] - sim["entry_epoch"]) / 60.0, 2),
            "planned_risk_usd": round(planned_risk, 6),
            "planned_net_reward_risk": round(risk["net_reward_risk_ratio"], 4),
            "gross_pnl_usd": round(sim["gross_pnl_usd"], 6),
            "cost_usd": round(sim["cost_usd"], 6),
            "net_pnl_usd": round(sim["net_pnl_usd"], 6),
            "r_multiple": round(sim["net_pnl_usd"] / planned_risk, 4),
            "balance_after_usd": round(balance, 6),
            "signal_score": result["buy_score"] if side == "BUY" else result["sell_score"],
            "spread_pips": config.spread_pips,
            "slippage_pips": config.slippage_per_side_pips,
            "reasons": " | ".join(result["reasons"]),
        })
        stats["trades"] += 1
        k = sim["exit_index"]  # next evaluation: close of the candle where the trade ended

    return {
        "config": asdict(config),
        "window": {
            "first_close_utc": _iso(closes[first]) if first < n else None,
            "last_close_utc": _iso(closes[last_index]) if 0 <= last_index < n else None,
        },
        "stats": stats,
        "trades": trades,
    }


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------
def basic_summary(result: Mapping[str, Any]) -> str:
    trades = result["trades"]
    config = result["config"]
    wins = sum(1 for t in trades if t["net_pnl_usd"] > 0)
    net = sum(t["net_pnl_usd"] for t in trades)
    worst = min((t["net_pnl_usd"] for t in trades), default=0.0)
    rate = (100.0 * wins / len(trades)) if trades else 0.0
    return (
        f"spread={config['spread_pips']}p slip={config['slippage_per_side_pips']}p | "
        f"signals={result['stats']['signals']} trades={len(trades)} wins={wins} "
        f"({rate:.1f}%) net=${net:.2f} worst=${worst:.2f}"
    )


def write_outputs(output_dir: str | Path, tag: str, result: Mapping[str, Any]) -> tuple[Path, Path]:
    folder = Path(output_dir)
    folder.mkdir(parents=True, exist_ok=True)
    csv_path = folder / f"backtest_trades_{tag}.csv"
    json_path = folder / f"backtest_result_{tag}.json"
    with open(csv_path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=TRADE_FIELDS)
        writer.writeheader()
        writer.writerows(result["trades"])
    with open(json_path, "w", encoding="utf-8") as handle:
        json.dump(result, handle, indent=2, ensure_ascii=False)
    return csv_path, json_path


# --------------------------------------------------------------------------
# Self-tests (synthetic data only)
# --------------------------------------------------------------------------
def _approx(a: float, b: float, tol: float = 1e-6) -> bool:
    return abs(a - b) <= tol


def _mk(spec: list[tuple[float, float, float, float]], t0: int = 1_700_000_040):
    rows = [{"open": o, "high": h, "low": low, "close": c} for o, h, low, c in spec]
    return rows, [t0 + M1_SECONDS * i for i in range(len(rows))]


def _expect_error(exc_type: type, func: Any, label: str) -> None:
    try:
        func()
    except exc_type:
        return
    raise AssertionError(f"Expected {exc_type.__name__} for: {label}")


def _self_test_simulation() -> None:
    base = dict(spread_pips=1.0, slippage_per_side_pips=0.2)
    config = BacktestConfig(**base)
    flat = (1.1000, 1.1005, 1.0995, 1.1000)

    def run(side, spec, stop, target, entry=0, last=None, conf=config):
        rows, opens = _mk(spec)
        return simulate_trade(side=side, rows=rows, open_epochs=opens, entry_index=entry,
                              last_index=len(rows) - 1 if last is None else last,
                              stop_price=stop, target_price=target, lots=0.01, config=conf)

    # BUY take profit: entry 1.10012 (ask + slip), exit 1.10198 (target - slip)
    r = run("BUY", [flat, (1.1000, 1.1021, 1.0999, 1.1020)], 1.0990, 1.1020)
    assert r["exit_reason"] == "TAKE_PROFIT" and r["exit_index"] == 1
    assert _approx(r["net_pnl_usd"], 1.86) and _approx(r["gross_pnl_usd"] - r["net_pnl_usd"], r["cost_usd"])
    assert r["exit_epoch"] == r["entry_epoch"] + 2 * M1_SECONDS
    # commission is deducted: 2 sides x 0.01 lot x 3.5 USD
    paid = BacktestConfig(**base, commission_per_lot_per_side_usd=3.5)
    r = run("BUY", [flat, (1.1000, 1.1021, 1.0999, 1.1020)], 1.0990, 1.1020, conf=paid)
    assert _approx(r["net_pnl_usd"], 1.86 - 0.07)
    # BUY stop loss
    r = run("BUY", [flat, (1.1000, 1.1002, 1.0989, 1.0990)], 1.0990, 1.1020)
    assert r["exit_reason"] == "STOP_LOSS" and _approx(r["net_pnl_usd"], -1.14) and not r["exit_gap"]
    # stop and target in the same candle -> stop first
    r = run("BUY", [flat, (1.1000, 1.1030, 1.0980, 1.1000)], 1.0990, 1.1020)
    assert r["exit_reason"] == "STOP_LOSS" and _approx(r["net_pnl_usd"], -1.14)
    # gap through the stop fills at the open, worse than the stop
    r = run("BUY", [flat, (1.0980, 1.0985, 1.0975, 1.0980)], 1.0990, 1.1020)
    assert r["exit_reason"] == "STOP_LOSS" and r["exit_gap"] and _approx(r["net_pnl_usd"], -2.14)
    # a target is not touched by a bid high below it
    r = run("BUY", [flat, (1.1000, 1.10199, 1.0999, 1.1000), (1.1000, 1.1021, 1.0999, 1.1020)],
            1.0990, 1.1020)
    assert r["exit_index"] == 2 and r["exit_reason"] == "TAKE_PROFIT"
    # SELL take profit needs ASK low <= target (bid low + spread)
    r = run("SELL", [flat, (1.1000, 1.1002, 1.0980, 1.0990), (1.1000, 1.1002, 1.0978, 1.0979)],
            1.1010, 1.0980)
    assert r["exit_index"] == 2 and r["exit_reason"] == "TAKE_PROFIT"
    assert _approx(r["net_pnl_usd"], 1.96)
    # SELL stop needs ASK high >= stop
    r = run("SELL", [flat, (1.1000, 1.10085, 1.0999, 1.1000), (1.1000, 1.10095, 1.0999, 1.1000)],
            1.1010, 1.0980)
    assert r["exit_index"] == 2 and r["exit_reason"] == "STOP_LOSS" and _approx(r["net_pnl_usd"], -1.04)
    # time exit after 30 minutes at the open (BUY and SELL)
    quiet = [(1.1000, 1.1004, 1.0996, 1.1000)] * 40
    r = run("BUY", quiet, 1.0900, 1.1100)
    assert r["exit_reason"] == "TIME_EXIT" and r["exit_index"] == 30 and _approx(r["net_pnl_usd"], -0.14)
    r = run("SELL", quiet, 1.1100, 1.0900)
    assert r["exit_reason"] == "TIME_EXIT" and r["exit_index"] == 30 and _approx(r["net_pnl_usd"], -0.14)
    # end of period closes at the last candle
    r = run("BUY", quiet[:5], 1.0900, 1.1100)
    assert r["exit_reason"] == "END_OF_PERIOD" and r["exit_index"] == 4 and _approx(r["net_pnl_usd"], -0.14)
    r = run("BUY", quiet, 1.0900, 1.1100, last=10)
    assert r["exit_reason"] == "END_OF_PERIOD" and r["exit_index"] == 10
    # session end: still open on the last candle of the session -> closed there
    rows_q, opens_q = _mk(quiet)
    for side_name, stop_p, target_p in (("BUY", 1.0900, 1.1100), ("SELL", 1.1100, 1.0900)):
        r = simulate_trade(side=side_name, rows=rows_q, open_epochs=opens_q, entry_index=0,
                           last_index=len(rows_q) - 1, stop_price=stop_p, target_price=target_p,
                           lots=0.01, config=config, session_end_epoch=opens_q[10] + M1_SECONDS)
        assert r["exit_reason"] == "SESSION_END" and r["exit_index"] == 10, r
        assert _approx(r["net_pnl_usd"], -0.14) and r["exit_epoch"] == opens_q[10] + M1_SECONDS
    # a stop touched on the very last candle of the session still counts as a stop
    stop_rows = quiet[:5] + [(1.1000, 1.1002, 1.0989, 1.0990)]
    rows_s, opens_s = _mk(stop_rows)
    r = simulate_trade(side="BUY", rows=rows_s, open_epochs=opens_s, entry_index=0, last_index=5,
                       stop_price=1.0990, target_price=1.1100, lots=0.01, config=config,
                       session_end_epoch=opens_s[5] + M1_SECONDS)
    assert r["exit_reason"] == "STOP_LOSS" and r["exit_index"] == 5
    # weekend gap: without session protection the trade would be carried over the gap
    gap_rows, gap_opens = _mk([(1.1000, 1.1004, 1.0996, 1.1000)] * 45)
    gap_opens = gap_opens[:5] + [t + 2 * 86400 for t in gap_opens[5:]]
    carried = simulate_trade(side="BUY", rows=gap_rows, open_epochs=gap_opens, entry_index=0,
                             last_index=44, stop_price=1.09, target_price=1.11, lots=0.01, config=config)
    assert carried["exit_reason"] == "TIME_EXIT" and carried["exit_epoch"] - carried["entry_epoch"] > 86400
    guarded = simulate_trade(side="BUY", rows=gap_rows, open_epochs=gap_opens, entry_index=0,
                             last_index=44, stop_price=1.09, target_price=1.11, lots=0.01, config=config,
                             session_end_epoch=gap_opens[4] + M1_SECONDS)
    assert guarded["exit_reason"] == "SESSION_END" and guarded["exit_index"] == 4
    _expect_error(ValueError, lambda: run("HOLD", quiet, 1.09, 1.11), "bad side")
    _expect_error(ValueError, lambda: run("BUY", quiet, 1.09, 1.11, entry=50), "bad entry index")


def run_self_tests() -> None:
    _self_test_simulation()
    print("[1] trade simulation (fills, costs, same-candle, gaps, time/end exits): PASSED")

    # Configuration guards.
    _expect_error(ValueError, lambda: BacktestConfig(spread_pips=0), "zero spread")
    _expect_error(ValueError, lambda: BacktestConfig(spread_pips=-1), "negative spread")
    _expect_error(ValueError, lambda: BacktestConfig(spread_pips=1, slippage_per_side_pips=-0.1), "negative slippage")
    _expect_error(ValueError, lambda: BacktestConfig(spread_pips=1, max_loss_usd=5.5), "loss cap above hard cap")
    _expect_error(ValueError, lambda: BacktestConfig(spread_pips=1, target_selection="best"), "bad target selection")
    _expect_error(ValueError, lambda: BacktestConfig(spread_pips=1, max_holding_minutes=0), "zero holding minutes")
    _expect_error(ValueError, lambda: BacktestConfig(spread_pips=1, session_break_minutes=0), "zero session break")
    _expect_error(ValueError, lambda: BacktestConfig(spread_pips=1, close_buffer_minutes=-1), "negative close buffer")
    _expect_error(TypeError, lambda: BacktestConfig(), "missing spread")
    print("[2] configuration guards (no zero-cost backtests): PASSED")

    options = StrategyOptions(min_score=3)  # low threshold so synthetic data trades
    candles = _synthetic_candles()
    pipeline = StrategyPipeline(candles, options)
    config = BacktestConfig(spread_pips=1.2, slippage_per_side_pips=0.2, min_net_reward_risk=1.0)
    result = run_backtest(pipeline, config)
    trades = result["trades"]
    stats = result["stats"]
    assert len(trades) >= 5, f"too few synthetic trades to test properly: {len(trades)}"

    # 3) Invariants on every trade.
    previous_exit = None
    for t in trades:
        assert t["signal_time_utc"] == t["entry_time_utc"], "entry must be the open of the next M1 candle"
        if previous_exit is not None:
            assert t["entry_time_utc"] >= previous_exit, "overlapping trades"
        previous_exit = t["exit_time_utc"]
        assert t["exit_time_utc"] > t["entry_time_utc"]
        assert config.min_lot <= t["lots"] <= config.max_lot
        assert t["planned_risk_usd"] <= config.max_loss_usd + 1e-9
        assert t["planned_net_reward_risk"] + 1e-9 >= config.min_net_reward_risk
        assert t["cost_usd"] > 0
        if t["side"] == "BUY":
            assert t["stop_price"] < t["invalidation_price"] + 1e-12 < t["target_price"]
        else:
            assert t["stop_price"] > t["invalidation_price"] - 1e-12 > t["target_price"]
        if t["exit_reason"] == "STOP_LOSS" and not t["exit_gap"]:
            assert t["net_pnl_usd"] >= -t["planned_risk_usd"] - 1e-6, "loss above the planned cap"
    balance = config.starting_balance_usd
    for t in trades:
        balance += t["net_pnl_usd"]
        assert _approx(t["balance_after_usd"], balance, 1e-4)
    assert stats["trades"] == len(trades) and stats["signals"] >= len(trades)
    reasons = {t["exit_reason"] for t in trades}
    def market_breaks(source: StrategyPipeline) -> list[tuple[int, int]]:
        closes_m1 = source._tf["M1"].close_epochs
        return [(closes_m1[i], closes_m1[i + 1] - M1_SECONDS) for i in range(len(closes_m1) - 1)
                if closes_m1[i + 1] - M1_SECONDS - closes_m1[i] >= config.session_break_minutes * 60]

    def crossings(trade_list: list[dict[str, Any]], breaks: list[tuple[int, int]]) -> int:
        count = 0
        for t in trade_list:
            entry_e, exit_e = _to_epoch(t["entry_time_utc"]), _to_epoch(t["exit_time_utc"])
            count += sum(1 for gap_start, gap_end in breaks
                         if entry_e < gap_start and exit_e >= gap_end)
        return count

    assert len(market_breaks(pipeline)) >= 2, "synthetic data should contain weekend gaps"
    assert crossings(trades, market_breaks(pipeline)) == 0, "a trade was carried across a market break"
    assert all(t["holding_minutes"] <= config.max_holding_minutes + 1 for t in trades)
    assert stats["rejected"].get("TOO_CLOSE_TO_SESSION_END", 0) > 0
    # Control: on a dataset where an unprotected run DOES carry trades over the weekend
    # (seed 1), the protected run must not. This proves the check can detect the problem.
    control = StrategyPipeline(_synthetic_candles(weeks=3, seed=1), options)
    control_breaks = market_breaks(control)
    unprotected = run_backtest(control, BacktestConfig(
        spread_pips=1.2, slippage_per_side_pips=0.2, min_net_reward_risk=1.0,
        session_break_minutes=10**6))
    protected = run_backtest(control, config)
    assert crossings(unprotected["trades"], control_breaks) > 0, "control shows no weekend carry"
    assert crossings(protected["trades"], control_breaks) == 0
    print(f"[3] trade invariants on {len(trades)} trades "
          f"(exit reasons seen: {sorted(reasons)}; rejections: {stats['rejected']}): PASSED")

    # 4) Reproducible.
    assert run_backtest(pipeline, config) == result
    print("[4] repeatable results: PASSED")

    # 5) Time window: entries and exits stay inside the requested period.
    lo, hi = pipeline.m1_close_time(4000), pipeline.m1_close_time(12000)
    windowed = run_backtest(pipeline, config, start=lo, end=hi)
    assert windowed["trades"], "no trades inside the test window"
    for t in windowed["trades"]:
        assert _to_epoch(t["entry_time_utc"]) >= lo and _to_epoch(t["exit_time_utc"]) <= hi
    print(f"[5] evaluation window respected ({len(windowed['trades'])} trades): PASSED")

    # 6) No look-ahead across the whole backtest: cutting every timeframe at time X
    #    must reproduce exactly the trades that were completed before X.
    cut = pipeline.m1_close_time(12000)
    truncated = {}
    for tf, rows in candles.items():
        closes = [_to_epoch(r["timestamp_utc"]) + TIMEFRAME_SECONDS[tf] for r in rows]
        truncated[tf] = rows[:bisect_right(closes, cut)]
    short = run_backtest(StrategyPipeline(truncated, options), config)["trades"]
    done = [t for t in short if t["exit_reason"] != "END_OF_PERIOD"]
    assert len(done) >= 2, len(done)
    assert done == trades[:len(done)], "backtest result changed when the future was removed"
    print(f"[6] no look-ahead (truncated run reproduces {len(done)} completed trades): PASSED")

    # 6b) Row-access guard: while the backtest runs, every H4/H1/M15/M5 row that is
    #     read must already be CLOSED at the current evaluation time. This catches
    #     leaks (for example reading "the next H1 candle") that a result comparison
    #     can miss, because swing levels change rarely.
    guarded = StrategyPipeline(candles, options)
    state: dict[str, Any] = {"t": None, "reads": {"M5": 0, "M15": 0, "H1": 0, "H4": 0}}

    class _GuardedRows(list):
        def __init__(self, source: list, tf: str, close_epochs: list) -> None:
            super().__init__(source)
            self._tf, self._closes = tf, close_epochs

        def __getitem__(self, index):  # type: ignore[override]
            if isinstance(index, int) and self._tf != "M1" and state["t"] is not None:
                position = index if index >= 0 else len(self) + index
                assert self._closes[position] <= state["t"], (
                    f"{self._tf} row {position} was read before it closed")
                state["reads"][self._tf] += 1
            return super().__getitem__(index)

    from strategy import PreparedTimeframe
    for tf in ("M5", "M15", "H1", "H4"):
        original = guarded._tf[tf]
        guarded._tf[tf] = PreparedTimeframe(
            tf, _GuardedRows(original.rows, tf, original.close_epochs), original.close_epochs)
    original_evaluate = guarded.evaluate_m1_index

    def tracked_evaluate(index: int) -> dict[str, Any]:
        state["t"] = guarded.m1_close_time(index)
        return original_evaluate(index)

    guarded.evaluate_m1_index = tracked_evaluate  # type: ignore[method-assign]
    guarded_result = run_backtest(guarded, config)
    assert guarded_result["trades"] == trades, "guarded run changed the result"
    assert all(count > 0 for count in state["reads"].values()), state["reads"]
    print(f"[6b] row-access guard (no unclosed row read; reads per timeframe: "
          f"{state['reads']}): PASSED")

    # 7) Higher costs / stricter settings never crash and respect their own limits.
    harsh = run_backtest(pipeline, BacktestConfig(spread_pips=2.3, slippage_per_side_pips=0.5))
    for t in harsh["trades"]:
        assert t["planned_risk_usd"] <= 5.0 + 1e-9 and t["planned_net_reward_risk"] >= 1.5 - 1e-9
    print(f"[7] harsh-cost scenario (2.3 pip spread, default R:R 1.5): "
          f"{len(harsh['trades'])} trades, rejections {harsh['stats']['rejected']}: PASSED")

    # 8) File output.
    with tempfile.TemporaryDirectory() as tmp:
        csv_path, json_path = write_outputs(tmp, "test", result)
        with open(csv_path, encoding="utf-8", newline="") as handle:
            loaded = list(csv.DictReader(handle))
        assert len(loaded) == len(trades) and set(loaded[0]) == set(TRADE_FIELDS)
        with open(json_path, encoding="utf-8") as handle:
            assert json.load(handle)["stats"]["trades"] == len(trades)
    print("[8] CSV/JSON output: PASSED")

    # 9) BUY/SELL symmetry: mirroring every price around a constant must turn BUY into
    #    SELL with the same times and exits. A mismatch would mean a code asymmetry.
    mirror_c = 2.2

    def mirrored(source: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
        return {tf: [{"timestamp_utc": r["timestamp_utc"],
                      "open": round(mirror_c - r["open"], 5), "high": round(mirror_c - r["low"], 5),
                      "low": round(mirror_c - r["high"], 5), "close": round(mirror_c - r["close"], 5)}
                     for r in rows] for tf, rows in source.items()}

    twin = StrategyPipeline(mirrored(candles), options)
    tiny = BacktestConfig(spread_pips=0.001, slippage_per_side_pips=0.0, min_net_reward_risk=1.0)
    original_run, mirror_run = run_backtest(pipeline, tiny), run_backtest(twin, tiny)
    assert len(original_run["trades"]) == len(mirror_run["trades"]) >= 20, \
        (len(original_run["trades"]), len(mirror_run["trades"]))
    flip = {"BUY": "SELL", "SELL": "BUY"}
    for a, b in zip(original_run["trades"], mirror_run["trades"]):
        assert flip[a["side"]] == b["side"] and a["entry_time_utc"] == b["entry_time_utc"], (a, b)
        assert a["exit_reason"] == b["exit_reason"] and a["exit_time_utc"] == b["exit_time_utc"], (a, b)
    total_a = sum(t["net_pnl_usd"] for t in original_run["trades"])
    total_b = sum(t["net_pnl_usd"] for t in mirror_run["trades"])
    assert abs(total_a - total_b) < 0.05, (total_a, total_b)
    checked = 0
    for index in range(0, pipeline.m1_count, 5):
        first, second = pipeline.evaluate_m1_index(index), twin.evaluate_m1_index(index)
        if first["signal"] in flip:
            checked += 1
            assert flip[first["signal"]] == second["signal"], index
            assert first["buy_score"] == second["sell_score"] and first["sell_score"] == second["buy_score"]
    assert checked > 100
    print(f"[9] BUY/SELL mirror symmetry ({len(original_run['trades'])} trades, "
          f"{checked} signals checked): PASSED")

    print("backtest.py self-tests: ALL PASSED (synthetic data only; "
          "this says nothing about profitability)")


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AYMAN EURUSD V1 backtest")
    parser.add_argument("--self-test", action="store_true", help="run the synthetic-data self-tests")
    parser.add_argument("--data-dir", help="folder with EURUSD_M1.csv.gz ... EURUSD_H4.csv.gz")
    parser.add_argument("--spread-pips", type=float, nargs="+",
                        help="one or more spread scenarios in pips (required with --data-dir)")
    parser.add_argument("--slippage-pips", type=float, default=0.2, help="per side, in pips")
    parser.add_argument("--commission", type=float, default=0.0, help="USD per lot per side")
    parser.add_argument("--min-score", type=int, default=StrategyOptions().min_score)
    parser.add_argument("--max-lot", type=float, default=0.01)
    parser.add_argument("--starting-balance", type=float, default=100.0)
    parser.add_argument("--start", help="first M1 close to evaluate (ISO, UTC, e.g. 2025-01-01T00:00:00Z)")
    parser.add_argument("--end", help="last M1 close to evaluate (ISO, UTC)")
    parser.add_argument("--output-dir", help="write trades CSV and result JSON here")
    args = parser.parse_args(argv)

    if args.self_test or not args.data_dir:
        run_self_tests()
    if args.data_dir:
        if not args.spread_pips:
            parser.error("--spread-pips is required with --data-dir (no zero-cost backtests)")
        pipeline = StrategyPipeline.from_csv_directory(
            args.data_dir, StrategyOptions(min_score=args.min_score)
        )
        print("Basic summaries only; the full metrics come from performance_report.py.")
        for spread in args.spread_pips:
            config = BacktestConfig(
                spread_pips=spread,
                slippage_per_side_pips=args.slippage_pips,
                commission_per_lot_per_side_usd=args.commission,
                max_lot=args.max_lot,
                starting_balance_usd=args.starting_balance,
            )
            result = run_backtest(pipeline, config, start=args.start, end=args.end)
            print(basic_summary(result))
            print("  rejected signals:", result["stats"]["rejected"] or "none",
                  "| blocked evaluations:", result["stats"]["blocked"] or "none")
            if args.output_dir:
                tag = f"spread{spread}_slip{args.slippage_pips}"
                csv_path, json_path = write_outputs(args.output_dir, tag, result)
                print(f"  saved: {csv_path} , {json_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
