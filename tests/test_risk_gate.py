import unittest

from supply_demand.risk_gate import evaluate_risk


class TestRiskGate(unittest.TestCase):

    def setUp(self):
        self.candidate = {
            "status": "ENTRY_CANDIDATE",
            "risk_approved": False,
            "entry_ready": False,
            "execution_enabled": False,
            "symbol": "EURUSD",
            "zone_id": "ZONE_001",
            "side": "BUY",
            "direction": "BULLISH",
            "entry_price": 1.1000,
            "invalidation_price": 1.0990,
            "target_price": 1.1025,
        }

        # قيم اختبار اصطناعية فقط، وليست مواصفات وسيط حقيقية.
        self.broker_specs = {
            "price_value_per_lot_per_price_unit": 100000.0,
            "spread_price": 0.00010,
            "slippage_per_side_price": 0.00002,
            "commission_per_lot_per_side_usd": 0.0,
            "min_lot": 0.01,
            "lot_step": 0.01,
            "max_lot": 100.0,
        }

    def test_valid_candidate_is_approved(self):
        result = evaluate_risk(
            self.candidate,
            self.broker_specs,
        )

        self.assertTrue(result["approved"])
        self.assertEqual(result["status"], "RISK_APPROVED")
        self.assertTrue(result["risk_approved"])

    def test_execution_remains_disabled(self):
        result = evaluate_risk(
            self.candidate,
            self.broker_specs,
        )

        self.assertFalse(result["execution_enabled"])
        self.assertFalse(result["entry_ready"])

    def test_loss_never_exceeds_five_dollars(self):
        result = evaluate_risk(
            self.candidate,
            self.broker_specs,
        )

        if result["approved"]:
            self.assertLessEqual(
                result["estimated_max_loss_usd"],
                5.0 + 1e-8,
            )

    def test_minimum_reward_risk_is_enforced(self):
        result = evaluate_risk(
            self.candidate,
            self.broker_specs,
            min_reward_risk=1.5,
        )

        if result["approved"]:
            self.assertGreaterEqual(
                result["net_reward_risk_ratio"],
                1.5 - 1e-8,
            )

    def test_wrong_direction_is_rejected(self):
        candidate = dict(self.candidate)
        candidate["direction"] = "BEARISH"

        result = evaluate_risk(candidate, self.broker_specs)

        self.assertFalse(result["approved"])
        self.assertEqual(
            result["reason"],
            "DIRECTION_SIDE_MISMATCH",
        )

    def test_invalid_side_is_rejected(self):
        candidate = dict(self.candidate)
        candidate["side"] = "HOLD"

        result = evaluate_risk(candidate, self.broker_specs)

        self.assertFalse(result["approved"])
        self.assertEqual(result["reason"], "INVALID_SIDE")

    def test_non_entry_candidate_is_rejected(self):
        candidate = dict(self.candidate)
        candidate["status"] = "WAIT"

        result = evaluate_risk(candidate, self.broker_specs)

        self.assertFalse(result["approved"])
        self.assertEqual(
            result["reason"],
            "ENTRY_CANDIDATE_REQUIRED",
        )

    def test_already_approved_candidate_is_rejected(self):
        candidate = dict(self.candidate)
        candidate["risk_approved"] = True

        result = evaluate_risk(candidate, self.broker_specs)

        self.assertFalse(result["approved"])
        self.assertEqual(
            result["reason"],
            "INVALID_INITIAL_RISK_STATE",
        )

    def test_execution_enabled_candidate_is_rejected(self):
        candidate = dict(self.candidate)
        candidate["execution_enabled"] = True

        result = evaluate_risk(candidate, self.broker_specs)

        self.assertFalse(result["approved"])
        self.assertEqual(
            result["reason"],
            "EXECUTION_MUST_REMAIN_DISABLED",
        )

    def test_loss_limit_cannot_exceed_five(self):
        result = evaluate_risk(
            self.candidate,
            self.broker_specs,
            max_loss_usd=5.01,
        )

        self.assertFalse(result["approved"])
        self.assertEqual(result["reason"], "INVALID_LOSS_LIMIT")

    def test_reward_risk_cannot_be_lowered(self):
        result = evaluate_risk(
            self.candidate,
            self.broker_specs,
            min_reward_risk=1.0,
        )

        self.assertFalse(result["approved"])
        self.assertEqual(
            result["reason"],
            "INVALID_REWARD_RISK_LIMIT",
        )

    def test_missing_broker_spec_is_rejected(self):
        specs = dict(self.broker_specs)
        del specs["spread_price"]

        result = evaluate_risk(self.candidate, specs)

        self.assertFalse(result["approved"])
        self.assertEqual(
            result["reason"],
            "RISK_INPUT_VALIDATION_FAILED",
        )

    def test_invalid_candidate_type_is_rejected(self):
        result = evaluate_risk(
            None,
            self.broker_specs,
        )

        self.assertFalse(result["approved"])
        self.assertEqual(result["reason"], "INVALID_CANDIDATE")

    def test_sell_candidate_can_be_approved(self):
        candidate = {
            **self.candidate,
            "side": "SELL",
            "direction": "BEARISH",
            "entry_price": 1.1000,
            "invalidation_price": 1.1010,
            "target_price": 1.0975,
        }

        result = evaluate_risk(candidate, self.broker_specs)

        self.assertTrue(result["approved"])
        self.assertEqual(result["side"], "SELL")

    def test_technical_invalidation_is_not_buffered_twice(self):
        result = evaluate_risk(
            self.candidate,
            self.broker_specs,
        )

        if result["approved"]:
            self.assertEqual(
                result["stop_loss_price"],
                self.candidate["invalidation_price"],
            )

    def test_minimum_lot_too_risky_is_rejected(self):
        candidate = dict(self.candidate)
        candidate["invalidation_price"] = 1.0900
        candidate["target_price"] = 1.1250

        result = evaluate_risk(candidate, self.broker_specs)

        self.assertFalse(result["approved"])
        self.assertEqual(
            result["reason"],
            "MINIMUM_LOT_EXCEEDS_MAX_LOSS",
        )


if __name__ == "__main__":
    unittest.main()
