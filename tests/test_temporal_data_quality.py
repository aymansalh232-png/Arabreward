import csv
import gzip
import tempfile
import unittest

from datetime import datetime, timezone, timedelta
from pathlib import Path

from temporal_data_quality import (
    analyze_timestamps,
    parse_utc,
    sha256_file,
)


BASE = datetime(
    2025, 1, 6, 10, 0,
    tzinfo=timezone.utc,
)


class TestTemporalDataQuality(unittest.TestCase):

    def test_contiguous_no_gap(self):

        result = analyze_timestamps(
            [
                BASE,
                BASE + timedelta(minutes=1),
            ],
            60,
        )

        self.assertEqual(
            result["gap_event_count"],
            0,
        )

        self.assertEqual(
            len(result["gap_events"]),
            0,
        )

        self.assertEqual(
            result["contiguous_segments"],
            1,
        )

    def test_single_missing_interval(self):

        result = analyze_timestamps(
            [
                BASE,
                BASE + timedelta(minutes=2),
            ],
            60,
        )

        self.assertEqual(
            result["gap_event_count"],
            1,
        )

        self.assertEqual(
            len(result["gap_events"]),
            1,
        )

        self.assertEqual(
            result["gap_events"][0][
                "raw_interval_slots_between_candles"
            ],
            1,
        )

        self.assertEqual(
            result["contiguous_segments"],
            2,
        )

    def test_weekend_pattern_candidate(self):

        friday = datetime(
            2025, 1, 10, 21, 0,
            tzinfo=timezone.utc,
        )

        sunday = datetime(
            2025, 1, 12, 21, 0,
            tzinfo=timezone.utc,
        )

        result = analyze_timestamps(
            [friday, sunday],
            3600,
        )

        self.assertEqual(
            result["gap_events"][0]["classification"],
            "weekend_pattern_candidate",
        )

    def test_intraday_unclassified(self):

        result = analyze_timestamps(
            [
                BASE,
                BASE + timedelta(minutes=5),
            ],
            60,
        )

        self.assertEqual(
            result["gap_events"][0]["classification"],
            "intraday_unclassified",
        )

    def test_non_aligned_duration(self):

        result = analyze_timestamps(
            [
                BASE,
                BASE + timedelta(seconds=91),
            ],
            60,
        )

        event = result["gap_events"][0]

        self.assertTrue(
            event["non_aligned_elapsed"]
        )

        self.assertIsNone(
            event["raw_interval_slots_between_candles"]
        )

    def test_naive_timestamp_rejected(self):

        with self.assertRaises(ValueError):

            parse_utc(
                "2025-01-06T10:00:00"
            )

    def test_duplicate_rejected(self):

        with self.assertRaisesRegex(
            ValueError,
            "duplicate",
        ):

            analyze_timestamps(
                [BASE, BASE],
                60,
            )

    def test_out_of_order_rejected(self):

        with self.assertRaisesRegex(
            ValueError,
            "out_of_order",
        ):

            analyze_timestamps(
                [
                    BASE + timedelta(minutes=2),
                    BASE,
                ],
                60,
            )

    def test_multiple_timeframe_interval_math(self):

        intervals = [
            60,
            300,
            900,
            3600,
            14400,
        ]

        for interval in intervals:

            result = analyze_timestamps(
                [
                    BASE,
                    BASE + timedelta(
                        seconds=interval * 3
                    ),
                ],
                interval,
            )

            self.assertEqual(
                result["gap_events"][0][
                    "raw_interval_slots_between_candles"
                ],
                2,
            )

    def test_segment_increments_after_each_gap(self):

        values = [
            BASE,
            BASE + timedelta(minutes=1),
            BASE + timedelta(minutes=3),
            BASE + timedelta(minutes=4),
            BASE + timedelta(minutes=6),
        ]

        result = analyze_timestamps(
            values,
            60,
        )

        self.assertEqual(
            result["contiguous_segments"],
            3,
        )

        self.assertEqual(
            result["segment_id_last"],
            2,
        )

    def test_source_hash_unchanged_by_reading(self):

        with tempfile.TemporaryDirectory() as temp:

            path = Path(temp) / "sample.csv.gz"

            with gzip.open(
                path,
                "wt",
                newline="",
            ) as stream:

                writer = csv.writer(stream)

                writer.writerow(["timestamp_utc"])

                writer.writerow([
                    "2025-01-06T10:00:00Z"
                ])

            before = sha256_file(path)
            after = sha256_file(path)

            self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
