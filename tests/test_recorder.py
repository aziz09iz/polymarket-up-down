"""Unit test helper recorder book (tanpa network)."""

import json
import sqlite3
import unittest

from btc_updown.recorder import INSERT_BOOK, book_row, compact, default_db


class TestRecorder(unittest.TestCase):
    def test_default_db_per_pair(self):
        self.assertEqual(default_db(), "data/books.db")
        self.assertEqual(default_db("btc"), "data/books.db")
        self.assertEqual(default_db("eth"), "data/books_eth.db")
        self.assertEqual(default_db("sol"), "data/books_sol.db")
        self.assertEqual(default_db("bnb"), "data/books_bnb.db")

    def test_compact_best_first(self):
        book = {0.5: 10.0, 0.6: 5.0, 0.4: 1.0}
        self.assertEqual(compact(book), [[0.4, 1.0], [0.5, 10.0], [0.6, 5.0]])
        self.assertEqual(compact(book, reverse=True), [[0.6, 5.0], [0.5, 10.0], [0.4, 1.0]])

    def test_compact_limits_levels_and_drops_zero(self):
        book = {i / 100: 1.0 for i in range(1, 30)}
        book[0.15] = 0.0
        levels = compact(book)
        self.assertEqual(len(levels), 10)
        self.assertNotIn(0.15, [p for p, _s in levels])

    def test_book_row(self):
        row = book_row(1, "slug", "token", {0.4: 1.0}, {0.5: 2.0}, 0.01, "Up")
        self.assertEqual(row[3], "Up")
        self.assertEqual(row[4], 0.4)  # best bid
        self.assertEqual(row[5], 0.5)  # best ask
        self.assertEqual(row[6], 0.01)
        self.assertEqual(json.loads(row[9]), [[0.4, 1.0]])
        self.assertEqual(json.loads(row[10]), [[0.5, 2.0]])

    def test_book_row_empty(self):
        row = book_row(1, "slug", "token", {}, {}, None)
        self.assertIsNone(row[4])
        self.assertIsNone(row[5])

    def test_insert_maps_columns_on_migrated_db(self):
        # DB lama: kolom side ditambahkan di AKHIR lewat ALTER TABLE.
        conn = sqlite3.connect(":memory:")
        conn.execute(
            "CREATE TABLE books (ts INTEGER, slug TEXT, token TEXT, best_bid REAL, "
            "best_ask REAL, tick REAL, n_bid INTEGER, n_ask INTEGER, bids TEXT, asks TEXT, "
            "PRIMARY KEY (ts, token))"
        )
        conn.execute("ALTER TABLE books ADD COLUMN side TEXT")
        conn.execute(
            INSERT_BOOK, book_row(1, "s", "t", {0.4: 1.0}, {0.5: 2.0}, 0.01, "Up")
        )
        row = conn.execute(
            "SELECT side, best_bid, best_ask, bids, asks FROM books"
        ).fetchone()
        self.assertEqual(row[0], "Up")
        self.assertEqual(row[1], 0.4)
        self.assertEqual(row[2], 0.5)
        self.assertEqual(json.loads(row[3]), [[0.4, 1.0]])
        self.assertEqual(json.loads(row[4]), [[0.5, 2.0]])


if __name__ == "__main__":
    unittest.main()
