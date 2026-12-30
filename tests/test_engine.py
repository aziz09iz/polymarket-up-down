"""Unit test ledger paper account (multi-akun + fee)."""

import os
import tempfile
import time
import unittest

from btc_updown.engine import PaperEngine


class TestPaperEngine(unittest.TestCase):
    def setUp(self):
        self.engine = PaperEngine(":memory:", start_balance=1000.0)

    def tearDown(self):
        self.engine.close()

    def test_busy_timeout_is_set(self):
        self.assertEqual(self.engine.db.execute("PRAGMA busy_timeout").fetchone()[0], 5000)

    def test_initial_balance(self):
        self.assertEqual(self.engine.balance(), 1000.0)
        self.assertEqual(self.engine.start_balance(), 1000.0)

    def test_open_position_deducts_stake(self):
        pid = self.engine.open_position("m1", "Up", 0.50, 10.0)
        self.assertIsNotNone(pid)
        self.assertEqual(self.engine.balance(), 990.0)
        pos = self.engine.position_for("m1")
        self.assertEqual(pos["status"], "OPEN")
        self.assertAlmostEqual(pos["shares"], 20.0)

    def test_one_position_per_market(self):
        self.engine.open_position("m1", "Up", 0.50, 10.0)
        self.assertIsNone(self.engine.open_position("m1", "Down", 0.50, 10.0))
        self.assertEqual(self.engine.balance(), 990.0)

    def test_history_text_handles_unsettled_rows(self):
        # Regresi: /history pernah crash karena pnl NULL (entry gagal/belum settle).
        self.engine.open_position("m1", "Up", 0.50, 10.0)
        self.engine.db.execute("UPDATE positions SET status = 'FAILED' WHERE market_slug = 'm1'")
        self.engine.db.commit()
        text = self.engine.history_text()
        self.assertIn("#1", text)
        self.assertIn("FAILED", text)
        self.assertIn("entry=", text)
        self.assertIn("solved=-", text)

    def test_positions_text_only_unresolved(self):
        self.engine.open_position("m-open", "Up", 0.50, 10.0)
        self.engine.open_position("m-won", "Up", 0.50, 10.0)
        self.engine.settle("m-won", "Up")
        self.engine.open_position("m-lost", "Up", 0.50, 10.0)
        self.engine.settle("m-lost", "Down")
        self.engine.open_position("m-failed", "Up", 0.50, 10.0)
        self.engine.db.execute(
            "UPDATE positions SET status = 'FAILED' WHERE market_slug = 'm-failed'"
        )
        self.engine.db.commit()

        text = self.engine.positions_text()
        self.assertIn("m-open", text)
        self.assertIn("OPEN", text)
        self.assertIn("entry=", text)
        self.assertIn("solved=-", text)
        self.assertNotIn("m-won", text)
        self.assertNotIn("m-lost", text)
        self.assertNotIn("m-failed", text)

    def test_positions_text_empty_when_all_settled(self):
        self.engine.open_position("m1", "Up", 0.50, 10.0)
        self.engine.settle("m1", "Up")
        self.assertEqual(self.engine.positions_text(), "Tidak ada posisi terbuka.")
        history = self.engine.history_text()
        self.assertIn("entry=", history)
        self.assertNotIn("solved=-", history)

    def test_settle_win_pays_shares(self):
        self.engine.open_position("m1", "Up", 0.50, 10.0)
        result = self.engine.settle("m1", "Up")
        self.assertEqual(result["status"], "WON")
        self.assertAlmostEqual(result["payout"], 20.0)
        self.assertAlmostEqual(result["pnl"], 10.0)
        self.assertEqual(self.engine.balance(), 1010.0)

    def test_settle_loss_pays_nothing(self):
        self.engine.open_position("m1", "Up", 0.50, 10.0)
        result = self.engine.settle("m1", "Down")
        self.assertEqual(result["status"], "LOST")
        self.assertAlmostEqual(result["pnl"], -10.0)
        self.assertEqual(self.engine.balance(), 990.0)

    def test_settle_twice_is_noop(self):
        self.engine.open_position("m1", "Up", 0.50, 10.0)
        self.engine.settle("m1", "Up")
        self.assertIsNone(self.engine.settle("m1", "Up"))
        self.assertEqual(self.engine.balance(), 1010.0)

    def test_rejects_invalid_odds(self):
        with self.assertRaises(ValueError):
            self.engine.open_position("m1", "Up", 0.0, 10.0)
        with self.assertRaises(ValueError):
            self.engine.open_position("m1", "Up", 1.0, 10.0)

    def test_rejects_when_balance_too_low(self):
        engine = PaperEngine(":memory:", start_balance=5.0)
        try:
            with self.assertRaises(ValueError):
                engine.open_position("m1", "Up", 0.5, 10.0)
        finally:
            engine.close()

    def test_entry_fee_and_settle_fee(self):
        self.engine.open_position("m1", "Up", 0.50, 10.0, fee_bps=100)  # 1% = 0.10
        self.assertAlmostEqual(self.engine.balance(), 989.90)
        result = self.engine.settle("m1", "Up", settle_fee_bps=100)  # 1% dari payout 20 = 0.20
        self.assertAlmostEqual(result["payout_fee"], 0.20)
        self.assertAlmostEqual(result["pnl"], 20.0 - 0.20 - 10.0 - 0.10)
        self.assertAlmostEqual(self.engine.balance(), 989.90 + 19.80)

    def test_daily_stats_groups_by_day(self):
        self.engine.open_position("m1", "Up", 0.50, 10.0)
        self.engine.settle("m1", "Up")
        self.engine.open_position("m2", "Up", 0.50, 10.0)
        self.engine.settle("m2", "Down")
        days = self.engine.daily_stats(7)
        self.assertEqual(len(days), 1)
        self.assertEqual(days[0]["n"], 2)
        self.assertEqual(days[0]["wins"], 1)
        self.assertAlmostEqual(days[0]["pnl"], 0.0)

        # geser satu trade ke hari sebelumnya
        self.engine.db.execute("UPDATE positions SET exit_ts = exit_ts - 86400 WHERE market_slug = 'm2'")
        days = self.engine.daily_stats(7)
        self.assertEqual(len(days), 2)
        self.assertAlmostEqual(days[0]["pnl"], 10.0)

    def test_window_stats(self):
        self.engine.open_position("m1", "Up", 0.50, 10.0)
        self.engine.settle("m1", "Up")
        window = self.engine.window_stats(0)
        self.assertEqual(window["n"], 1)
        self.assertEqual(window["wins"], 1)
        self.assertAlmostEqual(window["pnl"], 10.0)
        self.assertEqual(self.engine.window_stats(int(time.time()) + 60)["n"], 0)

    def test_taker_fee_formula(self):
        # fee = shares x rate x p x (1-p)  (docs Polymarket, BTC 5m: 0.05)
        self.engine.open_position("m1", "Up", 0.50, 10.0, fee_rate=0.05)
        pos = self.engine.position_for("m1")
        # shares 20, 20 * 0.05 * 0.5 * 0.5 = 0.25
        self.assertAlmostEqual(pos["fee"], 0.25, places=6)
        self.assertAlmostEqual(self.engine.balance(), 1000 - 10 - 0.25)

    def test_taker_fee_scales_with_price(self):
        # stake tetap: fee = stake x rate x (1-p) (karena shares = stake/p)
        engine = PaperEngine(":memory:", 1000.0)
        try:
            engine.open_position("a", "Up", 0.30, 10.0, fee_rate=0.05)
            engine.open_position("b", "Down", 0.70, 10.0, fee_rate=0.05)
            self.assertAlmostEqual(engine.position_for("a")["fee"], 0.35, places=5)
            self.assertAlmostEqual(engine.position_for("b")["fee"], 0.15, places=5)
        finally:
            engine.close()

    def test_stats(self):
        self.engine.open_position("m1", "Up", 0.50, 10.0)
        self.engine.settle("m1", "Up")
        self.engine.open_position("m2", "Down", 0.40, 10.0)
        self.engine.settle("m2", "Up")
        stats = self.engine.stats()
        self.assertEqual(stats["wins"], 1)
        self.assertEqual(stats["losses"], 1)
        self.assertEqual(stats["win_rate"], 0.5)
        self.assertAlmostEqual(stats["pnl"], 0.0)


class TestMultiAccount(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "paper.db")
        self.a = PaperEngine(self.path, 1000.0, account="s1")
        self.b = PaperEngine(self.path, 1000.0, account="s2")

    def tearDown(self):
        self.a.close()
        self.b.close()
        self.tmp.cleanup()

    def test_same_market_in_two_accounts(self):
        self.a.open_position("m1", "Up", 0.50, 10.0)
        self.b.open_position("m1", "Down", 0.50, 10.0)
        self.assertEqual(self.a.stats()["open"], 1)
        self.assertEqual(self.b.stats()["open"], 1)

    def test_settlement_is_per_account(self):
        self.a.open_position("m1", "Up", 0.50, 10.0)
        self.b.open_position("m1", "Down", 0.50, 10.0)
        self.a.settle("m1", "Up")
        self.assertEqual(self.a.balance(), 1010.0)
        self.assertEqual(self.b.balance(), 990.0)
        self.assertEqual(self.b.position_for("m1")["status"], "OPEN")
        self.b.settle("m1", "Up")
        self.assertEqual(self.b.balance(), 990.0)
        self.assertEqual(self.b.position_for("m1")["status"], "LOST")

    def test_accounts_list(self):
        self.assertEqual(self.a.accounts(), ["s1", "s2"])

    def test_stats_are_isolated(self):
        self.a.open_position("m1", "Up", 0.50, 10.0)
        self.assertEqual(self.a.stats()["open"], 1)
        self.assertEqual(self.b.stats()["open"], 0)


class TestMigration(unittest.TestCase):
    def test_v1_database_migrates_to_multi_account(self):
        import sqlite3

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "old.db")
            db = sqlite3.connect(path)
            db.executescript(
                """
                CREATE TABLE account (id INTEGER PRIMARY KEY, balance REAL, start_balance REAL, created_at INTEGER);
                INSERT INTO account VALUES (1, 990, 1000, 123);
                CREATE TABLE positions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, market_slug TEXT NOT NULL UNIQUE,
                    side TEXT NOT NULL, odds REAL, stake REAL, shares REAL, entry_ts INTEGER,
                    candle_ts INTEGER, btc_price REAL, bb_close REAL, bb_mid REAL, bb_upper REAL,
                    bb_lower REAL, status TEXT, exit_ts INTEGER, payout REAL, pnl REAL, settle_src TEXT
                );
                INSERT INTO positions (market_slug, side, odds, stake, shares, entry_ts, status)
                    VALUES ('m1', 'Up', 0.5, 10, 20, 1, 'OPEN');
                CREATE TABLE equity (id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, balance REAL, exposure REAL, equity REAL);
                INSERT INTO equity (ts, balance, exposure, equity) VALUES (1, 990, 10, 1000);
                """
            )
            db.commit()
            db.close()

            engine = PaperEngine(path, 1000.0, account="main")
            try:
                self.assertEqual(engine.balance(), 990.0)
                pos = engine.position_for("m1")
                self.assertEqual(pos["account"], "main")
                self.assertEqual(pos["status"], "OPEN")
                n_equity = engine.db.execute("SELECT COUNT(*) FROM equity WHERE account = 'main'").fetchone()[0]
                self.assertEqual(n_equity, 1)
                tables = {r[0] for r in engine.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                self.assertNotIn("account", tables)
            finally:
                engine.close()


class TestSharedLiveLedger(unittest.TestCase):
    """Satu akun bersama, saldo tidak dibagi, statistik per strategi."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "shared.db")
        self.s1 = PaperEngine(self.path, 1000.0, account="LIVE", strategy="S1")
        self.s2 = PaperEngine(self.path, 1000.0, account="LIVE", strategy="S2")

    def tearDown(self):
        self.s1.close()
        self.s2.close()
        self.tmp.cleanup()

    def test_one_account_and_full_balance_for_every_strategy(self):
        self.assertEqual(self.s1.accounts(), ["LIVE"])
        self.s1.open_position("m1", "Up", 0.50, 10.0)
        self.s2.open_position("m1", "Down", 0.50, 10.0)
        self.assertAlmostEqual(self.s1.balance(), 980.0)
        self.assertAlmostEqual(self.s2.balance(), 980.0)
        self.assertAlmostEqual(self.s1.stats()["start_balance"], 1000.0)
        self.assertAlmostEqual(self.s2.stats()["start_balance"], 1000.0)

    def test_same_market_allowed_per_strategy(self):
        p1 = self.s1.open_position("m1", "Up", 0.50, 10.0)
        p2 = self.s2.open_position("m1", "Down", 0.50, 10.0)
        self.assertIsNotNone(p1)
        self.assertIsNotNone(p2)
        self.assertEqual(self.s1.position_for("m1")["side"], "Up")
        self.assertEqual(self.s2.position_for("m1")["side"], "Down")

    def test_settlement_and_stats_isolated_per_strategy(self):
        self.s1.open_position("m1", "Up", 0.50, 10.0)
        self.s2.open_position("m1", "Down", 0.50, 10.0)
        self.s1.settle("m1", "Up")  # S1 menang
        self.assertEqual(self.s1.position_for("m1")["status"], "WON")
        self.assertEqual(self.s2.position_for("m1")["status"], "OPEN")
        st1, st2 = self.s1.stats(), self.s2.stats()
        self.assertEqual((st1["wins"], st1["losses"]), (1, 0))
        self.assertEqual((st2["wins"], st2["losses"]), (0, 0))
        self.assertAlmostEqual(st1["pnl"], 10.0)
        self.assertAlmostEqual(st2["pnl"], 0.0)
        self.assertAlmostEqual(st1["balance"], 1000.0)
        self.assertAlmostEqual(st2["balance"], 1000.0)

        self.s2.settle("m1", "Up")  # S2 kalah
        st1, st2 = self.s1.stats(), self.s2.stats()
        self.assertAlmostEqual(st1["pnl"], 10.0)
        self.assertAlmostEqual(st2["pnl"], -10.0)
        self.assertAlmostEqual(self.s1.balance(), 1000.0)
        self.assertEqual(self.s1.strategies_for("LIVE"), ["S1", "S2"])
        self.assertEqual([r["side"] for r in self.s1.trade_rows()], ["Up"])

    def test_daily_and_window_stats_isolated(self):
        self.s1.open_position("m1", "Up", 0.50, 10.0)
        self.s2.open_position("m2", "Up", 0.50, 10.0)
        self.s1.settle("m1", "Up")
        self.assertEqual(self.s1.window_stats(0)["n"], 1)
        self.assertEqual(self.s2.window_stats(0)["n"], 0)
        self.assertEqual(self.s1.daily_stats(7)[0]["n"], 1)
        self.assertEqual(self.s2.daily_stats(7), [])


class TestStrategyMigration(unittest.TestCase):
    def test_old_positions_table_gets_strategy_column(self):
        import sqlite3

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "oldmulti.db")
            db = sqlite3.connect(path)
            db.executescript(
                """
                CREATE TABLE accounts (name TEXT PRIMARY KEY, balance REAL NOT NULL,
                    start_balance REAL NOT NULL, created_at INTEGER NOT NULL);
                INSERT INTO accounts VALUES ('s1', 990, 1000, 1);
                CREATE TABLE positions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account TEXT NOT NULL,
                    market_slug TEXT NOT NULL,
                    side TEXT NOT NULL,
                    odds REAL NOT NULL,
                    stake REAL NOT NULL,
                    shares REAL NOT NULL,
                    fee REAL NOT NULL DEFAULT 0,
                    entry_ts INTEGER NOT NULL,
                    candle_ts INTEGER,
                    btc_price REAL,
                    bb_close REAL,
                    bb_mid REAL,
                    bb_upper REAL,
                    bb_lower REAL,
                    status TEXT NOT NULL DEFAULT 'OPEN',
                    order_id TEXT,
                    exit_ts INTEGER,
                    payout REAL,
                    payout_fee REAL,
                    pnl REAL,
                    settle_src TEXT,
                    UNIQUE(account, market_slug)
                );
                INSERT INTO positions (account, market_slug, side, odds, stake, shares, entry_ts, status)
                    VALUES ('s1', 'm1', 'Up', 0.5, 10, 20, 1, 'OPEN');
                CREATE TABLE equity (id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT NOT NULL,
                    ts INTEGER NOT NULL, balance REAL NOT NULL, exposure REAL NOT NULL,
                    equity REAL NOT NULL);
                """
            )
            db.commit()
            db.close()

            engine = PaperEngine(path, 1000.0, account="s1")
            try:
                pos = engine.position_for("m1")
                self.assertIsNotNone(pos)
                self.assertEqual(pos["strategy"], "")
                self.assertEqual(engine.stats()["open"], 1)
                self.assertEqual(engine.strategy, "")
            finally:
                engine.close()


if __name__ == "__main__":
    unittest.main()
