"""Unit test statistik book (tanpa network)."""

import unittest

from btc_updown.bookstats import fill_vwap, parse_levels


class TestBookStats(unittest.TestCase):
    def test_parse_levels(self):
        self.assertEqual(parse_levels('[[0.5, 10], [0.4, 2]]'), [(0.5, 10.0), (0.4, 2.0)])
        self.assertEqual(parse_levels("bukan json"), [])
        self.assertEqual(parse_levels(None), [])

    def test_fill_vwap_walks_levels(self):
        # 1 pUSD: 1 share @0.4 (0.4) + 1.2 share @0.5 (0.6) = 2.2 shares
        self.assertAlmostEqual(fill_vwap([(0.4, 1.0), (0.5, 10.0)], 0.55), 1 / 2.2)

    def test_fill_vwap_returns_none_when_depth_short(self):
        self.assertIsNone(fill_vwap([(0.5, 1.0)], 0.4))
        self.assertIsNone(fill_vwap([], 0.6))

    def test_fill_vwap_ignores_levels_above_cap(self):
        self.assertAlmostEqual(fill_vwap([(0.3, 10.0), (0.9, 10.0)], 0.35), 0.3)


if __name__ == "__main__":
    unittest.main()
