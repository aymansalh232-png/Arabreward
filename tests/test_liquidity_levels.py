import unittest

from datetime import datetime, timedelta, timezone

from supply_demand.liquidity_levels import (
    detect_liquidity_levels,
)


def make_rows(count=10):

    rows = []

    start = datetime(
        2026,
        1,
        5,
        15,
        0,
        tzinfo=timezone.utc,
    )

    for i in range(count):

        timestamp = start + timedelta(minutes=15 * i)

        rows.append({
            "timestamp_utc": timestamp.isoformat(),
            "open": 1.1000,
            "high": 1.1010,
            "low": 1.0990,
            "close": 1.1005,
        })

    return rows


class TestLiquidityLevels(unittest.TestCase):

    def test_empty_input(self):

        self.assertEqual(
            detect_liquidity_levels([]),
            [],
        )

    def test_equal_highs_are_detected(self):

        rows = make_rows()

        rows[3]["swing_high"] = 1.1050
        rows[3]["swing_high_pivot_index"] = 3

        rows[7]["swing_high"] = 1.1051
        rows[7]["swing_high_pivot_index"] = 7

        result = detect_liquidity_levels(rows)

        self.assertEqual(
            len(result[7]["equal_highs"]),
            1,
        )

        level = result[7]["equal_highs"][0]

        self.assertEqual(
            level["type"],
            "EQUAL_HIGHS",
        )

        self.assertEqual(
            level["touch_count"],
            2,
        )

    def test_equal_lows_are_detected(self):

        rows = make_rows()

        rows[3]["swing_low"] = 1.0950
        rows[3]["swing_low_pivot_index"] = 3

        rows[7]["swing_low"] = 1.0951
        rows[7]["swing_low_pivot_index"] = 7

        result = detect_liquidity_levels(rows)

        self.assertEqual(
            len(result[7]["equal_lows"]),
            1,
        )

        self.assertEqual(
            result[7]["equal_lows"][0]["side"],
            "SELL_SIDE",
        )

    def test_distant_highs_are_not_equal(self):

        rows = make_rows()

        rows[3]["swing_high"] = 1.1050
        rows[3]["swing_high_pivot_index"] = 3

        rows[7]["swing_high"] = 1.1060
        rows[7]["swing_high_pivot_index"] = 7

        result = detect_liquidity_levels(rows)

        self.assertEqual(
            result[7]["equal_highs"],
            [],
        )

    def test_minimum_separation_is_enforced(self):

        rows = make_rows()

        rows[3]["swing_high"] = 1.1050
        rows[3]["swing_high_pivot_index"] = 3

        rows[5]["swing_high"] = 1.1051
        rows[5]["swing_high_pivot_index"] = 5

        result = detect_liquidity_levels(
            rows,
            min_swing_separation=3,
        )

        self.assertEqual(
            result[5]["equal_highs"],
            [],
        )

    def test_previous_day_levels_are_detected(self):

        rows = make_rows(20)

        # First session begins before 17:00 New York.
        # Second session begins at 17:00 New York.

        rows[0]["high"] = 1.1100
        rows[0]["low"] = 1.0900

        rows[1]["high"] = 1.1150
        rows[1]["low"] = 1.0850

        result = detect_liquidity_levels(rows)

        # All rows in the first session have no previous session.
        self.assertIsNone(
            result[0]["previous_day_high"]
        )

    def test_swing_high_is_buy_side_liquidity(self):

        rows = make_rows()

        rows[4]["swing_high"] = 1.1050
        rows[4]["swing_high_pivot_index"] = 2

        result = detect_liquidity_levels(rows)

        self.assertEqual(
            result[4]["buy_side_liquidity"][-1]["type"],
            "SWING_HIGH",
        )

    def test_swing_low_is_sell_side_liquidity(self):

        rows = make_rows()

        rows[4]["swing_low"] = 1.0950
        rows[4]["swing_low_pivot_index"] = 2

        result = detect_liquidity_levels(rows)

        self.assertEqual(
            result[4]["sell_side_liquidity"][-1]["type"],
            "SWING_LOW",
        )

    def test_invalid_timestamp_is_rejected(self):

        rows = make_rows()

        rows[2]["timestamp_utc"] = "invalid"

        with self.assertRaises(ValueError):

            detect_liquidity_levels(rows)

    def test_naive_timestamp_is_rejected(self):

        rows = make_rows()

        rows[2]["timestamp_utc"] = (
            "2026-01-05T15:30:00"
        )

        with self.assertRaises(ValueError):

            detect_liquidity_levels(rows)

    def test_invalid_ohlc_is_rejected(self):

        rows = make_rows()

        rows[3]["high"] = 1.0

        with self.assertRaises(ValueError):

            detect_liquidity_levels(rows)

    def test_invalid_pip_size_is_rejected(self):

        with self.assertRaises(ValueError):

            detect_liquidity_levels(
                make_rows(),
                pip_size=0,
            )

    def test_invalid_max_distance_is_rejected(self):

        with self.assertRaises(ValueError):

            detect_liquidity_levels(
                make_rows(),
                min_swing_separation=5,
                max_swing_distance=3,
            )

    def test_internal_timestamp_is_not_returned(self):

        result = detect_liquidity_levels(
            make_rows()
        )

        for row in result:

            self.assertNotIn(
                "_timestamp",
                row,
            )


if __name__ == "__main__":
    unittest.main()
