"""Unit test strategi momentum menit terakhir pada ask nyata."""

import io
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from btc_updown.candle_patterns import save_csv
from btc_updown.models import DOWN, UP, Candle
from btc_updown.momentum import (
    Opportunity,
    build_baselines,
    build_opportunities,
    by_abs_return,
    by_ask,
    evaluate,
    format_row,
    index_1m,
    load_first_asks,
    load_markets,
    main,
    momentum_return,
    momentum_side,
    taker_fee,
    trade_pnl,
    trade_stats,
)


def candle(ts, o, h, lo, c, v=1.0):
    return Candle(ts, o, h, lo, c, v)


def make_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        """CREATE TABLE markets (
            slug TEXT PRIMARY KEY, start_ts INTEGER, end_ts INTEGER,
            condition_id TEXT, resolved TEXT, finalized_at INTEGER
        )"""
    )
    conn.execute(
        """CREATE TABLE books (
            ts INTEGER NOT NULL, slug TEXT NOT NULL, token TEXT NOT NULL,
            best_bid REAL, best_ask REAL, tick REAL, n_bid INTEGER, n_ask INTEGER,
            bids TEXT, asks TEXT, side TEXT, PRIMARY KEY (ts, token)
        )"""
    )
    conn.executemany(
        "INSERT INTO markets (slug, start_ts, end_ts, resolved) VALUES (?, ?, ?, ?)",
        [
            ("btc-updown-5m-600", 600, 900, "Up"),
            ("btc-updown-5m-900", 900, 1200, "Down"),
            ("btc-updown-5m-1200", 1200, 1500, None),
        ],
    )
    books = [
        # sebelum start (harus diabaikan)
        (599, "btc-updown-5m-600", "t1", 0.50, 0.51, "Up"),
        # pertama setelah start (dipakai)
        (601, "btc-updown-5m-600", "t1", 0.56, 0.57, "Up"),
        (601, "btc-updown-5m-600", "t2", 0.44, 0.45, "Down"),
        (602, "btc-updown-5m-600", "t1", 0.58, 0.59, "Up"),
        # best_ask NULL diabaikan, lalu ada ask valid
        (901, "btc-updown-5m-900", "t3", 0.45, None, "Up"),
        (902, "btc-updown-5m-900", "t3", 0.44, 0.46, "Up"),
        (902, "btc-updown-5m-900", "t4", 0.54, 0.55, "Down"),
        # lewat max_offset (dengan max_offset=60 -> 1261 > 1260)
        (1261, "btc-updown-5m-1200", "t5", 0.40, 0.41, "Up"),
    ]
    conn.executemany(
        "INSERT INTO books (ts, slug, token, best_bid, best_ask, side) VALUES (?, ?, ?, ?, ?, ?)",
        books,
    )
    conn.commit()
    conn.close()


class TestMomentumSignal(unittest.TestCase):
    def test_momentum_return_uses_previous_minute(self):
        candles = index_1m(
            [
                candle(480, 100, 101, 99, 100),
                candle(540, 100, 103, 99, 102),  # menit [540, 600)
                candle(600, 102, 104, 101, 103),
            ]
        )
        self.assertAlmostEqual(momentum_return(candles, 600), 200.0)  # +2%
        self.assertIsNone(momentum_return(candles, 360))  # candle ts 300 tidak ada

    def test_momentum_side_and_threshold(self):
        self.assertEqual(momentum_side(3.0), UP)
        self.assertEqual(momentum_side(-3.0), DOWN)
        self.assertIsNone(momentum_side(0.0))
        self.assertIsNone(momentum_side(None))
        self.assertIsNone(momentum_side(2.0, threshold_bps=5.0))
        self.assertEqual(momentum_side(-5.0, threshold_bps=5.0), DOWN)


class TestMoney(unittest.TestCase):
    def test_taker_fee_matches_engine_formula(self):
        # shares=10/0.5=20; fee=20*0.05*0.5*0.5=0.25
        self.assertAlmostEqual(taker_fee(10.0, 0.5), 0.25)
        # stake*fee_rate*(1-ask) = 10*0.05*0.4 = 0.2
        self.assertAlmostEqual(taker_fee(10.0, 0.6), 0.2)

    def test_trade_pnl_win_and_loss(self):
        # win: shares 20 -> payout 20 - stake 10 - fee 0.25 = +9.75
        self.assertAlmostEqual(trade_pnl(0.5, True, stake=10.0), 9.75)
        self.assertAlmostEqual(trade_pnl(0.5, False, stake=10.0), -10.25)

    def test_trade_stats(self):
        self.assertIsNone(trade_stats([1.0]))
        stats = trade_stats([1.0, 2.0, 1.5, 2.5], stake=10.0)
        assert stats is not None
        self.assertAlmostEqual(stats["roi"], 17.5)
        self.assertGreater(stats["t"], 2)
        self.assertLess(stats["ci_low"], stats["roi"])
        self.assertGreater(stats["ci_high"], stats["roi"])


class TestRecorderLoading(unittest.TestCase):
    def test_load_markets_and_first_asks(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "books.db"
            make_db(path)
            conn = sqlite3.connect(path)
            markets = load_markets(conn)
            self.assertEqual([m[0] for m in markets], ["btc-updown-5m-600", "btc-updown-5m-900"])
            first = load_first_asks(conn, markets, max_offset=60)
            conn.close()
        self.assertEqual(first[("btc-updown-5m-600", UP)], (601, 0.57))
        self.assertEqual(first[("btc-updown-5m-600", DOWN)], (601, 0.45))
        # ts 901 ask NULL -> ambil 902
        self.assertEqual(first[("btc-updown-5m-900", UP)], (902, 0.46))
        # offset 61 detik -> tidak masuk
        self.assertNotIn(("btc-updown-5m-1200", UP), first)

    def test_build_opportunities_and_evaluate(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "books.db"
            make_db(path)
            conn = sqlite3.connect(path)
            markets = load_markets(conn)
            first = load_first_asks(conn, markets, max_offset=60)
            conn.close()
        candles_1m = index_1m(
            [
                candle(540, 100, 101, 99, 101),   # +100 bps -> Up, market 600 resolved Up -> win
                candle(600, 101, 101, 100, 100),
                candle(840, 101, 102, 99, 100),   # -99 bps -> Down, market 900 resolved Down -> win
                candle(1140, 100, 101, 99, 100),
            ]
        )
        opps = build_opportunities(markets, first, candles_1m)
        self.assertEqual(len(opps), 2)
        o1, o2 = opps
        self.assertEqual((o1.side, o1.ask, o1.won), (UP, 0.57, True))
        self.assertEqual((o2.side, o2.ask, o2.won), (DOWN, 0.55, True))
        self.assertEqual(o1.ask_offset, 1)
        stats = evaluate(opps, stake=10.0)
        assert stats is not None
        self.assertEqual(stats["n"], 2)
        self.assertEqual(stats["wr"], 100.0)
        self.assertAlmostEqual(stats["ask"], (0.57 + 0.55) / 2)

    def test_baselines(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "books.db"
            make_db(path)
            conn = sqlite3.connect(path)
            markets = load_markets(conn)
            first = load_first_asks(conn, markets, max_offset=60)
            conn.close()
        candles_1m = index_1m(
            [
                candle(540, 100, 101, 99, 101),
                candle(840, 101, 102, 99, 100),
            ]
        )
        base = build_baselines(markets, first, candles_1m)
        self.assertEqual(set(base), {"selalu Up", "selalu Down", "sisi lebih murah", "sisi lebih mahal"})
        # market 600: Up ask 0.57, Down 0.45 -> lebih murah = Down
        # market 900: Up ask 0.46, Down 0.55 -> lebih murah = Up
        cheaper = base["sisi lebih murah"]
        self.assertEqual([(o.slug, o.side, o.ask) for o in cheaper], [
            ("btc-updown-5m-600", DOWN, 0.45),
            ("btc-updown-5m-900", UP, 0.46),
        ])
        self.assertEqual([o.side for o in base["selalu Up"]], [UP, UP])

    def test_buckets_and_row_format(self):
        opps = [
            Opportunity("a", 0, "Up", 1.0, UP, 0.51),
            Opportunity("a2", 300, "Up", 2.0, UP, 0.52),
            Opportunity("b", 600, "Down", -7.0, DOWN, 0.60),
            Opportunity("b2", 900, "Down", -8.0, DOWN, 0.61),
            Opportunity("c", 1200, "Up", 25.0, UP, 0.75),
            Opportunity("c2", 1500, "Up", 30.0, UP, 0.80),
        ]
        buckets = by_abs_return(opps)
        self.assertEqual([b[0] for b in buckets], ["[0,3)", "[5,10)", "[20,inf)"])
        asks = by_ask(opps)
        self.assertEqual([b[0] for b in asks], ["[0.5,0.55)", "[0.6,0.65)", "[0.7,1.01)"])
        stats = evaluate(opps)
        assert stats is not None
        row = format_row("x", stats)
        self.assertIn("x", row)
        self.assertIn("+", row)


class TestCli(unittest.TestCase):
    def test_cli_runs_on_db_and_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "books.db"
            make_db(db_path)
            csv_path = Path(tmp) / "klines_1m.csv"
            save_csv(
                csv_path,
                [
                    candle(540, 100, 101, 99, 101),
                    candle(840, 101, 102, 99, 100),
                    candle(1140, 100, 101, 99, 100),
                    candle(1440, 100, 101, 99, 100),
                ],
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main(["--db", str(db_path), "--csv-1m", str(csv_path), "--thresholds", "0,50"])
        self.assertEqual(rc, 0)
        text = buf.getvalue()
        self.assertIn("Threshold momentum", text)
        self.assertIn(">=50 bps", text)
        self.assertIn("Kalibrasi ask", text)


if __name__ == "__main__":
    unittest.main()
