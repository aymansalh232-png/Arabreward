import unittest

from supply_demand.liquidity_scoring import (
    score_liquidity_sweep,
    WEIGHTS,
)


def make_sweep():
    return {
        "type": "EQUAL_HIGH",
        "level": 1.1050,
        "touch_count": 3,
        "sweep_direction": "BEARISH",
        "sweep_detected": True,
        "rejection_valid": True,
        "penetration": 0.00005,
        "wick_ratio": 0.60,
        "close_position": 0.20,
        "confirmation_status": "CONFIRMED",
        "confirmation_event": "CHOCH_BEAR",
    }


class TestLiquidityScoring(unittest.TestCase):

    def test_all_components_are_scored(self):
        result = score_liquidity_sweep(
            make_sweep(),
            {
                "atr": 0.0010,
                "htf_trend": "BEARISH",
            },
        )

        self.assertEqual(
            set(result["components"]),
            set(WEIGHTS),
        )

    def test_weights_total_100(self):
        self.assertEqual(sum(WEIGHTS.values()), 100)

    def test_score_is_between_zero_and_100(self):
        result = score_liquidity_sweep(
            make_sweep(),
            {
                "atr": 0.0010,
                "htf_trend": "BEARISH",
            },
        )

        self.assertGreaterEqual(result["score"], 0)
        self.assertLessEqual(result["score"], 100)

    def test_structure_confirmation_gets_points(self):
        result = score_liquidity_sweep(make_sweep())

        self.assertEqual(
            result["components"]["structure_confirmation"],
            20,
        )

    def test_missing_structure_confirmation(self):
        sweep = make_sweep()
        sweep["confirmation_status"] = "UNCONFIRMED"

        result = score_liquidity_sweep(sweep)

        self.assertEqual(
            result["components"]["structure_confirmation"],
            0,
        )

    def test_wrong_structure_direction_gets_zero(self):
        sweep = make_sweep()
        sweep["confirmation_event"] = "BOS_BULL"

        result = score_liquidity_sweep(sweep)

        self.assertEqual(
            result["components"]["structure_confirmation"],
            0,
        )

    def test_htf_alignment(self):
        result = score_liquidity_sweep(
            make_sweep(),
            {"htf_trend": "BEARISH"},
        )

        self.assertEqual(
            result["components"]["htf_alignment"],
            10,
        )

    def test_htf_misalignment(self):
        result = score_liquidity_sweep(
            make_sweep(),
            {"htf_trend": "BULLISH"},
        )

        self.assertEqual(
            result["components"]["htf_alignment"],
            0,
        )

    def test_equal_touch_score(self):
        result = score_liquidity_sweep(make_sweep())

        self.assertEqual(
            result["components"]["equal_touches"],
            12,
        )

    def test_non_equal_level_gets_no_touch_bonus(self):
        sweep = make_sweep()
        sweep["type"] = "SWING_HIGH"

        result = score_liquidity_sweep(sweep)

        self.assertEqual(
            result["components"]["equal_touches"],
            0,
        )

    def test_penetration_requires_atr(self):
        result = score_liquidity_sweep(
            make_sweep(),
            {},
        )

        self.assertEqual(
            result["components"]["penetration_strength"],
            0,
        )

    def test_invalid_atr_is_rejected(self):
        with self.assertRaises(ValueError):
            score_liquidity_sweep(
                make_sweep(),
                {"atr": -1},
            )

    def test_invalid_wick_ratio_is_rejected(self):
        sweep = make_sweep()
        sweep["wick_ratio"] = 1.5

        with self.assertRaises(ValueError):
            score_liquidity_sweep(sweep)

    def test_invalid_close_position_is_rejected(self):
        sweep = make_sweep()
        sweep["close_position"] = 2

        with self.assertRaises(ValueError):
            score_liquidity_sweep(sweep)

    def test_invalid_sweep_is_rejected(self):
        sweep = make_sweep()
        sweep["sweep_detected"] = False

        with self.assertRaises(ValueError):
            score_liquidity_sweep(sweep)

    def test_invalid_rejection_is_rejected(self):
        sweep = make_sweep()
        sweep["rejection_valid"] = False

        with self.assertRaises(ValueError):
            score_liquidity_sweep(sweep)

    def test_result_is_not_probability(self):
        result = score_liquidity_sweep(make_sweep())

        self.assertFalse(result["is_probability"])

    def test_grade_boundaries(self):

        # A: 93 points.
        result_a = score_liquidity_sweep(
            make_sweep(),
            {
                "atr": 0.00005,
                "htf_trend": "BEARISH",
            },
        )

        self.assertEqual(result_a["score"], 93)
        self.assertEqual(result_a["grade"], "A")

        # B: 68 points.
        result_b = score_liquidity_sweep(make_sweep())

        self.assertEqual(result_b["score"], 68)
        self.assertEqual(result_b["grade"], "B")

        # C: 58 points.
        sweep_c = make_sweep()
        sweep_c["confirmation_status"] = "UNCONFIRMED"

        result_c = score_liquidity_sweep(
            sweep_c,
            {"htf_trend": "BEARISH"},
        )

        self.assertEqual(result_c["score"], 58)
        self.assertEqual(result_c["grade"], "C")

        # D: 8 points.
        sweep_d = make_sweep()
        sweep_d["type"] = "UNKNOWN"
        sweep_d["touch_count"] = 1
        sweep_d["confirmation_status"] = "UNCONFIRMED"
        sweep_d["wick_ratio"] = 0
        sweep_d["close_position"] = 0.5

        result_d = score_liquidity_sweep(sweep_d)

        self.assertEqual(result_d["score"], 8)
        self.assertEqual(result_d["grade"], "D")


if __name__ == "__main__":
    unittest.main()
