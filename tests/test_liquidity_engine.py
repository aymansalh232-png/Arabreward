import unittest

from datetime import datetime, timedelta, timezone

from supply_demand.liquidity_engine import (
    analyze_liquidity,
)


def make_m15(count=8):
    start = datetime(
        2026, 1, 5, 10, 0,
        tzinfo=timezone.utc,
    )

    rows = []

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


def make_m5(count=20):
    start = datetime(
        2026, 1, 5, 10, 0,
        tzinfo=timezone.utc,
    )

    rows = []

    for i in range(count):
        rows.append({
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

    def test_rejection_invalid_is_not_candidate(self):
        m15 = make_m15()

        m15[2].update({
            "open": 1.1040,
            "high": 1.1060,
            "low": 1.1035,
            "close": 1.1049,
            "buy_side_liquidity": [{
                "type": "SWING_HIGH",
                "level": 1.1050,
            }],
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
        m15 = make_m15()

        m15[2].update({
            "open": 1.1040,
            "high": 1.1060,
            "low": 1.1030,
            "close": 1.1040,
            "buy_side_liquidity": [{
                "type": "SWING_HIGH",
                "level": 1.1050,
            }],
        })

        m5 = make_m5(12)

        result = analyze_liquidity(
            m15,
            m5,
        )

        self.assertEqual(len(result), 1)
        self.assertEqual(
            result[0]["status"],
            "WAITING_CONFIRMATION",
        )

    def test_wrong_direction_does_not_confirm(self):
        m15 = make_m15()

        m15[2].update({
            "open": 1.1040,
            "high": 1.1060,
            "low": 1.1030,
            "close": 1.1040,
            "buy_side_liquidity": [{
                "type": "SWING_HIGH",
                "level": 1.1050,
            }],
        })

        m5 = make_m5(20)

        m5[10]["structure_event"] = "BOS_BULL"

        result = analyze_liquidity(
            m15,
            m5,
        )

        self.assertEqual(
            result[0]["status"],
            "UNCONFIRMED",
        )

    def test_bearish_confirmation_is_detected(self):
        m15 = make_m15()

        m15[2].update({
            "open": 1.1040,
            "high": 1.1060,
            "low": 1.1030,
            "close": 1.1040,
            "buy_side_liquidity": [{
                "type": "SWING_HIGH",
                "level": 1.1050,
            }],
        })

        m5 = make_m5(20)

        m5[10]["structure_event"] = "BOS_BEAR"
        m5[10]["broken_level"] = 1.0990

        result = analyze_liquidity(
            m15,
            m5,
        )

        self.assertEqual(
            result[0]["confirmation_status"],
            "CONFIRMED",
        )

        self.assertIn(
            result[0]["status"],
            (
                "CONFIRMED_CANDIDATE",
                "CONFIRMED_LOW_SCORE",
            ),
        )

        self.assertIsNotNone(result[0]["score"])


if __name__ == "__main__":
    unittest.main()
