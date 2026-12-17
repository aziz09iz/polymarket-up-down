"""Unit test aturan entry dan definisi strategi."""

import unittest

from btc_updown.models import DOWN, UP
from btc_updown.strategy import DEFAULT_STRATEGIES, evaluate, parse_strategies

FLAT = [100.0] * 19


def odds(mapping):
    return lambda side: mapping.get(side)


class TestStrategy(unittest.TestCase):
    def test_no_signal_inside_band(self):
        d = evaluate(FLAT + [100.0], odds({"Up": 0.5, "Down": 0.5}), 0.60, 20, 2.0)
        self.assertEqual(d.action, "none")
        self.assertIn("dalam band", d.reason)

    def test_upper_band_enters_up(self):
        d = evaluate(FLAT + [103.0], odds({"Up": 0.55, "Down": 0.45}), 0.60, 20, 2.0)
        self.assertEqual(d.action, "enter")
        self.assertEqual(d.side, UP)
        self.assertAlmostEqual(d.ask, 0.55)

    def test_lower_band_enters_down(self):
        d = evaluate(FLAT + [97.0], odds({"Up": 0.45, "Down": 0.55}), 0.60, 20, 2.0)
        self.assertEqual(d.action, "enter")
        self.assertEqual(d.side, DOWN)

    def test_reversal_mode_flips_side(self):
        d = evaluate(FLAT + [103.0], odds({"Up": 0.5, "Down": 0.5}), 0.60, 20, 2.0, mode="reversal")
        self.assertEqual(d.action, "enter")
        self.assertEqual(d.side, DOWN)

    def test_max_entry_price_blocks(self):
        d = evaluate(FLAT + [103.0], odds({"Up": 0.61}), 0.60, 20, 2.0)
        self.assertEqual(d.action, "skip")
        self.assertEqual(d.side, UP)
        self.assertIn("> batas", d.reason)

    def test_exactly_at_limit_is_allowed(self):
        d = evaluate(FLAT + [103.0], odds({"Up": 0.60}), 0.60, 20, 2.0)
        self.assertEqual(d.action, "enter")

    def test_missing_odds_is_skip(self):
        d = evaluate(FLAT + [103.0], odds({}), 0.60, 20, 2.0)
        self.assertEqual(d.action, "skip")
        self.assertIn("odds tidak tersedia", d.reason)

    def test_not_enough_candles(self):
        d = evaluate([100.0] * 5, odds({"Up": 0.5}), 0.60, 20, 2.0)
        self.assertEqual(d.action, "none")
        self.assertIn("butuh 20 candle", d.reason)


class TestStrategySpecs(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(parse_strategies(""), list(DEFAULT_STRATEGIES))
        names = [s.name for s in DEFAULT_STRATEGIES]
        self.assertEqual(len(names), 2)
        self.assertIn("60c", DEFAULT_STRATEGIES[0].name)
        self.assertEqual(DEFAULT_STRATEGIES[1].mode, "rsi-momentum")

    def test_parse_multiple(self):
        specs = parse_strategies("A:20:2.0:breakout:0.6, B:14:2.5:reversal:1.01")
        self.assertEqual(len(specs), 2)
        self.assertEqual(specs[0].name, "A")
        self.assertEqual(specs[0].period, 20)
        self.assertEqual(specs[1].mode, "reversal")
        self.assertAlmostEqual(specs[1].max_price, 1.01)

    def test_invalid_format(self):
        with self.assertRaises(ValueError):
            parse_strategies("rusak:1")
        with self.assertRaises(ValueError):
            parse_strategies("X:20:2:aneh:0.6")


class TestAlwaysModes(unittest.TestCase):
    RISING = [100.0] * 20 + [101.0]
    FALLING = [100.0] * 20 + [99.0]

    def test_follow_uses_last_candle_direction(self):
        up = evaluate(self.RISING, odds({"Up": 0.5, "Down": 0.5}), 0.60, 20, 2.0, mode="follow")
        self.assertEqual(up.action, "enter")
        self.assertEqual(up.side, UP)
        down = evaluate(self.FALLING, odds({"Up": 0.5, "Down": 0.5}), 0.60, 20, 2.0, mode="follow")
        self.assertEqual(down.side, DOWN)

    def test_fade_is_opposite(self):
        d = evaluate(self.RISING, odds({"Up": 0.5, "Down": 0.5}), 0.60, 20, 2.0, mode="fade")
        self.assertEqual(d.side, DOWN)

    def test_always_up_and_down(self):
        d = evaluate(self.RISING, odds({"Up": 0.5, "Down": 0.5}), 0.60, 20, 2.0, mode="always-up")
        self.assertEqual(d.side, UP)
        d = evaluate(self.RISING, odds({"Up": 0.5, "Down": 0.5}), 0.60, 20, 2.0, mode="always-down")
        self.assertEqual(d.side, DOWN)

    def test_always_mode_respects_odds_limit(self):
        d = evaluate(self.RISING, odds({"Up": 0.80}), 0.60, 20, 2.0, mode="always-up")
        self.assertEqual(d.action, "skip")
        self.assertIn("> batas", d.reason)

    def test_always_mode_works_without_full_band_history(self):
        # selalu-entry tidak butuh 20 candle untuk Bollinger
        d = evaluate([100.0, 101.0], odds({"Up": 0.5}), 1.01, 20, 2.0, mode="always-up")
        self.assertEqual(d.action, "enter")

    def test_parse_always_modes(self):
        specs = parse_strategies("F:20:2:follow:0.6,G:20:2:fade:1.01")
        self.assertEqual([s.mode for s in specs], ["follow", "fade"])


class TestRsiModes(unittest.TestCase):
    RISING = [100.0 + i for i in range(20)]   # RSI = 100
    FALLING = [100.0 - i for i in range(20)]  # RSI = 0

    def test_momentum_overbought_enters_up(self):
        d = evaluate(self.RISING, odds({"Up": 0.5, "Down": 0.5}), 0.60, 5, 2.0, "rsi-momentum", 30, 70)
        self.assertEqual(d.action, "enter")
        self.assertEqual(d.side, UP)

    def test_momentum_oversold_enters_down(self):
        d = evaluate(self.FALLING, odds({"Up": 0.5, "Down": 0.5}), 0.60, 5, 2.0, "rsi-momentum", 30, 70)
        self.assertEqual(d.side, DOWN)

    def test_reversal_flips_side(self):
        d = evaluate(self.RISING, odds({"Up": 0.5, "Down": 0.5}), 0.60, 5, 2.0, "rsi-reversal", 30, 70)
        self.assertEqual(d.side, DOWN)

    def test_rsi_respects_odds_limit(self):
        d = evaluate(self.RISING, odds({"Up": 0.90}), 0.60, 5, 2.0, "rsi-momentum", 30, 70)
        self.assertEqual(d.action, "skip")

    def test_rsi_neutral_no_signal(self):
        values = [100.0 + (i % 2) for i in range(20)]  # RSI ~ 50
        d = evaluate(values, odds({"Up": 0.5, "Down": 0.5}), 0.60, 5, 2.0, "rsi-momentum", 30, 70)
        self.assertEqual(d.action, "none")

    def test_custom_thresholds(self):
        # RSI 100 tetap di atas threshold apa pun
        d = evaluate(self.RISING, odds({"Up": 0.5}), 0.60, 5, 2.0, "rsi-momentum", 20, 80)
        self.assertEqual(d.side, UP)
        self.assertIn("RSI 100.0", d.reason)

    def test_rsi_decision_keeps_band_values(self):
        d = evaluate(self.RISING, odds({"Up": 0.5}), 0.60, 5, 2.0, "rsi-momentum", 30, 70)
        self.assertIsNotNone(d.mid)
        self.assertIsNotNone(d.upper)
        self.assertIsNotNone(d.lower)

    def test_parse_rsi_thresholds(self):
        spec = parse_strategies("R:5:2:rsi-momentum:0.6:25:75")[0]
        self.assertEqual((spec.low, spec.high), (25.0, 75.0))


BOTH_ODDS = odds({"Up": 0.5, "Down": 0.5})


class TestCombinedModes(unittest.TestCase):
    # Harga datar lalu melonjak: close di atas upper band dan RSI(5) = 100.
    RISING = [100.0] * 20 + [101.0, 103.0, 105.0, 107.0, 109.0]
    FALLING = [100.0] * 20 + [99.0, 97.0, 95.0, 93.0, 91.0]

    def test_confirm_enters_up_on_double_momentum(self):
        d = evaluate(self.RISING, BOTH_ODDS, 0.60, 20, 2.0, "bb-rsi-confirm", 30, 70, 5)
        self.assertEqual(d.action, "enter")
        self.assertEqual(d.side, UP)

    def test_fade_takes_opposite_side(self):
        d = evaluate(self.RISING, BOTH_ODDS, 0.60, 20, 2.0, "bb-rsi-fade", 30, 70, 5)
        self.assertEqual(d.side, DOWN)

    def test_band_reversal_buys_oversold(self):
        d = evaluate(self.FALLING, BOTH_ODDS, 0.60, 20, 2.0, "rsi-band-rev", 30, 70, 5)
        self.assertEqual(d.side, UP)

    def test_early_filter_skips_overextended(self):
        d = evaluate(self.RISING, BOTH_ODDS, 0.60, 20, 2.0, "bb-rsi-early", 30, 70, 5)
        self.assertEqual(d.action, "none")

    def test_parse_rsi_period(self):
        spec = parse_strategies("C:20:2:bb-rsi-confirm:0.6:30:70:5")[0]
        self.assertEqual(spec.rsi_period, 5)
        self.assertEqual((spec.low, spec.high), (30.0, 70.0))


class TestTrendModes(unittest.TestCase):
    RISING = [100.0 + i for i in range(60)]

    def test_ema_cross_rising_is_up(self):
        d = evaluate(self.RISING, BOTH_ODDS, 0.60, 20, 2.0, "ema-cross")
        self.assertEqual(d.action, "enter")
        self.assertEqual(d.side, UP)

    def test_roc_momentum(self):
        d = evaluate(self.RISING, BOTH_ODDS, 0.60, 10, 2.0, "roc-mom")
        self.assertEqual(d.side, UP)
        d = evaluate(list(reversed(self.RISING)), BOTH_ODDS, 0.60, 10, 2.0, "roc-mom")
        self.assertEqual(d.side, DOWN)


class TestNewIndicatorModes(unittest.TestCase):
    def test_stoch_reversal_oversold_enters_up(self):
        d = evaluate(
            [9.0] * 20, odds({"Up": 0.4, "Down": 0.6}), 0.60, 14, 2.0,
            "stoch-reversal", 20, 80, 14, [10.0] * 20, [9.0] * 20,
        )
        self.assertEqual((d.action, d.side), ("enter", UP))

    def test_stoch_momentum_oversold_enters_down(self):
        d = evaluate(
            [9.0] * 20, odds({"Up": 0.4, "Down": 0.6}), 0.60, 14, 2.0,
            "stoch-momentum", 20, 80, 14, [10.0] * 20, [9.0] * 20,
        )
        self.assertEqual((d.action, d.side), ("enter", DOWN))

    def test_macd_cross_rising_enters_up(self):
        d = evaluate(
            [float(i * i) for i in range(80)], odds({"Up": 0.4, "Down": 0.6}),
            0.60, 20, 2.0, "macd-cross",
        )
        self.assertEqual((d.action, d.side), ("enter", UP))

    def test_williams_reversal_at_low_enters_up(self):
        d = evaluate(
            [5.0] * 20, odds({"Up": 0.4, "Down": 0.6}), 0.60, 14, 2.0,
            "williams-rev", 20, 80, 14, [10.0] * 20, [5.0] * 20,
        )
        self.assertEqual((d.action, d.side), ("enter", UP))

    def test_cci_reversal_extreme_low_enters_up(self):
        d = evaluate(
            [100.0] * 20 + [50.0], odds({"Up": 0.4, "Down": 0.6}), 0.60, 20, 2.0,
            "cci-rev", 30, 70, 14, [100.0] * 20 + [50.0], [100.0] * 20 + [50.0],
        )
        self.assertEqual((d.action, d.side), ("enter", UP))


if __name__ == "__main__":
    unittest.main()
