"""Unit test lapisan live dengan klien SDK tiruan (tanpa network)."""

import unittest
from decimal import Decimal
from types import SimpleNamespace

from btc_updown.live import (
    LiveBroker,
    LiveEngine,
    LiveError,
    LiveLimits,
    LiveNoFill,
    LiveWaiting,
    ceil_to_tick,
    fit_order_amounts,
    floor_to_tick,
    parse_fill,
    reject_reason,
)
from btc_updown.models import Market


def accepted(making="5", taking="10", order_id="oid-1"):
    return SimpleNamespace(
        ok=True, order_id=order_id, making_amount=making, taking_amount=taking
    )


def rejected(code="fok_not_filled", message="order couldn't be fully filled"):
    return SimpleNamespace(ok=False, code=code, message=message)


class FakeClient:
    def __init__(self, balance=50_000_000, allowances=None, response=None, order=None):
        self.wallet = "0xABC"
        self.balance = balance
        self.allowances = allowances if allowances is not None else {"0xEX": 10**18}
        self.response = response if response is not None else accepted()
        self.order = (
            order if order is not None
            else {"size_matched": "10", "price": "0.5", "status": "LIVE"}
        )
        self.orders = []
        self.limit_orders = []
        self.cancelled = []
        self.open_orders = []
        self.warmed = []
        self.balance_calls = 0
        self.book_calls = 0
        self.redeemed = []
        self.conditional = {}

    def place_limit_order(self, asset_id, price, size, side):
        self.limit_orders.append(
            {"asset_id": asset_id, "price": price, "size": size, "side": side}
        )
        return SimpleNamespace(ok=True, order_id="lim-1")

    def cancel_order(self, order_id):
        self.cancelled.append(order_id)
        return {}

    def list_open_orders(self):
        return self.open_orders

    def create_market_order(self, **kw):
        self.warmed.append(kw)
        return SimpleNamespace(ok=True)

    def get_balance_allowance(self, asset_type, asset_id=None):
        self.balance_calls += 1
        if asset_type == "COLLATERAL":
            return SimpleNamespace(balance=self.balance, allowances=self.allowances)
        return SimpleNamespace(balance=self.conditional.get(asset_id, 0), allowances={})

    def get_order_book(self, asset_id):
        self.book_calls += 1
        level = SimpleNamespace(price="0.55", size="100")
        return SimpleNamespace(asks=[level])

    def place_market_order(self, asset_id, side, amount, max_price, order_type):
        self.orders.append(
            {"asset_id": asset_id, "side": side, "amount": amount,
             "max_price": max_price, "order_type": order_type}
        )
        return self.response

    def get_order(self, order_id):
        return SimpleNamespace(**self.order) if isinstance(self.order, dict) else self.order

    def cancel_all(self):
        return {"canceled": []}

    def redeem_positions(self, **kwargs):
        self.redeemed.append(kwargs)
        return SimpleNamespace(wait=lambda: "0xTX")


class FakeMarkets:
    def fetch_market(self, slug):
        return Market(slug=slug, condition_id="0xcond", outcomes=["Up", "Down"], token_ids=["11", "22"])


class TestParseFill(unittest.TestCase):
    def test_sdk_accepted_order(self):
        # SDK mengembalikan satuan token, bukan satuan dasar 6 desimal.
        self.assertEqual(parse_fill(accepted()), (5.0, 10.0))
        self.assertEqual(parse_fill(accepted(making="1.0445", taking="9.0909")), (1.0445, 9.0909))

    def test_raw_dict(self):
        self.assertEqual(
            parse_fill({"status": "matched", "makingAmount": "5000000", "takingAmount": "10000000"}),
            (5.0, 10.0),
        )

    def test_not_filled(self):
        self.assertIsNone(parse_fill({"status": "live"}))
        self.assertIsNone(parse_fill({}))
        self.assertIsNone(parse_fill("bukan dict"))
        self.assertIsNone(parse_fill(accepted(making="0", taking="0")))
        self.assertIsNone(parse_fill(rejected()))

    def test_reject_reason(self):
        self.assertIn("fok_not_filled", reject_reason(rejected()))


class TestFitOrderAmounts(unittest.TestCase):
    def test_finds_pair_with_taker_at_most_4_decimals(self):
        amount, price = fit_order_amounts(1.0, 0.60, 0.40, 0.001)
        self.assertAlmostEqual(amount, 1.0)
        self.assertAlmostEqual(price, 0.5)
        taker = Decimal(str(amount)) / Decimal(str(price))
        self.assertEqual(taker, taker.quantize(Decimal("0.0001")))

    def test_never_below_min_order_amount(self):
        # $1 @ 0.60 tidak valid (taker 5 desimal) dan $0.99 ditolak exchange
        # (min $1) -> tidak ada kombinasi valid, bot harus menunggu.
        self.assertIsNone(fit_order_amounts(1.0, 0.60, 0.505, 0.001))

    def test_keeps_pair_that_is_already_valid(self):
        self.assertEqual(fit_order_amounts(1.0, 0.5, 0.4, 0.001), (1.0, 0.5))

    def test_prefers_highest_price(self):
        # Dengan min amount di bawah stake: 0.99 @ 0.60 lebih baik dari 1.00 @ 0.50.
        amount, price = fit_order_amounts(1.0, 0.60, 0.435, 0.001, min_amount=0.5)
        self.assertAlmostEqual(price, 0.60)
        self.assertAlmostEqual(amount, 0.99)


class TestFloorToTick(unittest.TestCase):
    def test_rounds_down(self):
        self.assertAlmostEqual(floor_to_tick(0.556), 0.55)
        self.assertAlmostEqual(floor_to_tick(0.55), 0.55)
        self.assertAlmostEqual(floor_to_tick(0.55000000001), 0.55)

    def test_finer_tick(self):
        self.assertAlmostEqual(floor_to_tick(0.5559, 0.001), 0.555)

    def test_ceil_never_undercuts_ask(self):
        self.assertAlmostEqual(ceil_to_tick(0.5499999), 0.55)
        self.assertAlmostEqual(ceil_to_tick(0.55), 0.55)
        self.assertAlmostEqual(ceil_to_tick(0.551), 0.56)


class TestLiveBroker(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient()
        self.broker = LiveBroker(
            LiveLimits(max_stake=5), client=self.client, market_client=FakeMarkets()
        )

    def test_preflight(self):
        info = self.broker.preflight()
        self.assertEqual(info["address"], "0xABC")
        self.assertAlmostEqual(info["collateral_usdc"], 50.0)
        self.assertTrue(info["ready"])

    def test_preflight_not_ready_without_balance(self):
        broker = LiveBroker(LiveLimits(max_stake=5), client=FakeClient(balance=1_000_000))
        self.assertFalse(broker.preflight()["ready"])

    def test_buy_respects_max_stake(self):
        with self.assertRaises(LiveError):
            self.broker.buy("11", 6.0, 0.5)

    def test_buy_rejects_invalid_price(self):
        with self.assertRaises(LiveError):
            self.broker.buy("11", 1.0, 1.0)

    def test_best_ask_floors_to_tick(self):
        class Book(FakeClient):
            def get_order_book(self, asset_id):
                level = SimpleNamespace(price="0.556", size="10")
                return SimpleNamespace(asks=[level], tick_size="0.01")

        broker = LiveBroker(LiveLimits(), client=Book(), market_client=FakeMarkets())
        self.assertAlmostEqual(broker.best_ask("11"), 0.55)

    def test_buy_rounds_max_price_up(self):
        self.broker.buy("11", 1.0, 0.5499999)
        self.assertAlmostEqual(self.client.orders[-1]["max_price"], 0.55)

    def test_buy_fits_amounts_on_fine_tick(self):
        # Tick 0.001: SDK akan membulatkan taker ke 5 desimal; amount disesuaikan.
        self.broker.buy("11", 1.0, 0.60, floor_price=0.40, tick=0.001)
        sent = self.client.orders[-1]
        self.assertAlmostEqual(sent["amount"], 1.0)
        self.assertAlmostEqual(sent["max_price"], 0.5)
        taker = Decimal(str(sent["amount"])) / Decimal(str(sent["max_price"]))
        self.assertEqual(taker, taker.quantize(Decimal("0.0001")))

    def test_buy_waits_when_no_valid_amount(self):
        # $1 tidak bisa dipasang di harga ≥ 0.505 tanpa melanggar min $1.
        with self.assertRaises(LiveWaiting):
            self.broker.buy("11", 1.0, 0.60, floor_price=0.505, tick=0.001)
        self.assertEqual(self.client.orders, [])

    def test_buy_keeps_amount_on_coarse_tick(self):
        self.broker.buy("11", 1.0, 0.60, floor_price=0.505, tick=0.01)
        self.assertEqual(self.client.orders[-1]["amount"], 1.0)

    def test_no_match_is_classified_as_no_fill(self):
        from polymarket import PolymarketError

        class NoMatch(FakeClient):
            def place_market_order(self, **kw):
                raise PolymarketError(
                    "no orders found to match with FAK order. FAK orders are "
                    "partially filled or killed if no match is found."
                )

        broker = LiveBroker(LiveLimits(), client=NoMatch())
        with self.assertRaises(LiveNoFill):
            broker.buy("11", 1.0, 0.55)

    def test_buy_places_order(self):
        self.broker.buy("11", 2.0, 0.55)
        sent = self.client.orders[-1]
        self.assertEqual(sent["asset_id"], "11")
        self.assertEqual(sent["side"], "BUY")
        self.assertEqual(sent["amount"], 2.0)
        self.assertEqual(sent["order_type"], "FAK")

    def test_buy_rejected_raises(self):
        broker = LiveBroker(LiveLimits(), client=FakeClient(response=rejected()))
        with self.assertRaises(LiveError):
            broker.buy("11", 1.0, 0.5)

    def test_cancel_orphan_orders(self):
        self.client.open_orders = [SimpleNamespace(id="keep"), SimpleNamespace(id="orphan")]
        cancelled = self.broker.cancel_orphan_orders({"keep"})
        self.assertEqual(cancelled, ["orphan"])
        self.assertEqual(self.client.cancelled, ["orphan"])

    def test_market_snapshot_reports_depth(self):
        ask, tick, depth = self.broker.market_snapshot("11", 0.6)
        self.assertAlmostEqual(ask, 0.55)
        self.assertAlmostEqual(tick, 0.01)
        self.assertAlmostEqual(depth, 100.0)
        _ask, _tick, no_depth = self.broker.market_snapshot("11", 0.5)
        self.assertAlmostEqual(no_depth, 0.0)

    def test_token_for(self):
        self.assertEqual(self.broker.token_for("m1", "Up"), "11")
        self.assertEqual(self.broker.token_for("m1", "Down"), "22")


class TestLiveRiskGroup(unittest.TestCase):
    def test_aggregate_daily_loss_blocks_other_strategy(self):
        from btc_updown.live import LiveRiskGroup

        limits = LiveLimits(max_stake=5, max_daily_loss=3, max_open_positions=10)
        broker = LiveBroker(limits, client=FakeClient(), market_client=FakeMarkets())
        e1 = LiveEngine(broker, ":memory:", 100.0, "A", limits)
        e2 = LiveEngine(broker, ":memory:", 100.0, "B", limits)
        group = LiveRiskGroup(limits.max_daily_loss)
        for e in (e1, e2):
            e.risk = group
            group.register(e)
        e1.open_position("m1", "Up", 0.5, 5.0)
        e1.settle("m1", "Down")
        with self.assertRaises(ValueError):
            e2.guard(1.0)

    def test_reconcile_aggregates_accounts(self):
        from btc_updown.live import LiveRiskGroup

        limits = LiveLimits(max_stake=5, max_open_positions=10)
        client = FakeClient()
        broker = LiveBroker(limits, client=client, market_client=FakeMarkets())
        e1 = LiveEngine(broker, ":memory:", 100.0, "A", limits)
        e2 = LiveEngine(broker, ":memory:", 100.0, "B", limits)
        group = LiveRiskGroup(limits.max_daily_loss)
        for e in (e1, e2):
            e.risk = group
            group.register(e)
        e1.open_position("m1", "Up", 0.5, 5.0)
        e2.open_position("m1", "Up", 0.5, 5.0)
        client.conditional["11"] = 20_000_000  # 10 + 10 shares
        info = e1.reconcile()
        self.assertEqual(info["mismatches"], [])
        self.assertAlmostEqual(info["cash_ledger"], 190.0)

    def test_aggregate_open_positions(self):
        from btc_updown.live import LiveRiskGroup

        limits = LiveLimits(max_stake=5, max_open_positions=1)
        broker = LiveBroker(limits, client=FakeClient(), market_client=FakeMarkets())
        e1 = LiveEngine(broker, ":memory:", 100.0, "A", limits)
        e2 = LiveEngine(broker, ":memory:", 100.0, "B", limits)
        group = LiveRiskGroup(limits.max_daily_loss)
        for e in (e1, e2):
            e.risk = group
            group.register(e)
        e1.open_position("m1", "Up", 0.5, 5.0)
        with self.assertRaises(ValueError):
            e2.guard(1.0)


class TestLiveEngine(unittest.TestCase):
    def make(self, client=None, limits=None, auto_redeem=False):
        client = client or FakeClient()
        limits = limits or LiveLimits(max_stake=5)
        broker = LiveBroker(limits, client=client, market_client=FakeMarkets())
        engine = LiveEngine(broker, ":memory:", 100.0, "L", limits, auto_redeem=auto_redeem)
        return client, engine

    def test_entry_stake_is_capped(self):
        # Regresi: stake paper 10 tidak boleh memblokir akun live berbatas 1.
        _client, engine = self.make(limits=LiveLimits(max_stake=1))
        self.assertEqual(engine.entry_stake(10.0), 1.0)
        self.assertEqual(engine.entry_stake(0.5), 0.5)

    def test_records_actual_fill(self):
        _client, engine = self.make()
        pid = engine.open_position("m1", "Up", 0.55, 5.0)
        self.assertIsNotNone(pid)
        pos = engine.position_for("m1")
        self.assertEqual(pos["status"], "OPEN")
        self.assertAlmostEqual(pos["shares"], 10.0)
        self.assertAlmostEqual(pos["odds"], 0.5)
        self.assertAlmostEqual(engine.balance(), 95.0)

    def test_no_second_position_same_market(self):
        _client, engine = self.make()
        engine.open_position("m1", "Up", 0.55, 5.0)
        self.assertIsNone(engine.open_position("m1", "Up", 0.55, 5.0))

    def test_max_open_positions(self):
        _client, engine = self.make(limits=LiveLimits(max_stake=5, max_open_positions=1))
        engine.open_position("m1", "Up", 0.55, 5.0)
        with self.assertRaises(ValueError):
            engine.open_position("m2", "Up", 0.55, 5.0)

    def test_daily_loss_limit_blocks(self):
        _client, engine = self.make(limits=LiveLimits(max_stake=5, max_daily_loss=3))
        engine.open_position("m1", "Up", 0.5, 5.0)
        engine.settle("m1", "Down")
        self.assertLessEqual(engine.daily_stats(1)[0]["pnl"], -5)
        with self.assertRaises(ValueError):
            engine.open_position("m2", "Up", 0.5, 5.0)

    def test_reconcile_matches_onchain_shares(self):
        client, engine = self.make()
        engine.open_position("m1", "Up", 0.5, 5.0)
        client.conditional["11"] = 10_000_000
        info = engine.reconcile()
        self.assertEqual(info["checked"], 1)
        self.assertEqual(info["mismatches"], [])

    def test_reconcile_detects_mismatch(self):
        client, engine = self.make()
        engine.open_position("m1", "Up", 0.5, 5.0)
        client.conditional["11"] = 7_000_000
        info = engine.reconcile()
        self.assertEqual(len(info["mismatches"]), 1)
        self.assertAlmostEqual(info["mismatches"][0]["onchain"], 7.0)

    def test_redeem_disabled_by_default(self):
        _client, engine = self.make()
        self.assertIsNone(engine.redeem(FakeMarkets().fetch_market("m1")))

    def test_redeem_via_sdk_uses_winning_position_id(self):
        client, engine = self.make(auto_redeem=True)
        engine.open_position("m1", "Up", 0.5, 5.0)
        engine.settle("m1", "Up")
        market = FakeMarkets().fetch_market("m1")
        market.resolved_outcome = "Up"
        out = engine.redeem(market)
        self.assertEqual(out["status"], "sent")
        self.assertEqual(client.redeemed, [{"position_id": "11"}])

    def test_redeem_already_auto_redeemed_is_quiet(self):
        from polymarket import UserInputError

        class NoBalance(FakeClient):
            def redeem_positions(self, **kw):
                raise UserInputError("Position has no balance to redeem")

        client, engine = self.make(client=NoBalance(), auto_redeem=True)
        engine.open_position("m1", "Up", 0.5, 5.0)
        engine.settle("m1", "Up")
        market = FakeMarkets().fetch_market("m1")
        market.resolved_outcome = "Up"
        out = engine.redeem(market)
        self.assertEqual(out["status"], "nothing-to-redeem")

    def test_fee_formula_when_balance_read_is_stale(self):
        _client, engine = self.make()
        engine.open_position("m1", "Up", 0.5, 5.0, fee_rate=0.05)
        pos = engine.position_for("m1")
        expected = pos["shares"] * 0.05 * pos["odds"] * (1 - pos["odds"])
        self.assertAlmostEqual(pos["fee"], expected, places=6)

    def test_redeem_skips_lost_position(self):
        client, engine = self.make(auto_redeem=True)
        engine.open_position("m1", "Up", 0.5, 5.0)
        engine.settle("m1", "Down")
        market = FakeMarkets().fetch_market("m1")
        market.resolved_outcome = "Down"
        self.assertIsNone(engine.redeem(market))
        self.assertEqual(client.redeemed, [])

    def test_waits_without_ordering_when_depth_too_small(self):
        class Thin(FakeClient):
            def get_order_book(self, asset_id):
                level = SimpleNamespace(price="0.55", size="0.5")
                return SimpleNamespace(asks=[level], tick_size="0.01")

        client = Thin()
        _c, engine = self.make(client=client)
        with self.assertRaises(LiveWaiting):
            engine.open_position("m1", "Up", 0.55, 5.0, max_price=0.6)
        self.assertEqual(client.orders, [])  # tidak ada order terkirim
        self.assertEqual(engine.position_for("m1")["status"], "WAITING")

    def test_failed_order_can_retry_same_market(self):
        client = FakeClient(response=rejected())
        _c, engine = self.make(client=client)
        with self.assertRaises(LiveError):
            engine.open_position("m1", "Up", 0.55, 5.0)
        self.assertEqual(engine.position_for("m1")["status"], "FAILED")
        client.response = accepted()
        self.assertIsNotNone(engine.open_position("m1", "Up", 0.55, 5.0))
        self.assertEqual(engine.position_for("m1")["status"], "OPEN")

    def test_orders_at_strategy_cap(self):
        # max_price order = batas strategi, bukan ask yang diamati.
        client, engine = self.make()
        engine.open_position("m1", "Up", 0.55, 5.0, max_price=0.60)
        self.assertAlmostEqual(client.orders[-1]["max_price"], 0.60)

    def test_cap_is_clamped_below_one(self):
        client, engine = self.make()
        engine.open_position("m1", "Up", 0.55, 5.0, max_price=1.01)
        self.assertAlmostEqual(client.orders[-1]["max_price"], 0.99)

    def test_uses_token_from_bot(self):
        class NoGamma(FakeMarkets):
            def fetch_market(self, slug):
                raise AssertionError("token_for tidak boleh dipanggil")

        client = FakeClient()
        broker = LiveBroker(LiveLimits(max_stake=5), client=client, market_client=NoGamma())
        engine = LiveEngine(broker, ":memory:", 100.0, "L", broker.limits)
        engine.open_position("m1", "Up", 0.55, 5.0, token="22")
        self.assertEqual(client.orders[-1]["asset_id"], "22")

    def test_no_fill_marks_failed_and_raises_no_fill(self):
        class NoBook(FakeClient):
            def place_market_order(self, **kw):
                raise LiveNoFill("no orders found to match")

        _c, engine = self.make(client=NoBook())
        with self.assertRaises(LiveNoFill):
            engine.open_position("m1", "Up", 0.55, 5.0, max_price=0.60)
        self.assertEqual(engine.position_for("m1")["status"], "FAILED")

    def test_warm_market_signs_once_per_market(self):
        client = FakeClient()
        _c, engine = self.make(client=client)
        market = Market(slug="m1", token_ids=["11", "22"], outcomes=["Up", "Down"])
        engine.warm_market(market)
        engine.warm_market(market)
        self.assertEqual(len(client.warmed), 2)  # sekali per token

    def test_keepalive_reads_balance(self):
        client = FakeClient()
        _c, engine = self.make(client=client)
        engine.keepalive()
        self.assertEqual(client.balance_calls, 1)

    def test_unverified_fill_keeps_row_for_reconcile(self):
        client = FakeClient(
            response=SimpleNamespace(ok=True, order_id="x", making_amount=None, taking_amount=None)
        )
        client.order = {"size_matched": "0", "price": "0"}
        _c, engine = self.make(client=client)
        with self.assertRaises(ValueError):
            engine.open_position("m1", "Up", 0.55, 5.0)
        self.assertEqual(engine.position_for("m1")["status"], "UNVERIFIED")

    def test_fill_from_order_fallback(self):
        client = FakeClient(
            response=SimpleNamespace(ok=True, order_id="x", making_amount=None, taking_amount=None)
        )
        client.order = {"size_matched": "10", "price": "0.5"}
        _c, engine = self.make(client=client)
        pid = engine.open_position("m1", "Up", 0.55, 5.0)
        self.assertIsNotNone(pid)
        self.assertAlmostEqual(engine.position_for("m1")["shares"], 10.0)

    def test_failed_order_marks_failed(self):
        class Boom(FakeClient):
            def place_market_order(self, **kw):
                raise RuntimeError("clob down")

        _c, engine = self.make(client=Boom())
        with self.assertRaises(RuntimeError):
            engine.open_position("m1", "Up", 0.55, 5.0)
        self.assertEqual(engine.position_for("m1")["status"], "FAILED")

    def test_snapshot_fast_path_skips_sdk_book(self):
        client, engine = self.make()
        engine.open_position(
            "m1", "Up", 0.55, 5.0, max_price=0.60, snapshot=(0.55, 0.001, 100.0)
        )
        self.assertEqual(client.book_calls, 0)
        self.assertEqual(len(client.orders), 1)
        self.assertEqual(client.orders[-1]["max_price"], 0.60)

    def test_snapshot_cache_shared_between_engines(self):
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "live.db")
            client = FakeClient()
            limits = LiveLimits(max_stake=5)
            broker = LiveBroker(limits, client=client, market_client=FakeMarkets())
            e1 = LiveEngine(broker, db, 100.0, "LIVE", limits, strategy="S1")
            e2 = LiveEngine(broker, db, 100.0, "LIVE", limits, strategy="S2")
            cache = {}
            try:
                e1.open_position("m1", "Up", 0.55, 5.0, max_price=0.60, snapshot_cache=cache)
                e2.open_position("m2", "Up", 0.55, 5.0, max_price=0.60, snapshot_cache=cache)
                self.assertEqual(client.book_calls, 1)
                self.assertEqual(len(client.orders), 2)
            finally:
                e1.close()
                e2.close()


class TestSharedLiveAccount(unittest.TestCase):
    def test_one_account_full_balance_and_per_strategy_stats(self):
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "live.db")
            client = FakeClient(balance=50_000_000)
            limits = LiveLimits(max_stake=5, max_open_positions=10, max_daily_loss=25)
            broker = LiveBroker(limits, client=client, market_client=FakeMarkets())
            e1 = LiveEngine(broker, db, 50.0, "LIVE", limits, strategy="S1")
            e2 = LiveEngine(broker, db, 50.0, "LIVE", limits, strategy="S2")
            try:
                self.assertEqual(e1.accounts(), ["LIVE"])
                self.assertAlmostEqual(e1.balance(), 50.0)
                self.assertAlmostEqual(e2.balance(), 50.0)
                self.assertAlmostEqual(e1.start_balance(), 50.0)
                self.assertAlmostEqual(e2.start_balance(), 50.0)

                self.assertIsNotNone(e1.open_position("m1", "Up", 0.55, 5.0))
                # S2 tetap bisa entry market yang sama, bukan dianggap duplikat.
                self.assertIsNotNone(e2.open_position("m1", "Down", 0.55, 5.0))
                self.assertAlmostEqual(e1.balance(), 40.0)
                self.assertAlmostEqual(e2.balance(), 40.0)

                e1.settle("m1", "Up")
                st1, st2 = e1.stats(), e2.stats()
                self.assertEqual((st1["wins"], st1["losses"]), (1, 0))
                self.assertEqual((st2["wins"], st2["losses"]), (0, 0))
                self.assertEqual(e2.position_for("m1")["status"], "OPEN")
                self.assertAlmostEqual(st1["pnl"], 5.0)
                self.assertAlmostEqual(st2["pnl"], 0.0)
            finally:
                e1.close()
                e2.close()


class TestRunLiveSingleAccount(unittest.TestCase):
    def test_run_live_creates_one_account_with_full_balance(self):
        import os
        import tempfile
        from unittest import mock

        from btc_updown.cli import run_live
        from btc_updown.config import Config
        from btc_updown.strategy import StrategySpec

        captured = []

        class FakeBroker:
            def __init__(self, limits):
                self.limits = limits
                self.client = SimpleNamespace(setup_trading_approvals=lambda: None)

            def preflight(self):
                return {
                    "address": "0xABC",
                    "collateral_usdc": 50.0,
                    "allowances": {"0xEX": 1e18},
                    "allowance_usdc": 1e18,
                    "ready": True,
                    "max_stake": 1.0,
                }

            def collateral_balance(self):
                return 50.0

            def cancel_orphan_orders(self, known):
                return []

        class FakeBot:
            def __init__(self, cfg, tg=None, runtimes=None, verbose=False,
                         settings_path="config.yaml", listen_commands=True):
                self.runtimes = runtimes or []
                self.tg = tg
                captured.append(self)

            def log(self, *args):
                pass

            def run(self):
                pass

        class FakeTg:
            def __init__(self):
                self.sent = []

            def send(self, text):
                self.sent.append(text)
                return True

        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "live.db")
            cfg = Config(
                live_enabled=True,
                live_max_stake=1.0,
                live_max_daily_loss=5.0,
                live_max_open_positions=5,
                db_path=db,
                strategy_specs=(
                    StrategySpec("S1", 20, 2.0, "breakout", 0.60),
                    StrategySpec("S2", 20, 2.0, "breakout", 0.60),
                ),
            )
            args = SimpleNamespace(
                setup_session=False, live_check=False, live_setup=False,
                verbose=False, config="config.yaml", no_commands=True,
            )
            tg = FakeTg()
            with mock.patch("btc_updown.live.LiveBroker", FakeBroker), \
                    mock.patch("btc_updown.cli.Bot", FakeBot):
                code = run_live(cfg, tg, args)
            self.assertEqual(code, 0)
            self.assertEqual(len(captured), 1)
            runtimes = captured[0].runtimes
            self.assertEqual([rt.spec.name for rt in runtimes], ["S1", "S2"])
            try:
                for rt in runtimes:
                    self.assertEqual(rt.engine.account, "LIVE")
                    self.assertAlmostEqual(rt.engine.balance(), 50.0)
                    self.assertAlmostEqual(rt.engine.start_balance(), 50.0)
                self.assertEqual(runtimes[0].engine.accounts(), ["LIVE"])
                self.assertEqual(
                    {rt.engine.strategy for rt in runtimes}, {"S1", "S2"}
                )
            finally:
                for rt in runtimes:
                    rt.engine.close()
            self.assertTrue(any("LIVE TRADING AKTIF" in m for m in tg.sent))


if __name__ == "__main__":
    unittest.main()
