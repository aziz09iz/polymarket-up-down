"""Unit test statistik validasi varian."""

import unittest

from btc_updown.validate import daily_roi, evaluate_variant, trade_stats


class TestTradeStats(unittest.TestCase):
    def test_needs_two_trades(self):
        self.assertIsNone(trade_stats([]))
        self.assertIsNone(trade_stats([1.0]))

    def test_roi_and_positive_t(self):
        stats = trade_stats([1.0, 2.0, 1.5, 2.5], stake=10.0)
        self.assertAlmostEqual(stats["roi"], 17.5)
        self.assertGreater(stats["t"], 2)
        self.assertLess(stats["ci_low"], stats["roi"])

    def test_noisy_series_has_low_t(self):
        stats = trade_stats([10.0, -10.0, 10.0, -10.0, 10.0, -10.0], stake=10.0)
        self.assertAlmostEqual(stats["roi"], 0.0)
        self.assertLess(abs(stats["t"]), 0.01)

    def test_half_split(self):
        trades = [
            ("m", "Up", 0.5, True, 10.0, 0.0, 100),
            ("m", "Up", 0.5, True, 10.0, 0.0, 200),
            ("m", "Up", 0.5, False, -10.0, 0.0, 300),
            ("m", "Up", 0.5, False, -10.0, 0.0, 400),
        ]
        stats = evaluate_variant(trades, 10.0, midpoint=250)
        self.assertAlmostEqual(stats["half_a"], 100.0)
        self.assertAlmostEqual(stats["half_b"], -100.0)


    def test_daily_roi_splits_by_day(self):
        day = 86400
        base = 5 * day
        trades = [
            ("m", "Up", 0.5, True, 5.0, 0.0, base + 10),
            ("m", "Up", 0.5, False, -5.0, 0.0, base + 20),
            ("m", "Up", 0.5, False, -5.0, 0.0, base + day + 10),
        ]
        out = daily_roi(trades, stake=10.0)
        self.assertEqual(len(out), 2)
        self.assertAlmostEqual(out["1970-01-06"], 0.0)
        self.assertAlmostEqual(out["1970-01-07"], -50.0)


if __name__ == "__main__":
    unittest.main()
