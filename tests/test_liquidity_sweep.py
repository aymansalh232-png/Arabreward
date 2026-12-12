import unittest

from datetime import datetime, timedelta, timezone

from supply_demand.liquidity_sweep import (
    detect_liquidity_sweeps,
    confirm_liquidity_sweeps,
)


def make_rows(count=5):
    rows = []

    start = datetime(
        2026, 1, 5, 10, 0,
        tzinfo=timezone.utc,
    )

    for i in range(count):
        rows.append({
            "timestamp_utc": (
                start + timedelta(minutes=15 * i)
            ).isoformat(),
            "open": 1.1000,
            "high": 1.1010,
            "low": 1.0990,
            "close": 1.1005,
            "buy_side_liquidity": [],
            "sell_side_liquidity": [],
        })

    return rows


class TestLiquiditySweep(unittest.TestCase):

    def test_bearish_sweep_detected(self):
        rows = make_rows()

        rows[2].update({
            "open": 1.1040,
            "high": 1.1060,
            "low": 1.1030,
            "close": 1.1040,
            "buy_side_liquidity": [{
                "type": "SWING_HIGH",
                "level": 1.1050,
            }],
        })

        result = detect_liquidity_sweeps(rows)

        self.assertEqual(
            len(result[2]["sweep_detected"]),
            1,
        )

        self.assertEqual(
            result[2]["sweep_detected"][0]["sweep_direction"],
            "BEARISH",
        )

    def test_bullish_sweep_detected(self):
        rows = make_rows()

        rows[2].update({
            "open": 1.0960,
            "high": 1.0970,
            "low": 1.0940,
            "close": 1.0960,
            "sell_side_liquidity": [{
                "type": "SWING_LOW",
                "level": 1.0950,
            }],
        })

        result = detect_liquidity_sweeps(rows)

        self.assertEqual(
            len(result[2]["sweep_detected"]),
            1,
        )

        self.assertEqual(
            result[2]["sweep_detected"][0]["sweep_direction"],
            "BULLISH",
        )

    def test_no_sweep_without_return_inside(self):
        rows = make_rows()

        rows[2].update({
            "high": 1.1060,
            "close": 1.1055,
            "buy_side_liquidity": [{
                "level": 1.1050,
            }],
        })

        result = detect_liquidity_sweeps(rows)

        self.assertEqual(
            result[2]["sweep_detected"],
            [],
        )

    def test_no_sweep_without_penetration_buffer(self):
        rows = make_rows()

        rows[2].update({
            "high": 1.10503,
            "close": 1.1040,
            "buy_side_liquidity": [{
                "level": 1.1050,
            }],
        })

        result = detect_liquidity_sweeps(
            rows,
            buffer_pips=0.5,
        )

        self.assertEqual(
            result[2]["sweep_detected"],
            [],
        )

    def test_rejection_quality_is_separate(self):
        rows = make_rows()

        rows[2].update({
            "open": 1.1040,
            "high": 1.1060,
            "low": 1.1035,
            "close": 1.1055,
            "buy_side_liquidity": [{
                "level": 1.1050,
            }],
        })

        result = detect_liquidity_sweeps(rows)

        self.assertEqual(
            len(result[2]["sweep_detected"]),
            1,
        )

        self.assertFalse(
            result[2]["sweep_detected"][0]["rejection_valid"]
        )

    def test_previous_day_high_is_used(self):
        rows = make_rows()

        rows[2].update({
            "open": 1.1040,
            "high": 1.1060,
            "low": 1.1030,
            "close": 1.1040,
            "previous_day_high": 1.1050,
        })

        result = detect_liquidity_sweeps(rows)

        self.assertEqual(
            result[2]["sweep_detected"][0]["type"],
            "PREVIOUS_DAY_HIGH",
        )

    def test_empty_input(self):
        self.assertEqual(
            detect_liquidity_sweeps([]),
            [],
        )

    def test_invalid_ohlc(self):
        rows = make_rows()
        rows[2]["high"] = 1.0

        with self.assertRaises(ValueError):
            detect_liquidity_sweeps(rows)

    def test_invalid_timestamp(self):
        rows = make_rows()
        rows[2]["timestamp_utc"] = "invalid"

        with self.assertRaises(ValueError):
            detect_liquidity_sweeps(rows)

    def test_internal_timestamp_removed(self):
        result = detect_liquidity_sweeps(make_rows())

        for row in result:
            self.assertNotIn("_parsed_timestamp", row)

    def test_bearish_m5_confirmation(self):
        m15 = make_rows()

        m15[1].update({
            "open": 1.1040,
            "high": 1.1060,
            "low": 1.1030,
            "close": 1.1040,
            "buy_side_liquidity": [{
                "type": "SWING_HIGH",
                "level": 1.1050,
            }],
        })

        detected = detect_liquidity_sweeps(m15)

        m5 = []

        start = datetime(
            2026, 1, 5, 10, 30,
            tzinfo=timezone.utc,
        )

        for i in range(8):
            m5.append({
                "timestamp_utc": (
                    start + timedelta(minutes=5 * i)
                ).isoformat(),
                "open": 1.1000,
                "high": 1.1010,
                "low": 1.0990,
                "close": 1.1005,
                "structure_event": None,
                "broken_level": None,
            })

        m5[1]["structure_event"] = "BOS_BEAR"
        m5[1]["broken_level"] = 1.0990

        result = confirm_liquidity_sweeps(
            detected,
            m5,
        )

        self.assertEqual(
            len(result[1]["sweep_confirmed"]),
            1,
        )

    def test_wrong_direction_does_not_confirm(self):
        m15 = make_rows()

        m15[1].update({
            "open": 1.1040,
            "high": 1.1060,
            "low": 1.1030,
            "close": 1.1040,
            "buy_side_liquidity": [{
                "level": 1.1050,
            }],
        })

        detected = detect_liquidity_sweeps(m15)

        m5 = []

        start = datetime(
            2026, 1, 5, 10, 30,
            tzinfo=timezone.utc,
        )

        for i in range(8):
            m5.append({
                "timestamp_utc": (
                    start + timedelta(minutes=5 * i)
                ).isoformat(),
                "open": 1.1000,
                "high": 1.1010,
                "low": 1.0990,
                "close": 1.1005,
                "structure_event": None,
            })

        m5[1]["structure_event"] = "BOS_BULL"

        result = confirm_liquidity_sweeps(
            detected,
            m5,
        )

        self.assertEqual(
            result[1]["sweep_confirmed"],
            [],
        )


if __name__ == "__main__":
    unittest.main()
