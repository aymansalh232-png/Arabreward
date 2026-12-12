import unittest

from datetime import datetime, timedelta, timezone

from market_structure import analyze_market_structure
from supply_demand.liquidity_engine import analyze_liquidity


def make_m15_with_sweep():

    start = datetime(
        2026, 1, 5, 10, 0,
        tzinfo=timezone.utc,
    )

    highs = [
        1.1010,
        1.1020,
        1.1030,
        1.1050,
        1.1030,
        1.1020,
        1.1010,
        1.1060,
    ]

    lows = [
        1.0990,
        1.1000,
        1.1010,
        1.1020,
        1.1010,
        1.1000,
        1.0990,
        1.1035,
    ]

    closes = [
        1.1005,
        1.1015,
        1.1025,
        1.1040,
        1.1025,
        1.1015,
        1.1005,
        1.1040,
    ]

    rows = []

    for i in range(len(highs)):

        timestamp = start + timedelta(
            minutes=15 * i
        )

        rows.append({
            "timestamp_utc": timestamp.isoformat(),
            "open": closes[i] - 0.0002,
            "high": highs[i],
            "low": lows[i],
            "close": closes[i],
        })

    # Run the real market structure detector.
    rows = analyze_market_structure(
        rows,
        left_bars=3,
        right_bars=3,
        timeframe_seconds=900,
    )

    return rows


def make_m5(count=24):

    start = datetime(
        2026, 1, 5, 10, 0,
        tzinfo=timezone.utc,
    )

    rows = []

    for i in range(count):

        timestamp = start + timedelta(
            minutes=5 * i
        )

        rows.append({
            "timestamp_utc": timestamp.isoformat(),
            "open": 1.1000,
            "high": 1.1010,
            "low": 1.0990,
            "close": 1.1005,
            "structure_event": None,
            "broken_level": None,
        })

    return rows


class TestLiquidityEngine(unittest.TestCase):

    def test_empty_input(self):

        result = analyze_liquidity([], [])

        self.assertEqual(result, [])

    def test_invalid_context(self):

        with self.assertRaises(ValueError):

            analyze_liquidity(
                [],
                [],
                context="invalid",
            )

    def test_invalid_score_threshold(self):

        with self.assertRaises(ValueError):

            analyze_liquidity(
                [],
                [],
                minimum_candidate_score=120,
            )

    def test_market_structure_confirms_swing_high(self):

        m15 = make_m15_with_sweep()

        self.assertEqual(
            m15[6]["swing_high"],
            1.1050,
        )

        self.assertEqual(
            m15[6]["swing_high_pivot_index"],
            3,
        )

        self.assertIsNone(
            m15[5]["swing_high"],
        )

    def test_rejection_invalid_is_not_candidate(self):

        m15 = make_m15_with_sweep()

        # Weak rejection: close is not sufficiently low.
        m15[7].update({
            "open": 1.1040,
            "high": 1.1060,
            "low": 1.1035,
            "close": 1.1049,
        })

        result = analyze_liquidity(
            m15,
            make_m5(),
        )

        self.assertEqual(len(result), 1)

        self.assertEqual(
            result[0]["status"],
            "REJECTION_INVALID",
        )

    def test_valid_sweep_waits_for_confirmation(self):

        m15 = make_m15_with_sweep()

        m5 = make_m5(24)

        result = analyze_liquidity(
            m15,
            m5,
        )

        self.assertEqual(len(result), 1)

        self.assertEqual(
            result[0]["status"],
            "WAITING_CONFIRMATION",
        )

        self.assertTrue(
            result[0]["rejection_valid"]
        )

    def test_wrong_direction_does_not_confirm(self):

        m15 = make_m15_with_sweep()

        # Extend M5 data beyond confirmation deadline.
        m5 = make_m5(40)

        # Wrong direction for a bearish sweep.
        m5[25]["structure_event"] = "BOS_BULL"

        result = analyze_liquidity(
            m15,
            m5,
        )

        self.assertEqual(len(result), 1)

        self.assertEqual(
            result[0]["confirmation_status"],
            "UNCONFIRMED",
        )

        self.assertEqual(
            result[0]["status"],
            "UNCONFIRMED",
        )

    def test_bearish_confirmation_is_detected(self):

        m15 = make_m15_with_sweep()

        m5 = make_m5(30)

        # Valid bearish confirmation after M15 candle closes.
        m5[25]["structure_event"] = "BOS_BEAR"
        m5[25]["broken_level"] = 1.0990

        result = analyze_liquidity(
            m15,
            m5,
        )

        self.assertEqual(len(result), 1)

        self.assertEqual(
            result[0]["confirmation_status"],
            "CONFIRMED",
        )

        self.assertEqual(
            result[0]["confirmation_event"],
            "BOS_BEAR",
        )

        self.assertIn(
            result[0]["status"],
            (
                "CONFIRMED_CANDIDATE",
                "CONFIRMED_LOW_SCORE",
            ),
        )

        self.assertIsNotNone(
            result[0]["score"]
        )

        self.assertGreaterEqual(
            result[0]["score"],
            0,
        )

        self.assertLessEqual(
            result[0]["score"],
            100,
        )


if __name__ == "__main__":
    unittest.main()
