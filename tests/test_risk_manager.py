import unittest

from risk_manager import calculate_trade_risk


class TestRiskManager(unittest.TestCase):

    def setUp(self):
        self.common = {
            "entry_price": 1.1000,
            "invalidation_price": 1.0990,
            "target_price": 1.1025,
            "stop_buffer_price": 0.0001,
            "price_value_per_lot_per_price_unit": 100000.0,
            "spread_price": 0.00010,
            "slippage_per_side_price": 0.00002,
            "commission_per_lot_per_side_usd": 0.0,
            "min_lot": 0.01,
            "lot_step": 0.01,
            "max_lot": 100.0,
        }

    def calculate(self, **overrides):
        params = dict(self.common)
        params.update(overrides)
        return calculate_trade_risk(side="BUY", **params)

    def test_buy_trade_approved(self):
        result = self.calculate()

        self.assertTrue(result["approved"])
        self.assertEqual(result["reason"], "RISK_CHECK_PASSED")
        self.assertGreaterEqual(result["lot_size"], 0.01)

    def test_sell_trade_approved(self):
        params = dict(self.common)
        params.update({
            "invalidation_price": 1.1010,
            "target_price": 1.0975,
        })

        result = calculate_trade_risk(side="SELL", **params)

        self.assertTrue(result["approved"])
        self.assertGreater(
            result["stop_loss_price"],
            result["invalidation_price"],
        )

    def test_buy_stop_below_invalidation(self):
        result = self.calculate()

        self.assertLess(
            result["stop_loss_price"],
            result["invalidation_price"],
        )

    def test_sell_stop_above_invalidation(self):
        params = dict(self.common)
        params.update({
            "invalidation_price": 1.1010,
            "target_price": 1.0975,
        })

        result = calculate_trade_risk(side="SELL", **params)

        self.assertGreater(
            result["stop_loss_price"],
            result["invalidation_price"],
        )

    def test_loss_never_exceeds_five_dollars(self):
        result = self.calculate()

        if result["approved"]:
            self.assertLessEqual(
                result["estimated_max_loss_usd"],
                5.0 + 1e-8,
            )

    def test_minimum_lot_exceeds_loss_cap(self):
        result = self.calculate(
            invalidation_price=1.0900,
            target_price=1.1200,
        )

        self.assertFalse(result["approved"])
        self.assertEqual(
            result["reason"],
            "MINIMUM_LOT_EXCEEDS_MAX_LOSS",
        )
        self.assertEqual(result["lot_size"], 0.0)

    def test_net_reward_risk_below_minimum(self):
        result = self.calculate(
            target_price=1.1008,
        )

        self.assertFalse(result["approved"])
        self.assertEqual(
            result["reason"],
            "NET_REWARD_RISK_TOO_LOW",
        )

    def test_maximum_lot_is_respected(self):
        result = self.calculate(
            max_lot=0.02,
        )

        self.assertLessEqual(result["lot_size"], 0.02)

    def test_lot_size_respects_step(self):
        result = self.calculate()

        if result["lot_size"] > 0:
            steps = result["lot_size"] / 0.01
            self.assertAlmostEqual(steps, round(steps), places=7)

    def test_spread_increases_risk(self):
        normal = self.calculate()
        expensive = self.calculate(spread_price=0.00030)

        self.assertGreater(
            expensive["risk_per_lot_usd"],
            normal["risk_per_lot_usd"],
        )

    def test_slippage_increases_risk(self):
        normal = self.calculate()
        expensive = self.calculate(
            slippage_per_side_price=0.00010,
        )

        self.assertGreater(
            expensive["risk_per_lot_usd"],
            normal["risk_per_lot_usd"],
        )

    def test_commission_increases_risk(self):
        normal = self.calculate()
        expensive = self.calculate(
            commission_per_lot_per_side_usd=2.0,
        )

        self.assertGreater(
            expensive["risk_per_lot_usd"],
            normal["risk_per_lot_usd"],
        )

    def test_zero_stop_buffer_is_allowed(self):
        result = self.calculate(stop_buffer_price=0.0)

        self.assertTrue(result["approved"])

    def test_invalid_side_rejected(self):
        with self.assertRaises(ValueError):
            calculate_trade_risk(
                side="INVALID",
                **self.common,
            )

    def test_buy_invalidation_must_be_below_entry(self):
        with self.assertRaises(ValueError):
            self.calculate(invalidation_price=1.1010)

    def test_buy_target_must_be_above_entry(self):
        with self.assertRaises(ValueError):
            self.calculate(target_price=1.0990)

    def test_loss_cap_cannot_exceed_five(self):
        with self.assertRaises(ValueError):
            self.calculate(max_loss_usd=5.01)

    def test_negative_spread_rejected(self):
        with self.assertRaises(ValueError):
            self.calculate(spread_price=-0.0001)

    def test_zero_lot_step_rejected(self):
        with self.assertRaises(ValueError):
            self.calculate(lot_step=0)

    def test_minimum_lot_cannot_exceed_maximum(self):
        with self.assertRaises(ValueError):
            self.calculate(
                min_lot=0.10,
                max_lot=0.01,
            )

    def test_execution_is_never_performed(self):
        result = self.calculate()

        self.assertNotIn("order_id", result)
        self.assertIn("approved", result)
        self.assertIn("message", result)


if __name__ == "__main__":
    unittest.main()
