"""Unit test helper scan varian."""

import unittest

from btc_updown.scan import preset_variants


class TestScanPresets(unittest.TestCase):
    def test_all_includes_baseline(self):
        names = [v.name for v in preset_variants("all")]
        self.assertIn("Baseline always UP", names)
        self.assertGreater(len(names), 20)

    def test_single_preset(self):
        names = [v.name for v in preset_variants("indicator")]
        self.assertTrue(any(n.startswith("Stoch") for n in names))
        self.assertTrue(any(n.startswith("MACD") for n in names))


if __name__ == "__main__":
    unittest.main()
