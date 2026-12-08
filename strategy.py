"""AYMAN EURUSD V1 - strategy pipeline (links all analysis modules).

What this file does
-------------------
1. Loads the historical candles of the five timeframes (M1, M5, M15, H1, H4).
2. For each timeframe, in this exact order:
       indicators.calculate_indicators
       -> market_structure.analyze_market_structure
       -> ict_analysis.analyze_ict
   (ICT must run AFTER market structure so BOS/CHOCH events exist for the
   order-block logic.)
3. At any evaluation time T, selects from every timeframe the LAST candle
   that was fully CLOSED at T, and passes those five rows to
   entry_engine.evaluate_entry.
4. Returns BUY / SELL / WAIT with the reference price, signal time, reasons
   and scores, plus an audit record of exactly which candles were used.

Closed-candle and look-ahead rules
----------------------------------
* The CSV column ``timestamp_utc`` is treated as the candle OPEN time.
  A candle opened at O on timeframe D is closed at O + D.
* A candle is usable at time T only if O + D <= T.
* Every analysis module is causal (row i uses rows <= i only), so computing
  them once over the whole series and then reading the last closed row gives
  the same values as computing on data truncated at T. The self-tests prove
  this by truncating and by poisoning all future candles.
* The signal is known at the CLOSE of the M1 candle (time T). The earliest
  possible execution is the OPEN of the next M1 candle (``execution_not_before_utc``).
  A backtest must not fill at the signal candle's own prices.

Safety blocks (result is WAIT, ``evaluated`` is False)
------------------------------------------------------
* NO_CLOSED_CANDLE : a timeframe has no closed candle yet at T.
* STALE_DATA       : the last closed candle of a timeframe is older than
                     ``max_lag_multiple`` x timeframe length (e.g. after the
                     weekend gap). Set ``max_lag_multiple=None`` to disable.
* WARMUP           : EMA 200 is not yet available on M1, M5 or M15.

Memory note: rows are kept in memory with all analysis fields. The full M1
history (about 739k candles) needs roughly 1.5-2.5 GB of RAM. Fine for
GitHub Actions; not suitable for a phone.

This module does not size positions, set stops or targets, or place orders.
Those are handled later by risk_manager.py and the backtest engine.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import inspect
import math
import random
import sys
import tempfile
from bisect import bisect_right
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import strategy_config as cfg
from entry_engine import DEFAULT_MIN_SCORE, MAX_SCORE, evaluate_entry
from ict_analysis import analyze_ict
from indicators import calculate_indicators
from market_structure import analyze_market_structure

TIMEFRAME_SECONDS: dict[str, int] = {
    "M1": 60,
    "M5": 300,
    "M15": 900,
    "H1": 3600,
    "H4": 14400,
}
_EVAL_ORDER = ("M1", "M5", "M15", "H1", "H4")
# entry_engine reads ema_50/ema_200 only on these timeframes.
_WARMUP_TIMEFRAMES = ("M1", "M5", "M15")
_REQUIRED_CSV_COLUMNS = ("timestamp_utc", "open", "high", "low", "close")

if set(cfg.TIMEFRAMES) != set(TIMEFRAME_SECONDS):
    raise RuntimeError(
        f"strategy_config.TIMEFRAMES {cfg.TIMEFRAMES!r} does not match the "
        f"timeframes supported by strategy.py {tuple(TIMEFRAME_SECONDS)!r}"
    )


# --------------------------------------------------------------------------
# Time helpers
# --------------------------------------------------------------------------
def _to_epoch(value: Any) -> int:
    """Convert a timezone-aware datetime, ISO string or epoch seconds to int UTC seconds."""
    if isinstance(value, bool):
        raise ValueError("a boolean is not a valid time")
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            raise ValueError("time must be finite")
        return int(value)
    if isinstance(value, datetime):
        moment = value
    else:
        text = str(value).strip().replace("Z", "+00:00")
        moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise ValueError(f"time {value!r} has no timezone; UTC must be explicit")
    return int(moment.astimezone(timezone.utc).timestamp())


def _iso(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------
# Options
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class StrategyOptions:
    """Tunable settings. Defaults are starting points, not tested optima.

    min_score:
        Minimum score for BUY/SELL (entry_engine default is 7). It must be
        tuned on In-Sample data only.
    swing_left / swing_right / ob_lookback:
        Passed to BOTH market_structure and ict_analysis so they agree.
    max_lag_multiple:
        A timeframe is stale if (T - last closed candle's close) is greater
        than this many timeframe lengths. None disables the check.
    """

    min_score: int = DEFAULT_MIN_SCORE
    max_entry_distance_atr: float = 0.50
    swing_left: int = 3
    swing_right: int = 3
    ob_lookback: int = 10
    max_lag_multiple: float | None = 2.0

    def __post_init__(self) -> None:
        if isinstance(self.min_score, bool) or not isinstance(self.min_score, int):
            raise ValueError("min_score must be an integer")
        if not 1 <= self.min_score <= MAX_SCORE:
            raise ValueError(f"min_score must be between 1 and {MAX_SCORE}")
        if self.max_entry_distance_atr < 0:
            raise ValueError("max_entry_distance_atr cannot be negative")
        for name in ("swing_left", "swing_right", "ob_lookback"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be an integer >= 1")
        if self.max_lag_multiple is not None and self.max_lag_multiple < 1:
            raise ValueError("max_lag_multiple must be >= 1 or None")


# --------------------------------------------------------------------------
# CSV loading
# --------------------------------------------------------------------------
def load_candles_csv(path: str | Path, timeframe: str | None = None) -> list[dict[str, Any]]:
    """Load one timeframe CSV (plain or .gz) into clean candle dictionaries.

    Expected header (extra columns are ignored):
        timestamp_utc,open,high,low,close,tick_volume,symbol,symbol_id,timeframe

    Rows must already be strictly chronological; unsorted or duplicate
    timestamps raise ValueError (the data is never silently re-sorted).
    Only timestamp_utc, open, high, low, close are kept, to save memory.
    """
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError(f"Candle file not found: {file_path}")
    opener = gzip.open if file_path.suffix == ".gz" else open

    rows: list[dict[str, Any]] = []
    previous: int | None = None
    with opener(file_path, "rt", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fields = reader.fieldnames or []
        missing = [name for name in _REQUIRED_CSV_COLUMNS if name not in fields]
        if missing:
            raise ValueError(f"{file_path.name}: missing columns: {', '.join(missing)}")
        has_timeframe_column = "timeframe" in fields

        for line_number, record in enumerate(reader, start=2):
            try:
                if timeframe and has_timeframe_column:
                    found = (record["timeframe"] or "").strip()
                    if found != timeframe:
                        raise ValueError(f"timeframe is {found!r}, expected {timeframe!r}")
                stamp = (record["timestamp_utc"] or "").strip()
                epoch = _to_epoch(stamp)
                o = float(record["open"])
                h = float(record["high"])
                low = float(record["low"])
                c = float(record["close"])
                if not all(math.isfinite(x) for x in (o, h, low, c)):
                    raise ValueError("price is not finite")
            except (ValueError, TypeError) as exc:
                raise ValueError(f"{file_path.name} line {line_number}: {exc}") from exc
            if previous is not None and epoch <= previous:
                raise ValueError(
                    f"{file_path.name} line {line_number}: timestamps must be "
                    "strictly increasing (duplicate or unsorted row)"
                )
            previous = epoch
            rows.append(
                {"timestamp_utc": stamp, "open": o, "high": h, "low": low, "close": c}
            )

    if not rows:
        raise ValueError(f"{file_path.name}: no candle rows")
    return rows


# --------------------------------------------------------------------------
# Per-timeframe preparation
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class PreparedTimeframe:
    """Fully analysed candles of one timeframe plus their closing times."""

    name: str
    rows: list[dict[str, Any]]
    close_epochs: list[int]


def prepare_timeframe(
    name: str, candles: Sequence[Mapping[str, Any]], options: StrategyOptions
) -> PreparedTimeframe:
    """Run indicators -> market structure -> ICT on one timeframe."""
    if name not in TIMEFRAME_SECONDS:
        raise ValueError(f"Unsupported timeframe {name!r}")
    duration = TIMEFRAME_SECONDS[name]
    raw = list(candles)
    if not raw:
        raise ValueError(f"{name}: no candles")

    opens: list[int] = []
    for i, row in enumerate(raw):
        stamp = row.get("timestamp_utc")
        if stamp in (None, ""):
            raise ValueError(f"{name} row {i}: timestamp_utc is required")
        try:
            opens.append(_to_epoch(stamp))
        except ValueError as exc:
            raise ValueError(f"{name} row {i}: {exc}") from exc
    for i in range(1, len(opens)):
        gap = opens[i] - opens[i - 1]
        if gap <= 0:
            raise ValueError(f"{name} row {i}: timestamps must be strictly increasing")
        if gap < duration:
            raise ValueError(
                f"{name} row {i}: candles overlap ({gap}s apart, "
                f"timeframe is {duration}s); closed-candle logic would be unsafe"
            )

    rows = calculate_indicators(raw)
    rows = analyze_market_structure(
        rows, left_bars=options.swing_left, right_bars=options.swing_right
    )
    rows = analyze_ict(
        rows,
        swing_left=options.swing_left,
        swing_right=options.swing_right,
        ob_lookback=options.ob_lookback,
    )
    return PreparedTimeframe(name, rows, [o + duration for o in opens])


# --------------------------------------------------------------------------
# Pipeline
# --------------------------------------------------------------------------
class StrategyPipeline:
    """Five analysed timeframes and a closed-candle-safe evaluator."""

    def __init__(
        self,
        candles_by_timeframe: Mapping[str, Sequence[Mapping[str, Any]]],
        options: StrategyOptions | None = None,
    ) -> None:
        if not cfg.USE_CLOSED_CANDLES_ONLY or not cfg.FORBID_LOOKAHEAD:
            raise RuntimeError(
                "strategy_config requires USE_CLOSED_CANDLES_ONLY and "
                "FORBID_LOOKAHEAD to be True"
            )
        self.options = options or StrategyOptions()
        missing = [tf for tf in _EVAL_ORDER if tf not in candles_by_timeframe]
        if missing:
            raise ValueError(f"Missing timeframes: {', '.join(missing)}")
        self._tf: dict[str, PreparedTimeframe] = {
            tf: prepare_timeframe(tf, candles_by_timeframe[tf], self.options)
            for tf in _EVAL_ORDER
        }

    @classmethod
    def from_csv_directory(
        cls,
        data_dir: str | Path,
        options: StrategyOptions | None = None,
        file_pattern: str = "{symbol}_{timeframe}.csv",
    ) -> "StrategyPipeline":
        """Load e.g. EURUSD_M1.csv ... EURUSD_H4.csv (or the same name + .gz)."""
        folder = Path(data_dir)
        candles: dict[str, list[dict[str, Any]]] = {}
        for tf in _EVAL_ORDER:
            base = folder / file_pattern.format(symbol=cfg.SYMBOL, timeframe=tf)
            choices = [base, base.with_name(base.name + ".gz")]
            found = next((p for p in choices if p.is_file()), None)
            if found is None:
                raise FileNotFoundError(
                    f"No data file for {tf}; looked for: "
                    + ", ".join(str(p) for p in choices)
                )
            candles[tf] = load_candles_csv(found, timeframe=tf)
        return cls(candles, options)

    # ---- information ------------------------------------------------------
    @property
    def m1_count(self) -> int:
        return len(self._tf["M1"].rows)

    def m1_close_time(self, index: int) -> int:
        return self._tf["M1"].close_epochs[index]

    def summary(self) -> dict[str, dict[str, Any]]:
        info: dict[str, dict[str, Any]] = {}
        for tf in _EVAL_ORDER:
            prepared = self._tf[tf]
            duration = TIMEFRAME_SECONDS[tf]
            info[tf] = {
                "candles": len(prepared.rows),
                "first_open_utc": _iso(prepared.close_epochs[0] - duration),
                "last_close_utc": _iso(prepared.close_epochs[-1]),
            }
        return info

    # ---- evaluation -------------------------------------------------------
    def evaluate_at_time(self, when: Any) -> dict[str, Any]:
        """Evaluate using only candles fully closed at time `when` (UTC)."""
        t = _to_epoch(when)
        selected: dict[str, dict[str, Any]] = {}
        candles_used: dict[str, dict[str, Any]] = {}
        no_candle: list[str] = []
        stale: list[str] = []
        warmup: list[str] = []
        limit = self.options.max_lag_multiple

        for tf in _EVAL_ORDER:
            prepared = self._tf[tf]
            duration = TIMEFRAME_SECONDS[tf]
            index = bisect_right(prepared.close_epochs, t) - 1
            if index < 0:
                no_candle.append(tf)
                continue
            row = prepared.rows[index]
            close_epoch = prepared.close_epochs[index]
            lag = t - close_epoch
            selected[tf] = row
            candles_used[tf] = {
                "index": index,
                "open_time_utc": _iso(close_epoch - duration),
                "close_time_utc": _iso(close_epoch),
                "lag_seconds": lag,
            }
            if limit is not None and lag > limit * duration:
                stale.append(tf)
            if tf in _WARMUP_TIMEFRAMES and row.get("ema_200") is None:
                warmup.append(tf)

        if no_candle:
            return self._blocked("NO_CLOSED_CANDLE", no_candle, t, candles_used)
        if stale:
            return self._blocked("STALE_DATA", stale, t, candles_used)
        if warmup:
            return self._blocked("WARMUP", warmup, t, candles_used)

        # entry_engine reads the entry time from "time"; the source data only
        # has "timestamp_utc", so a copy of the M1 row gets the CLOSE time.
        m1_row = dict(selected["M1"])
        m1_row["time"] = candles_used["M1"]["close_time_utc"]

        result = evaluate_entry(
            m1_rows=[m1_row],
            m5_rows=[selected["M5"]],
            m15_rows=[selected["M15"]],
            h1_rows=[selected["H1"]],
            h4_rows=[selected["H4"]],
            min_score=self.options.min_score,
            max_entry_distance_atr=self.options.max_entry_distance_atr,
        )
        result["evaluated"] = True
        result["data_status"] = "OK"
        result["blocked_timeframes"] = []
        result["signal_time_utc"] = _iso(t)
        result["execution_not_before_utc"] = _iso(t)
        result["candles_used"] = candles_used
        return result

    def evaluate_m1_index(self, index: int) -> dict[str, Any]:
        """Evaluate at the CLOSE of the M1 candle with the given index."""
        if isinstance(index, bool) or not isinstance(index, int):
            raise TypeError("index must be an integer")
        if not 0 <= index < self.m1_count:
            raise IndexError(f"M1 index {index} is out of range (0..{self.m1_count - 1})")
        result = self.evaluate_at_time(self.m1_close_time(index))
        result["m1_index"] = index
        return result

    def iter_evaluations(
        self,
        start_index: int = 0,
        end_index: int | None = None,
        *,
        only_signals: bool = False,
    ) -> Iterator[dict[str, Any]]:
        """Yield an evaluation at the close of each M1 candle in [start, end)."""
        stop = self.m1_count if end_index is None else min(end_index, self.m1_count)
        for index in range(max(0, start_index), stop):
            result = self.evaluate_m1_index(index)
            if only_signals and result["signal"] not in ("BUY", "SELL"):
                continue
            yield result

    def _blocked(
        self,
        status: str,
        timeframes: list[str],
        t: int,
        candles_used: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        return {
            "signal": "WAIT",
            "evaluated": False,
            "data_status": status,
            "blocked_timeframes": list(timeframes),
            "buy_score": None,
            "sell_score": None,
            "min_score": self.options.min_score,
            "max_score": MAX_SCORE,
            "entry_reference_price": None,
            "entry_time": None,
            "entry_distance_check": "NOT_EVALUATED",
            "reasons": [],
            "buy_reasons": [],
            "sell_reasons": [],
            "evidence": {},
            "timeframes_used": [],
            "execution_ready": False,
            "signal_time_utc": _iso(t),
            "execution_not_before_utc": _iso(t),
            "candles_used": candles_used,
            "note": f"Not evaluated: {status} on {', '.join(timeframes)}.",
        }


# --------------------------------------------------------------------------
# Self-tests (synthetic data only; no real market data is used here)
# --------------------------------------------------------------------------
def _synthetic_m1(weeks: int = 3, seed: int = 7) -> list[dict[str, Any]]:
    """Synthetic M1 candles with FX-like weekly sessions (Sun 22:00 -> Fri 22:00 UTC)."""
    rng = random.Random(seed)
    first_open = datetime(2025, 1, 5, 22, 0, tzinfo=timezone.utc)  # a Sunday
    rows: list[dict[str, Any]] = []
    price = 1.1000
    drift = 0.0
    for week in range(weeks):
        week_start = first_open + timedelta(days=7 * week)
        for minute in range(5 * 24 * 60):
            if minute % 180 == 0:
                drift = rng.choice((-1, 0, 1)) * 0.00002
            o = round(price, 5)
            c = round(o + drift + rng.gauss(0, 0.00015), 5)
            h = round(max(o, c) + abs(rng.gauss(0, 0.00008)), 5)
            low = round(min(o, c) - abs(rng.gauss(0, 0.00008)), 5)
            stamp = (week_start + timedelta(minutes=minute)).strftime("%Y-%m-%dT%H:%M:%SZ")
            rows.append({"timestamp_utc": stamp, "open": o, "high": h, "low": low, "close": c})
            price = c
    return rows


def _aggregate(m1_rows: list[dict[str, Any]], seconds: int) -> list[dict[str, Any]]:
    buckets: dict[int, dict[str, Any]] = {}
    order: list[int] = []
    for r in m1_rows:
        epoch = _to_epoch(r["timestamp_utc"])
        start = epoch - epoch % seconds
        if start not in buckets:
            buckets[start] = {
                "timestamp_utc": _iso(start),
                "open": r["open"], "high": r["high"], "low": r["low"], "close": r["close"],
            }
            order.append(start)
        else:
            b = buckets[start]
            b["high"] = max(b["high"], r["high"])
            b["low"] = min(b["low"], r["low"])
            b["close"] = r["close"]
    return [buckets[s] for s in order]


def _synthetic_candles(weeks: int = 3, seed: int = 7) -> dict[str, list[dict[str, Any]]]:
    m1 = _synthetic_m1(weeks, seed)
    return {tf: (m1 if tf == "M1" else _aggregate(m1, TIMEFRAME_SECONDS[tf]))
            for tf in _EVAL_ORDER}


def _strip(result: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in result.items() if k != "m1_index"}


def _expect_error(exc_type: type, func: Any, label: str) -> None:
    try:
        func()
    except exc_type:
        return
    raise AssertionError(f"Expected {exc_type.__name__} for: {label}")


def _write_csv(path: Path, tf: str, rows: list[dict[str, Any]], gz: bool = False) -> None:
    opener = gzip.open if gz else open
    with opener(path, "wt", encoding="utf-8", newline="") as handle:
        handle.write("timestamp_utc,open,high,low,close,tick_volume,symbol,symbol_id,timeframe\n")
        for r in rows:
            handle.write(
                f"{r['timestamp_utc']},{r['open']},{r['high']},{r['low']},"
                f"{r['close']},10,EURUSD,1,{tf}\n"
            )


def run_self_tests() -> None:
    options = StrategyOptions(min_score=3)  # low threshold so synthetic data produces signals
    candles = _synthetic_candles()
    pipeline = StrategyPipeline(candles, options)
    close_epochs = {tf: [_to_epoch(r["timestamp_utc"]) + TIMEFRAME_SECONDS[tf]
                         for r in candles[tf]] for tf in _EVAL_ORDER}
    rng = random.Random(11)

    # 1) Real signatures of the existing modules match what this file calls.
    sig = inspect.signature
    assert {"ema_fast_period", "ema_slow_period", "rsi_period", "atr_period"} <= set(sig(calculate_indicators).parameters)
    assert {"left_bars", "right_bars"} <= set(sig(analyze_market_structure).parameters)
    assert {"swing_left", "swing_right", "ob_lookback"} <= set(sig(analyze_ict).parameters)
    assert {"m1_rows", "m5_rows", "m15_rows", "h1_rows", "h4_rows",
            "min_score", "max_entry_distance_atr"} <= set(sig(evaluate_entry).parameters)
    print("[1] interface compatibility with existing modules: PASSED")

    # 2) Enriched columns required by entry_engine exist on every timeframe.
    needed = ("ema_50", "ema_200", "atr_14", "market_trend", "structure_event",
              "liquidity_sweep", "fvg_type", "ob_type")
    for tf in _EVAL_ORDER:
        assert all(k in pipeline._tf[tf].rows[-1] for k in needed), tf
    assert any(r["ob_type"] for r in pipeline._tf["M15"].rows), "ICT ran before market structure?"
    print("[2] pipeline order and required fields: PASSED")

    # 3) Closed-candle synchronisation: last CLOSED candle, never an open one.
    in_progress = {"M5": 0, "M15": 0, "H1": 0, "H4": 0}
    checked = 0
    for k in list(range(0, pipeline.m1_count, 97)) + [pipeline.m1_count - 1]:
        res = pipeline.evaluate_m1_index(k)
        t = pipeline.m1_close_time(k)
        for tf, info in res["candles_used"].items():
            i = info["index"]
            ce = close_epochs[tf]
            assert ce[i] <= t, (tf, k)
            if i + 1 < len(ce):
                assert ce[i + 1] > t, (tf, k)
                if ce[i + 1] - TIMEFRAME_SECONDS[tf] <= t and tf in in_progress:
                    in_progress[tf] += 1
        checked += 1
    assert all(v > 0 for v in in_progress.values()), in_progress
    print(f"[3] closed-candle sync on {checked} points "
          f"(open candles skipped: {in_progress}): PASSED")

    # 4) No look-ahead: truncating the data at T, or poisoning everything after
    #    T (including candles still open at T), must not change the result.
    all_results = {k: pipeline.evaluate_m1_index(k) for k in range(0, pipeline.m1_count, 7)}
    signal_idx = [k for k, r in all_results.items() if r["signal"] in ("BUY", "SELL")]
    wait_ok_idx = [k for k, r in all_results.items()
                   if r["signal"] == "WAIT" and r["evaluated"]]
    assert len(signal_idx) >= 5 and len(wait_ok_idx) >= 3, (len(signal_idx), len(wait_ok_idx))
    sample = rng.sample(signal_idx, 6) + rng.sample(wait_ok_idx, 3)
    poison = {"open": 5.0, "high": 50.0, "low": 0.5, "close": 20.0}
    for k in sample:
        t = pipeline.m1_close_time(k)
        expected = _strip(pipeline.evaluate_m1_index(k))
        truncated, poisoned = {}, {}
        for tf in _EVAL_ORDER:
            n = bisect_right(close_epochs[tf], t)
            truncated[tf] = candles[tf][:n]
            poisoned[tf] = candles[tf][:n] + [
                {"timestamp_utc": r["timestamp_utc"], **poison} for r in candles[tf][n:]
            ]
        assert _strip(StrategyPipeline(truncated, options).evaluate_at_time(t)) == expected, k
        assert _strip(StrategyPipeline(poisoned, options).evaluate_at_time(t)) == expected, k
    print(f"[4] no look-ahead (truncation + future poisoning, {len(sample)} points, "
          f"{len(signal_idx[:6])} with signals): PASSED")

    # 5) Reproducibility.
    k = signal_idx[0]
    assert pipeline.evaluate_m1_index(k) == pipeline.evaluate_m1_index(k)
    print("[5] repeatable results: PASSED")

    # 6) Signal content: price, time, reasons, scores.
    res = pipeline.evaluate_m1_index(k)
    m1_row = pipeline._tf["M1"].rows[k]
    assert res["signal"] in ("BUY", "SELL") and res["evaluated"] and res["data_status"] == "OK"
    assert res["entry_reference_price"] == m1_row["close"]
    assert res["entry_time"] == res["signal_time_utc"] == res["execution_not_before_utc"]
    assert res["entry_time"] == _iso(pipeline.m1_close_time(k))
    assert res["reasons"] and isinstance(res["buy_score"], int) and isinstance(res["sell_score"], int)
    assert res["execution_ready"] is False
    print("[6] signal price/time/reasons/scores: PASSED")

    # 7) Safety blocks: nothing closed yet, warm-up, weekend stale data.
    first = pipeline.evaluate_m1_index(0)
    assert first["data_status"] == "NO_CLOSED_CANDLE" and first["signal"] == "WAIT"
    assert "M5" in first["blocked_timeframes"]
    early = pipeline.evaluate_m1_index(1000)
    assert early["data_status"] == "WARMUP" and "M15" in early["blocked_timeframes"]
    week_gap = pipeline.evaluate_m1_index(5 * 24 * 60)  # first M1 after the weekend
    assert week_gap["data_status"] == "STALE_DATA" and "H4" in week_gap["blocked_timeframes"]
    assert week_gap["signal"] == "WAIT" and week_gap["evaluated"] is False
    fresh = pipeline.evaluate_m1_index(5 * 24 * 60 + 119)  # 00:00 Monday: first H4 closed
    assert fresh["data_status"] != "STALE_DATA", fresh["blocked_timeframes"]
    no_stale = StrategyPipeline(candles, StrategyOptions(min_score=3, max_lag_multiple=None))
    assert no_stale.evaluate_m1_index(5 * 24 * 60)["data_status"] != "STALE_DATA"
    print("[7] no-candle / warm-up / weekend-stale blocks: PASSED")

    # 8) CSV round trip in the real file format (one file gzip-compressed).
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        for tf in _EVAL_ORDER:
            _write_csv(folder / (f"EURUSD_{tf}.csv" + (".gz" if tf == "M15" else "")),
                       tf, candles[tf], gz=(tf == "M15"))
        from_disk = StrategyPipeline.from_csv_directory(folder, options)
        for idx in rng.sample(range(pipeline.m1_count), 15) + signal_idx[:3]:
            assert from_disk.evaluate_m1_index(idx) == pipeline.evaluate_m1_index(idx), idx
        assert from_disk.summary()["M1"]["candles"] == len(candles["M1"])

        bad = folder / "bad.csv"
        bad.write_text("timestamp_utc,open,high,low,close\n"
                       "2025-01-05T22:01:00Z,1,1,1,1\n2025-01-05T22:00:00Z,1,1,1,1\n")
        _expect_error(ValueError, lambda: load_candles_csv(bad), "unsorted rows")
        bad.write_text("timestamp_utc,open,high,low,close\n"
                       "2025-01-05T22:00:00Z,1,1,1,1\n2025-01-05T22:00:00Z,1,1,1,1\n")
        _expect_error(ValueError, lambda: load_candles_csv(bad), "duplicate rows")
        bad.write_text("timestamp_utc,open,high,low\n2025-01-05T22:00:00Z,1,1,1\n")
        _expect_error(ValueError, lambda: load_candles_csv(bad), "missing column")
        bad.write_text("timestamp_utc,open,high,low,close,timeframe\n"
                       "2025-01-05T22:00:00Z,1,1,1,1,M5\n")
        _expect_error(ValueError, lambda: load_candles_csv(bad, "M1"), "wrong timeframe column")
        _expect_error(FileNotFoundError, lambda: load_candles_csv(folder / "none.csv"), "missing file")
        (folder / "EURUSD_H4.csv").unlink()
        _expect_error(FileNotFoundError, lambda: StrategyPipeline.from_csv_directory(folder),
                      "missing timeframe file")
    print("[8] CSV loading and data-error handling: PASSED")

    # 9) Invalid input and configuration guards.
    _expect_error(ValueError, lambda: StrategyOptions(min_score=0), "min_score 0")
    _expect_error(ValueError, lambda: StrategyOptions(min_score=11), "min_score 11")
    _expect_error(ValueError, lambda: StrategyOptions(swing_left=0), "swing_left 0")
    _expect_error(ValueError, lambda: StrategyOptions(max_lag_multiple=0.5), "max_lag_multiple 0.5")
    _expect_error(ValueError, lambda: pipeline.evaluate_at_time("2025-01-06T10:00:00"),
                  "time without timezone")
    _expect_error(IndexError, lambda: pipeline.evaluate_m1_index(pipeline.m1_count), "index out of range")
    overlap = [{"timestamp_utc": f"2025-01-06T10:0{i}:00Z", "open": 1.0, "high": 1.1,
                "low": 0.9, "close": 1.0} for i in range(4)]
    _expect_error(ValueError, lambda: prepare_timeframe("M5", overlap, options), "overlapping candles")
    _expect_error(ValueError, lambda: prepare_timeframe("M2", overlap, options), "unsupported timeframe")
    partial = {tf: candles[tf] for tf in ("M1", "M5")}
    _expect_error(ValueError, lambda: StrategyPipeline(partial, options), "missing timeframes")
    original = cfg.USE_CLOSED_CANDLES_ONLY
    cfg.USE_CLOSED_CANDLES_ONLY = False
    try:
        _expect_error(RuntimeError, lambda: StrategyPipeline(candles, options), "config closed-only flag")
    finally:
        cfg.USE_CLOSED_CANDLES_ONLY = original
    print("[9] input and configuration guards: PASSED")

    print("strategy.py self-tests: ALL PASSED (synthetic data only; "
          "this does not say anything about profitability)")


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AYMAN EURUSD V1 strategy pipeline")
    parser.add_argument("--self-test", action="store_true", help="run the synthetic-data self-tests")
    parser.add_argument("--data-dir", help="folder containing EURUSD_M1.csv ... EURUSD_H4.csv")
    parser.add_argument("--last", type=int, default=5, help="evaluate the last N M1 candles")
    parser.add_argument("--min-score", type=int, default=DEFAULT_MIN_SCORE)
    args = parser.parse_args(argv)

    if args.self_test or not args.data_dir:
        run_self_tests()
    if args.data_dir:
        pipeline = StrategyPipeline.from_csv_directory(
            args.data_dir, StrategyOptions(min_score=args.min_score)
        )
        for tf, info in pipeline.summary().items():
            print(f"{tf}: {info['candles']} candles, {info['first_open_utc']} -> {info['last_close_utc']}")
        start = max(0, pipeline.m1_count - max(1, args.last))
        for result in pipeline.iter_evaluations(start):
            print(result["signal_time_utc"], result["signal"], result["data_status"],
                  f"buy={result['buy_score']} sell={result['sell_score']}",
                  f"price={result['entry_reference_price']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
