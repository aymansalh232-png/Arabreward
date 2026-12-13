import unittest
from datetime import datetime, timezone

from supply_demand.entry_engine import evaluate_entry
from supply_demand.risk_gate import evaluate_risk


def ts(value):
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)


def candle(timestamp, o, h, low, c, structure_event=None):
    result = {
        "timestamp_utc": ts(timestamp),
        "open": o,
        "high": h,
        "low": low,
        "close": c,
        "closed": True,
    }

    if structure_event:
        result["structure_event"] = structure_event

    return result


def make_entry_candidate():
    candidate = {
        "status": "QUALIFIED_CANDIDATE",
        "entry_ready": False,
        "zone_id": "DEMAND_001",
        "symbol": "EURUSD",
        "direction": "BULLISH",
        "setup_type": "REVERSAL",
        "fusion_score": 88,
    }

    zone = {
        "zone_id": "DEMAND_001",
        "zone_type": "DEMAND",
        "status": "FRESH",
        "zone_low": 1.1000,
        "zone_high": 1.1010,
    }

    m5 = [
        candle(
            "2026-01-05T10:00:00",
            1.1005, 1.1009, 1.1002, 1.1006
        ),
        candle(
            "2026-01-05T10:05:00",
            1.1005, 1.1013, 1.1000, 1.1012
        ),
        candle(
            "2026-01-05T10:10:00",
            1.1011, 1.1015, 1.1011, 1.1014,
            "BOS_BULL"
        ),
        candle(
            "2026-01-05T10:15:00",
            1.1013, 1.1015, 1.1012, 1.1014
        ),
    ]

    m1 = [
        candle(
            "2026-01-05T10:20:00",
            1.10100, 1.10104, 1.10098, 1.10102
        ),
        candle(
            "2026-01-05T10:21:00",
            1.10102, 1.10107, 1.10100, 1.10105
        ),
    ]

    return evaluate_entry(
        candidate,
        zone,
        m5,
        m1,
        evaluation_timestamp=ts("2026-01-05T10:23:00"),
        atr_m1=0.0002,
    )


class TestEntryRiskIntegration(unittest.TestCase):

    def setUp(self):
        # مواصفات اصطناعية للاختبار فقط.
        self.broker_specs = {
            "price_value_per_lot_per_price_unit": 100000.0,
            "spread_price": 0.00010,
            "slippage_per_side_price": 0.00002,
            "commission_per_lot_per_side_usd": 0.0,
            "min_lot": 0.01,
            "lot_step": 0.01,
            "max_lot": 100.0,
        }

    def test_entry_engine_output_passes_to_risk_gate(self):
        entry = make_entry_candidate()

        self.assertEqual(entry["status"], "ENTRY_CANDIDATE")

        result = evaluate_risk(entry, self.broker_specs)

        self.assertEqual(result["status"], "RISK_APPROVED")
        self.assertTrue(result["approved"])

    def test_integrated_output_has_valid_lot_size(self):
        entry = make_entry_candidate()

        result = evaluate_risk(entry, self.broker_specs)

        self.assertGreaterEqual(result["lot_size"], 0.01)

    def test_integrated_loss_respects_five_dollar_cap(self):
        entry = make_entry_candidate()

        result = evaluate_risk(entry, self.broker_specs)

        if result["approved"]:
            self.assertLessEqual(
                result["estimated_max_loss_usd"],
                5.0 + 1e-8,
            )

    def test_integrated_net_reward_risk_is_valid(self):
        entry = make_entry_candidate()

        result = evaluate_risk(entry, self.broker_specs)

        if result["approved"]:
            self.assertGreaterEqual(
                result["net_reward_risk_ratio"],
                1.5 - 1e-8,
            )

    def test_integrated_stop_matches_technical_invalidation(self):
        entry = make_entry_candidate()

        result = evaluate_risk(entry, self.broker_specs)

        if result["approved"]:
            self.assertAlmostEqual(
                result["stop_loss_price"],
                entry["invalidation_price"],
            )

    def test_execution_never_activates_after_risk_approval(self):
        entry = make_entry_candidate()

        result = evaluate_risk(entry, self.broker_specs)

        self.assertFalse(result["execution_enabled"])
        self.assertFalse(result["entry_ready"])

    def test_excessive_minimum_lot_risk_is_rejected(self):
        entry = make_entry_candidate()

        specs = dict(self.broker_specs)
        specs["price_value_per_lot_per_price_unit"] = 1000000.0

        result = evaluate_risk(entry, specs)

        self.assertFalse(result["approved"])
        self.assertEqual(
            result["reason"],
            "MINIMUM_LOT_EXCEEDS_MAX_LOSS",
        )

    def test_invalid_entry_candidate_cannot_reach_risk_approval(self):
        entry = make_entry_candidate()
        entry["status"] = "WAIT"

        result = evaluate_risk(entry, self.broker_specs)

        self.assertFalse(result["approved"])
        self.assertEqual(
            result["reason"],
            "ENTRY_CANDIDATE_REQUIRED",
        )


if __name__ == "__main__":
    unittest.main()
