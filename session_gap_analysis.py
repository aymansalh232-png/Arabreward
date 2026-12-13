from __future__ import annotations

import argparse
import csv
import gzip
import json

from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


TIMEFRAMES = {
    "M1": 60,
    "M5": 300,
    "M15": 900,
    "H1": 3600,
    "H4": 14400,
}

MAX_EXAMPLES = 30


def parse_timestamp(value: str) -> datetime:
    """
    Parse a timezone-aware ISO-8601 timestamp.
    All timestamps are normalized to UTC.
    """

    value = value.strip()

    if value.endswith("Z"):
        value = value[:-1] + "+00:00"

    try:
        result = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(
            f"Invalid timestamp: {value}"
        ) from exc

    if result.tzinfo is None:
        raise ValueError(
            f"Naive timestamp is not allowed: {value}"
        )

    return result.astimezone(timezone.utc)


def load_timestamps(file_path: Path) -> list[datetime]:
    """
    Read timestamps without modifying the source CSV.
    Supports gzip CSV files.
    """

    timestamps = []

    with gzip.open(
        file_path,
        mode="rt",
        encoding="utf-8-sig",
        newline="",
    ) as handle:

        reader = csv.DictReader(handle)

        if not reader.fieldnames:
            raise ValueError(
                f"Missing CSV header: {file_path}"
            )

        if "timestamp_utc" not in reader.fieldnames:
            raise ValueError(
                f"Missing timestamp_utc column: {file_path}"
            )

        for row_number, row in enumerate(reader, start=2):

            raw_timestamp = row.get("timestamp_utc")

            if not raw_timestamp:
                raise ValueError(
                    f"Empty timestamp at row {row_number}"
                )

            timestamps.append(
                parse_timestamp(raw_timestamp)
            )

    for index in range(1, len(timestamps)):

        if timestamps[index] <= timestamps[index - 1]:
            raise ValueError(
                f"Timestamps are not strictly increasing "
                f"at position {index}"
            )

    return timestamps


def classify_gap(
    previous: datetime,
    current: datetime,
    interval_seconds: int,
) -> Optional[dict]:
    """
    Classify the time gap between two consecutive candles.

    This is a conservative UTC-based classification.
    It does not claim to know the broker's exact sessions.
    """

    if previous.tzinfo is None or current.tzinfo is None:
        raise ValueError(
            "Both timestamps must be timezone-aware"
        )

    previous = previous.astimezone(timezone.utc)
    current = current.astimezone(timezone.utc)

    if interval_seconds <= 0:
        raise ValueError(
            "interval_seconds must be positive"
        )

    elapsed_seconds = (
        current - previous
    ).total_seconds()

    if elapsed_seconds <= interval_seconds:
        return None

    estimated_missing = max(
        1,
        round(elapsed_seconds / interval_seconds) - 1,
    )

    duration_hours = elapsed_seconds / 3600

    previous_day = previous.weekday()
    current_day = current.weekday()

    classification = None

    # Friday to Sunday: likely normal weekly closure.
    # A wide duration range allows for DST differences.
    if (
        previous_day == 4
        and current_day == 6
        and 36 <= duration_hours <= 60
    ):
        classification = "weekend_closure_likely"

    # Friday to Monday: possibly weekend plus holiday.
    elif (
        previous_day == 4
        and current_day == 0
        and 60 <= duration_hours <= 96
    ):
        classification = (
            "likely_weekend_plus_holiday_or_broker_closure"
        )

    # Long closures that do not match the normal
    # Friday-to-Sunday pattern.
    elif duration_hours >= 12:
        classification = (
            "likely_holiday_or_broker_closure"
        )

    # Short gaps are not automatically considered corruption.
    else:
        classification = "intraday_gap"

    return {
        "previous_timestamp_utc": previous.isoformat(),
        "next_timestamp_utc": current.isoformat(),
        "duration_hours": round(duration_hours, 4),
        "estimated_missing_bars": estimated_missing,
        "classification": classification,
        "interval_seconds": interval_seconds,
        "interval_aligned": (
            elapsed_seconds % interval_seconds == 0
        ),
    }


def analyze_timeframe(
    file_path: Path,
    timeframe: str,
) -> dict:

    if timeframe not in TIMEFRAMES:
        raise ValueError(
            f"Unsupported timeframe: {timeframe}"
        )

    interval_seconds = TIMEFRAMES[timeframe]

    timestamps = load_timestamps(file_path)

    classifications = Counter()

    total_gaps = 0
    estimated_missing = 0

    examples = []
    largest_gaps = []

    for index in range(1, len(timestamps)):

        gap = classify_gap(
            timestamps[index - 1],
            timestamps[index],
            interval_seconds,
        )

        if gap is None:
            continue

        total_gaps += 1

        category = gap["classification"]

        classifications[category] += 1

        estimated_missing += (
            gap["estimated_missing_bars"]
        )

        if len(examples) < MAX_EXAMPLES:
            examples.append(gap)

        largest_gaps.append(gap)

    largest_gaps.sort(
        key=lambda item: item["duration_hours"],
        reverse=True,
    )

    return {
        "timeframe": timeframe,
        "source_file": file_path.name,
        "candles_count": len(timestamps),
        "gap_segments": total_gaps,
        "estimated_missing_bars": estimated_missing,
        "classification_counts": dict(
            classifications
        ),
        "largest_gaps": largest_gaps[:10],
        "examples": examples,
    }


def run_analysis(
    data_dir: Path,
    report_path: Path,
) -> dict:

    results = {}

    for timeframe in TIMEFRAMES:

        file_path = (
            data_dir / f"EURUSD_{timeframe}.csv.gz"
        )

        if not file_path.exists():
            raise FileNotFoundError(
                f"Missing data file: {file_path}"
            )

        print(
            f"Analyzing {timeframe}..."
        )

        results[timeframe] = analyze_timeframe(
            file_path,
            timeframe,
        )

    report = {
        "report_name": "AYMAN EURUSD Session Gap Analysis",
        "generated_at_utc": datetime.now(
            timezone.utc
        ).isoformat(),
        "timezone": "UTC",
        "classification_policy": {
            "weekend_closure_likely": (
                "Friday to Sunday closure, "
                "36 to 60 hours."
            ),
            "likely_weekend_plus_holiday_or_broker_closure": (
                "Friday to Monday extended closure."
            ),
            "likely_holiday_or_broker_closure": (
                "Long gap of at least 12 hours."
            ),
            "intraday_gap": (
                "Gap shorter than 12 hours."
            ),
            "important": (
                "These are probabilistic classifications. "
                "They do not confirm broker trading sessions."
            ),
        },
        "data_integrity": {
            "original_data_modified": False,
            "missing_candles_filled": False,
            "candles_deleted": False,
        },
        "timeframes": results,
    }

    report_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with report_path.open(
        "w",
        encoding="utf-8",
    ) as handle:

        json.dump(
            report,
            handle,
            indent=2,
            ensure_ascii=False,
        )

    return report


def main():

    parser = argparse.ArgumentParser(
        description=(
            "AYMAN EURUSD Session Gap Analysis"
        )
    )

    parser.add_argument(
        "--data-dir",
        default="data/raw",
    )

    parser.add_argument(
        "--report",
        default="data/reports/session_gap_analysis.json",
    )

    args = parser.parse_args()

    report = run_analysis(
        Path(args.data_dir),
        Path(args.report),
    )

    print("\nAYMAN SESSION GAP ANALYSIS")

    for timeframe, result in report["timeframes"].items():

        print(
            f"{timeframe}: "
            f"candles={result['candles_count']} "
            f"gaps={result['gap_segments']} "
            f"missing_estimate="
            f"{result['estimated_missing_bars']}"
        )

        for category, count in (
            result["classification_counts"].items()
        ):
            print(
                f"  {category}: {count}"
            )

    print(
        f"\nReport: {args.report}"
    )

    print(
        "Original data was not modified."
    )


if __name__ == "__main__":
    main()
