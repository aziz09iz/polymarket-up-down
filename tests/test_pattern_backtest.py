"""Unit test backtest library pola candlestick dengan book recorder."""

import io
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from btc_updown.candle_patterns import PATTERNS, save_csv
from btc_updown.models import DOWN, UP, Candle
from btc_updown.momentum import load_first_asks, load_markets
from btc_updown.pattern_backtest import (
    build_trades,
    evaluate,
    format_result_row,
    index_5m,
    main,
    pattern_window,
    reverse_pattern,
    run_patterns,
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
            ("btc-updown-5m-1200", 1200, 1500, "Down"),
            ("btc-updown-5m-1800", 1800, 2100, "Up"),
        ],
    )
    books = [
        (601, "btc-updown-5m-600", "t1", 0.59, 0.60, "Up"),
        (601, "btc-updown-5m-600", "t2", 0.40, 0.41, "Down"),
        (1202, "btc-updown-5m-1200", "t3", 0.49, 0.50, "Up"),
        (1202, "btc-updown-5m-1200", "t4", 0.50, 0.51, "Down"),
    ]
    conn.executemany(
        "INSERT INTO books (ts, slug, token, best_bid, best_ask, side) VALUES (?, ?, ?, ?, ?, ?)",
        books,
    )
    conn.commit()
    conn.close()


def candles_5m():
    return index_5m(
        [
            candle(0, 100, 101, 98.5, 99),        # bearish
            candle(300, 99.2, 99.7, 97.0, 99.7),   # hammer -> market 600 hammer
            candle(600, 100, 101, 98.5, 99),       # bearish
            candle(900, 99.2, 99.7, 97.0, 99.7),   # hammer -> market 1200 hammer
        ]
    )


def candles_1m():
    return {
        540: candle(540, 100, 100, 100, 100),
        840: candle(840, 101, 101, 101, 101),      # proxy Up untuk market 600
        1140: candle(1140, 102, 102, 102, 102),
        1440: candle(1440, 100, 100, 100, 100),    # proxy Down untuk market 1200
    }


class TestPatternBacktest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "books.db"
        make_db(self.db)
        conn = sqlite3.connect(self.db)
        self.markets = load_markets(conn)
        self.first = load_first_asks(conn, self.markets, max_offset=60)
        conn.close()
        self.c5 = candles_5m()
        self.c1 = candles_1m()

    def tearDown(self):
        self.tmp.cleanup()

    def test_pattern_window(self):
        window = pattern_window(self.c5, 600, 2)
        assert window is not None
        self.assertEqual([c.ts for c in window], [0, 300])
        self.assertIsNone(pattern_window(self.c5, 600, 3))  # ts -300 tidak ada
        self.assertIsNone(pattern_window(self.c5, 3000, 1))

    def test_build_trades_and_evaluate(self):
        trades = build_trades(
            self.markets,
            self.first,
            self.c5,
            self.c1,
            PATTERNS["hammer"],
            max_offset=60,
        )
        self.assertEqual(len(trades), 2)
        t1, t2 = trades
        self.assertEqual((t1.slug, t1.side, t1.ask, t1.ask_offset), (
            "btc-updown-5m-600",
            UP,
            0.60,
            1,
        ))
        self.assertTrue(t1.won)
        self.assertEqual(t1.proxy, UP)
        self.assertEqual((t2.slug, t2.side, t2.ask, t2.ask_offset), (
            "btc-updown-5m-1200",
            UP,
            0.50,
            2,
        ))
        self.assertFalse(t2.won)
        self.assertEqual(t2.proxy, DOWN)
        stats = evaluate(trades, stake=10.0, fee_rate=0.05)
        assert stats is not None
        self.assertEqual(stats["n"], 2)
        self.assertEqual(stats["wr"], 50.0)
        self.assertEqual(stats["proxy_wr"], 50.0)
        self.assertAlmostEqual(stats["ask"], 0.55)
        # win @0.60: 16.6667 - 10 - 0.2 = 6.4667; loss @0.50: -10 - 0.25 = -10.25
        self.assertAlmostEqual(stats["pnl"], -3.7833333, places=5)

    def test_missing_ask_is_skipped(self):
        c5 = dict(self.c5)
        c5[1500] = candle(1500, 100, 101, 98.5, 99)
        c5[1800] = candle(1800, 99.2, 99.7, 97.0, 99.7)
        trades = build_trades(
            self.markets,
            self.first,
            c5,
            self.c1,
            PATTERNS["hammer"],
            max_offset=60,
        )
        # market 1800 kena pola hammer tapi tidak ada ask di books
        self.assertEqual([t.slug for t in trades], ["btc-updown-5m-600", "btc-updown-5m-1200"])

    def test_reverse_pattern_and_run_patterns(self):
        rev = reverse_pattern(PATTERNS["hammer"])
        self.assertEqual((rev.name, rev.side), ("hammer", DOWN))
        trades = build_trades(self.markets, self.first, self.c5, self.c1, rev)
        self.assertEqual([t.ask for t in trades], [0.41, 0.51])
        self.assertEqual([t.won for t in trades], [False, True])
        results = run_patterns(
            self.markets,
            self.first,
            self.c5,
            self.c1,
            patterns={"hammer": PATTERNS["hammer"], "bearish_engulfing": PATTERNS["bearish_engulfing"]},
        )
        self.assertEqual([p.name for p, _t, _s in results], ["hammer", "bearish_engulfing"])
        self.assertIsNone(results[1][2])  # tidak ada trade -> stats None

    def test_format_row(self):
        trades = build_trades(self.markets, self.first, self.c5, self.c1, PATTERNS["hammer"])
        stats = evaluate(trades)
        assert stats is not None
        row = format_result_row("hammer", UP, stats)
        self.assertIn("hammer", row)
        self.assertIn("50.00", row)

    def test_cli_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "books.db"
            make_db(db_path)
            csv_5m = Path(tmp) / "k5.csv"
            csv_1m = Path(tmp) / "k1.csv"
            save_csv(csv_5m, list(candles_5m().values()))
            save_csv(csv_1m, list(candles_1m().values()))
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main(
                    [
                        "--db",
                        str(db_path),
                        "--csv-5m",
                        str(csv_5m),
                        "--csv-1m",
                        str(csv_1m),
                        "--pattern",
                        "hammer",
                        "--min-n",
                        "1",
                        "--by-ask",
                    ]
                )
        self.assertEqual(rc, 0)
        text = buf.getvalue()
        self.assertIn("hammer", text)
        self.assertIn("Ranking", text)
        self.assertIn("Rincian bucket ask", text)
        self.assertIn("Pola dengan ROI >= 10%", text)

    def test_cli_reverse_and_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "books.db"
            make_db(db_path)
            csv_5m = Path(tmp) / "k5.csv"
            csv_1m = Path(tmp) / "k1.csv"
            save_csv(csv_5m, list(candles_5m().values()))
            save_csv(csv_1m, list(candles_1m().values()))
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main(
                    [
                        "--db",
                        str(db_path),
                        "--csv-5m",
                        str(csv_5m),
                        "--csv-1m",
                        str(csv_1m),
                        "--pattern",
                        "hammer",
                        "--reverse",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertIn("hammer", buf.getvalue())
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main(["--db", str(db_path), "--pattern", "tidak_ada"])
            self.assertEqual(rc, 1)
            self.assertIn("pola tidak dikenal", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
