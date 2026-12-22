"""Unit test pola candlestick engulfing dan statistik win rate."""

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from btc_updown.candle_patterns import (
    PATTERNS,
    all_pattern_stats,
    base_rate,
    bearish_engulfing,
    body,
    bullish_engulfing,
    candle_direction,
    candle_range,
    candles_5m_from_1m,
    engulfing_signal,
    engulfing_stats,
    fetch_klines,
    format_pattern_stats,
    format_stats,
    is_doji,
    is_engulfing,
    load_csv,
    lower_wick,
    main,
    pattern_stats,
    refresh_csv,
    save_csv,
    stats_by_year,
    twap_proxy_outcome,
    upper_wick,
    wilson_interval,
    with_twap_proxy,
)
from btc_updown.models import DOWN, UP, Candle


def candle(ts, o, h, lo, c, v=1.0):
    return Candle(ts, o, h, lo, c, v)


class TestEngulfingPattern(unittest.TestCase):
    def test_bullish_engulfing_inclusive(self):
        prev = candle(0, 100, 101, 98, 99)   # bearish
        cur = candle(300, 99, 103, 98.5, 102)  # bullish, menutup body prev
        self.assertTrue(bullish_engulfing(prev, cur))
        self.assertFalse(bullish_engulfing(prev, cur, strict=True))  # open2 == close1

    def test_bullish_engulfing_strict_needs_gap(self):
        prev = candle(0, 100, 101, 98, 99)
        cur = candle(300, 98.5, 103, 98, 102)
        self.assertTrue(bullish_engulfing(prev, cur, strict=True))

    def test_bearish_engulfing(self):
        prev = candle(0, 99, 101, 98, 100)    # bullish
        cur = candle(300, 100, 101, 97, 97.5)  # bearish, menutup body prev
        self.assertTrue(bearish_engulfing(prev, cur))

    def test_wrong_color_or_small_body(self):
        prev = candle(0, 99, 101, 98, 100)   # bullish
        cur = candle(300, 99, 102, 98, 101)  # bullish juga -> bukan engulfing
        self.assertFalse(bullish_engulfing(prev, cur))
        self.assertFalse(bearish_engulfing(prev, cur))
        prev2 = candle(0, 100, 101, 98, 99)
        cur2 = candle(300, 98.5, 99.5, 98, 99.2)  # bullish tapi tidak menembus open prev
        self.assertFalse(bullish_engulfing(prev2, cur2))

    def test_full_range_filter(self):
        prev = candle(0, 100, 105, 98, 99)
        cur = candle(300, 99, 103, 97.5, 102)  # high2 < high1
        self.assertTrue(bullish_engulfing(prev, cur))
        self.assertFalse(bullish_engulfing(prev, cur, full_range=True))

    def test_signal_and_body_ratio(self):
        prev = candle(0, 100, 101, 98, 99)
        cur = candle(300, 99, 103, 98.5, 102)
        self.assertEqual(engulfing_signal(prev, cur), UP)
        self.assertTrue(is_engulfing(prev, cur, "bullish", body_ratio=1.0))
        self.assertFalse(is_engulfing(prev, cur, "bullish", body_ratio=5.0))
        with self.assertRaises(ValueError):
            is_engulfing(prev, cur, "sideways")

    def test_candle_direction(self):
        self.assertEqual(candle_direction(candle(0, 10, 11, 9, 11)), UP)
        self.assertEqual(candle_direction(candle(0, 10, 11, 9, 9)), DOWN)
        self.assertIsNone(candle_direction(candle(0, 10, 11, 9, 10)))


class TestStats(unittest.TestCase):
    def test_wilson_interval(self):
        low, high = wilson_interval(50, 100)
        self.assertLess(low, 50)
        self.assertGreater(high, 50)
        self.assertAlmostEqual(low, 40.37, places=1)
        self.assertAlmostEqual(high, 59.63, places=1)
        self.assertEqual(wilson_interval(0, 0), (0.0, 0.0))

    def test_bullish_win_rate_and_base_rate(self):
        # 2 candle pembentuk pola, lalu candle entry Up, dan beberapa candle biasa.
        candles = [
            candle(0, 100, 101, 98, 99),      # c1 bearish
            candle(300, 99, 103, 98.5, 102),  # c2 bullish engulfing
            candle(600, 102, 104, 101, 103),  # entry Up -> win
            candle(900, 103, 104, 101, 102),  # bearish (non-pola)
            candle(1200, 102, 103, 100, 101),  # bearish
        ]
        stats = engulfing_stats(candles, "bullish")
        assert stats is not None
        self.assertEqual(stats["n"], 1)
        self.assertEqual(stats["wins"], 1)
        self.assertEqual(stats["win_rate"], 100.0)
        self.assertAlmostEqual(base_rate(candles, UP), 40.0)
        self.assertEqual(stats["expected"], UP)
        self.assertIn("WR=", format_stats("x", stats))

    def test_bearish_tie_and_loss(self):
        candles = [
            candle(0, 99, 101, 98, 100),
            candle(300, 100, 101, 97, 97.5),
            candle(600, 97.5, 98, 96, 97),    # entry Down -> win
            candle(900, 99, 101, 98, 100),
            candle(1200, 100, 101, 97, 97.5),
            candle(1500, 97.5, 99, 97, 98.5),  # entry Up -> loss
            candle(1800, 99, 101, 98, 100),
            candle(2100, 100, 101, 97, 97.5),
            candle(2400, 97.5, 98.5, 97, 97.5),  # tie -> tidak dihitung menang/kalah
        ]
        stats = engulfing_stats(candles, "bearish")
        assert stats is not None
        self.assertEqual(stats["n"], 2)
        self.assertEqual(stats["wins"], 1)
        self.assertEqual(stats["losses"], 1)
        self.assertEqual(stats["ties"], 1)
        self.assertEqual(stats["win_rate"], 50.0)

    def test_gap_is_skipped(self):
        # Entry candle hilang (lubang 5m) -> pola tidak dihitung.
        candles = [
            candle(0, 100, 101, 98, 99),
            candle(300, 99, 103, 98.5, 102),
            candle(900, 102, 104, 101, 103),  # ts 600 hilang
        ]
        self.assertIsNone(engulfing_stats(candles, "bullish"))

    def test_no_match_returns_none(self):
        candles = [
            candle(0, 10, 11, 9, 10),
            candle(300, 10, 11, 9, 10),
            candle(600, 10, 11, 9, 10),
        ]
        self.assertIsNone(engulfing_stats(candles, "bullish"))

    def test_by_year_split(self):
        year = 365 * 86400
        candles = [
            candle(0, 100, 101, 98, 99),
            candle(300, 99, 103, 98.5, 102),
            candle(600, 102, 104, 101, 103),
            candle(year, 100, 101, 98, 99),
            candle(year + 300, 99, 103, 98.5, 102),
            candle(year + 600, 102, 104, 101, 101.5),  # entry Down -> loss
        ]
        out = stats_by_year(candles, "bullish")
        self.assertEqual(len(out), 2)
        self.assertEqual(sorted(out)[0], 1970)
        self.assertEqual(out[sorted(out)[0]]["wins"], 1)
        self.assertEqual(out[sorted(out)[1]]["wins"], 0)


class TestAggregation(unittest.TestCase):
    def _series(self, n, start=0, price=100.0):
        timestamps = [start + 60 * i for i in range(n)]
        opens = [price] * n
        highs = [price + 1] * n
        lows = [price - 1] * n
        closes = [price + 0.5] * n
        volumes = [1.0] * n
        return timestamps, opens, highs, lows, closes, volumes

    def test_three_complete_5m_buckets(self):
        ts, o, h, lo, c, v = self._series(15)
        c[-1] = 101.5
        lo[-1] = 96.0
        out = candles_5m_from_1m(ts, o, h, lo, c, v, count=3)
        assert out is not None
        self.assertEqual([x.ts for x in out], [0, 300, 600])
        self.assertEqual(out[0].open, 100.0)
        self.assertEqual(out[0].close, 100.5)
        self.assertEqual(out[2].close, 101.5)
        self.assertEqual(out[2].low, 96.0)
        self.assertEqual(out[2].volume, 5.0)

    def test_incomplete_or_misaligned_returns_none(self):
        ts, o, h, lo, c, v = self._series(15)
        # 14 candle terakhir berakhir di 840 (bukan batas 5m)
        self.assertIsNone(candles_5m_from_1m(ts[:-1], o[:-1], h[:-1], lo[:-1], c[:-1], v[:-1]))
        # lubang satu candle di bucket terakhir
        ts_gap = ts[:-1] + [900]
        o_gap = o[:-1] + [100.0]
        h_gap = h[:-1] + [101.0]
        lo_gap = lo[:-1] + [99.0]
        c_gap = c[:-1] + [100.5]
        v_gap = v[:-1] + [1.0]
        self.assertIsNone(candles_5m_from_1m(ts_gap, o_gap, h_gap, lo_gap, c_gap, v_gap))
        # panjang array tidak cocok
        self.assertIsNone(candles_5m_from_1m(ts, o, h, lo, c, v[:-1]))


class TestPatternLibrary(unittest.TestCase):
    def test_registry_complete_and_valid(self):
        self.assertEqual(len(PATTERNS), 30)
        for name, pattern in PATTERNS.items():
            self.assertEqual(pattern.name, name)
            self.assertIn(pattern.side, (UP, DOWN))
            self.assertIn(pattern.lookback, (1, 2, 3))
        for name in (
            "bullish_engulfing",
            "bearish_engulfing",
            "hammer",
            "shooting_star",
            "morning_star",
            "three_black_crows",
            "three_outside_down",
        ):
            self.assertIn(name, PATTERNS)

    def test_geometry_helpers(self):
        c = candle(0, 100, 103, 97, 101)
        self.assertEqual(body(c), 1.0)
        self.assertEqual(candle_range(c), 6.0)
        self.assertEqual(upper_wick(c), 2.0)
        self.assertEqual(lower_wick(c), 3.0)
        self.assertTrue(is_doji(candle(0, 100, 101, 99, 100.1)))
        self.assertFalse(is_doji(candle(0, 100, 101, 99, 100.5)))

    def test_all_pattern_definitions_match(self):
        cases = {
            "hammer": [candle(0, 100, 101, 99, 99), candle(300, 99.2, 99.7, 97.0, 99.7)],
            "hanging_man": [candle(0, 99, 101, 98, 100), candle(300, 100.2, 100.7, 98.0, 100.7)],
            "inverted_hammer": [
                candle(0, 100, 101, 99, 99),
                candle(300, 99.0, 101.5, 98.9, 99.4),
            ],
            "shooting_star": [candle(0, 99, 101, 98, 100), candle(300, 100.0, 102.5, 99.9, 100.4)],
            "dragonfly_doji": [candle(0, 100, 100.02, 98, 100.01)],
            "gravestone_doji": [candle(0, 100, 102, 99.98, 100.01)],
            "bullish_marubozu": [candle(0, 100, 101, 100, 101)],
            "bearish_marubozu": [candle(0, 101, 101, 100, 100)],
            "bullish_engulfing": [
                candle(0, 102, 102.5, 98, 99),
                candle(300, 98.5, 102.5, 98.2, 102),
            ],
            "bearish_engulfing": [
                candle(0, 98, 102, 97.5, 101),
                candle(300, 101.5, 101.8, 97.5, 98),
            ],
            "bullish_harami": [candle(0, 102, 102.5, 98, 99), candle(300, 100, 100.8, 99.5, 100.5)],
            "bearish_harami": [candle(0, 99, 102, 98.5, 101), candle(300, 100.2, 100.5, 99.5, 100)],
            "piercing_line": [candle(0, 102, 102.5, 98, 99), candle(300, 98.5, 101.5, 98.2, 101)],
            "dark_cloud_cover": [candle(0, 99, 102, 98.5, 101), candle(300, 101.2, 101.5, 99.0, 99.8)],
            "tweezer_bottom": [
                candle(0, 102, 102.5, 98, 99),
                candle(300, 99, 101, 98.00001, 100.5),
            ],
            "tweezer_top": [
                candle(0, 99, 102, 98.5, 101),
                candle(300, 101.5, 102.00001, 99.5, 99.8),
            ],
            "bullish_kicker": [candle(0, 100, 100.5, 98.5, 99), candle(300, 100.2, 102, 100, 101.5)],
            "bearish_kicker": [candle(0, 100, 101.5, 99.5, 101), candle(300, 99.5, 99.8, 98, 98.5)],
            "morning_star": [
                candle(0, 102, 102.5, 99, 99.5),
                candle(300, 99.0, 99.2, 98.8, 98.9),
                candle(600, 99.2, 101.5, 99.0, 101.0),
            ],
            "evening_star": [
                candle(0, 99, 102, 98.5, 101.5),
                candle(300, 101.7, 101.9, 101.6, 101.7),
                candle(600, 101.4, 101.5, 99, 99.5),
            ],
            "morning_doji_star": [
                candle(0, 102, 102.5, 99, 99.5),
                candle(300, 98.9, 99.1, 98.7, 98.9),
                candle(600, 99.2, 101.5, 99, 101.0),
            ],
            "evening_doji_star": [
                candle(0, 99, 102, 98.5, 101.5),
                candle(300, 101.7, 102.0, 101.6, 101.7),
                candle(600, 101.2, 101.4, 99, 99.5),
            ],
            "three_white_soldiers": [
                candle(0, 100, 101, 99.8, 100.9),
                candle(300, 100.5, 101.7, 100.4, 101.5),
                candle(600, 101.2, 102.4, 101.1, 102.2),
            ],
            "three_black_crows": [
                candle(0, 102.2, 102.4, 101.1, 101.3),
                candle(300, 101.7, 101.9, 100.5, 100.7),
                candle(600, 101.1, 101.3, 99.9, 100.1),
            ],
            "three_inside_up": [
                candle(0, 102, 102.5, 98, 99),
                candle(300, 100, 100.8, 99.5, 100.5),
                candle(600, 100.5, 101, 100.2, 100.9),
            ],
            "three_inside_down": [
                candle(0, 99, 102, 98.5, 101),
                candle(300, 100.2, 100.5, 99.5, 100),
                candle(600, 100.2, 100.4, 99.0, 99.6),
            ],
            "three_outside_up": [
                candle(0, 102, 102.5, 98, 99),
                candle(300, 98.5, 102.5, 98.2, 102),
                candle(600, 102, 103, 101.8, 102.8),
            ],
            "three_outside_down": [
                candle(0, 98, 102, 97.5, 101),
                candle(300, 101.5, 101.8, 97.5, 98),
                candle(600, 98, 98.2, 96.8, 97.2),
            ],
            "bullish_abandoned_baby": [
                candle(0, 102, 102.5, 99, 99.5),
                candle(300, 98.5, 98.6, 98.3, 98.5),
                candle(600, 99.0, 101.5, 98.9, 101.0),
            ],
            "bearish_abandoned_baby": [
                candle(0, 99, 102, 98.5, 101.5),
                candle(300, 102.5, 102.7, 102.3, 102.5),
                candle(600, 101.5, 101.6, 99, 99.5),
            ],
        }
        self.assertEqual(set(cases), set(PATTERNS))
        for name, window in cases.items():
            with self.subTest(pattern=name):
                self.assertEqual(len(window), PATTERNS[name].lookback)
                self.assertTrue(PATTERNS[name].check(tuple(window)))

    def test_pattern_negative_cases(self):
        # Hammer butuh candle sebelumnya bearish.
        self.assertFalse(
            PATTERNS["hammer"].check(
                (candle(0, 99, 101, 98, 100), candle(300, 100.2, 100.7, 98.0, 100.7))
            )
        )
        # Morning star butuh candle ketiga menutup di atas midpoint candle pertama.
        self.assertFalse(
            PATTERNS["morning_star"].check(
                (
                    candle(0, 102, 102.5, 99, 99.5),
                    candle(300, 99.0, 99.2, 98.8, 98.9),
                    candle(600, 99.2, 100.2, 99.0, 100.1),
                )
            )
        )
        # Three white soldiers gagal kalau upper wick lebih besar dari body.
        self.assertFalse(
            PATTERNS["three_white_soldiers"].check(
                (
                    candle(0, 100, 102.0, 99.8, 100.9),
                    candle(300, 100.5, 101.7, 100.4, 101.5),
                    candle(600, 101.2, 102.4, 101.1, 102.2),
                )
            )
        )

    def test_pattern_stats_and_format(self):
        candles = [
            candle(0, 100, 101, 99, 99),
            candle(300, 99.2, 99.7, 97.0, 99.7),
            candle(600, 99.7, 100.5, 99.5, 100.4),  # entry Up -> win
            candle(900, 100, 100.5, 99.5, 99.8),
            candle(1200, 101, 102, 100, 100.2),
            candle(1500, 100.2, 100.7, 98, 100.7),
            candle(1800, 100.7, 101, 99.5, 99.6),
        ]
        stats = pattern_stats(candles, PATTERNS["hammer"])
        assert stats is not None
        self.assertEqual(stats["name"], "hammer")
        self.assertEqual(stats["side"], UP)
        # hammer di ts 300 (entry 600: win) dan ts 1500 (entry 1800: loss)
        self.assertEqual(stats["n"], 2)
        self.assertEqual(stats["wins"], 1)
        self.assertEqual(stats["win_rate"], 50.0)
        self.assertIn("hammer", format_pattern_stats(stats))
        names = [s["name"] for s in all_pattern_stats(candles)]
        self.assertIn("hammer", names)


class TestTwapProxy(unittest.TestCase):
    def test_proxy_compares_trailing_and_last_minute(self):
        candles_1m = {
            540: candle(540, 100, 100, 100, 100),  # menit sebelum entry (end=600)
            840: candle(840, 101, 101, 101, 101),  # menit terakhir entry (600..900)
        }
        self.assertEqual(twap_proxy_outcome(candles_1m, 600), UP)
        candles_1m[840] = candle(840, 99, 99, 99, 99)
        self.assertEqual(twap_proxy_outcome(candles_1m, 600), DOWN)

    def test_proxy_tie_resolves_up_like_polymarket(self):
        candles_1m = {
            540: candle(540, 100, 100, 100, 100),
            840: candle(840, 100, 100, 100, 100),
        }
        self.assertEqual(twap_proxy_outcome(candles_1m, 600), UP)

    def test_proxy_missing_data(self):
        self.assertIsNone(twap_proxy_outcome({}, 600))

    def test_engulfing_stats_with_proxy_outcome(self):
        # Pola bullish di candle 5m ts 0..600, entry candle ts 600.
        candles = [
            candle(0, 100, 101, 98, 99),
            candle(300, 99, 103, 98.5, 102),
            candle(600, 102, 102.5, 101, 101.5),  # open/close: Down (loss)
        ]
        # TWAP proxy: menit sebelum start (ts 540) = 102, menit terakhir (ts 840) = 104 -> Up (win)
        one_min = {
            540: candle(540, 102, 102, 102, 102),
            840: candle(840, 104, 104, 104, 104),
        }
        plain = engulfing_stats(candles, "bullish")
        proxy = engulfing_stats(candles, "bullish", outcome_fn=with_twap_proxy(list(one_min.values())))
        assert plain is not None and proxy is not None
        self.assertEqual(plain["wins"], 0)
        self.assertEqual(plain["losses"], 1)
        self.assertEqual(proxy["wins"], 1)
        self.assertEqual(proxy["losses"], 0)


class TestIO(unittest.TestCase):
    def test_csv_roundtrip(self):
        candles = [
            candle(0, 100, 101, 98, 99, 5.5),
            candle(300, 99, 103, 98.5, 102, 7.25),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "klines.csv"
            save_csv(path, candles)
            loaded = load_csv(path)
        self.assertEqual(loaded, candles)

    def test_fetch_klines_paginates(self):
        raw = [
            [0, "100", "101", "98", "99", "1"],
            [300000, "99", "103", "98.5", "102", "2"],
        ]
        with mock.patch("btc_updown.candle_patterns.get_json", return_value=raw) as m:
            out = fetch_klines("5m", 0, 600)
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0].close, 99.0)
        self.assertEqual(m.call_count, 1)

    def test_refresh_csv_merges_cache(self):
        cached = [
            candle(0, 100, 101, 98, 99),
            candle(300, 99, 103, 98.5, 102),
        ]
        fetched = [
            candle(600, 102, 104, 101, 103),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "klines.csv"
            save_csv(path, cached)
            with mock.patch("btc_updown.candle_patterns.fetch_klines", return_value=fetched):
                out = refresh_csv(path, days=1)
            self.assertEqual([c.ts for c in out], [0, 300, 600])
            self.assertEqual(len(load_csv(path)), 3)

    def test_cli_runs_on_csv(self):
        candles = [
            candle(0, 100, 101, 98, 99),
            candle(300, 99, 103, 98.5, 102),
            candle(600, 102, 104, 101, 103),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "klines.csv"
            save_csv(path, candles)
            m1_path = Path(tmp) / "klines_1m.csv"
            save_csv(
                m1_path,
                [
                    candle(540, 102, 102, 102, 102),
                    candle(840, 103, 103, 103, 103),
                ],
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main(["--csv", str(path), "--twap-csv", str(m1_path), "--variants", "--by-year"])
        self.assertEqual(rc, 0)
        text = buf.getvalue()
        self.assertIn("bullish engulfing -> entry Up", text)
        self.assertIn("[TWAP proxy]", text)
        self.assertIn("Per tahun", text)

    def test_cli_library_all_and_pattern(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "klines.csv"
            save_csv(
                path,
                [
                    candle(0, 100, 101, 99, 99),
                    candle(300, 99.2, 99.7, 97.0, 99.7),
                    candle(600, 99.7, 100.5, 99.5, 100.4),
                ],
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main(["--csv", str(path), "--all"])
            self.assertEqual(rc, 0)
            text = buf.getvalue()
            self.assertIn("Library pola candlestick", text)
            self.assertIn("hammer", text)
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main(["--csv", str(path), "--pattern", "hammer,unknown"])
            self.assertEqual(rc, 1)
            self.assertIn("pola tidak dikenal", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
