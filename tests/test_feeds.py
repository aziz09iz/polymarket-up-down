"""Unit test parsing data WebSocket (tanpa koneksi jaringan)."""

import json
import unittest

from btc_updown.feeds.polymarket import apply_clob_message
from btc_updown.feeds.price import CandleStore, parse_binance_kline
from btc_updown.models import Candle


class TestBinanceKline(unittest.TestCase):
    def test_parse(self):
        raw = json.dumps(
            {
                "stream": "btcusdt@kline_1m",
                "data": {
                    "e": "kline",
                    "k": {
                        "t": 1796773500000,
                        "o": "47000.1",
                        "h": "47100",
                        "l": "46900",
                        "c": "47050.5",
                        "v": "12.3",
                        "s": "BTCUSDT",
                    },
                },
            }
        )
        c = parse_binance_kline(raw)
        self.assertEqual(c.ts, 1796773500)
        self.assertAlmostEqual(c.open, 47000.1)
        self.assertAlmostEqual(c.high, 47100.0)
        self.assertAlmostEqual(c.low, 46900.0)
        self.assertAlmostEqual(c.close, 47050.5)
        self.assertAlmostEqual(c.volume, 12.3)

    def test_invalid_messages(self):
        self.assertIsNone(parse_binance_kline("bukan json"))
        self.assertIsNone(parse_binance_kline(json.dumps({"data": {}})))
        self.assertIsNone(
            parse_binance_kline(json.dumps({"data": {"k": {"t": 1, "c": "1", "s": "ETHUSDT"}}}))
        )
        self.assertIsNone(parse_binance_kline(json.dumps({"data": {"k": {"t": 1}}})))


class TestCandleStore(unittest.TestCase):
    def test_upsert_and_replace(self):
        store = CandleStore()
        store.upsert(Candle(2, 1, 2, 1, 2))
        store.upsert(Candle(1, 1, 2, 1, 2))
        store.upsert(Candle(2, 1, 3, 1, 3))  # update candle yang sama
        self.assertEqual([c.ts for c in store.all()], [1, 2])
        self.assertEqual(store.all()[-1].close, 3.0)
        self.assertGreater(store.last_update, 0)

        store.replace([Candle(10, 1, 1, 1, 1)])
        self.assertEqual([c.ts for c in store.all()], [10])
        self.assertEqual(store.all(limit=0)[0].ts, 10)


class TestClobMessages(unittest.TestCase):
    def test_book_message(self):
        asks = {}
        apply_clob_message(
            asks,
            {
                "event_type": "book",
                "asset_id": "A",
                "asks": [
                    {"price": "0.61", "size": "100"},
                    {"price": "0.60", "size": "5"},
                ],
            },
        )
        self.assertEqual(asks["A"], {0.61: 100.0, 0.60: 5.0})

    def test_price_change_message(self):
        # Format sejak Sep 2025: price_changes[] dengan asset_id per level.
        asks = {"A": {0.61: 100.0}}
        apply_clob_message(
            asks,
            {
                "event_type": "price_change",
                "market": "0xcond",
                "price_changes": [
                    {"asset_id": "A", "price": "0.61", "side": "SELL", "size": "0"},
                    {"asset_id": "A", "price": "0.59", "side": "SELL", "size": "10"},
                    {"asset_id": "A", "price": "0.62", "side": "BUY", "size": "50"},
                    {"asset_id": "B", "price": "0.72", "side": "SELL", "size": "7"},
                ],
            },
        )
        self.assertEqual(asks["A"], {0.59: 10.0})
        # B belum punya snapshot book -> entry-nya dibuang.
        self.assertNotIn("B", asks)

    def test_price_change_ignores_old_format(self):
        # Tanpa price_changes[] tidak ada yang dibuang/diubah.
        asks = {"A": {0.61: 100.0}}
        apply_clob_message(
            asks,
            {"event_type": "price_change", "asset_id": "A",
             "changes": [{"price": "0.61", "side": "SELL", "size": "0"}]},
        )
        self.assertEqual(asks["A"], {0.61: 100.0})

    def test_book_message_stores_tick_size(self):
        asks, ticks = {}, {}
        apply_clob_message(
            asks,
            {"event_type": "book", "asset_id": "A", "asks": [], "tick_size": "0.001"},
            ticks,
        )
        self.assertEqual(ticks["A"], 0.001)

    def test_sequencing_contiguous_applies(self):
        asks, cursors, resync = {"A": {0.60: 10.0}}, {"A": ("e1", 5)}, set()
        apply_clob_message(
            asks,
            {"event_type": "price_change", "price_changes": [
                {"asset_id": "A", "price": "0.61", "size": "5", "side": "SELL", "epoch": "e1", "seq": 6},
            ]},
            None, cursors, resync,
        )
        self.assertEqual(asks["A"][0.61], 5.0)
        self.assertEqual(cursors["A"], ("e1", 6))
        self.assertEqual(resync, set())

    def test_sequencing_gap_triggers_resync(self):
        asks, cursors, resync = {"A": {0.60: 10.0}}, {"A": ("e1", 5)}, set()
        need = apply_clob_message(
            asks,
            {"event_type": "price_change", "price_changes": [
                {"asset_id": "A", "price": "0.61", "size": "5", "side": "SELL", "epoch": "e1", "seq": 8},
            ]},
            None, cursors, resync,
        )
        self.assertIn("A", need)
        self.assertNotIn("A", asks)

    def test_sequencing_duplicate_ignored(self):
        asks, cursors, resync = {"A": {0.60: 10.0}}, {"A": ("e1", 5)}, set()
        apply_clob_message(
            asks,
            {"event_type": "price_change", "price_changes": [
                {"asset_id": "A", "price": "0.61", "size": "5", "side": "SELL", "epoch": "e1", "seq": 5},
            ]},
            None, cursors, resync,
        )
        self.assertNotIn(0.61, asks["A"])

    def test_sequencing_buy_side_advances_cursor(self):
        asks, cursors, resync = {"A": {0.60: 10.0}}, {"A": ("e1", 5)}, set()
        apply_clob_message(
            asks,
            {"event_type": "price_change", "price_changes": [
                {"asset_id": "A", "price": "0.59", "size": "5", "side": "BUY", "epoch": "e1", "seq": 6},
            ]},
            None, cursors, resync,
        )
        self.assertEqual(cursors["A"], ("e1", 6))
        self.assertNotIn(0.59, asks["A"])

    def test_sequencing_epoch_change_resyncs(self):
        asks, cursors, resync = {"A": {0.60: 10.0}}, {"A": ("e1", 5)}, set()
        need = apply_clob_message(
            asks,
            {"event_type": "price_change", "price_changes": [
                {"asset_id": "A", "price": "0.61", "size": "5", "side": "SELL", "epoch": "e2", "seq": 1},
            ]},
            None, cursors, resync,
        )
        self.assertIn("A", need)

    def test_sequencing_unsequenced_after_sequenced_resyncs(self):
        asks, cursors, resync = {"A": {0.60: 10.0}}, {"A": ("e1", 5)}, set()
        need = apply_clob_message(
            asks,
            {"event_type": "price_change", "price_changes": [
                {"asset_id": "A", "price": "0.61", "size": "5", "side": "SELL"},
            ]},
            None, cursors, resync,
        )
        self.assertIn("A", need)

    def test_book_sets_cursor_and_ignores_older(self):
        asks, cursors, resync = {}, {}, set()
        apply_clob_message(
            asks, {"event_type": "book", "asset_id": "A", "asks": [], "epoch": "e1", "seq": 10},
            None, cursors, resync,
        )
        self.assertEqual(cursors["A"], ("e1", 10))
        apply_clob_message(
            asks,
            {"event_type": "book", "asset_id": "A", "asks": [{"price": "0.5", "size": "1"}],
             "epoch": "e1", "seq": 9},
            None, cursors, resync,
        )
        self.assertEqual(asks["A"], {})  # book lebih lama diabaikan

    def test_depth_up_to(self):
        from btc_updown.feeds.polymarket import ClobBookStream

        stream = ClobBookStream()
        stream._asks = {"A": {0.5: 10.0, 0.6: 5.0, 0.7: 1.0}}
        self.assertEqual(stream.depth_up_to("A", 0.6), 15.0)
        self.assertEqual(stream.depth_up_to("A", 0.5), 10.0)
        self.assertIsNone(stream.depth_up_to("B", 0.6))

    def test_book_message_with_bids(self):
        asks, bids = {}, {}
        apply_clob_message(
            asks,
            {
                "event_type": "book", "asset_id": "A",
                "asks": [{"price": "0.61", "size": "5"}],
                "bids": [{"price": "0.59", "size": "7"}],
            },
            bids=bids,
        )
        self.assertEqual(asks["A"], {0.61: 5.0})
        self.assertEqual(bids["A"], {0.59: 7.0})

    def test_price_change_updates_bids(self):
        asks, bids = {"A": {0.61: 5.0}}, {"A": {0.59: 7.0}}
        apply_clob_message(
            asks,
            {"event_type": "price_change", "price_changes": [
                {"asset_id": "A", "price": "0.59", "side": "BUY", "size": "0"},
                {"asset_id": "A", "price": "0.60", "side": "BUY", "size": "3"},
            ]},
            bids=bids,
        )
        self.assertEqual(bids["A"], {0.60: 3.0})
        self.assertEqual(asks["A"], {0.61: 5.0})

    def test_stream_snapshot(self):
        from btc_updown.feeds.polymarket import ClobBookStream

        stream = ClobBookStream()
        stream._asks = {"A": {0.5: 1.0}}
        stream._bids = {"A": {0.4: 2.0}}
        stream._ticks = {"A": 0.01}
        self.assertEqual(stream.snapshot("A"), ({0.4: 2.0}, {0.5: 1.0}, 0.01))
        self.assertIsNone(stream.snapshot("B"))

    def test_ignores_unrelated(self):
        asks = {}
        apply_clob_message(asks, {"event_type": "last_trade_price", "asset_id": "A"})
        apply_clob_message(asks, {"event_type": "book"})  # tanpa asset_id
        apply_clob_message(asks, "bukan dict")
        self.assertEqual(asks, {})

    def test_updated_timestamp_and_snapshot_age(self):
        from btc_updown.feeds.polymarket import ClobBookStream

        updated = {}
        asks = {}
        apply_clob_message(
            asks,
            {"event_type": "book", "asset_id": "A",
             "asks": [{"price": "0.5", "size": "2"}]},
            updated=updated,
        )
        self.assertIn("A", updated)
        stream = ClobBookStream()
        stream._asks = asks
        stream._updated = updated
        age = stream.snapshot_age("A")
        self.assertIsNotNone(age)
        self.assertLess(age, 1.0)
        self.assertIsNone(stream.snapshot_age("B"))

    def test_clob_odds_book_snapshot_respects_max_price_and_age(self):
        import time as _time

        from btc_updown.feeds.polymarket import ClobBookStream, ClobOdds

        stream = ClobBookStream()
        stream._asks = {"A": {0.5: 10.0, 0.6: 5.0}}
        stream._bids = {"A": {0.4: 2.0}}
        stream._updated = {"A": _time.time()}
        odds = ClobOdds()
        odds.stream = stream
        self.assertEqual(odds.book_snapshot("A", 0.55, max_age=1.0), (0.5, 0.01, 10.0))
        self.assertEqual(odds.book_snapshot("A", 0.60, max_age=1.0), (0.5, 0.01, 15.0))
        self.assertIsNone(odds.book_snapshot("A", 0.60, max_age=0.0))
        self.assertIsNone(odds.book_snapshot("B", 0.60, max_age=1.0))


if __name__ == "__main__":
    unittest.main()
