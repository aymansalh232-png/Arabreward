import unittest

from types import SimpleNamespace

from supply_demand.zone_lifecycle import ZoneLifecycle


def make_zone(
    zone_type="DEMAND",
    low=1.1000,
    high=1.1010,
    confirmation_index=10,
):

    return SimpleNamespace(
        zone_id="TEST001",
        zone_type=zone_type,
        zone_low=low,
        zone_high=high,
        confirmation_index=confirmation_index,
        status="FRESH",
        is_fresh=True,
        retest_count=0,
        mitigation_ratio=0.0,
    )


def candle(open_, high, low, close):

    return {
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
    }


class TestZoneLifecycle(unittest.TestCase):

    def setUp(self):

        self.manager = ZoneLifecycle(
            invalidation_buffer=0.0001,
            max_age_bars=500,
        )

        self.zone = make_zone()

        self.state = self.manager.initialize(
            self.zone
        )

    def update(self, candle_data, index):

        return self.manager.update(
            self.zone,
            candle_data,
            index,
            self.state,
        )

    # ----------------------------------
    # INITIALIZATION
    # ----------------------------------

    def test_initial_state_is_fresh(self):

        self.assertEqual(
            self.state.status,
            "FRESH",
        )

        self.assertEqual(
            self.state.last_processed_index,
            10,
        )

    # ----------------------------------
    # DEMAND MITIGATION
    # ----------------------------------

    def test_demand_touch_is_detected(self):

        state = self.update(
            candle(1.1012, 1.1013, 1.1008, 1.1010),
            11,
        )

        self.assertEqual(
            state.status,
            "PARTIALLY_MITIGATED",
        )

        self.assertEqual(
            self.zone.retest_count,
            1,
        )

    def test_demand_shallow_touch(self):

        state = self.update(
            candle(1.1015, 1.1016, 1.1010, 1.1012),
            11,
        )

        self.assertEqual(
            state.status,
            "TESTED",
        )

        self.assertEqual(
            self.state.max_mitigation_ratio,
            0.0,
        )

    def test_demand_partial_mitigation(self):

        state = self.update(
            candle(1.1010, 1.1011, 1.1005, 1.1008),
            11,
        )

        self.assertAlmostEqual(
            state.max_mitigation_ratio,
            0.5,
            places=5,
        )

        self.assertEqual(
            state.status,
            "PARTIALLY_MITIGATED",
        )

    def test_demand_full_wick_mitigation(self):

        state = self.update(
            candle(1.1005, 1.1010, 1.0999, 1.1005),
            11,
        )

        self.assertEqual(
            state.status,
            "FULLY_MITIGATED",
        )

        self.assertEqual(
            state.max_mitigation_ratio,
            1.0,
        )

    # ----------------------------------
    # SUPPLY MITIGATION
    # ----------------------------------

    def test_supply_partial_mitigation(self):

        zone = make_zone(
            zone_type="SUPPLY",
        )

        state = self.manager.initialize(zone)

        state = self.manager.update(
            zone,
            candle(
                1.0995,
                1.1005,
                1.0994,
                1.1002,
            ),
            11,
            state,
        )

        self.assertAlmostEqual(
            state.max_mitigation_ratio,
            0.5,
            places=5,
        )

        self.assertEqual(
            state.status,
            "PARTIALLY_MITIGATED",
        )

    def test_supply_full_wick_mitigation(self):

        zone = make_zone(
            zone_type="SUPPLY",
        )

        state = self.manager.initialize(zone)

        state = self.manager.update(
            zone,
            candle(
                1.1005,
                1.1011,
                1.1000,
                1.1005,
            ),
            11,
            state,
        )

        self.assertEqual(
            state.status,
            "FULLY_MITIGATED",
        )

    # ----------------------------------
    # RETEST COUNT
    # ----------------------------------

    def test_consecutive_touches_count_as_one_retest(self):

        self.update(
            candle(1.1010, 1.1012, 1.1005, 1.1008),
            11,
        )

        self.update(
            candle(1.1008, 1.1010, 1.1004, 1.1007),
            12,
        )

        self.assertEqual(
            self.zone.retest_count,
            1,
        )

    def test_separate_visits_count_separately(self):

        self.update(
            candle(1.1010, 1.1012, 1.1005, 1.1008),
            11,
        )

        self.update(
            candle(1.1020, 1.1022, 1.1015, 1.1020),
            12,
        )

        self.update(
            candle(1.1010, 1.1012, 1.1005, 1.1008),
            13,
        )

        self.assertEqual(
            self.zone.retest_count,
            2,
        )

    # ----------------------------------
    # INVALIDATION
    # ----------------------------------

    def test_demand_invalidation_uses_close(self):

        state = self.update(
            candle(1.1005, 1.1008, 1.0990, 1.0998),
            11,
        )

        self.assertEqual(
            state.status,
            "INVALIDATED",
        )

    def test_demand_wick_alone_does_not_invalidate(self):

        state = self.update(
            candle(1.1005, 1.1008, 1.0998, 1.1002),
            11,
        )

        self.assertNotEqual(
            state.status,
            "INVALIDATED",
        )

    def test_supply_invalidation_uses_close(self):

        zone = make_zone(
            zone_type="SUPPLY",
        )

        state = self.manager.initialize(zone)

        state = self.manager.update(
            zone,
            candle(
                1.1010,
                1.1020,
                1.1008,
                1.1012,
            ),
            11,
            state,
        )

        self.assertEqual(
            state.status,
            "INVALIDATED",
        )

    # ----------------------------------
    # EXPIRATION
    # ----------------------------------

    def test_zone_expires_after_max_age(self):

        manager = ZoneLifecycle(
            max_age_bars=5,
        )

        zone = make_zone()

        state = manager.initialize(zone)

        state = manager.update(
            zone,
            candle(
                1.1020,
                1.1022,
                1.1015,
                1.1020,
            ),
            16,
            state,
        )

        self.assertEqual(
            state.status,
            "EXPIRED",
        )

    # ----------------------------------
    # VALIDATION
    # ----------------------------------

    def test_non_increasing_index_is_rejected(self):

        with self.assertRaises(ValueError):

            self.manager.update(
                self.zone,
                candle(
                    1.1020,
                    1.1022,
                    1.1015,
                    1.1020,
                ),
                10,
                self.state,
            )

    def test_invalid_candle_is_rejected(self):

        with self.assertRaises(ValueError):

            self.update(
                candle(
                    1.1000,
                    1.0900,
                    1.0950,
                    1.1000,
                ),
                11,
            )

    def test_invalid_zone_boundaries_are_rejected(self):

        self.zone.zone_low = 1.1020
        self.zone.zone_high = 1.1010

        with self.assertRaises(ValueError):

            self.update(
                candle(
                    1.1020,
                    1.1022,
                    1.1015,
                    1.1020,
                ),
                11,
            )

    def test_terminal_zone_cannot_be_updated(self):

        self.update(
            candle(
                1.1005,
                1.1008,
                1.0990,
                1.0998,
            ),
            11,
        )

        with self.assertRaises(ValueError):

            self.update(
                candle(
                    1.1020,
                    1.1022,
                    1.1015,
                    1.1020,
                ),
                12,
            )

    def test_zone_properties_are_synchronized(self):

        self.update(
            candle(
                1.1010,
                1.1012,
                1.1005,
                1.1008,
            ),
            11,
        )

        self.assertEqual(
            self.zone.status,
            self.state.status,
        )

        self.assertFalse(
            self.zone.is_fresh,
        )

        self.assertGreater(
            self.zone.mitigation_ratio,
            0,
        )


if __name__ == "__main__":
    unittest.main()
