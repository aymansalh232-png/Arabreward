import unittest
from datetime import datetime, timedelta, timezone

from market_structure import analyze_market_structure


def make_rows(highs, lows, closes, start_minute=0):
    rows = []

    base_time = datetime(
        2026, 1, 1, 0, 0, 0,
        tzinfo=timezone.utc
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

        self.assertIsNone(result[5]["swing_high"])

        self.assertEqual(result[6]["swing_high"], 15)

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

        self.assertEqual(result[6]["swing_low"], 5)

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
            all(row["swing_high"] is None for row in result)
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

        # تأكيد وجود Swing High عند المستوى 15
        self.assertEqual(
            result[6]["swing_high"],
            15,
        )

        # تأكيد وجود Swing Low عند المستوى 5
        self.assertEqual(
            result[6]["swing_low"],
            5,
        )

        # كسر القمة = BOS صاعد
        self.assertEqual(
            result[7]["structure_event"],
            "BOS_BULL",
        )

        # كسر القاع بعد الاتجاه الصاعد = CHOCH هابط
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
        rows = [dict(row) for row in self.rows]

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


if __name__ == "__main__":
    unittest.main()
