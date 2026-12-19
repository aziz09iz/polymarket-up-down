"""Unit test helper recorder book (tanpa network)."""

import json
import unittest

from btc_updown.recorder import book_row, compact


class TestRecorder(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
