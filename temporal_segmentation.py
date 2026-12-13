#!/usr/bin/env python3
"""AYMAN EURUSD Temporal Segmentation Engine."""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json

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

                timestamp = parse_utc(
                    row["timestamp_utc"]
                )

                if timestamps and timestamp <= timestamps[-1]:

                    reason = (
                        "duplicate"
                        if timestamp == timestamps[-1]
                        else "out_of_order"
                    )

                    raise ValueError(
                        f"{reason} timestamp"
                    )

                timestamps.append(timestamp)

            except Exception as exc:

                raise ValueError(
                    f"{path}: row {row_number}: {exc}"
                ) from exc

    if not timestamps:
        raise ValueError(
            f"No timestamps found in {path}"
        )

    return timestamps


def validate_interval(interval_seconds: int):

    if (
        not isinstance(interval_seconds, int)
        or isinstance(interval_seconds, bool)
        or interval_seconds <= 0
    ):
        raise ValueError(
            "interval_seconds must be a positive integer"
        )


def build_segment_ids(
    timestamps: list[datetime],
    interval_seconds: int,
) -> list[int]:

    validate_interval(interval_seconds)

    if not timestamps:
        raise ValueError(
            "timestamps cannot be empty"
        )

    segment_ids = [0]

    current_segment = 0

    previous = timestamps[0]

    for index in range(1, len(timestamps)):

        current = timestamps[index]

        delta = (
            current - previous
        ).total_seconds()

        if delta <= 0:

            reason = (
                "duplicate"
                if delta == 0
                else "out_of_order"
            )

            raise ValueError(
                f"{reason} timestamp at index {index}"
            )

        # Every gap starts a new independent segment.
        if delta > interval_seconds:
            current_segment += 1

        segment_ids.append(
            current_segment
        )

        previous = current

    return segment_ids


def window_is_contiguous(
    segment_ids: list[int],
) -> bool:

    if not segment_ids:
        return False

    first_segment = segment_ids[0]

    return all(
        segment_id == first_segment
        for segment_id in segment_ids
    )


def build_segment_metadata(
    timestamps: list[datetime],
    segment_ids: list[int],
) -> list[dict]:

    if len(timestamps) != len(segment_ids):
        raise ValueError(
            "Timestamp and segment ID lengths differ"
        )

    if not timestamps:
        return []

    segments = []

    start_index = 0

    for index in range(1, len(segment_ids) + 1):

        segment_finished = (
            index == len(segment_ids)
            or segment_ids[index] != segment_ids[start_index]
        )

        if segment_finished:

            segments.append({

                "segment_id": segment_ids[start_index],

                "start_index": start_index,

                "end_index": index - 1,

                "candle_count": (
                    index - start_index
                ),

                "start_timestamp_utc":
                    timestamps[start_index].isoformat().replace(
                        "+00:00", "Z"
                    ),

                "end_timestamp_utc":
                    timestamps[index - 1].isoformat().replace(
                        "+00:00", "Z"
                    ),

            })

            start_index = index

    return segments


def write_segment_map(
    output_path: Path,
    timestamps: list[datetime],
    segment_ids: list[int],
):

    if len(timestamps) != len(segment_ids):
        raise ValueError(
            "Timestamp and segment ID lengths differ"
        )

    output_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with gzip.open(
        output_path,
        "wt",
        encoding="utf-8",
        newline="",
    ) as stream:

        writer = csv.writer(stream)

        writer.writerow([
            "timestamp_utc",
            "segment_id",
        ])

        for timestamp, segment_id in zip(
            timestamps,
            segment_ids,
        ):

            writer.writerow([

                timestamp.isoformat().replace(
                    "+00:00", "Z"
                ),

                segment_id,

            ])


def analyze_timeframe(
    timeframe: str,
    data_dir: Path,
    output_dir: Path,
) -> dict:

    if timeframe not in TIMEFRAMES:
        raise ValueError(
            f"Unsupported timeframe: {timeframe}"
        )

    interval = TIMEFRAMES[timeframe]

    source_path = (
        data_dir
        / f"EURUSD_{timeframe}.csv.gz"
    )

    if not source_path.is_file():
        raise FileNotFoundError(
            f"Missing source file: {source_path}"
        )

    source_hash_before = sha256_file(
        source_path
    )

    timestamps = load_timestamps(
        source_path
    )

    segment_ids = build_segment_ids(
        timestamps,
        interval,
    )

    segments = build_segment_metadata(
        timestamps,
        segment_ids,
    )

    map_path = (
        output_dir
        / f"EURUSD_{timeframe}_segments.csv.gz"
    )

    write_segment_map(
        map_path,
        timestamps,
        segment_ids,
    )

    source_hash_after = sha256_file(
        source_path
    )

    if source_hash_before != source_hash_after:
        raise RuntimeError(
            f"Source data changed: {source_path}"
        )

    gap_count = max(
        len(segments) - 1,
        0,
    )

    return {

        "timeframe": timeframe,

        "interval_seconds": interval,

        "candles": len(timestamps),

        "gap_count": gap_count,

        "segment_count": len(segments),

        "segment_map_file": str(map_path),

        "source_sha256": source_hash_before,

        "source_unchanged": True,

        "segments": segments,

    }


def run_segmentation(
    data_dir: Path,
    output_dir: Path,
    report_path: Path,
) -> dict:

    timeframe_reports = {}

    for timeframe in TIMEFRAMES:

        print(
            f"Processing {timeframe}..."
        )

        timeframe_reports[timeframe] = (
            analyze_timeframe(
                timeframe,
                data_dir,
                output_dir,
            )
        )

    report = {

        "report_name":
            "AYMAN EURUSD Temporal Segmentation",

        "source_data_modified": False,

        "segmentation_policy": {

            "new_segment_after_every_gap": True,

            "gap_definition":
                "Timestamp difference greater than timeframe interval.",

            "session_calendar_assumed": False,

            "segments_are_observed_contiguous_sequences": True,

            "backtest_rule":
                "All candles in a lookback window or trade path must belong to the same segment.",

            "lookahead_protection":
                "Must be enforced separately using candle close and decision timestamps.",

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
        "--output-dir",
        default="data/reports/temporal_segments",
    )

    parser.add_argument(
        "--report",
        default="data/reports/temporal_segmentation.json",
    )

    args = parser.parse_args()

    report = run_segmentation(
        Path(args.data_dir),
        Path(args.output_dir),
        Path(args.report),
    )

    print("\nAYMAN TEMPORAL SEGMENTATION")

    for timeframe, item in report["timeframes"].items():

        print(
            f"{timeframe}: "
            f"candles={item['candles']} "
            f"segments={item['segment_count']} "
            f"gaps={item['gap_count']}"
        )

    print("\nReport:", args.report)


if __name__ == "__main__":
    main()
