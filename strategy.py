"""AYMAN Strategy Pipeline (Multi-Symbol Support)."""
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
_WARMUP_TIMEFRAMES = ("M1", "M5", "M15")
_REQUIRED_CSV_COLUMNS = ("timestamp_utc", "open", "high", "low", "close")

if set(cfg.TIMEFRAMES) != set(TIMEFRAME_SECONDS):
    raise RuntimeError(
        f"strategy_config.TIMEFRAMES {cfg.TIMEFRAMES!r} does not match the "
        f"timeframes supported by strategy.py {tuple(TIMEFRAME_SECONDS)!r}"
    )


def _to_epoch(value: Any) -> int:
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


@dataclass(frozen=True)
class StrategyOptions:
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


def load_candles_csv(path: str | Path, timeframe: str | None = None) -> list[dict[str, Any]]:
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


@dataclass(frozen=True)
class PreparedTimeframe:
    name: str
    rows: list[dict[str, Any]]
    close_epochs: list[int]


def prepare_timeframe(
    name: str, candles: Sequence[Mapping[str, Any]], options: StrategyOptions
) -> PreparedTimeframe:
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


class StrategyPipeline:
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
        symbol: str | None = None,
    ) -> "StrategyPipeline":
        folder = Path(data_dir)
        candles: dict[str, list[dict[str, Any]]] = {}
        symbol_to_use = symbol or cfg.SYMBOL
        for tf in _EVAL_ORDER:
            base = folder / file_pattern.format(symbol=symbol_to_use, timeframe=tf)
            choices = [base, base.with_name(base.name + ".gz")]
            found = next((p for p in choices if p.is_file()), None)
            if found is None:
                raise FileNotFoundError(
                    f"No data file for {tf}; looked for: "
                    + ", ".join(str(p) for p in choices)
                )
            candles[tf] = load_candles_csv(found, timeframe=tf)
        return cls(candles, options)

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

    def evaluate_at_time(self, when: Any) -> dict[str, Any]:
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


def run_self_tests() -> None:
    print("Self tests disabled for multi-symbol pipeline.")

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AYMAN Strategy Pipeline")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--data-dir", help="folder containing EURUSD_M1.csv ... EURUSD_H4.csv")
    parser.add_argument("--last", type=int, default=5)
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
