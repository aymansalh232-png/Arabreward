import unittest

from datetime import datetime, timezone

from session_gap_analysis import (
    classify_gap,
    TIMEFRAMES,
)


def utc(value):
    return datetime.fromisoformat(
        value
    ).replace(tzinfo=timezone.utc)


class TestSessionGapAnalysis(unittest.TestCase):

    def test_contiguous_candles_have_no_gap(self):

        previous = utc("2026-12-07T10:00:00")
        current = utc("2026-12-07T10:01:00")

        result = classify_gap(
            previous,
            current,
            60,
        )

        self.assertIsNone(result)

    def test_one_missing_m1_candle(self):

        previous = utc("2026-12-07T10:00:00")
        current = utc("2026-12-07T10:02:00")

        result = classify_gap(
            previous,
            current,
            60,
        )

        self.assertEqual(
            result["estimated_missing_bars"],
            1,
        )

        self.assertEqual(
            result["classification"],
            "intraday_gap",
        )

    def test_weekend_closure(self):

        previous = utc("2026-12-11T21:00:00")
        current = utc("2026-12-13T21:00:00")

        result = classify_gap(
            previous,
            current,
            60,
        )

        self.assertEqual(
            result["classification"],
            "weekend_closure_likely",
        )

    def test_extended_weekend_closure(self):

        previous = utc("2026-12-11T21:00:00")
        current = utc("2026-12-14T21:00:00")

        result = classify_gap(
            previous,
            current,
            3600,
        )

        self.assertEqual(
            result["classification"],
            "likely_weekend_plus_holiday_or_broker_closure",
        )

    def test_long_weekday_closure(self):

        previous = utc("2026-12-08T10:00:00")
        current = utc("2026-12-09T01:00:00")

        result = classify_gap(
            previous,
            current,
            60,
        )

        self.assertEqual(
            result["classification"],
            "likely_holiday_or_broker_closure",
        )

    def test_short_intraday_gap(self):

        previous = utc("2026-12-08T10:00:00")
        current = utc("2026-12-08T10:05:00")

        result = classify_gap(
            previous,
            current,
            60,
        )

        self.assertEqual(
            result["classification"],
            "intraday_gap",
        )

    def test_naive_timestamp_rejected(self):

        previous = datetime(
            2026, 12, 8, 10, 0
        )

        current = utc("2026-12-08T10:02:00")

        with self.assertRaises(ValueError):

            classify_gap(
                previous,
                current,
                60,
            )

    def test_invalid_interval_rejected(self):

        previous = utc("2026-12-08T10:00:00")
        current = utc("2026-12-08T10:02:00")

        with self.assertRaises(ValueError):

            classify_gap(
                previous,
                current,
                0,
            )

    def test_all_timeframes_exist(self):

        self.assertEqual(
            TIMEFRAMES,
            {
                "M1": 60,
                "M5": 300,
                "M15": 900,
                "H1": 3600,
                "H4": 14400,
            },
        )


if __name__ == "__main__":
    unittest.main()
