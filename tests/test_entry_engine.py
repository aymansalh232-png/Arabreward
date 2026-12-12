import unittest
from datetime import datetime, timezone

from supply_demand.entry_engine import evaluate_entry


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


def valid_candidate():
    return {
        "status": "QUALIFIED_CANDIDATE",
        "entry_ready": False,
        "zone_id": "DEMAND_001",
        "symbol": "EURUSD",
        "direction": "BULLISH",
        "setup_type": "REVERSAL",
        "fusion_score": 88,
    }


def valid_zone():
    return {
        "zone_id": "DEMAND_001",
        "zone_type": "DEMAND",
        "status": "FRESH",
        "zone_low": 1.1000,
        "zone_high": 1.1010,
    }


def valid_m5():
    return [
        candle(
            "2026-01-05T10:00:00",
            1.1005, 1.1009, 1.1002, 1.1006
        ),
        candle(
            "2026-01-05T10:05:00",
            1.1008, 1.1013, 1.1000, 1.1012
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


def valid_m1():
    return [
        candle(
            "2026-01-05T10:20:00",
            1.10100, 1.10104, 1.10098, 1.10102
        ),
        candle(
            "2026-01-05T10:21:00",
            1.10102, 1.10107, 1.10100, 1.10105
        ),
    ]


def run_valid(**overrides):
    args = {
        "candidate": valid_candidate(),
        "zone": valid_zone(),
        "m5_candles": valid_m5(),
        "m1_candles": valid_m1(),
        "evaluation_timestamp": ts("2026-01-05T10:23:00"),
        "atr_m1": 0.0002,
    }

    args.update(overrides)

    return evaluate_entry(**args)


class TestEntryEngine(unittest.TestCase):

    def test_valid_bullish_entry_candidate(self):
        result = run_valid()

        self.assertEqual(result["status"], "ENTRY_CANDIDATE")
        self.assertFalse(result["entry_ready"])
        self.assertFalse(result["risk_approved"])
        self.assertFalse(result["execution_enabled"])
        self.assertEqual(result["side"], "BUY")

    def test_target_is_two_to_one(self):
        result = run_valid()

        risk = (
            result["entry_price"]
            - result["invalidation_price"]
        )

        reward = (
            result["target_price"]
            - result["entry_price"]
        )

        self.assertAlmostEqual(reward / risk, 2.0)

    def test_unqualified_candidate_rejected(self):
        candidate = valid_candidate()
        candidate["status"] = "WAIT"

        with self.assertRaises(ValueError):
            run_valid(candidate=candidate)

    def test_entry_ready_must_remain_false(self):
        candidate = valid_candidate()
        candidate["entry_ready"] = True

        with self.assertRaises(ValueError):
            run_valid(candidate=candidate)

    def test_wrong_zone_direction_rejected(self):
        zone = valid_zone()
        zone["zone_type"] = "SUPPLY"

        with self.assertRaises(ValueError):
            run_valid(zone=zone)

    def test_mismatched_zone_id_rejected(self):
        zone = valid_zone()
        zone["zone_id"] = "OTHER_ZONE"

        with self.assertRaises(ValueError):
            run_valid(zone=zone)

    def test_invalid_zone_status_rejected(self):
        zone = valid_zone()
        zone["status"] = "INVALIDATED"

        with self.assertRaises(ValueError):
            run_valid(zone=zone)

    def test_no_rejection_returns_wait(self):
        candles = valid_m5()

        candles[1] = candle(
            "2026-01-05T10:05:00",
            1.1008,
            1.1010,
            1.1002,
            1.1009,
        )

        result = run_valid(m5_candles=candles)

        self.assertEqual(result["status"], "WAIT")
        self.assertEqual(
            result["reason"],
            "NO_VALID_M5_ZONE_REJECTION",
        )

    def test_missing_post_rejection_structure_returns_wait(self):
        candles = valid_m5()
        candles[2].pop("structure_event", None)

        result = run_valid(m5_candles=candles)

        self.assertEqual(result["status"], "WAIT")
        self.assertEqual(
            result["reason"],
            "MISSING_POST_REJECTION_M5_STRUCTURE",
        )

    def test_wrong_direction_structure_does_not_confirm(self):
        candles = valid_m5()
        candles[2]["structure_event"] = "BOS_BEAR"

        result = run_valid(m5_candles=candles)

        self.assertEqual(result["status"], "WAIT")
        self.assertEqual(
            result["reason"],
            "MISSING_POST_REJECTION_M5_STRUCTURE",
        )

    def test_m1_without_break_returns_wait(self):
        candles = valid_m1()

        candles[1] = candle(
            "2026-01-05T10:21:00",
            1.10102,
            1.10104,
            1.10100,
            1.10103,
        )

        result = run_valid(m1_candles=candles)

        self.assertEqual(result["status"], "WAIT")
        self.assertEqual(
            result["reason"],
            "M1_BREAK_NOT_CONFIRMED",
        )

    def test_future_m5_candle_rejected(self):
        with self.assertRaises(ValueError):
            run_valid(
                evaluation_timestamp=ts("2026-01-05T10:19:00")
            )

    def test_future_m1_candle_rejected(self):
        with self.assertRaises(ValueError):
            run_valid(
                evaluation_timestamp=ts("2026-01-05T10:21:30")
            )

    def test_unclosed_candle_rejected(self):
        candles = valid_m1()
        candles[-1]["closed"] = False

        with self.assertRaises(ValueError):
            run_valid(m1_candles=candles)

    def test_naive_timestamp_rejected(self):
        candles = valid_m1()
        candles[-1]["timestamp_utc"] = datetime(
            2026, 1, 5, 10, 21
        )

        with self.assertRaises(ValueError):
            run_valid(m1_candles=candles)

    def test_out_of_order_candles_rejected(self):
        candles = valid_m1()
        candles.reverse()

        with self.assertRaises(ValueError):
            run_valid(m1_candles=candles)

    def test_invalid_atr_rejected(self):
        with self.assertRaises(ValueError):
            run_valid(atr_m1=0)

    def test_invalid_ohlc_rejected(self):
        candles = valid_m1()
        candles[-1]["high"] = 1.1005

        with self.assertRaises(ValueError):
            run_valid(m1_candles=candles)

    def test_entry_too_far_from_zone_rejected(self):
        candles = valid_m1()

        candles[-1] = candle(
            "2026-01-05T10:21:00",
            1.1020,
            1.1023,
            1.1019,
            1.1022,
        )

        result = run_valid(m1_candles=candles)

        self.assertEqual(result["status"], "REJECTED")
        self.assertEqual(
            result["reason"],
            "ENTRY_TOO_FAR_FROM_ZONE",
        )

    def test_invalid_reward_risk_configuration_rejected(self):
        with self.assertRaises(ValueError):
            run_valid(config={"reward_risk": 0})

    def test_m1_data_must_not_be_stale(self):
        candles = [
            candle(
                "2026-01-05T10:17:00",
                1.1010, 1.1011, 1.1009, 1.1010
            ),
            candle(
                "2026-01-05T10:18:00",
                1.1010, 1.1011, 1.1009, 1.1010
            ),
        ]

        with self.assertRaises(ValueError):
            run_valid(m1_candles=candles)


if __name__ == "__main__":
    unittest.main()
