"""Unit test statistik pola market."""

import unittest

from btc_updown.patterns import binomial_z, hour_stats, streak_stats


class TestBinomialZ(unittest.TestCase):
    def test_zero_at_base_rate(self):
        self.assertAlmostEqual(binomial_z(50, 100, 0.5), 0.0)

    def test_large_deviation(self):
        self.assertGreater(binomial_z(70, 100, 0.5), 3)

    def test_guards(self):
        self.assertEqual(binomial_z(0, 0, 0.5), 0.0)
        self.assertEqual(binomial_z(5, 10, 0.0), 0.0)


class TestStreakStats(unittest.TestCase):
    def test_counts_only_consecutive_windows(self):
        # 5 window berurutan: Up, Down, Down, Down, Up
        markets = [
            {"slug": str(i), "start": i * 300, "resolved": r, "up": []}
            for i, r in enumerate(["Up", "Down", "Down", "Down", "Up"])
        ]
        rows, base = streak_stats(markets, max_k=3, min_n=1)
        self.assertAlmostEqual(base, 2 / 5)
        # k=3, sebelumnya Down -> berikutnya Up (1 kasus)
        hit = [r for r in rows if r[0] == 3 and r[1] == "Down" and r[2] == "Up"]
        self.assertEqual(len(hit), 1)
        self.assertEqual(hit[0][3], 1)

    def test_gap_breaks_streak(self):
        markets = [
            {"slug": str(i), "start": s, "resolved": r, "up": []}
            for i, (s, r) in enumerate([(0, "Down"), (900, "Up")])
        ]
        rows, _base = streak_stats(markets, max_k=1, min_n=1)
        self.assertEqual(rows, [])


class TestHourStats(unittest.TestCase):
    def test_min_n_filter(self):
        markets = [
            {"slug": str(i), "start": i, "resolved": "Up", "up": []} for i in range(5)
        ]
        self.assertEqual(hour_stats(markets, min_n=10), [])


if __name__ == "__main__":
    unittest.main()
