import unittest

from datetime import datetime, timedelta, timezone

from market_structure import analyze_market_structure


def make_rows(
    highs,
    lows,
    closes,
    start_minute=0,
):

    rows = []

    base_time = datetime(
        2026,
        1,
        1,
        0,
        0,
        0,
        tzinfo=timezone.utc,
    )

    for i, (high, low, close) in enumerate(
        zip(highs, lows, closes)
    ):

        timestamp = base_time + timedelta(
            minutes=start_minute + i
        )

        rows.append({
            "timestamp_utc": timestamp.isoformat(),
            "open": close - 0.1,
            "high": high,
            "low": low,
            "close": close,
        })

    return rows


class TestMarketStructure(unittest.TestCase):

    def setUp(self):

        self.rows = make_rows(
            highs=[10, 11, 12, 15, 13, 12, 11],
            lows=[5, 6, 7, 8, 7, 6, 5],
            closes=[9, 10, 11, 13, 12, 10, 9],
        )

    def test_swing_high_is_confirmed_after_three_bars(self):

        result = analyze_market_structure(
            self.rows,
            left_bars=3,
            right_bars=3,
        )

        self.assertIsNone(
            result[5]["swing_high"]
        )

        self.assertEqual(
            result[6]["swing_high"],
            15,
        )

        self.assertEqual(
            result[6]["swing_high_pivot_index"],
            3,
        )

    def test_swing_low_is_detected(self):

        rows = make_rows(
            highs=[20, 19, 18, 17, 18, 19, 20],
            lows=[15, 14, 13, 5, 7, 8, 9],
            closes=[18, 17, 16, 6, 8, 9, 10],
        )

        result = analyze_market_structure(
            rows,
            left_bars=3,
            right_bars=3,
        )

        self.assertEqual(
            result[6]["swing_low"],
            5,
        )

        self.assertEqual(
            result[6]["swing_low_pivot_index"],
            3,
        )

    def test_future_candles_are_required_for_confirmation(self):

        result = analyze_market_structure(
            self.rows[:6],
            left_bars=3,
            right_bars=3,
        )

        self.assertTrue(
            all(
                row["swing_high"] is None
                for row in result
            )
        )

    def test_bullish_bos_requires_close_above_swing(self):

        rows = self.rows + make_rows(
            highs=[17],
            lows=[8],
            closes=[16],
            start_minute=len(self.rows),
        )

        result = analyze_market_structure(
            rows,
            left_bars=3,
            right_bars=3,
        )

        self.assertEqual(
            result[7]["structure_event"],
            "BOS_BULL",
        )

        self.assertEqual(
            result[7]["market_trend"],
            "bullish",
        )

        self.assertEqual(
            result[7]["broken_level"],
            15,
        )

    def test_wick_break_without_close_does_not_count(self):

        rows = self.rows + make_rows(
            highs=[16],
            lows=[8],
            closes=[14.9],
            start_minute=len(self.rows),
        )

        result = analyze_market_structure(
            rows,
            left_bars=3,
            right_bars=3,
        )

        self.assertIsNone(
            result[7]["structure_event"]
        )

    def test_same_swing_level_is_not_broken_twice(self):

        rows = self.rows + make_rows(
            highs=[17, 18],
            lows=[8, 9],
            closes=[16, 17],
            start_minute=len(self.rows),
        )

        result = analyze_market_structure(
            rows,
            left_bars=3,
            right_bars=3,
        )

        self.assertEqual(
            result[7]["structure_event"],
            "BOS_BULL",
        )

        self.assertIsNone(
            result[8]["structure_event"]
        )

    def test_bearish_break_after_bullish_trend_is_choch(self):

        rows = make_rows(
            highs=[10, 11, 12, 15, 13, 12, 11],
            lows=[8, 7, 6, 5, 6, 7, 8],
            closes=[9, 10, 11, 13, 12, 10, 9],
        )

        rows += make_rows(
            highs=[17, 8],
            lows=[8, 4],
            closes=[16, 4.5],
            start_minute=len(rows),
        )

        result = analyze_market_structure(
            rows,
            left_bars=3,
            right_bars=3,
        )

        self.assertEqual(
            result[6]["swing_high"],
            15,
        )

        self.assertEqual(
            result[6]["swing_low"],
            5,
        )

        self.assertEqual(
            result[7]["structure_event"],
            "BOS_BULL",
        )

        self.assertEqual(
            result[8]["structure_event"],
            "CHOCH_BEAR",
        )

        self.assertEqual(
            result[8]["market_trend"],
            "bearish",
        )

        self.assertEqual(
            result[8]["broken_level"],
            5,
        )

    def test_invalid_ohlc_is_rejected(self):

        rows = list(self.rows)

        rows[2] = dict(rows[2])
        rows[2]["high"] = 1

        with self.assertRaises(ValueError):

            analyze_market_structure(rows)

    def test_duplicate_timestamps_are_rejected(self):

        rows = [
            dict(row)
            for row in self.rows
        ]

        rows[1]["timestamp_utc"] = (
            rows[0]["timestamp_utc"]
        )

        with self.assertRaises(ValueError):

            analyze_market_structure(rows)

    def test_invalid_parameters_are_rejected(self):

        with self.assertRaises(ValueError):

            analyze_market_structure(
                self.rows,
                left_bars=0,
            )

    def test_empty_input_returns_empty_list(self):

        self.assertEqual(
            analyze_market_structure([]),
            [],
        )

    # ---------------------------------------------
    # New timestamp tests
    # ---------------------------------------------

    def test_pivot_timestamp_matches_original_candle(self):

        result = analyze_market_structure(
            self.rows,
            left_bars=3,
            right_bars=3,
        )

        self.assertEqual(
            result[6]["swing_high_pivot_timestamp"],
            self.rows[3]["timestamp_utc"],
        )

    def test_confirmation_candle_timestamp_matches_current_candle(self):

        result = analyze_market_structure(
            self.rows,
            left_bars=3,
            right_bars=3,
        )

        self.assertEqual(
            result[6][
                "swing_high_confirmation_candle_timestamp"
            ],
            self.rows[6]["timestamp_utc"],
        )

    def test_confirmation_index_matches_current_index(self):

        result = analyze_market_structure(
            self.rows,
            left_bars=3,
            right_bars=3,
        )

        self.assertEqual(
            result[6]["swing_high_confirmation_index"],
            6,
        )

    def test_confirmation_close_timestamp_is_calculated(self):

        result = analyze_market_structure(
            self.rows,
            left_bars=3,
            right_bars=3,
            timeframe_seconds=900,
        )

        expected = (
            datetime.fromisoformat(
                self.rows[6]["timestamp_utc"]
            )
            + timedelta(seconds=900)
        ).isoformat()

        self.assertEqual(
            result[6][
                "swing_high_confirmation_timestamp"
            ],
            expected,
        )

    def test_confirmation_close_timestamp_without_timeframe_is_none(self):

        result = analyze_market_structure(
            self.rows,
            left_bars=3,
            right_bars=3,
        )

        self.assertIsNone(
            result[6][
                "swing_high_confirmation_timestamp"
            ]
        )

    def test_swing_low_timestamps_are_recorded(self):

        rows = make_rows(
            highs=[20, 19, 18, 17, 18, 19, 20],
            lows=[15, 14, 13, 5, 7, 8, 9],
            closes=[18, 17, 16, 6, 8, 9, 10],
        )

        result = analyze_market_structure(
            rows,
            left_bars=3,
            right_bars=3,
            timeframe_seconds=900,
        )

        self.assertEqual(
            result[6]["swing_low_pivot_timestamp"],
            rows[3]["timestamp_utc"],
        )

        self.assertEqual(
            result[6]["swing_low_confirmation_index"],
            6,
        )

        self.assertEqual(
            result[6][
                "swing_low_confirmation_candle_timestamp"
            ],
            rows[6]["timestamp_utc"],
        )

        self.assertIsNotNone(
            result[6][
                "swing_low_confirmation_timestamp"
            ]
        )

    def test_invalid_timeframe_seconds_is_rejected(self):

        with self.assertRaises(ValueError):

            analyze_market_structure(
                self.rows,
                timeframe_seconds=0,
            )

        with self.assertRaises(ValueError):

            analyze_market_structure(
                self.rows,
                timeframe_seconds=-60,
            )

    def test_boolean_timeframe_seconds_is_rejected(self):

        with self.assertRaises(TypeError):

            analyze_market_structure(
                self.rows,
                timeframe_seconds=True,
            )

    def test_float_timeframe_seconds_is_rejected(self):

        with self.assertRaises(TypeError):

            analyze_market_structure(
                self.rows,
                timeframe_seconds=900.5,
            )

    def test_mixed_timezone_information_is_rejected(self):

        rows = [
            dict(row)
            for row in self.rows
        ]

        rows[1]["timestamp_utc"] = (
            "2026-01-01T00:01:00"
        )

        with self.assertRaises(ValueError):

            analyze_market_structure(rows)

    def test_missing_timestamps_produce_none_metadata(self):

        rows = [
            {
                "open": row["open"],
                "high": row["high"],
                "low": row["low"],
                "close": row["close"],
            }
            for row in self.rows
        ]

        result = analyze_market_structure(
            rows,
            left_bars=3,
            right_bars=3,
            timeframe_seconds=900,
        )

        self.assertEqual(
            result[6]["swing_high"],
            15,
        )

        self.assertIsNone(
            result[6]["swing_high_pivot_timestamp"]
        )

        self.assertIsNone(
            result[6][
                "swing_high_confirmation_candle_timestamp"
            ]
        )

        self.assertIsNone(
            result[6][
                "swing_high_confirmation_timestamp"
            ]
        )

    def test_internal_timestamp_field_does_not_leak(self):

        result = analyze_market_structure(
            self.rows,
        )

        for row in result:

            self.assertNotIn(
                "_parsed_timestamp",
                row,
            )


if __name__ == "__main__":
    unittest.main()
