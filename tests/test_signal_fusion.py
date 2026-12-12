import unittest

from datetime import datetime, timedelta, timezone

from supply_demand.signal_fusion import (
    evaluate_signal,
    evaluate_zones,
    WEIGHTS,
)


def make_zone(
    zone_type="DEMAND",
    status="FRESH",
    quality_score=100,
):

    if zone_type == "DEMAND":
        low = 1.1000
        high = 1.1020
    else:
        low = 1.1050
        high = 1.1070

    return {
        "zone_id": "ZONE-001",
        "zone_type": zone_type,
        "zone_low": low,
        "zone_high": high,
        "timeframe": "M15",
        "status": status,
        "is_fresh": status == "FRESH",
        "retest_count": 0,
        "mitigation_ratio": 0.0,
        "quality_score": quality_score,
    }


def make_liquidity_event(
    direction="BULLISH",
    score=90,
):

    start = datetime(
        2026, 1, 5, 10, 0,
        tzinfo=timezone.utc,
    )

    confirmation = start + timedelta(minutes=20)

    structure_event = (
        "CHOCH_BULL"
        if direction == "BULLISH"
        else "CHOCH_BEAR"
    )

    return {
        "timestamp": start.isoformat(),
        "confirmation_timestamp": confirmation.isoformat(),
        "sweep_direction": direction,
        "status": "CONFIRMED_CANDIDATE",
        "confirmation_status": "CONFIRMED",
        "confirmation_event": structure_event,
        "score": score,
        "grade": "A",
    }


def make_context(
    setup_type="REVERSAL",
    direction="BULLISH",
):

    return {
        "symbol": "EURUSD",

        "setup_type": setup_type,

        "h4_trend": direction,
        "h1_trend": direction,

        "current_price": (
            1.1005
            if direction == "BULLISH"
            else 1.1065
        ),

        "m5_structure_event": (
            "CHOCH_BULL"
            if direction == "BULLISH"
            else "CHOCH_BEAR"
        ),

        "m5_confirmation_timestamp": (
            "2026-01-05T10:20:00+00:00"
        ),

        "evaluation_timestamp": (
            "2026-01-05T10:30:00+00:00"
        ),

        "candles_closed": True,

        "liquidity_events": [
            make_liquidity_event(direction)
        ],
    }


class TestSignalFusion(unittest.TestCase):

    def test_weights_total_100(self):

        self.assertEqual(
            sum(WEIGHTS.values()),
            100,
        )

    def test_valid_bullish_reversal(self):

        result = evaluate_signal(
            make_zone("DEMAND"),
            make_context(),
        )

        self.assertEqual(
            result["status"],
            "QUALIFIED_CANDIDATE",
        )

        self.assertEqual(
            result["direction"],
            "BULLISH",
        )

        self.assertTrue(
            result["hard_filters_passed"]
        )

        self.assertTrue(
            result["liquidity_confirmed"]
        )

        self.assertFalse(
            result["entry_ready"]
        )

    def test_valid_bearish_reversal(self):

        result = evaluate_signal(
            make_zone("SUPPLY"),
            make_context(direction="BEARISH"),
        )

        self.assertEqual(
            result["status"],
            "QUALIFIED_CANDIDATE",
        )

        self.assertEqual(
            result["direction"],
            "BEARISH",
        )

    def test_continuation_does_not_require_sweep(self):

        context = make_context(
            setup_type="CONTINUATION",
        )

        context["liquidity_events"] = []

        result = evaluate_signal(
            make_zone("DEMAND"),
            context,
        )

        self.assertEqual(
            result["status"],
            "QUALIFIED_CANDIDATE",
        )

        self.assertFalse(
            result["liquidity_confirmed"]
        )

    def test_invalidated_zone_is_rejected(self):

        result = evaluate_signal(
            make_zone(status="INVALIDATED"),
            make_context(),
        )

        self.assertEqual(
            result["status"],
            "REJECTED",
        )

        self.assertIn(
            "ZONE_NOT_ACTIVE",
            result["reasons"],
        )

    def test_expired_zone_is_rejected(self):

        result = evaluate_signal(
            make_zone(status="EXPIRED"),
            make_context(),
        )

        self.assertEqual(
            result["status"],
            "REJECTED",
        )

    def test_wrong_structure_direction_is_rejected(self):

        context = make_context()
        context["m5_structure_event"] = "CHOCH_BEAR"

        result = evaluate_signal(
            make_zone("DEMAND"),
            context,
        )

        self.assertEqual(
            result["status"],
            "REJECTED",
        )

        self.assertIn(
            "WRONG_M5_DIRECTION",
            result["reasons"],
        )

    def test_reversal_without_liquidity_is_rejected(self):

        context = make_context()
        context["liquidity_events"] = []

        result = evaluate_signal(
            make_zone("DEMAND"),
            context,
        )

        self.assertEqual(
            result["status"],
            "REJECTED",
        )

        self.assertIn(
            "MISSING_VALID_LIQUIDITY_SWEEP",
            result["reasons"],
        )

    def test_unclosed_candles_are_rejected(self):

        context = make_context()
        context["candles_closed"] = False

        with self.assertRaises(ValueError):

            evaluate_signal(
                make_zone(),
                context,
            )

    def test_invalid_zone_boundaries_are_rejected(self):

        zone = make_zone()

        zone["zone_low"] = 1.1030
        zone["zone_high"] = 1.1020

        with self.assertRaises(ValueError):

            evaluate_signal(
                zone,
                make_context(),
            )

    def test_invalid_score_threshold_is_rejected(self):

        with self.assertRaises(ValueError):

            evaluate_signal(
                make_zone(),
                make_context(),
                minimum_score=150,
            )

    def test_score_is_not_probability(self):

        result = evaluate_signal(
            make_zone(),
            make_context(),
        )

        self.assertFalse(
            result["score_is_probability"]
        )

    def test_score_stays_between_zero_and_100(self):

        result = evaluate_signal(
            make_zone(),
            make_context(),
        )

        self.assertGreaterEqual(
            result["fusion_score"],
            0,
        )

        self.assertLessEqual(
            result["fusion_score"],
            100,
        )

    def test_entry_is_never_ready_in_fusion_engine(self):

        result = evaluate_signal(
            make_zone(),
            make_context(),
        )

        self.assertFalse(
            result["entry_ready"]
        )

    def test_multiple_zones_are_sorted(self):

        zones = [
            make_zone(quality_score=70),
            make_zone(quality_score=100),
        ]

        results = evaluate_zones(
            zones,
            make_context(),
        )

        self.assertEqual(len(results), 2)

        self.assertGreaterEqual(
            results[0]["fusion_score"],
            results[1]["fusion_score"],
        )

    # ================================================
    # STRICT LIQUIDITY CONFIRMATION TESTS
    # ================================================

    def test_unconfirmed_liquidity_event_is_rejected(self):

        context = make_context()

        context["liquidity_events"][0][
            "confirmation_status"
        ] = "PENDING"

        result = evaluate_signal(
            make_zone(),
            context,
        )

        self.assertFalse(result["liquidity_confirmed"])

        self.assertIn(
            "LIQUIDITY_NOT_CONFIRMED",
            result["reasons"],
        )

    def test_missing_liquidity_confirmation_timestamp(self):

        context = make_context()

        del context["liquidity_events"][0][
            "confirmation_timestamp"
        ]

        result = evaluate_signal(
            make_zone(),
            context,
        )

        self.assertFalse(result["liquidity_confirmed"])

        self.assertIn(
            "INVALID_CONFIRMATION_TIMESTAMP",
            result["reasons"],
        )

    def test_mismatched_confirmation_timestamps(self):

        context = make_context()

        context["m5_confirmation_timestamp"] = (
            "2026-01-05T10:25:00+00:00"
        )

        result = evaluate_signal(
            make_zone(),
            context,
        )

        self.assertFalse(result["liquidity_confirmed"])

        self.assertIn(
            "M5_CONFIRMATION_TIMESTAMP_MISMATCH",
            result["reasons"],
        )

    def test_confirmation_before_m15_close_is_rejected(self):

        context = make_context()

        context["liquidity_events"][0][
            "confirmation_timestamp"
        ] = "2026-01-05T10:10:00+00:00"

        context["m5_confirmation_timestamp"] = (
            "2026-01-05T10:10:00+00:00"
        )

        result = evaluate_signal(
            make_zone(),
            context,
        )

        self.assertFalse(result["liquidity_confirmed"])

        self.assertIn(
            "CONFIRMATION_BEFORE_M15_CLOSE",
            result["reasons"],
        )

    def test_future_liquidity_confirmation_is_rejected(self):

        context = make_context()

        context["liquidity_events"][0][
            "confirmation_timestamp"
        ] = "2026-01-05T10:35:00+00:00"

        context["m5_confirmation_timestamp"] = (
            "2026-01-05T10:35:00+00:00"
        )

        result = evaluate_signal(
            make_zone(),
            context,
        )

        self.assertFalse(result["liquidity_confirmed"])

        self.assertIn(
            "FUTURE_M5_CONFIRMATION",
            result["reasons"],
        )

    def test_liquidity_structure_mismatch_is_rejected(self):

        context = make_context()

        context["liquidity_events"][0][
            "confirmation_event"
        ] = "CHOCH_BEAR"

        result = evaluate_signal(
            make_zone("DEMAND"),
            context,
        )

        self.assertFalse(result["liquidity_confirmed"])

        self.assertIn(
            "LIQUIDITY_STRUCTURE_MISMATCH",
            result["reasons"],
        )

    def test_missing_liquidity_structure_event_is_rejected(self):

        context = make_context()

        del context["liquidity_events"][0][
            "confirmation_event"
        ]

        result = evaluate_signal(
            make_zone(),
            context,
        )

        self.assertFalse(result["liquidity_confirmed"])

        self.assertIn(
            "MISSING_LIQUIDITY_STRUCTURE_EVENT",
            result["reasons"],
        )

    def test_valid_liquidity_confirmation_timestamp_is_returned(self):

        result = evaluate_signal(
            make_zone(),
            make_context(),
        )

        self.assertEqual(
            result["liquidity_confirmation_timestamp"],
            "2026-01-05T10:20:00+00:00",
        )

    # ================================================
    # CONTINUATION TIMESTAMP TESTS
    # ================================================

    def test_continuation_missing_confirmation_timestamp(self):

        context = make_context(
            setup_type="CONTINUATION",
        )

        context["m5_confirmation_timestamp"] = None

        with self.assertRaises(ValueError):

            evaluate_signal(
                make_zone(),
                context,
            )

    def test_continuation_future_confirmation_is_rejected(self):

        context = make_context(
            setup_type="CONTINUATION",
        )

        context["m5_confirmation_timestamp"] = (
            "2026-01-05T10:35:00+00:00"
        )

        context["evaluation_timestamp"] = (
            "2026-01-05T10:30:00+00:00"
        )

        with self.assertRaises(ValueError):

            evaluate_signal(
                make_zone(),
                context,
            )


if __name__ == "__main__":
    unittest.main()
