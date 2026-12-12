"""
AYMAN SUPPLY & DEMAND
Zone Scoring Tests v1.0

Run:
python -m unittest tests.test_zone_scoring -v
"""

import unittest

from supply_demand.zone_scoring import (
    ZoneScorer,
    score_zone,
)


class TestZoneScoring(unittest.TestCase):

    def setUp(self):
        self.scorer = ZoneScorer()

        self.zone = {
            "zone_id": "TEST001",
            "zone_type": "DEMAND",
            "departure_strength": 90,
            "is_fresh": True,
            "status": "FRESH",
            "retest_count": 0,
            "mitigation_ratio": 0.0,
        }

        self.context = {
            "base_quality": 80,
            "bos": True,
            "choch": False,
            "htf_alignment": 90,
            "retest_reaction": 80,
            "price_location": 70,
        }

    def test_weights_total_100(self):
        total = sum(self.scorer.weights.values())

        self.assertEqual(total, 100)

    def test_all_components_are_scored(self):
        result = self.scorer.score(
            self.zone,
            self.context,
        )

        self.assertEqual(result.departure_score, 90)
        self.assertEqual(result.structure_score, 85)
        self.assertEqual(result.base_quality_score, 80)
        self.assertEqual(result.freshness_score, 100)
        self.assertEqual(result.htf_alignment_score, 90)
        self.assertEqual(result.retest_reaction_score, 80)
        self.assertEqual(result.price_location_score, 70)

    def test_weighted_total_is_correct(self):
        result = self.scorer.score(
            self.zone,
            self.context,
        )

        expected = (
            90 * 0.25
            + 85 * 0.20
            + 80 * 0.15
            + 100 * 0.15
            + 90 * 0.10
            + 80 * 0.10
            + 70 * 0.05
        )

        self.assertAlmostEqual(
            result.total_score,
            expected,
            places=2,
        )

    def test_score_is_between_zero_and_100(self):
        result = self.scorer.score(
            self.zone,
            self.context,
        )

        self.assertGreaterEqual(
            result.total_score,
            0,
        )

        self.assertLessEqual(
            result.total_score,
            100,
        )

    def test_missing_context_receives_zero(self):
        result = self.scorer.score(
            self.zone,
            {},
        )

        self.assertEqual(result.structure_score, 0)
        self.assertEqual(result.base_quality_score, 0)
        self.assertEqual(result.htf_alignment_score, 0)
        self.assertEqual(result.retest_reaction_score, 0)
        self.assertEqual(result.price_location_score, 0)

    def test_invalidated_zone_has_zero_freshness(self):
        zone = dict(self.zone)

        zone["status"] = "INVALIDATED"
        zone["is_fresh"] = False
        zone["retest_count"] = 3

        result = self.scorer.score(
            zone,
            self.context,
        )

        self.assertEqual(
            result.freshness_score,
            0,
        )

    def test_expired_zone_has_zero_freshness(self):
        zone = dict(self.zone)

        zone["status"] = "EXPIRED"
        zone["is_fresh"] = False

        result = self.scorer.score(
            zone,
            self.context,
        )

        self.assertEqual(
            result.freshness_score,
            0,
        )

    def test_fresh_zone_gets_full_freshness(self):
        result = self.scorer.score(
            self.zone,
            self.context,
        )

        self.assertEqual(
            result.freshness_score,
            100,
        )

    def test_retested_zone_loses_freshness(self):
        zone = dict(self.zone)

        zone["is_fresh"] = False
        zone["status"] = "TESTED"
        zone["retest_count"] = 1
        zone["mitigation_ratio"] = 0.25

        result = self.scorer.score(
            zone,
            self.context,
        )

        self.assertLess(
            result.freshness_score,
            100,
        )

        self.assertGreater(
            result.freshness_score,
            0,
        )

    def test_structure_bos_score(self):
        result = self.scorer.calculate_structure({
            "bos": True,
            "choch": False,
        })

        self.assertEqual(result, 85)

    def test_structure_choch_score(self):
        result = self.scorer.calculate_structure({
            "bos": False,
            "choch": True,
        })

        self.assertEqual(result, 75)

    def test_structure_bos_and_choch_score(self):
        result = self.scorer.calculate_structure({
            "bos": True,
            "choch": True,
        })

        self.assertEqual(result, 100)

    def test_no_structure_confirmation(self):
        result = self.scorer.calculate_structure({})

        self.assertEqual(result, 0)

    def test_component_values_are_clamped(self):
        zone = dict(self.zone)

        zone["departure_strength"] = 150

        context = dict(self.context)
        context["base_quality"] = -20
        context["htf_alignment"] = 200

        result = self.scorer.score(
            zone,
            context,
        )

        self.assertEqual(
            result.departure_score,
            100,
        )

        self.assertEqual(
            result.base_quality_score,
            0,
        )

        self.assertEqual(
            result.htf_alignment_score,
            100,
        )

    def test_invalid_zone_type_is_rejected(self):
        zone = dict(self.zone)
        zone["zone_type"] = "UNKNOWN"

        with self.assertRaises(ValueError):
            self.scorer.score(zone)

    def test_invalid_context_type_is_rejected(self):
        with self.assertRaises(TypeError):
            self.scorer.score(
                self.zone,
                [],
            )

    def test_grade_boundaries(self):
        self.assertEqual(
            self.scorer.get_grade(90),
            "A",
        )

        self.assertEqual(
            self.scorer.get_grade(80),
            "B",
        )

        self.assertEqual(
            self.scorer.get_grade(70),
            "C",
        )

        self.assertEqual(
            self.scorer.get_grade(55),
            "D",
        )

        self.assertEqual(
            self.scorer.get_grade(40),
            "WEAK",
        )

    def test_result_is_not_probability(self):
        result = self.scorer.score(
            self.zone,
            self.context,
        )

        self.assertFalse(
            result.details["score_is_probability"]
        )

    def test_public_function(self):
        result = score_zone(
            self.zone,
            self.context,
        )

        self.assertIsNotNone(result)
        self.assertGreaterEqual(
            result.total_score,
            0,
        )

    def test_result_can_be_converted_to_dictionary(self):
        result = self.scorer.score(
            self.zone,
            self.context,
        )

        data = result.to_dict()

        self.assertIsInstance(data, dict)
        self.assertIn("total_score", data)
        self.assertIn("grade", data)
        self.assertIn("details", data)


if __name__ == "__main__":
    unittest.main()
