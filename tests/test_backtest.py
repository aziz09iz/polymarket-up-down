"""Unit test komponen backtest (tanpa network)."""

import os
import tempfile
import unittest

from btc_updown.backtest import (
    MarketData,
    Variant,
    _load_cache,
    _save_cache,
    iter_candidates,
    simulate,
)
from btc_updown.models import Candle


def ramp(n=39, last=110.0, volume=1.0):
    """Harga datar lalu lonjakan terakhir - menembus upper Bollinger."""
    out = [Candle(i * 60, 100.0, 100.0, 100.0, 100.0, volume) for i in range(n - 1)]
    out.append(Candle((n - 1) * 60, 100.0, last, 100.0, last, volume))
    return out


class TestVolumeFilter(unittest.TestCase):
    def test_blocks_when_volume_is_average(self):
        variant = Variant("v", 20, 2.0, "bb-vol", 1.01, vol_mult=2.0)
        self.assertEqual(list(iter_candidates(ramp(), variant)), [])

    def test_allows_high_volume_candle(self):
        candles = ramp()
        last = candles[-1]
        candles[-1] = Candle(last.ts, last.open, last.high, last.low, last.close, 100.0)
        variant = Variant("v", 20, 2.0, "bb-vol", 1.01, vol_mult=2.0)
        self.assertTrue(list(iter_candidates(candles, variant)))


class TestWidthRegime(unittest.TestCase):
    def test_narrow_filter_blocks_wide_bands(self):
        # spike -> lebar BB ~8.7% dari harga
        variant = Variant("n", 20, 2.0, "bb-width", 1.01, width_min=0, width_max=5)
        self.assertEqual(list(iter_candidates(ramp(), variant)), [])

    def test_wide_filter_allows(self):
        variant = Variant("w", 20, 2.0, "bb-width", 1.01, width_min=5, width_max=999)
        self.assertTrue(list(iter_candidates(ramp(), variant)))


class TestEdgeSignal(unittest.TestCase):
    def _candles(self):
        closes = [100.0, 100.4, 101.9, 102.1, 104.0]
        return [Candle(i * 60, c, c, c, c) for i, c in enumerate(closes)]

    def _data(self, up_odds):
        hist = {
            "Up": [(0, up_odds), (60, up_odds), (120, up_odds)],
            "Down": [(0, 1 - up_odds), (60, 1 - up_odds), (120, 1 - up_odds)],
        }
        return {"btc-updown-5m-0": MarketData("btc-updown-5m-0", 0, 300, "Up", hist)}

    def test_enters_when_probability_beats_price(self):
        variant = Variant("e", 20, 2.0, "edge-z", 1.01, vol_period=3, edge_min=0.05)
        res = simulate(self._candles(), self._data(0.30), variant, 10.0)
        self.assertEqual(len(res.trades), 1)
        self.assertEqual(res.trades[0].side, "Up")
        self.assertTrue(res.trades[0].won)

    def test_skips_when_price_already_high(self):
        variant = Variant("e", 20, 2.0, "edge-z", 1.01, vol_period=3, edge_min=0.05)
        res = simulate(self._candles(), self._data(0.995), variant, 10.0)
        self.assertEqual(res.trades, [])
        self.assertGreater(res.skips, 0)


class TestCosts(unittest.TestCase):
    def _run(self, **kwargs):
        candles = [Candle(i * 60, 100, 100, 100, 100) for i in range(3)]
        data = {
            "btc-updown-5m-0": MarketData(
                "btc-updown-5m-0", 0, 300, "Up",
                {"Up": [(0, 0.5)], "Down": [(0, 0.5)]},
            )
        }
        variant = Variant("t", 20, 2.0, "always-up", 1.01)
        return simulate(candles, data, variant, 10.0, **kwargs)

    def test_default_is_cost_aware(self):
        trade = self._run().trades[0]
        self.assertAlmostEqual(trade.odds, 0.505)  # mid + setengah spread
        expected = 10 / 0.505 - 10 - 10 * 0.05 * (1 - 0.505)
        self.assertAlmostEqual(trade.pnl, expected)

    def test_costs_can_be_disabled(self):
        trade = self._run(fee_rate=0.0, spread=0.0).trades[0]
        self.assertAlmostEqual(trade.odds, 0.5)
        self.assertAlmostEqual(trade.pnl, 10.0)


class TestCache(unittest.TestCase):
    def test_roundtrip(self):
        data = {"m1": MarketData("m1", 0, 300, "Up", {"Up": [(0, 0.5), (60, 0.6)]})}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "cache.json")
            _save_cache(path, data)
            loaded = _load_cache(path)
        self.assertIn("m1", loaded)
        self.assertEqual(loaded["m1"].resolved, "Up")
        self.assertEqual(loaded["m1"].history["Up"], [(0, 0.5), (60, 0.6)])

    def test_bad_cache_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "cache.json")
            open(path, "w").write("bukan json")
            self.assertEqual(_load_cache(path), {})
            self.assertEqual(_load_cache(os.path.join(tmp, "missing.json")), {})


if __name__ == "__main__":
    unittest.main()
