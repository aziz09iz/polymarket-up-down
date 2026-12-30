"""Unit test aturan entry dan definisi strategi."""

import unittest

from btc_updown.models import DOWN, UP, Candle
from btc_updown.strategy import DEFAULT_STRATEGIES, EntryFilters, evaluate, parse_strategies

FLAT = [100.0] * 19


def odds(mapping):
    return lambda side: mapping.get(side)


def hammer_candles_1m():
    """15 candle 1m = 3 bucket 5m: datar, bearish, lalu hammer."""
    out = [Candle(60 * i, 100.0, 100.0, 100.0, 100.0) for i in range(5)]
    bearish = [
        (100.0, 101.0, 99.5, 99.8),
        (99.8, 100.0, 99.3, 99.6),
        (99.6, 99.9, 99.2, 99.4),
        (99.4, 99.7, 99.0, 99.2),
        (99.2, 99.5, 98.5, 99.0),
    ]
    for i, (o, h, lo, c) in enumerate(bearish):
        out.append(Candle(300 + 60 * i, o, h, lo, c))
    hammer = [
        (99.2, 99.5, 99.0, 99.3),
        (99.3, 99.6, 99.1, 99.5),
        (99.5, 99.7, 99.2, 99.4),
        (99.4, 99.6, 98.8, 99.3),
        (99.3, 99.7, 97.0, 99.7),
    ]
    for i, (o, h, lo, c) in enumerate(hammer):
        out.append(Candle(600 + 60 * i, o, h, lo, c))
    return out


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


class TestCandlePatternMode(unittest.TestCase):
    def setUp(self):
        self.candles = hammer_candles_1m()

    def evaluate_pattern(self, candles=None, **kwargs):
        candles = candles if candles is not None else self.candles
        params = dict(
            closes=[c.close for c in candles],
            ask_for=odds({"Up": 0.55, "Down": 0.47}),
            max_entry_price=0.60,
            mode="candle-pattern",
            highs=[c.high for c in candles],
            lows=[c.low for c in candles],
            volumes=[c.volume for c in candles],
            opens=[c.open for c in candles],
            timestamps=[c.ts for c in candles],
            pattern="hammer",
        )
        params.update(kwargs)
        return evaluate(**params)

    def test_hammer_enters_up(self):
        d = self.evaluate_pattern()
        self.assertEqual(d.action, "enter")
        self.assertEqual(d.side, UP)
        self.assertAlmostEqual(d.ask, 0.55)
        self.assertIn("pola hammer", d.reason)

    def test_reverse_flips_to_down(self):
        d = self.evaluate_pattern(reverse=True)
        self.assertEqual((d.action, d.side), ("enter", DOWN))
        self.assertIn("lawan", d.reason)

    def test_other_pattern_does_not_match(self):
        d = self.evaluate_pattern(pattern="shooting_star")
        self.assertEqual(d.action, "none")
        self.assertIn("tidak cocok", d.reason)

    def test_incomplete_5m_window_is_ignored(self):
        # Candle terakhir 780 -> belum di batas 5 menit
        d = self.evaluate_pattern(candles=self.candles[:-1])
        self.assertEqual(d.action, "none")
        self.assertIn("belum lengkap", d.reason)

    def test_unknown_pattern_and_missing_ohlc(self):
        self.assertIn("tidak dikenal", self.evaluate_pattern(pattern="aneh").reason)
        d = self.evaluate_pattern(opens=None)
        self.assertEqual(d.action, "none")
        self.assertIn("butuh data open", d.reason)
        d = self.evaluate_pattern(timestamps=None)
        self.assertEqual(d.action, "none")

    def test_max_price_blocks(self):
        d = self.evaluate_pattern(ask_for=odds({"Up": 0.61, "Down": 0.40}))
        self.assertEqual(d.action, "skip")
        self.assertIn("> batas", d.reason)


class TestEntryFilters(unittest.TestCase):
    def test_default_allows_everything(self):
        f = EntryFilters()
        self.assertEqual(f.check(ask=0.01, hour_utc=16, mode="breakout"), "")
        self.assertEqual(f.label(), "tanpa filter tambahan")

    def test_price_floor_and_skip_band(self):
        f = EntryFilters(min_price=0.35, skip_price_min=0.55, skip_price_max=0.65)
        self.assertIn("batas bawah", f.check(ask=0.34, hour_utc=10, mode="breakout"))
        self.assertEqual(f.check(ask=0.35, hour_utc=10, mode="breakout"), "")
        self.assertEqual(f.check(ask=0.54, hour_utc=10, mode="breakout"), "")
        self.assertIn("zona rugi", f.check(ask=0.55, hour_utc=10, mode="breakout"))
        self.assertIn("zona rugi", f.check(ask=0.64, hour_utc=10, mode="breakout"))
        self.assertEqual(f.check(ask=0.65, hour_utc=10, mode="breakout"), "")

    def test_price_ceiling_blocks_high_odds(self):
        f = EntryFilters(min_price=0.35, max_price=0.90)
        self.assertEqual(f.check(ask=0.90, hour_utc=10, mode="breakout"), "")
        self.assertEqual(f.check(ask=0.35, hour_utc=10, mode="breakout"), "")
        self.assertIn("batas maksimum", f.check(ask=0.901, hour_utc=10, mode="breakout"))
        self.assertIn("batas maksimum", f.check(ask=0.999, hour_utc=10, mode="breakout"))
        self.assertIn("odds 0.35-0.90", f.label())

    def test_label_variants_with_max_price(self):
        self.assertEqual(EntryFilters(max_price=0.90).label(), "odds <= 0.90")
        self.assertIn("odds 0.35-0.90", EntryFilters(min_price=0.35, max_price=0.90).label())

    def test_blocked_hours_utc(self):
        f = EntryFilters(blocked_hours_utc=(16, 17, 18, 19))
        self.assertIn("16:00 UTC", f.check(ask=0.50, hour_utc=16, mode="breakout"))
        self.assertIn("19:00 UTC", f.check(ask=0.50, hour_utc=19, mode="breakout"))
        self.assertEqual(f.check(ask=0.50, hour_utc=15, mode="breakout"), "")
        self.assertEqual(f.check(ask=0.50, hour_utc=20, mode="breakout"), "")

    def test_pattern_bb_pos_zone_only_for_patterns(self):
        f = EntryFilters(pattern_bb_pos_min=-0.25, pattern_bb_pos_max=0.0)
        kwargs = dict(
            ask=0.50, hour_utc=10, close=99.5, mid=100.0, upper=102.0, lower=98.0
        )
        self.assertIn("bb_pos", f.check(mode="candle-pattern", **kwargs))
        self.assertEqual(f.check(mode="breakout", **kwargs), "")
        # bb_pos = +0.25 -> lolos; bb_pos = -0.25 -> kena (batas bawah inklusif)
        self.assertEqual(
            f.check(mode="candle-pattern", ask=0.50, hour_utc=10,
                    close=100.5, mid=100.0, upper=102.0, lower=98.0),
            "",
        )
        self.assertIn(
            "bb_pos",
            f.check(mode="candle-pattern", ask=0.50, hour_utc=10,
                    close=99.5, mid=100.0, upper=102.0, lower=98.0),
        )


if __name__ == "__main__":
    unittest.main()
