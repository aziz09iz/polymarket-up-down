"""Unit test replay book nyata (tanpa network)."""

import json
import sqlite3
import unittest

from btc_updown.replay import MarketBooks, TokenBook, load_books


class TestTokenBook(unittest.TestCase):
    def test_lookup_uses_last_sample_before_ts(self):
        book = TokenBook()
        book.add(100, 0.5, [(0.5, 10.0)])
        book.add(110, 0.6, [(0.6, 5.0)])
        self.assertEqual(book.at(115)[0], 0.6)
        self.assertEqual(book.at(105)[0], 0.5)

    def test_lookup_outside_tolerance_is_missing(self):
        book = TokenBook()
        book.add(100, 0.5, [])
        self.assertEqual(book.at(200), (None, None))

    def test_nan_ask_becomes_none(self):
        book = TokenBook()
        book.add(100, None, [(0.5, 1.0)])
        self.assertIsNone(book.at(100)[0])


class TestLoadBooks(unittest.TestCase):
    def _conn(self, resolved, side=None):
        conn = sqlite3.connect(":memory:")
        conn.executescript(
            """
            CREATE TABLE books (
                ts INTEGER, slug TEXT, token TEXT, side TEXT,
                best_ask REAL, asks TEXT
            );
            CREATE TABLE markets (slug TEXT PRIMARY KEY, resolved TEXT);
            """
        )
        levels = json.dumps([[0.4, 10.0]])
        rows = [
            (100, "s1", "WIN", side, 0.9, levels),
            (101, "s1", "WIN", side, 1.0, levels),
            (100, "s1", "LOSE", side, 0.2, levels),
            (101, "s1", "LOSE", side, 0.05, levels),
        ]
        conn.executemany("INSERT INTO books VALUES (?,?,?,?,?,?)", rows)
        conn.execute("INSERT INTO markets VALUES ('s1', ?)", (resolved,))
        conn.commit()
        return conn

    def test_token_sides_mapping(self):
        books, resolved = load_books(
            self._conn("Down"), {"s1": {"WIN": "Down", "LOSE": "Up"}}
        )
        self.assertEqual(resolved["s1"], "Down")
        self.assertEqual(books["s1"].down.at(101)[0], 1.0)
        self.assertEqual(books["s1"].up.at(101)[0], 0.05)

    def test_side_column_is_used(self):
        conn = self._conn("Up")
        conn.execute("UPDATE books SET side = CASE token WHEN 'WIN' THEN 'Up' ELSE 'Down' END")
        conn.commit()
        books, _ = load_books(conn)
        self.assertEqual(books["s1"].up.at(101)[0], 1.0)

    def test_missing_mapping_is_skipped(self):
        books, _ = load_books(self._conn("Down"))
        self.assertEqual(books, {})

    def test_unresolved_market_is_skipped(self):
        conn = self._conn("Down")
        conn.execute("UPDATE markets SET resolved = NULL")
        conn.commit()
        books, _ = load_books(conn, {"s1": {"WIN": "Down", "LOSE": "Up"}})
        self.assertEqual(books, {})

    def test_depth_sums_levels_below_cap(self):
        up = TokenBook()
        up.add(100, 0.4, [(0.4, 5.0), (0.55, 7.0), (0.7, 100.0)])
        books = MarketBooks(up, TokenBook())
        self.assertAlmostEqual(books.depth("Up", 100, 0.6), 12.0)
        self.assertAlmostEqual(books.depth("Up", 100, 0.4), 5.0)


if __name__ == "__main__":
    unittest.main()
