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
