"""AYMAN EURUSD V1 - performance report for backtest results.

Reads the ``backtest_result_*.json`` files written by backtest.py and produces,
for each cost scenario:

  * overall metrics: trades, wins, losses, win rate, net profit, gross profit,
    gross loss, profit factor, average win / loss, average reward:risk,
    expectancy, maximum drawdown, longest losing streak, trades per day,
    average holding time, total costs and net profit after costs;
  * breakdowns by trading session, by month, by BUY vs SELL, and (as
    diagnostics) by exit reason, signal score and target source.

Outputs (CSV, JSON and a plain-text report):
    performance_summary.csv   one row per scenario
    performance_report.json   everything, machine readable
    performance_report.txt    readable report

Conventions (stated so nobody has to guess)
-------------------------------------------
* Win = net P/L > 0, loss = net P/L < 0, break-even = exactly 0 (counted in
  neither). Net P/L is after spread, slippage and commission.
* Profit factor = gross profit / |gross loss| (None when there are no losses).
  Here "gross" means the sum of winning / losing trades, both already net of
  costs. The cost totals are reported separately.
* Drawdown is measured on the closed-trade balance curve that starts at the
  configured starting balance (intra-trade swings are not included).
* Sessions use the ENTRY time in UTC and fixed hours, with no daylight-saving
  adjustment:  ASIA 22:00-07:00, LONDON 07:00-12:00,
  LONDON_NY_OVERLAP 12:00-16:00, NEW_YORK 16:00-22:00.
* Trades per weekday counts Monday-Friday dates inside the evaluated window.
* A bucket with fewer than 30 trades is marked LOW_SAMPLE; do not read
  conclusions into it.

This report states facts about a simulation. It does not establish that a
strategy is, or will be, profitable.
"""
from __future__ import annotations

import argparse
import contextlib
import csv
import io
import json
import math
import sys
import tempfile
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

LOW_SAMPLE_TRADES = 30
SMALL_TOTAL_SAMPLE_TRADES = 100
SESSION_ORDER = ("ASIA", "LONDON", "LONDON_NY_OVERLAP", "NEW_YORK")

_REQUIRED_TRADE_KEYS = (
    "side", "entry_time_utc", "exit_time_utc", "exit_reason", "holding_minutes",
    "planned_net_reward_risk", "gross_pnl_usd", "cost_usd", "net_pnl_usd",
    "r_multiple", "balance_after_usd", "signal_score", "target_source",
)


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def _parse_time(value: Any) -> datetime:
    text = str(value).strip().replace("Z", "+00:00")
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise ValueError(f"time {value!r} has no timezone")
    return moment.astimezone(timezone.utc)


def session_of(entry_time: Any) -> str:
    hour = _parse_time(entry_time).hour
    if hour >= 22 or hour < 7:
        return "ASIA"
    if hour < 12:
        return "LONDON"
    if hour < 16:
        return "LONDON_NY_OVERLAP"
    return "NEW_YORK"


def _ratio(numerator: float, denominator: float) -> float | None:
    return numerator / denominator if denominator else None


def _round(value: float | None, digits: int = 4) -> float | None:
    return None if value is None else round(value, digits)


def _validate_trades(trades: Sequence[Mapping[str, Any]]) -> None:
    previous: datetime | None = None
    for i, trade in enumerate(trades):
        missing = [k for k in _REQUIRED_TRADE_KEYS if k not in trade]
        if missing:
            raise ValueError(f"trade {i}: missing fields: {', '.join(missing)}")
        for key in ("net_pnl_usd", "gross_pnl_usd", "cost_usd", "balance_after_usd"):
            value = trade[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or not math.isfinite(value):
                raise ValueError(f"trade {i}: {key} must be a finite number")
        if trade["side"] not in ("BUY", "SELL"):
            raise ValueError(f"trade {i}: side must be BUY or SELL")
        entry = _parse_time(trade["entry_time_utc"])
        if previous is not None and entry < previous:
            raise ValueError(f"trade {i}: trades are not in chronological order")
        previous = entry


# --------------------------------------------------------------------------
# Metrics
# --------------------------------------------------------------------------
def bucket_metrics(trades: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Compact metrics for a group of trades."""
    pnl = [float(t["net_pnl_usd"]) for t in trades]
    wins = [p for p in pnl if p > 0]
    losses = [p for p in pnl if p < 0]
    gross_profit = sum(wins)
    gross_loss = sum(losses)
    n = len(pnl)
    r_values = [float(t["r_multiple"]) for t in trades]
    return {
        "trades": n,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": _round(100.0 * len(wins) / n, 2) if n else None,
        "net_profit_usd": _round(sum(pnl), 4),
        "gross_profit_usd": _round(gross_profit, 4),
        "gross_loss_usd": _round(gross_loss, 4),
        "profit_factor": _round(_ratio(gross_profit, abs(gross_loss)), 4),
        "avg_r_multiple": _round(sum(r_values) / n, 4) if n else None,
        "low_sample": n < LOW_SAMPLE_TRADES,
    }


def _max_drawdown(start_balance: float, pnl: Sequence[float]) -> tuple[float, float]:
    """Return (max drawdown in USD, max drawdown as % of the peak it fell from)."""
    equity = peak = start_balance
    max_usd = 0.0
    max_pct = 0.0
    for p in pnl:
        equity += p
        if equity > peak:
            peak = equity
        drawdown = peak - equity
        if drawdown > max_usd:
            max_usd = drawdown
        if peak > 0:
            max_pct = max(max_pct, 100.0 * drawdown / peak)
    return max_usd, max_pct


def _longest_losing_streak(pnl: Sequence[float]) -> int:
    longest = current = 0
    for p in pnl:
        if p < 0:
            current += 1
            longest = max(longest, current)
        else:
            current = 0
    return longest


def _weekdays_between(first: datetime, last: datetime) -> int:
    day = first.date()
    count = 0
    while day <= last.date():
        if day.weekday() < 5:
            count += 1
        day += timedelta(days=1)
    return count


def _group(trades: Sequence[Mapping[str, Any]], key: Callable[[Mapping[str, Any]], Any],
           order: Sequence[Any] | None = None) -> dict[str, dict[str, Any]]:
    buckets: dict[str, list[Mapping[str, Any]]] = {}
    for trade in trades:
        buckets.setdefault(str(key(trade)), []).append(trade)
    labels = [str(x) for x in order] if order else sorted(buckets)
    return OrderedDict((label, bucket_metrics(buckets[label]))
                       for label in labels if label in buckets)


def compute_metrics(
    trades: Sequence[Mapping[str, Any]],
    *,
    starting_balance_usd: float,
    window: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """All metrics for one list of trades (chronological)."""
    _validate_trades(trades)
    start = float(starting_balance_usd)
    if not math.isfinite(start) or start <= 0:
        raise ValueError("starting_balance_usd must be > 0")

    pnl = [float(t["net_pnl_usd"]) for t in trades]
    wins = [p for p in pnl if p > 0]
    losses = [p for p in pnl if p < 0]
    n = len(pnl)
    gross_profit = sum(wins)
    gross_loss = sum(losses)
    avg_win = gross_profit / len(wins) if wins else None
    avg_loss = gross_loss / len(losses) if losses else None
    realized_rr = _ratio(avg_win, abs(avg_loss)) if avg_win is not None and avg_loss else None
    breakeven_win_rate = None
    if avg_win is not None and avg_loss is not None:
        breakeven_win_rate = 100.0 * abs(avg_loss) / (avg_win + abs(avg_loss))

    dd_usd, dd_pct = _max_drawdown(start, pnl)
    net = sum(pnl)
    total_cost = sum(float(t["cost_usd"]) for t in trades)
    gross_before_costs = sum(float(t["gross_pnl_usd"]) for t in trades)

    first_close = last_close = None
    calendar_days = weekdays = None
    if window and window.get("first_close_utc") and window.get("last_close_utc"):
        first_close = _parse_time(window["first_close_utc"])
        last_close = _parse_time(window["last_close_utc"])
        calendar_days = max((last_close - first_close).total_seconds() / 86400.0, 0.0)
        weekdays = _weekdays_between(first_close, last_close)

    holding = [float(t["holding_minutes"]) for t in trades]
    planned_rr = [float(t["planned_net_reward_risk"]) for t in trades]
    r_values = [float(t["r_multiple"]) for t in trades]
    active_days = len({str(t["entry_time_utc"])[:10] for t in trades})

    overall = {
        "trades": n,
        "wins": len(wins),
        "losses": len(losses),
        "breakeven": n - len(wins) - len(losses),
        "win_rate_pct": _round(100.0 * len(wins) / n, 2) if n else None,
        "net_profit_usd": _round(net, 4),
        "gross_profit_usd": _round(gross_profit, 4),
        "gross_loss_usd": _round(gross_loss, 4),
        "profit_factor": _round(_ratio(gross_profit, abs(gross_loss)), 4),
        "average_win_usd": _round(avg_win),
        "average_loss_usd": _round(avg_loss),
        "average_realized_reward_risk": _round(realized_rr),
        "average_planned_net_reward_risk": _round(sum(planned_rr) / n, 4) if n else None,
        "average_r_multiple": _round(sum(r_values) / n, 4) if n else None,
        "expectancy_usd_per_trade": _round(net / n, 4) if n else None,
        "breakeven_win_rate_pct_at_realized_rr": _round(breakeven_win_rate, 2),
        "max_drawdown_usd": _round(dd_usd, 4),
        "max_drawdown_pct": _round(dd_pct, 2),
        "longest_losing_streak": _longest_losing_streak(pnl),
        "starting_balance_usd": start,
        "ending_balance_usd": _round(start + net, 4),
        "return_pct": _round(100.0 * net / start, 2),
        "trades_per_calendar_day": _round(_ratio(n, calendar_days), 4) if calendar_days else None,
        "trades_per_weekday": _round(_ratio(n, weekdays), 4) if weekdays else None,
        "days_with_trades": active_days,
        "average_holding_minutes": _round(sum(holding) / n, 2) if n else None,
        "total_costs_usd": _round(total_cost, 4),
        "net_profit_before_costs_usd": _round(gross_before_costs, 4),
        "net_profit_after_costs_usd": _round(net, 4),
        "low_sample": n < SMALL_TOTAL_SAMPLE_TRADES,
    }
    return {
        "overall": overall,
        "by_session": _group(trades, lambda t: session_of(t["entry_time_utc"]), SESSION_ORDER),
        "by_month": _group(trades, lambda t: str(t["entry_time_utc"])[:7]),
        "by_side": _group(trades, lambda t: t["side"], ("BUY", "SELL")),
        "by_exit_reason": _group(trades, lambda t: t["exit_reason"]),
        "by_signal_score": _group(trades, lambda t: t["signal_score"]),
        "by_target_source": _group(trades, lambda t: t["target_source"]),
    }


def build_report(result: Mapping[str, Any], name: str = "") -> dict[str, Any]:
    """Build the report for one backtest_result JSON object."""
    for key in ("config", "stats", "trades"):
        if key not in result:
            raise ValueError(f"backtest result is missing '{key}'")
    config = result["config"]
    for key in ("spread_pips", "slippage_per_side_pips", "starting_balance_usd"):
        if key not in config:
            raise ValueError(f"backtest result config is missing '{key}'")
    metrics = compute_metrics(
        result["trades"],
        starting_balance_usd=config["starting_balance_usd"],
        window=result.get("window"),
    )
    trades = result["trades"]
    if trades:
        expected_end = config["starting_balance_usd"] + metrics["overall"]["net_profit_usd"]
        if abs(trades[-1]["balance_after_usd"] - expected_end) > 1e-3:
            raise ValueError("balance_after_usd of the last trade does not match the trade P/L")
    return {
        "scenario": name or f"spread{config['spread_pips']}_slip{config['slippage_per_side_pips']}",
        "config": config,
        "window": result.get("window"),
        "signal_stats": result["stats"],
        **metrics,
        "notes": [
            "Simulation results only; this report does not establish profitability.",
            f"Buckets with fewer than {LOW_SAMPLE_TRADES} trades are marked low_sample.",
        ],
    }


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------
_SUMMARY_COLUMNS = (
    "scenario", "spread_pips", "slippage_pips", "trades", "wins", "losses",
    "win_rate_pct", "net_profit_usd", "gross_profit_usd", "gross_loss_usd",
    "profit_factor", "average_win_usd", "average_loss_usd",
    "average_realized_reward_risk", "expectancy_usd_per_trade",
    "breakeven_win_rate_pct_at_realized_rr", "max_drawdown_usd", "max_drawdown_pct",
    "longest_losing_streak", "trades_per_weekday", "average_holding_minutes",
    "total_costs_usd", "net_profit_before_costs_usd", "net_profit_after_costs_usd",
)


def summary_row(report: Mapping[str, Any]) -> dict[str, Any]:
    overall = report["overall"]
    row = {"scenario": report["scenario"],
           "spread_pips": report["config"]["spread_pips"],
           "slippage_pips": report["config"]["slippage_per_side_pips"]}
    for column in _SUMMARY_COLUMNS[3:]:
        row[column] = overall[column]
    return row


def _fmt(value: Any) -> str:
    return "n/a" if value is None else str(value)


def _bucket_lines(title: str, buckets: Mapping[str, Mapping[str, Any]]) -> list[str]:
    lines = [f"  {title}"]
    if not buckets:
        return lines + ["    (no trades)"]
    for label, m in buckets.items():
        flag = "  LOW_SAMPLE" if m["low_sample"] else ""
        lines.append(
            f"    {label:<20} n={m['trades']:<5} win%={_fmt(m['win_rate_pct']):<7} "
            f"net=${_fmt(m['net_profit_usd']):<9} PF={_fmt(m['profit_factor'])}{flag}"
        )
    return lines


def format_text(reports: Sequence[Mapping[str, Any]]) -> str:
    lines = ["AYMAN EURUSD V1 - performance report",
             "Simulation results only. This does not establish profitability.", ""]
    for report in reports:
        o = report["overall"]
        window = report.get("window") or {}
        lines += [
            "=" * 72,
            f"Scenario: {report['scenario']}  (spread {report['config']['spread_pips']} pips, "
            f"slippage {report['config']['slippage_per_side_pips']} pips/side)",
            f"Window: {_fmt(window.get('first_close_utc'))} -> {_fmt(window.get('last_close_utc'))}",
            "=" * 72,
            f"  Trades: {o['trades']}   wins: {o['wins']}   losses: {o['losses']}   "
            f"break-even: {o['breakeven']}",
            f"  Win rate: {_fmt(o['win_rate_pct'])}%   "
            f"(break-even win rate at the realized reward:risk: "
            f"{_fmt(o['breakeven_win_rate_pct_at_realized_rr'])}%)",
            f"  Net profit: ${_fmt(o['net_profit_usd'])}   gross profit: ${_fmt(o['gross_profit_usd'])}   "
            f"gross loss: ${_fmt(o['gross_loss_usd'])}",
            f"  Profit factor: {_fmt(o['profit_factor'])}   expectancy/trade: "
            f"${_fmt(o['expectancy_usd_per_trade'])}",
            f"  Average win: ${_fmt(o['average_win_usd'])}   average loss: ${_fmt(o['average_loss_usd'])}",
            f"  Reward:risk  realized: {_fmt(o['average_realized_reward_risk'])}   "
            f"planned (net): {_fmt(o['average_planned_net_reward_risk'])}   "
            f"avg R: {_fmt(o['average_r_multiple'])}",
            f"  Max drawdown: ${_fmt(o['max_drawdown_usd'])} ({_fmt(o['max_drawdown_pct'])}% of peak)   "
            f"longest losing streak: {o['longest_losing_streak']}",
            f"  Balance: ${_fmt(o['starting_balance_usd'])} -> ${_fmt(o['ending_balance_usd'])} "
            f"({_fmt(o['return_pct'])}%)",
            f"  Trades per weekday: {_fmt(o['trades_per_weekday'])}   "
            f"days with trades: {o['days_with_trades']}   "
            f"avg holding: {_fmt(o['average_holding_minutes'])} min",
            f"  Costs: ${_fmt(o['total_costs_usd'])}   net before costs: "
            f"${_fmt(o['net_profit_before_costs_usd'])}   net after costs: "
            f"${_fmt(o['net_profit_after_costs_usd'])}",
        ]
        if o["low_sample"]:
            lines.append(f"  WARNING: fewer than {SMALL_TOTAL_SAMPLE_TRADES} trades; "
                         "statistics are unreliable.")
        stats = report["signal_stats"]
        lines.append(f"  Signals: {stats.get('signals')}   rejected: {stats.get('rejected') or 'none'}")
        lines.append(f"  Blocked evaluations: {stats.get('blocked') or 'none'}")
        lines.append("")
        lines += _bucket_lines("By session (UTC entry time):", report["by_session"])
        lines += _bucket_lines("By side:", report["by_side"])
        lines += _bucket_lines("By exit reason:", report["by_exit_reason"])
        lines += _bucket_lines("By signal score:", report["by_signal_score"])
        lines += _bucket_lines("By target source:", report["by_target_source"])
        lines += _bucket_lines("By month:", report["by_month"])
        lines.append("")
    return "\n".join(lines)


def write_reports(reports: Sequence[Mapping[str, Any]],
                  output_dir: str | Path) -> dict[str, Path]:
    folder = Path(output_dir)
    folder.mkdir(parents=True, exist_ok=True)
    paths = {
        "csv": folder / "performance_summary.csv",
        "json": folder / "performance_report.json",
        "txt": folder / "performance_report.txt",
    }
    with open(paths["csv"], "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=_SUMMARY_COLUMNS)
        writer.writeheader()
        for report in reports:
            writer.writerow(summary_row(report))
    with open(paths["json"], "w", encoding="utf-8") as handle:
        json.dump(list(reports), handle, indent=2, ensure_ascii=False)
    paths["txt"].write_text(format_text(reports), encoding="utf-8")
    return paths


def load_result(path: str | Path) -> dict[str, Any]:
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError(f"Backtest result not found: {file_path}")
    with open(file_path, encoding="utf-8") as handle:
        try:
            data = json.load(handle)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{file_path.name}: invalid JSON ({exc})") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{file_path.name}: expected a JSON object")
    return data


def _scenario_sort_key(path: Path) -> tuple[float, str]:
    try:
        cfg = load_result(path)["config"]
        return float(cfg["spread_pips"]), path.name
    except (KeyError, ValueError, TypeError):
        return math.inf, path.name


def report_from_files(paths: Sequence[str | Path]) -> list[dict[str, Any]]:
    if not paths:
        raise ValueError("no backtest result files were given")
    ordered = sorted((Path(p) for p in paths), key=_scenario_sort_key)
    reports = []
    for path in ordered:
        name = path.stem.replace("backtest_result_", "")
        reports.append(build_report(load_result(path), name))
    return reports


# --------------------------------------------------------------------------
# Self-tests (synthetic data only)
# --------------------------------------------------------------------------
def _approx(a: float | None, b: float, tol: float = 1e-6) -> bool:
    return a is not None and abs(a - b) <= tol


def _fake_trade(i: int, pnl: float, entry: str, side: str = "BUY", balance: float = 0.0,
                exit_reason: str = "TAKE_PROFIT", score: int = 7) -> dict[str, Any]:
    return {
        "trade_id": i, "side": side, "entry_time_utc": entry, "exit_time_utc": entry,
        "exit_reason": exit_reason, "holding_minutes": 10.0, "planned_net_reward_risk": 1.5,
        "gross_pnl_usd": pnl + 0.1, "cost_usd": 0.1, "net_pnl_usd": pnl,
        "r_multiple": pnl, "balance_after_usd": balance, "signal_score": score,
        "target_source": "M15_SWING_HIGH",
    }


def _expect_error(exc_type: type, func: Callable[[], Any], label: str) -> None:
    try:
        func()
    except exc_type:
        return
    raise AssertionError(f"Expected {exc_type.__name__} for: {label}")


def run_self_tests() -> None:
    # 1) Hand-computed example. P/L: +2 -1 -1 +3 -1 -1 -1 +1 on a 100 USD start.
    pnl = [2, -1, -1, 3, -1, -1, -1, 1]
    times = ["2025-01-06T08:00:00Z", "2025-01-06T13:00:00Z", "2025-01-07T17:00:00Z",
             "2025-01-08T23:00:00Z", "2025-01-09T03:00:00Z", "2025-02-03T09:00:00Z",
             "2025-02-04T12:00:00Z", "2025-02-05T21:59:00Z"]
    balance = 100.0
    trades = []
    for i, (p, t) in enumerate(zip(pnl, times), start=1):
        balance += p
        trades.append(_fake_trade(i, p, t, "BUY" if i % 2 else "SELL", balance))
    window = {"first_close_utc": "2025-01-06T00:00:00Z", "last_close_utc": "2025-02-07T00:00:00Z"}
    m = compute_metrics(trades, starting_balance_usd=100.0, window=window)
    o = m["overall"]
    assert (o["trades"], o["wins"], o["losses"], o["breakeven"]) == (8, 3, 5, 0)
    assert _approx(o["win_rate_pct"], 37.5) and _approx(o["net_profit_usd"], 1.0)
    assert _approx(o["gross_profit_usd"], 6.0) and _approx(o["gross_loss_usd"], -5.0)
    assert _approx(o["profit_factor"], 1.2)
    assert _approx(o["average_win_usd"], 2.0) and _approx(o["average_loss_usd"], -1.0)
    assert _approx(o["average_realized_reward_risk"], 2.0)
    assert _approx(o["breakeven_win_rate_pct_at_realized_rr"], 33.33, 0.01)
    assert _approx(o["max_drawdown_usd"], 3.0)           # peak 103 -> trough 100
    assert _approx(o["max_drawdown_pct"], 100 * 3 / 103, 0.01)
    assert o["longest_losing_streak"] == 3
    assert _approx(o["expectancy_usd_per_trade"], 0.125)
    assert _approx(o["ending_balance_usd"], 101.0) and _approx(o["return_pct"], 1.0)
    assert _approx(o["total_costs_usd"], 0.8) and _approx(o["net_profit_before_costs_usd"], 1.8)
    assert _approx(o["net_profit_after_costs_usd"], 1.0)
    assert o["low_sample"] is True and o["days_with_trades"] == 7
    assert _approx(o["trades_per_weekday"], 8 / 25)      # 6 Jan .. 7 Feb 2025 = 5 weeks = 25 weekdays
    assert _approx(o["average_holding_minutes"], 10.0)
    sessions = m["by_session"]
    assert sessions["LONDON"]["trades"] == 2             # 08:00, 09:00
    assert sessions["LONDON_NY_OVERLAP"]["trades"] == 2  # 13:00, 12:00
    assert sessions["NEW_YORK"]["trades"] == 2           # 17:00, 21:59
    assert sessions["ASIA"]["trades"] == 2               # 23:00, 03:00
    assert list(m["by_month"]) == ["2025-01", "2025-02"] and m["by_month"]["2025-02"]["trades"] == 3
    assert m["by_side"]["BUY"]["trades"] == 4 and m["by_side"]["SELL"]["trades"] == 4
    for group in ("by_session", "by_month", "by_side", "by_exit_reason", "by_signal_score",
                  "by_target_source"):
        assert sum(b["trades"] for b in m[group].values()) == 8, group
        assert _approx(sum(b["net_profit_usd"] for b in m[group].values()), 1.0), group
    assert all(b["low_sample"] for b in sessions.values())
    print("[1] hand-computed metrics and breakdowns: PASSED")

    # 2) Edge cases: no trades, only wins, only losses, break-even trade.
    empty = compute_metrics([], starting_balance_usd=100.0)["overall"]
    assert empty["trades"] == 0 and empty["win_rate_pct"] is None and empty["profit_factor"] is None
    assert empty["max_drawdown_usd"] == 0.0 and empty["longest_losing_streak"] == 0
    winners = [_fake_trade(1, 1.0, times[0], balance=101.0), _fake_trade(2, 2.0, times[1], balance=103.0)]
    w = compute_metrics(winners, starting_balance_usd=100.0)["overall"]
    assert w["profit_factor"] is None and w["win_rate_pct"] == 100.0 and w["max_drawdown_usd"] == 0.0
    assert w["average_loss_usd"] is None and w["breakeven_win_rate_pct_at_realized_rr"] is None
    losers = [_fake_trade(1, -1.0, times[0], balance=99.0), _fake_trade(2, -2.0, times[1], balance=97.0)]
    lo = compute_metrics(losers, starting_balance_usd=100.0)["overall"]
    assert lo["profit_factor"] == 0.0 and lo["average_win_usd"] is None and lo["longest_losing_streak"] == 2
    assert _approx(lo["max_drawdown_usd"], 3.0)
    flat = compute_metrics([_fake_trade(1, 0.0, times[0], balance=100.0)], starting_balance_usd=100.0)["overall"]
    assert flat["breakeven"] == 1 and flat["wins"] == 0 and flat["losses"] == 0
    print("[2] edge cases (no trades, all wins, all losses, break-even): PASSED")

    # 3) Invalid input is rejected.
    bad = dict(trades[0]); del bad["net_pnl_usd"]
    _expect_error(ValueError, lambda: compute_metrics([bad], starting_balance_usd=100.0), "missing field")
    nan = dict(trades[0], net_pnl_usd=float("nan"))
    _expect_error(ValueError, lambda: compute_metrics([nan], starting_balance_usd=100.0), "NaN pnl")
    _expect_error(ValueError, lambda: compute_metrics(list(reversed(trades)), starting_balance_usd=100.0),
                  "unordered trades")
    _expect_error(ValueError, lambda: compute_metrics(trades, starting_balance_usd=0), "zero balance")
    _expect_error(ValueError, lambda: compute_metrics([dict(trades[0], side="HOLD")],
                                                       starting_balance_usd=100.0), "bad side")
    _expect_error(ValueError, lambda: build_report({"config": {}, "stats": {}, "trades": []}), "bad config")
    _expect_error(ValueError, lambda: build_report({"trades": []}), "missing keys")
    mismatch = {"config": {"spread_pips": 1.2, "slippage_per_side_pips": 0.2, "starting_balance_usd": 100.0},
                "stats": {}, "window": window, "trades": [dict(trades[0], balance_after_usd=500.0)]}
    _expect_error(ValueError, lambda: build_report(mismatch), "balance mismatch")
    _expect_error(ValueError, lambda: report_from_files([]), "no input files")
    _expect_error(FileNotFoundError, lambda: load_result("/nonexistent/result.json"), "missing file")
    print("[3] invalid input handling: PASSED")

    # 4) Real backtest output on synthetic candles: internal consistency and files.
    from backtest import BacktestConfig, run_backtest, write_outputs
    from strategy import StrategyOptions, StrategyPipeline, _synthetic_candles

    pipeline = StrategyPipeline(_synthetic_candles(), StrategyOptions(min_score=3))
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / "bt"
        for spread in (2.3, 1.2):
            result = run_backtest(pipeline, BacktestConfig(spread_pips=spread))
            assert result["trades"], "synthetic backtest produced no trades"
            write_outputs(folder, f"spread{spread}_slip0.2", result)
        reports = report_from_files(sorted(folder.glob("backtest_result_*.json")))
        assert [r["config"]["spread_pips"] for r in reports] == [1.2, 2.3], "scenarios not ordered"
        for report in reports:
            o = report["overall"]
            n = o["trades"]
            assert n > 0 and o["wins"] + o["losses"] + o["breakeven"] == n
            assert _approx(o["net_profit_usd"], o["net_profit_before_costs_usd"] - o["total_costs_usd"], 2e-3)
            for group in ("by_session", "by_month", "by_side", "by_exit_reason",
                          "by_signal_score", "by_target_source"):
                assert sum(b["trades"] for b in report[group].values()) == n, group
                assert _approx(sum(b["net_profit_usd"] for b in report[group].values()),
                               o["net_profit_usd"], 2e-3), group
        # More spread must not improve the outcome on identical signals' costs.
        assert reports[1]["overall"]["total_costs_usd"] >= reports[0]["overall"]["total_costs_usd"] * 0.5

        out = Path(tmp) / "perf"
        paths = write_reports(reports, out)
        rows = list(csv.DictReader(open(paths["csv"], encoding="utf-8")))
        assert [r["spread_pips"] for r in rows] == ["1.2", "2.3"]
        assert list(rows[0]) == list(_SUMMARY_COLUMNS)
        assert json.load(open(paths["json"], encoding="utf-8"))[0]["scenario"] == reports[0]["scenario"]
        text = paths["txt"].read_text(encoding="utf-8")
        assert "does not establish profitability" in text and "By session" in text
        quiet_out, quiet_err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(quiet_out), contextlib.redirect_stderr(quiet_err):
            assert main(["--input-dir", str(folder), "--output-dir", str(Path(tmp) / "cli")]) == 0
            assert (Path(tmp) / "cli" / "performance_summary.csv").is_file()
            _expect_error(SystemExit, lambda: main(["--input-dir", str(Path(tmp) / "empty_none")]),
                          "missing input directory")
            (Path(tmp) / "empty").mkdir()
            _expect_error(SystemExit, lambda: main(["--input-dir", str(Path(tmp) / "empty")]),
                          "no result files")
    print("[4] real backtest output, consistency checks, CSV/JSON/text files, CLI: PASSED")

    print("performance_report.py self-tests: ALL PASSED (synthetic data only; "
          "this says nothing about profitability)")


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AYMAN EURUSD V1 performance report")
    parser.add_argument("--self-test", action="store_true", help="run the synthetic-data self-tests")
    parser.add_argument("--input-dir", help="folder containing backtest_result_*.json")
    parser.add_argument("--input", nargs="+", help="one or more backtest_result_*.json files")
    parser.add_argument("--output-dir", default="data/reports/performance")
    args = parser.parse_args(argv)

    if args.self_test or not (args.input_dir or args.input):
        run_self_tests()
    if args.input_dir or args.input:
        files: list[Path] = [Path(p) for p in (args.input or [])]
        if args.input_dir:
            folder = Path(args.input_dir)
            if not folder.is_dir():
                parser.error(f"input directory not found: {folder}")
            files += sorted(folder.glob("backtest_result_*.json"))
        if not files:
            parser.error("no backtest_result_*.json files found")
        reports = report_from_files(files)
        paths = write_reports(reports, args.output_dir)
        print(format_text(reports))
        print("Saved:", ", ".join(str(p) for p in paths.values()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
