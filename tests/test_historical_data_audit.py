import csv
import gzip
import tempfile
import unittest
from pathlib import Path

from historical_data_audit import (
    audit_candles,
    load_candles,
)


class HistoricalDataAuditTests(unittest.TestCase):

    def make_row(self, timestamp, high="1.10100"):
        return {
            "timestamp_utc": timestamp,
            "open": "1.10000",
            "high": high,
            "low": "1.09900",
            "close": "1.10050",
            "tick_volume": "10",
            "symbol": "EURUSD",
            "symbol_id": "1",
            "timeframe": "M1",
        }

    def write_file(self, path, rows):
        with gzip.open(
            path, "wt", encoding="utf-8", newline=""
        ) as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=list(rows[0].keys()),
            )
            writer.writeheader()
            writer.writerows(rows)

    def test_valid_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.csv.gz"

            self.write_file(path, [
                self.make_row("2026-01-01T00:00:00Z")
            ])

            rows = load_candles(path, "M1")

            self.assertEqual(len(rows), 1)
            self.assertEqual(
                rows[0]["closed_at"],
                "2026-01-01T00:01:00+00:00",
            )

    def test_duplicate_timestamp_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.csv.gz"

            self.write_file(path, [
                self.make_row("2026-01-01T00:00:00Z"),
                self.make_row("2026-01-01T00:00:00Z"),
            ])

            with self.assertRaises(ValueError):
                load_candles(path, "M1")

    def test_invalid_ohlc_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.csv.gz"

            self.write_file(path, [
                self.make_row(
                    "2026-01-01T00:00:00Z",
                    high="1.09800",
                )
            ])

            with self.assertRaises(ValueError):
                load_candles(path, "M1")

    def test_gap_is_reported_not_filled(self):
        rows = [
            {"timestamp": "2026-01-01T00:00:00+00:00"},
            {"timestamp": "2026-01-01T00:03:00+00:00"},
        ]

        result = audit_candles(rows, "M1")

        self.assertEqual(result["gap_segments"], 1)
        self.assertEqual(
            result["estimated_missing_intervals"], 2
        )
        self.assertEqual(len(rows), 2)

    def test_naive_timestamp_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.csv.gz"

            self.write_file(path, [
                self.make_row("2026-01-01T00:00:00")
            ])

            with self.assertRaises(ValueError):
                load_candles(path, "M1")


if __name__ == "__main__":
    unittest.main()
