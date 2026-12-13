#!/usr/bin/env python3
"""AYMAN EURUSD Temporal Data Quality."""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json

from collections import Counter
from datetime import datetime, timezone
from pathlib import Path


TIMEFRAMES = {
    "M1": 60,
    "M5": 300,
    "M15": 900,
    "H1": 3600,
    "H4": 14400,
}


def parse_utc(value: str) -> datetime:
    try:
        dt = datetime.fromisoformat(
            value.strip().replace("Z", "+00:00")
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"Invalid timestamp: {value!r}"
        ) from exc

    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(
            f"Naive timestamp rejected: {value!r}"
        )

    return dt.astimezone(timezone.utc)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()

    with path.open("rb") as stream:
        for chunk in iter(
            lambda: stream.read(1024 * 1024),
            b"",
        ):
            digest.update(chunk)

    return digest.hexdigest()


def classify_gap(
    previous: datetime,
    current: datetime,
    elapsed_seconds: int,
) -> str:

    if elapsed_seconds >= 12 * 3600:

        if (
            previous.weekday() == 4
            and current.weekday() == 6
            and 36 * 3600 <= elapsed_seconds <= 60 * 3600
        ):
            return "weekend_pattern_candidate"

        if (
            previous.weekday() == 4
            and current.weekday() == 0
            and 60 * 3600 < elapsed_seconds <= 96 * 3600
        ):
            return "weekend_plus_closure_candidate"

        return "long_closure_candidate"

    return "intraday_unclassified"


def analyze_timestamps(
    timestamps: list[datetime],
    interval_seconds: int,
) -> dict:

    if interval_seconds <= 0:
        raise ValueError(
            "interval_seconds must be positive"
        )

    if not timestamps:
        raise ValueError(
            "No candle timestamps found"
        )

    events = []

    segment_count = 1

    weekday_counts = Counter()
    hour_counts = Counter()

    non_aligned_count = 0

    segment_ids = [0]

    for index in range(1, len(timestamps)):

        previous = timestamps[index - 1]
        current = timestamps[index]

        delta = int(
            (current - previous).total_seconds()
        )

        if delta <= 0:

            reason = (
                "duplicate"
                if delta == 0
                else "out_of_order"
            )

            raise ValueError(
                f"{reason} timestamp at index {index}"
            )

        if delta > interval_seconds:

            non_aligned = (
                delta % interval_seconds != 0
            )

            if non_aligned:
                non_aligned_count += 1

            raw_slots = (
                delta // interval_seconds - 1
                if not non_aligned
                else None
            )

            classification = classify_gap(
                previous,
                current,
                delta,
            )

            weekday_counts[
                str(previous.weekday())
            ] += 1

            hour_counts[
                f"{previous.hour:02d}"
            ] += 1

            events.append({

                "previous_timestamp_utc":
                    previous.isoformat().replace(
                        "+00:00", "Z"
                    ),

                "next_timestamp_utc":
                    current.isoformat().replace(
                        "+00:00", "Z"
                    ),

                "elapsed_seconds": delta,

                "elapsed_hours": round(
                    delta / 3600,
                    4,
                ),

                "raw_interval_slots_between_candles":
                    raw_slots,

                "non_aligned_elapsed":
                    non_aligned,

                "classification":
                    classification,

                "segment_before":
                    segment_count - 1,

                "segment_after":
                    segment_count,

            })

            segment_count += 1

        segment_ids.append(segment_count - 1)

    counts = Counter(
        event["classification"]
        for event in events
    )

    return {

        "candles": len(timestamps),

        "gap_events": len(events),

        "contiguous_segments": segment_count,

        "non_aligned_gap_events": non_aligned_count,

        "classification_counts":
            dict(sorted(counts.items())),

        "gap_start_weekday_utc_counts":
            dict(sorted(weekday_counts.items())),

        "gap_start_hour_utc_counts":
            dict(sorted(hour_counts.items())),

        "gap_events": events,

        "segment_id_first": segment_ids[0],

        "segment_id_last": segment_ids[-1],

        "segment_id_rule":
            "A new segment starts after every timestamp gap.",

    }


def load_timestamps(path: Path) -> list[datetime]:

    timestamps = []

    with gzip.open(
        path,
        "rt",
        encoding="utf-8-sig",
        newline="",
    ) as stream:

        reader = csv.DictReader(stream)

        if (
            not reader.fieldnames
            or "timestamp_utc" not in reader.fieldnames
        ):
            raise ValueError(
                f"{path}: timestamp_utc column missing"
            )

        for row_number, row in enumerate(
            reader,
            start=2,
        ):

            try:
                timestamps.append(
                    parse_utc(row["timestamp_utc"])
                )

            except Exception as exc:

                raise ValueError(
                    f"{path}: row {row_number}: {exc}"
                ) from exc

    return timestamps


def run_quality_audit(
    data_dir: Path,
    report_path: Path,
) -> dict:

    before_hashes = {}

    timeframe_reports = {}

    for timeframe, interval in TIMEFRAMES.items():

        path = (
            data_dir
            / f"EURUSD_{timeframe}.csv.gz"
        )

        if not path.is_file():
            raise FileNotFoundError(
                f"Missing data file: {path}"
            )

        before_hashes[path.name] = sha256_file(path)

        timestamps = load_timestamps(path)

        timeframe_reports[timeframe] = {

            "interval_seconds": interval,

            **analyze_timestamps(
                timestamps,
                interval,
            ),

            "source_sha256_before":
                before_hashes[path.name],

        }

    after_hashes = {

        name: sha256_file(data_dir / name)

        for name in before_hashes

    }

    unchanged = (
        before_hashes == after_hashes
    )

    if not unchanged:
        raise RuntimeError(
            "Source data changed during audit"
        )

    report = {

        "report_name":
            "AYMAN EURUSD Temporal Data Quality",

        "source_files_unchanged": unchanged,

        "source_sha256_after": after_hashes,

        "policy": {

            "source_data_modified": False,

            "gaps_are_filled": False,

            "broker_session_calendar_assumed": False,

            "gap_classifications_are_candidates_only": True,

            "raw_interval_slots_are_not_missing_market_candles": True,

            "backtest_warning": (
                "Backtest windows and trade paths must "
                "remain inside one contiguous segment. "
                "This report alone does not prevent "
                "lookahead. Candle closure and decision "
                "timing must be enforced separately."
            ),

        },

        "timeframes": timeframe_reports,

    }

    report_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    report_path.write_text(
        json.dumps(
            report,
            indent=2,
        ),
        encoding="utf-8",
    )

    return report


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--data-dir",
        default="data/raw",
    )

    parser.add_argument(
        "--report",
        default="data/reports/temporal_data_quality.json",
    )

    args = parser.parse_args()

    report = run_quality_audit(
        Path(args.data_dir),
        Path(args.report),
    )

    print(
        "AYMAN TEMPORAL DATA QUALITY"
    )

    print(
        "Source files unchanged:",
        report["source_files_unchanged"],
    )

    for timeframe, item in report["timeframes"].items():

        print(
            f"{timeframe}: "
            f"candles={item['candles']} "
            f"gaps={item['gap_events']} "
            f"segments={item['contiguous_segments']} "
            f"non_aligned={item['non_aligned_gap_events']}"
        )

        print(
            "  classifications:",
            item["classification_counts"],
        )

    print(
        "Report:",
        args.report,
    )


if __name__ == "__main__":
    main()
