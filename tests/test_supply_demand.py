"""
AYMAN SUPPLY & DEMAND
Unit Tests v1.1

Run:
python -m unittest tests.test_supply_demand -v
"""

import unittest

from types import SimpleNamespace

from supply_demand.base_detector import BaseDetector

from supply_demand.departure_detector import (
    DepartureDetector,
)

from supply_demand.zone_builder import ZoneBuilder


# ----------------------------------------------
# TEST HELPERS
# ----------------------------------------------

def make_candle(
    timestamp,
    open_price,
    high,
    low,
    close,
):

    return {
        "timestamp": timestamp,
        "open": float(open_price),
        "high": float(high),
        "low": float(low),
        "close": float(close),
    }


def make_test_candles():

    return [

        make_candle(
            "2026-01-01 00:00",
            1.1000,
            1.1010,
            1.0990,
            1.1002,
        ),

        make_candle(
            "2026-01-01 00:15",
            1.1002,
            1.1010,
            1.0995,
            1.1000,
        ),

        make_candle(
            "2026-01-01 00:30",
            1.1000,
            1.1008,
            1.0992,
            1.1003,
        ),

        make_candle(
            "2026-01-01 00:45",
            1.1003,
            1.1010,
            1.0994,
            1.1001,
        ),

        make_candle(
            "2026-01-01 01:00",
            1.1001,
            1.1009,
            1.0996,
            1.1002,
        ),

        make_candle(
            "2026-01-01 01:15",
            1.1002,
            1.1035,
            1.1001,
            1.1032,
        ),

        make_candle(
            "2026-01-01 01:30",
            1.1032,
            1.1050,
            1.1030,
            1.1048,
        ),

        make_candle(
            "2026-01-01 01:45",
            1.1048,
            1.1055,
            1.1040,
            1.1052,
        ),

    ]


def make_test_base():

    return SimpleNamespace(
        start_index=1,
        end_index=2,
        atr=0.001,
        body_high=1.1010,
        body_low=1.0995,
    )


# ==============================================
# BASE DETECTOR TESTS
# ==============================================

class TestBaseDetector(unittest.TestCase):

    def setUp(self):

        self.detector = BaseDetector(
            atr_period=2,
            min_candles=1,
            max_candles=5,
        )

    def test_valid_candles_are_accepted(self):

        candles = make_test_candles()

        self.detector.validate_candles(
            candles
        )

    def test_duplicate_timestamps_are_rejected(self):

        candles = make_test_candles()

        candles[1]["timestamp"] = (
            candles[0]["timestamp"]
        )

        with self.assertRaises(ValueError):

            self.detector.validate_candles(
                candles
            )

    def test_invalid_ohlc_is_rejected(self):

        candles = make_test_candles()

        candles[2]["high"] = 1.0

        with self.assertRaises(ValueError):

            self.detector.validate_candles(
                candles
            )

    def test_atr_values_are_calculated(self):

        candles = make_test_candles()

        atr_values = (
            self.detector.calculate_atr(
                candles
            )
        )

        self.assertIsNone(
            atr_values[0]
        )

        self.assertIsNotNone(
            atr_values[1]
        )

        self.assertGreater(
            atr_values[1],
            0,
        )

    def test_base_boundaries_use_wicks_and_bodies(self):

        candles = make_test_candles()

        base = self.detector.evaluate_base(
            candles=candles,
            start_index=1,
            end_index=2,
            atr=0.01,
        )

        self.assertIsNotNone(base)

        expected_low = min(
            candles[1]["low"],
            candles[2]["low"],
        )

        expected_high = max(
            candles[1]["high"],
            candles[2]["high"],
        )

        self.assertAlmostEqual(
            base.base_low,
            expected_low,
        )

        self.assertAlmostEqual(
            base.base_high,
            expected_high,
        )

    def test_base_detection_returns_candidates(self):

        candles = make_test_candles()

        candidates = self.detector.detect(
            candles
        )

        self.assertIsInstance(
            candidates,
            list,
        )

        self.assertGreater(
            len(candidates),
            0,
        )

    def test_future_candles_are_not_needed_for_base_evaluation(self):

        candles = make_test_candles()

        first_result = (
            self.detector.evaluate_base(
                candles,
                1,
                2,
                0.01,
            )
        )

        changed_future = list(candles)

        changed_future[7] = make_candle(
            "2026-01-01 01:45",
            1.2000,
            1.3000,
            1.1000,
            1.2500,
        )

        second_result = (
            self.detector.evaluate_base(
                changed_future,
                1,
                2,
                0.01,
            )
        )

        self.assertEqual(
            first_result.base_low,
            second_result.base_low,
        )

        self.assertEqual(
            first_result.base_high,
            second_result.base_high,
        )


# ==============================================
# DEPARTURE DETECTOR TESTS
# ==============================================

class TestDepartureDetector(unittest.TestCase):

    def setUp(self):

        self.detector = DepartureDetector(
            min_net_move_atr=1.5,
            min_single_body_atr=0.8,
            min_aggregate_body_atr=1.2,
            max_departure_candles=3,
        )

    def test_invalid_direction_is_rejected(self):

        candles = make_test_candles()

        base = make_test_base()

        with self.assertRaises(ValueError):

            self.detector.evaluate(
                candles,
                base,
                "SIDEWAYS",
            )

    def test_current_index_prevents_using_later_candles(self):

        candles = make_test_candles()

        base = make_test_base()

        result = self.detector.evaluate(
            candles,
            base,
            "BULLISH",
            current_index=4,
        )

        self.assertIsNone(result)

    def test_departure_confirmation_is_not_after_current_index(self):

        candles = make_test_candles()

        base = make_test_base()

        result = self.detector.evaluate(
            candles,
            base,
            "BULLISH",
            current_index=6,
        )

        if result is not None:

            self.assertLessEqual(
                result.confirmation_index,
                6,
            )

    def test_confirmation_close_matches_confirmation_candle(self):

        candles = make_test_candles()

        base = make_test_base()

        result = self.detector.evaluate(
            candles,
            base,
            "BULLISH",
            current_index=7,
        )

        if result is not None:

            actual_close = candles[
                result.confirmation_index
            ]["close"]

            self.assertAlmostEqual(
                result.confirmation_close,
                actual_close,
                places=8,
            )

    def test_confirmation_close_uses_actual_confirmation_candle(self):

        candles = [

            make_candle(
                "2026-01-01 00:00",
                1.1000,
                1.1010,
                1.0990,
                1.1002,
            ),

            make_candle(
                "2026-01-01 00:15",
                1.1002,
                1.1010,
                1.0995,
                1.1000,
            ),

            make_candle(
                "2026-01-01 00:30",
                1.1000,
                1.1008,
                1.0992,
                1.1003,
            ),

            # First departure candle.
            # Movement is sufficient,
            # but body is not strong enough.

            make_candle(
                "2026-01-01 00:45",
                1.1020,
                1.1030,
                1.1019,
                1.1027,
            ),

            # Second candle confirms
            # aggregate directional body.
            #
            # Its close is LOWER than
            # the previous candle close.

            make_candle(
                "2026-01-01 01:00",
                1.1020,
                1.1028,
                1.1019,
                1.1026,
            ),

        ]

        base = SimpleNamespace(
            start_index=1,
            end_index=2,
            atr=0.001,
            body_high=1.1010,
            body_low=1.0995,
        )

        result = self.detector.evaluate(
            candles,
            base,
            "BULLISH",
            current_index=4,
        )

        self.assertIsNotNone(result)

        self.assertEqual(
            result.confirmation_index,
            4,
        )

        self.assertAlmostEqual(
            result.confirmation_close,
            candles[4]["close"],
            places=8,
        )

        self.assertNotEqual(
            result.confirmation_close,
            candles[3]["close"],
        )

        self.assertEqual(
            result.departure_candles,
            2,
        )

    def test_confirmation_does_not_use_future_candles(self):

        candles = [

            make_candle(
                "2026-01-01 00:00",
                1.1000,
                1.1010,
                1.0990,
                1.1002,
            ),

            make_candle(
                "2026-01-01 00:15",
                1.1002,
                1.1010,
                1.0995,
                1.1000,
            ),

            make_candle(
                "2026-01-01 00:30",
                1.1000,
                1.1008,
                1.0992,
                1.1003,
            ),

            make_candle(
                "2026-01-01 00:45",
                1.1000,
                1.1005,
                1.0998,
                1.1002,
            ),

            make_candle(
                "2026-01-01 01:00",
                1.1002,
                1.1010,
                1.1000,
                1.1005,
            ),

            make_candle(
                "2026-01-01 01:15",
                1.1010,
                1.1040,
                1.1009,
                1.1030,
            ),

        ]

        base = make_test_base()

        result = self.detector.evaluate(
            candles,
            base,
            "BULLISH",
            current_index=4,
        )

        self.assertIsNone(result)


# ==============================================
# ZONE BUILDER TESTS
# ==============================================

class TestZoneBuilder(unittest.TestCase):

    def setUp(self):

        self.builder = ZoneBuilder(
            minimum_zone_height=0.00001,
            maximum_zone_height_atr=1.2,
        )

        self.candles = [

            make_candle(
                "2026-01-01 00:00",
                1.1000,
                1.1010,
                1.0990,
                1.1005,
            ),

            make_candle(
                "2026-01-01 00:15",
                1.1005,
                1.1020,
                1.0980,
                1.1010,
            ),

            make_candle(
                "2026-01-01 00:30",
                1.1010,
                1.1015,
                1.0990,
                1.1000,
            ),

            make_candle(
                "2026-01-01 00:45",
                1.1000,
                1.1040,
                1.0998,
                1.1038,
            ),

        ]

        self.base = SimpleNamespace(
            start_index=1,
            end_index=2,
            atr=0.01,
            quality=80.0,
        )

    def make_departure(self, direction):

        return SimpleNamespace(
            direction=direction,
            confirmation_index=3,
            departure_start_index=3,
            departure_end_index=3,
            strength_score=90.0,
        )

    def test_demand_zone_uses_lowest_wick_and_highest_body(self):

        zone = self.builder.build(
            self.candles,
            self.base,
            self.make_departure("BULLISH"),
            "M15",
        )

        self.assertIsNotNone(zone)

        self.assertEqual(
            zone.zone_type,
            "DEMAND",
        )

        expected_low = min(
            self.candles[1]["low"],
            self.candles[2]["low"],
        )

        expected_high = max(
            self.candles[1]["open"],
            self.candles[1]["close"],
            self.candles[2]["open"],
            self.candles[2]["close"],
        )

        self.assertAlmostEqual(
            zone.zone_low,
            expected_low,
        )

        self.assertAlmostEqual(
            zone.zone_high,
            expected_high,
        )

        self.assertAlmostEqual(
            zone.distal,
            expected_low,
        )

        self.assertAlmostEqual(
            zone.proximal,
            expected_high,
        )

    def test_supply_zone_uses_lowest_body_and_highest_wick(self):

        zone = self.builder.build(
            self.candles,
            self.base,
            self.make_departure("BEARISH"),
            "M15",
        )

        self.assertIsNotNone(zone)

        self.assertEqual(
            zone.zone_type,
            "SUPPLY",
        )

        expected_low = min(
            self.candles[1]["open"],
            self.candles[1]["close"],
            self.candles[2]["open"],
            self.candles[2]["close"],
        )

        expected_high = max(
            self.candles[1]["high"],
            self.candles[2]["high"],
        )

        self.assertAlmostEqual(
            zone.zone_low,
            expected_low,
        )

        self.assertAlmostEqual(
            zone.zone_high,
            expected_high,
        )

        self.assertAlmostEqual(
            zone.distal,
            expected_high,
        )

        self.assertAlmostEqual(
            zone.proximal,
            expected_low,
        )

    def test_zone_starts_as_fresh(self):

        zone = self.builder.build(
            self.candles,
            self.base,
            self.make_departure("BULLISH"),
            "M15",
        )

        self.assertTrue(
            zone.is_fresh
        )

        self.assertEqual(
            zone.status,
            "FRESH",
        )

        self.assertEqual(
            zone.retest_count,
            0,
        )

    def test_unsupported_timeframe_is_rejected(self):

        with self.assertRaises(ValueError):

            self.builder.build(
                self.candles,
                self.base,
                self.make_departure("BULLISH"),
                "M5",
            )

    def test_confirmation_must_be_after_base(self):

        departure = self.make_departure(
            "BULLISH"
        )

        departure.confirmation_index = 2

        departure.departure_end_index = 2

        with self.assertRaises(ValueError):

            self.builder.build(
                self.candles,
                self.base,
                departure,
                "M15",
            )


if __name__ == "__main__":

    unittest.main()
