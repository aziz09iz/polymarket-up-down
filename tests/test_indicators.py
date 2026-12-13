"""Unit test indikator Bollinger."""

import unittest

from btc_updown.indicators import bollinger, ema, roc, rsi, sma


class TestIndicators(unittest.TestCase):
    def test_sma(self):
        self.assertEqual(sma([1, 2, 3, 4]), 2.5)

    def test_bollinger_constant_series(self):
        mid, upper, lower = bollinger([5.0] * 20, 20, 2.0)
        self.assertEqual(mid, 5.0)
        self.assertEqual(upper, 5.0)
        self.assertEqual(lower, 5.0)

    def test_bollinger_known_values(self):
        # 1..20: mean 10.5, stdev populasi = sqrt(33.25) ~= 5.766
        mid, upper, lower = bollinger(list(range(1, 21)), 20, 2.0)
        self.assertAlmostEqual(mid, 10.5)
        self.assertAlmostEqual(upper, 10.5 + 2 * 5.766281297335398)
        self.assertAlmostEqual(lower, 10.5 - 2 * 5.766281297335398)

    def test_bollinger_uses_last_window(self):
        values = [1000.0] * 10 + [1.0] * 20
        mid, _, _ = bollinger(values, 20, 2.0)
        self.assertEqual(mid, 1.0)

    def test_bollinger_not_enough_data(self):
        self.assertIsNone(bollinger([1.0, 2.0, 3.0], 20, 2.0))
        self.assertIsNone(bollinger([], 20, 2.0))


    def test_rsi_all_gains_is_100(self):
        self.assertEqual(rsi(list(range(1, 20)), 14), 100.0)

    def test_rsi_all_losses_is_0(self):
        self.assertEqual(rsi(list(range(20, 1, -1)), 14), 0.0)

    def test_rsi_balanced_is_50(self):
        values = [100.0 + (i % 2) for i in range(15)]  # 7 naik, 7 turun sama besar
        self.assertAlmostEqual(rsi(values, 14), 50.0, places=6)

    def test_rsi_known_value(self):
        # period 2, satu naik + satu turun -> avg_gain = avg_loss -> RSI 50
        self.assertAlmostEqual(rsi([10.0, 11.0, 10.0], 2), 50.0)

    def test_rsi_not_enough_data(self):
        self.assertIsNone(rsi([1.0, 2.0, 3.0], 14))
        self.assertIsNone(rsi([], 14))


    def test_ema(self):
        # seed SMA(3) = 2, lalu k=0.5: 4 -> 3.0, 5 -> 4.0
        self.assertAlmostEqual(ema([1, 2, 3, 4, 5], 3), 4.0)
        self.assertIsNone(ema([1, 2], 3))
        self.assertIsNone(ema([], 3))

    def test_roc(self):
        self.assertAlmostEqual(roc([100.0, 110.0], 1), 0.1)
        self.assertIsNone(roc([100.0], 1))
        self.assertIsNone(roc([0.0, 110.0], 1))


if __name__ == "__main__":
    unittest.main()
