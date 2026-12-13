import unittest
from datetime import datetime, timezone

from supply_demand.signal_fusion import evaluate_signal
from supply_demand.entry_engine import evaluate_entry
from supply_demand.risk_gate import evaluate_risk


def ts(value):
    return datetime.fromisoformat(
        value.replace("Z", "+00:00")
    )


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


def make_zone():
    return {
        "zone_id": "DEMAND_001",
        "zone_type": "DEMAND",
        "zone_low": 1.1000,
        "zone_high": 1.1010,
        "timeframe": "M15",
        "status": "FRESH",
        "is_fresh": True,
        "retest_count": 0,
        "mitigation_ratio": 0.0,
        "quality_score": 100,
    }


def make_liquidity_event():
    return {
        "timestamp": "2026-01-05T10:00:00+00:00",
        "confirmation_timestamp": "2026-01-05T10:20:00+00:00",
        "sweep_direction": "BULLISH",
        "status": "CONFIRMED_CANDIDATE",
        "confirmation_status": "CONFIRMED",
        "confirmation_event": "CHOCH_BULL",
        "score": 90,
        "grade": "A",
    }


def make_context():
    return {
        "symbol": "EURUSD",
        "setup_type": "REVERSAL",
        "h4_trend": "BULLISH",
        "h1_trend": "BULLISH",
        "current_price": 1.1005,
        "m5_structure_event": "CHOCH_BULL",
        "m5_confirmation_timestamp": (
            "2026-01-05T10:20:00+00:00"
        ),
        "evaluation_timestamp": (
            "2026-01-05T10:23:00+00:00"
        ),
        "candles_closed": True,
        "liquidity_events": [
            make_liquidity_event()
        ],
    }


def make_m5():
    return [
        candle(
            "2026-01-05T10:00:00Z",
            1.1005, 1.1009, 1.1002, 1.1006
        ),
        candle(
            "2026-01-05T10:05:00Z",
            1.1005, 1.1013, 1.1000, 1.1012
        ),
        candle(
            "2026-01-05T10:10:00Z",
            1.1011, 1.1015, 1.1011, 1.1014,
            "BOS_BULL"
        ),
        candle(
            "2026-01-05T10:15:00Z",
            1.1013, 1.1015, 1.1012, 1.1014
        ),
    ]


def make_m1():
    return [
        candle(
            "2026-01-05T10:20:00Z",
            1.10100, 1.10104, 1.10098, 1.10102
        ),
        candle(
            "2026-01-05T10:21:00Z",
            1.10102, 1.10107, 1.10100, 1.10105
        ),
    ]


def make_broker_specs():
    # Synthetic test specifications only.
    return {
        "price_value_per_lot_per_price_unit": 100000.0,
        "spread_price": 0.00010,
        "slippage_per_side_price": 0.00002,
        "commission_per_lot_per_side_usd": 0.0,
        "min_lot": 0.01,
        "lot_step": 0.01,
        "max_lot": 100.0,
    }


def run_full_pipeline():
    zone = make_zone()
    context = make_context()

    # Stage 1: Signal Fusion
    fusion = evaluate_signal(zone, context)

    # Stage 2: Entry Engine
    entry = evaluate_entry(
        fusion,
        zone,
        make_m5(),
        make_m1(),
        evaluation_timestamp=ts(
            "2026-01-05T10:23:00+00:00"
        ),
        atr_m1=0.0002,
    )

    # Stage 3: Risk Gate
    risk = evaluate_risk(
        entry,
        make_broker_specs(),
    )

    return fusion, entry, risk


class TestFullPipelineIntegration(unittest.TestCase):

    def test_complete_pipeline_approves_valid_candidate(self):
        fusion, entry, risk = run_full_pipeline()

        self.assertEqual(
            fusion["status"],
            "QUALIFIED_CANDIDATE",
        )

        self.assertEqual(
            entry["status"],
            "ENTRY_CANDIDATE",
        )

        self.assertEqual(
            risk["status"],
            "RISK_APPROVED",
        )

        self.assertTrue(risk["approved"])

    def test_fusion_candidate_is_not_entry_ready(self):
        fusion, _, _ = run_full_pipeline()

        self.assertFalse(fusion["entry_ready"])

    def test_entry_candidate_is_not_execution_ready(self):
        _, entry, _ = run_full_pipeline()

        self.assertFalse(entry["entry_ready"])
        self.assertFalse(entry["risk_approved"])
        self.assertFalse(entry["execution_enabled"])

    def test_risk_approval_never_enables_execution(self):
        _, _, risk = run_full_pipeline()

        self.assertTrue(risk["approved"])
        self.assertFalse(risk["entry_ready"])
        self.assertFalse(risk["execution_enabled"])

    def test_full_pipeline_respects_five_dollar_loss_limit(self):
        _, _, risk = run_full_pipeline()

        self.assertTrue(risk["approved"])

        self.assertLessEqual(
            risk["estimated_max_loss_usd"],
            5.0 + 1e-8,
        )

    def test_full_pipeline_respects_minimum_net_reward_risk(self):
        _, _, risk = run_full_pipeline()

        self.assertTrue(risk["approved"])

        self.assertGreaterEqual(
            risk["net_reward_risk_ratio"],
            1.5 - 1e-8,
        )

    def test_full_pipeline_uses_valid_minimum_lot(self):
        _, _, risk = run_full_pipeline()

        self.assertTrue(risk["approved"])

        self.assertGreaterEqual(
            risk["lot_size"],
            0.01,
        )

    def test_missing_liquidity_rejects_reversal_signal(self):
        zone = make_zone()
        context = make_context()

        context["liquidity_events"] = []

        fusion = evaluate_signal(zone, context)

        self.assertEqual(
            fusion["status"],
            "REJECTED",
        )

        self.assertFalse(fusion["entry_ready"])

        self.assertIn(
            "MISSING_VALID_LIQUIDITY_SWEEP",
            fusion["reasons"],
        )

    def test_rejected_fusion_candidate_cannot_enter_entry_engine(self):
        zone = make_zone()
        context = make_context()

        context["liquidity_events"] = []

        fusion = evaluate_signal(zone, context)

        with self.assertRaises(ValueError):
            evaluate_entry(
                fusion,
                zone,
                make_m5(),
                make_m1(),
                evaluation_timestamp=ts(
                    "2026-01-05T10:23:00+00:00"
                ),
                atr_m1=0.0002,
            )

    def test_future_liquidity_confirmation_rejects_signal(self):
        zone = make_zone()
        context = make_context()

        context["liquidity_events"][0][
            "confirmation_timestamp"
        ] = "2026-01-05T10:35:00+00:00"

        context["m5_confirmation_timestamp"] = (
            "2026-01-05T10:35:00+00:00"
        )

        fusion = evaluate_signal(zone, context)

        self.assertEqual(
            fusion["status"],
            "REJECTED",
        )

        self.assertIn(
            "FUTURE_M5_CONFIRMATION",
            fusion["reasons"],
        )

    def test_minimum_lot_that_exceeds_risk_limit_is_rejected(self):
        zone = make_zone()
        context = make_context()

        fusion = evaluate_signal(zone, context)

        entry = evaluate_entry(
            fusion,
            zone,
            make_m5(),
            make_m1(),
            evaluation_timestamp=ts(
                "2026-01-05T10:23:00+00:00"
            ),
            atr_m1=0.0002,
        )

        specs = make_broker_specs()
        specs["price_value_per_lot_per_price_unit"] = (
            1000000.0
        )

        risk = evaluate_risk(entry, specs)

        self.assertFalse(risk["approved"])

        self.assertEqual(
            risk["reason"],
            "MINIMUM_LOT_EXCEEDS_MAX_LOSS",
        )

        self.assertFalse(risk["execution_enabled"])


if __name__ == "__main__":
    unittest.main()
