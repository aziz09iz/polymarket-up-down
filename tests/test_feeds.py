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
        self.assertEqual(asks["B"], {0.72: 7.0})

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

    def test_ignores_unrelated(self):
        asks = {}
        apply_clob_message(asks, {"event_type": "last_trade_price", "asset_id": "A"})
        apply_clob_message(asks, {"event_type": "book"})  # tanpa asset_id
        apply_clob_message(asks, "bukan dict")
        self.assertEqual(asks, {})


if __name__ == "__main__":
    unittest.main()
