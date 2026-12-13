"""Independent audit of existing cTrader EURUSD historical data."""

import argparse
import csv
import gzip
import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

TIMEFRAMES = {
    "M1": 60,
    "M5": 300,
    "M15": 900,
    "H1": 3600,
    "H4": 14400,
}


def parse_utc(value):
    stamp = datetime.fromisoformat(
        str(value).replace("Z", "+00:00")
    )

    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError("Timestamp must include timezone")

    return stamp.astimezone(timezone.utc)


def load_candles(path, timeframe):
    if timeframe not in TIMEFRAMES:
        raise ValueError("Unsupported timeframe")

    path = Path(path)
    rows = []
    previous = None

    with gzip.open(
        path, "rt", encoding="utf-8", newline=""
    ) as handle:

        reader = csv.DictReader(handle)

        required = {
            "timestamp_utc",
            "open",
            "high",
            "low",
            "close",
            "timeframe",
        }

        if not reader.fieldnames or not required.issubset(
            reader.fieldnames
        ):
            raise ValueError("Missing required CSV columns")

        for line, raw in enumerate(reader, start=2):

            stamp = parse_utc(raw["timestamp_utc"])

            values = {
                key: float(raw[key])
                for key in ("open", "high", "low", "close")
            }

            if not all(math.isfinite(v) for v in values.values()):
                raise ValueError(f"Invalid numeric value at line {line}")

            o = values["open"]
            h = values["high"]
            low = values["low"]
            c = values["close"]

            if low > min(o, c) or h < max(o, c) or low > h:
                raise ValueError(f"Invalid OHLC at line {line}")

            if raw["timeframe"].upper() != timeframe:
                raise ValueError(f"Wrong timeframe at line {line}")

            if previous is not None and stamp <= previous:
                raise ValueError(
                    f"Duplicate/out-of-order timestamp at line {line}"
                )

            previous = stamp

            rows.append({
                "timestamp": stamp.isoformat(),
                "timestamp_utc": stamp.isoformat(),
                **values,
                "timeframe": timeframe,
                "tick_volume": int(float(raw.get("tick_volume") or 0)),
                "closed_at": (
                    stamp + timedelta(seconds=TIMEFRAMES[timeframe])
                ).isoformat(),
            })

    if not rows:
        raise ValueError(f"No data found: {path}")

    return rows


def audit_candles(rows, timeframe):
    if not rows:
        raise ValueError("Empty candle list")

    seconds = TIMEFRAMES[timeframe]
    stamps = [parse_utc(row["timestamp"]) for row in rows]

    gaps = []
    missing = 0

    for previous, current in zip(stamps, stamps[1:]):
        delta = int((current - previous).total_seconds())

        if delta <= 0:
            raise ValueError("Invalid chronological order")

        if delta > seconds:
            count = max(0, delta // seconds - 1)
            missing += count

            gaps.append({
                "after": previous.isoformat(),
                "before": current.isoformat(),
                "elapsed_seconds": delta,
                "estimated_missing_bars": count,
            })

    return {
        "timeframe": timeframe,
        "rows": len(rows),
        "first_open_utc": stamps[0].isoformat(),
        "last_open_utc": stamps[-1].isoformat(),
        "last_close_utc": (
            stamps[-1] + timedelta(seconds=seconds)
        ).isoformat(),
        "gap_segments": len(gaps),
        "estimated_missing_intervals": missing,
        "largest_gap_hours": round(
            max(
                (g["elapsed_seconds"] for g in gaps),
                default=0,
            ) / 3600,
            3,
        ),
        "gaps": gaps,
        "gap_policy": (
            "Gaps are reported, not filled. "
            "Weekend and holiday closures are not automatically "
            "classified as corrupted data."
        ),
    }


def run_audit(data_dir):
    report = {
        "symbol": "EURUSD",
        "source": "Existing cTrader historical artifacts",
        "timestamp_semantics": "UTC candle OPEN time",
        "cost_data_available": False,
        "cost_warning": (
            "Historical bid/ask spread, commission and slippage "
            "are not present in the OHLC files."
        ),
        "timeframes": {},
    }

    for timeframe in TIMEFRAMES:
        path = Path(data_dir) / f"EURUSD_{timeframe}.csv.gz"
        rows = load_candles(path, timeframe)
        report["timeframes"][timeframe] = audit_candles(
            rows, timeframe
        )

    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", default="data/raw")
    parser.add_argument(
        "--report",
        default="data/reports/historical_data_audit.json",
    )
    args = parser.parse_args()

    report = run_audit(args.data_dir)

    output = Path(args.report)
    output.parent.mkdir(parents=True, exist_ok=True)

    output.write_text(
        json.dumps(report, indent=2),
        encoding="utf-8",
    )

    print("AYMAN HISTORICAL DATA AUDIT")

    for tf, result in report["timeframes"].items():
        print(
            f'{tf}: rows={result["rows"]:,} '
            f'gaps={result["gap_segments"]:,} '
            f'missing={result["estimated_missing_intervals"]:,}'
        )

    print(f"Report: {output}")
    print("Original data was not modified.")


if __name__ == "__main__":
    main()
