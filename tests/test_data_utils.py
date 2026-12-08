import unittest

from data_utils import (
    normalize_symbol,
    relative_price,
    chunk_ranges,
    validate_ohlc,
)


class TestDataUtils(unittest.TestCase):

    def test_normalize_symbol(self):
        self.assertEqual(
            normalize_symbol("EUR/USD"),
            "EURUSD"
        )

    def test_relative_price(self):
        self.assertEqual(
            relative_price(108350),
            1.0835
        )

    def test_validate_ohlc_valid(self):
        self.assertTrue(
            validate_ohlc(1.10, 1.15, 1.05, 1.12)
        )

    def test_validate_ohlc_invalid(self):
        self.assertFalse(
            validate_ohlc(1.10, 1.05, 1.00, 1.12)
        )

    def test_chunk_ranges(self):
        ranges = chunk_ranges(
            1000,
            3000,
            1
        )
        self.assertTrue(len(ranges) > 0)
        self.assertEqual(ranges[0][0], 1000)
        self.assertEqual(ranges[-1][1], 3000)


if __name__ == "__main__":
    unittest.main()
