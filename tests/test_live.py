"""Unit test lapisan live dengan klien tiruan (tanpa network)."""

import unittest

from btc_updown.live import LiveBroker, LiveEngine, LiveError, LiveLimits, parse_fill
from btc_updown.models import Market


class FakeClient:
    def __init__(self):
        self.orders = []

    def get_address(self):
        return "0xABC"

    def get_balance_allowance(self, params=None):
        return {"balance": "50000000"}  # 50 USDC

    def get_fee_rate_bps(self, token):
        return 0

    def create_market_order(self, args):
        return {"args": args}

    def post_order(self, signed, order_type):
        self.orders.append((signed, order_type))
        # 5 USDC dibelanjakan, dapat 10 shares -> harga efektif 0.50
        return {"status": "matched", "makingAmount": "5000000", "takingAmount": "10000000"}

    def cancel_all(self):
        return {"canceled": []}

    def get_order_book(self, token):
        level = type("Level", (), {"price": "0.55", "size": "100"})()
        return type("Book", (), {"asks": [level]})()

    def get_order(self, order_id):
        return {}

    def get_neg_risk(self, token):
        return False

    def get_exchange_address(self):
        return "0x" + "33" * 20


class FakeMarkets:
    def fetch_market(self, slug):
        return Market(slug=slug, outcomes=["Up", "Down"], token_ids=["11", "22"])


class TestParseFill(unittest.TestCase):
    def test_valid_fill(self):
        self.assertEqual(
            parse_fill({"status": "matched", "makingAmount": "5000000", "takingAmount": "10000000"}),
            (5.0, 10.0),
        )

    def test_not_filled(self):
        self.assertIsNone(parse_fill({"status": "live"}))
        self.assertIsNone(parse_fill({}))
        self.assertIsNone(parse_fill("bukan dict"))
        self.assertIsNone(parse_fill({"status": "matched", "makingAmount": "0", "takingAmount": "0"}))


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

    def test_buy_respects_max_stake(self):
        with self.assertRaises(LiveError):
            self.broker.buy("11", 10.0, 0.5)

    def test_buy_places_order(self):
        resp = self.broker.buy("11", 5.0, 0.5)
        self.assertEqual(resp["status"], "matched")
        self.assertEqual(len(self.client.orders), 1)

    def test_token_for(self):
        self.assertEqual(self.broker.token_for("m1", "Up"), "11")
        self.assertEqual(self.broker.token_for("m1", "Down"), "22")


class FakeRPC:
    def __init__(self, balance):
        self.balance = balance

    def eth_call(self, to, data):
        return hex(self.balance)

    def estimate_gas(self, tx):
        return 70_000


class FakeRedeemer:
    owner = "0x" + "ab" * 20

    def __init__(self, balance):
        self.rpc = FakeRPC(balance)


class TestLiveEngine(unittest.TestCase):
    def setUp(self):
        self.broker = LiveBroker(
            LiveLimits(max_stake=5, max_daily_loss=25, max_open_positions=1),
            client=FakeClient(),
            market_client=FakeMarkets(),
        )
        self.engine = LiveEngine(self.broker, ":memory:", 1000.0, "LIVE test")

    def tearDown(self):
        self.engine.close()

    def test_records_actual_fill(self):
        pid = self.engine.open_position("m1", "Up", 0.55, 5.0)
        self.assertIsNotNone(pid)
        pos = self.engine.position_for("m1")
        self.assertAlmostEqual(pos["odds"], 0.50)  # 5 USDC / 10 shares
        self.assertAlmostEqual(pos["stake"], 5.0)
        self.assertAlmostEqual(self.engine.balance(), 995.0)

    def test_max_open_positions(self):
        self.engine.open_position("m1", "Up", 0.55, 5.0)
        with self.assertRaises(ValueError):
            self.engine.open_position("m2", "Up", 0.55, 5.0)

    def test_daily_loss_limit_blocks(self):
        for i in range(5):  # 5 x rugi $5 = -25
            self.engine.open_position(f"m{i}", "Up", 0.5, 5.0)
            self.engine.settle(f"m{i}", "Down")
        self.assertLessEqual(sum(r["pnl"] for r in self.engine.daily_stats(1)), -25)
        with self.assertRaises(ValueError):
            self.engine.open_position("m-next", "Up", 0.5, 5.0)


    def test_reconcile_matches_onchain_shares(self):
        engine = LiveEngine(
            self.broker, ":memory:", 1000.0, "L", self.broker.limits,
            redeemer=FakeRedeemer(10_000_000), auto_redeem=True,
        )
        try:
            engine.open_position("m1", "Up", 0.55, 5.0)  # 10 shares
            info = engine.reconcile()
            self.assertEqual(info["checked"], 1)
            self.assertEqual(info["mismatches"], [])
        finally:
            engine.close()

    def test_reconcile_detects_mismatch(self):
        engine = LiveEngine(
            self.broker, ":memory:", 1000.0, "L", self.broker.limits,
            redeemer=FakeRedeemer(5_000_000), auto_redeem=True,
        )
        try:
            engine.open_position("m1", "Up", 0.55, 5.0)  # ledger 10 shares
            info = engine.reconcile()
            self.assertEqual(len(info["mismatches"]), 1)
            self.assertEqual(info["mismatches"][0]["onchain"], 5.0)
            self.assertEqual(info["mismatches"][0]["ledger"], 10.0)
        finally:
            engine.close()

    def test_reconcile_requires_redeemer(self):
        with self.assertRaises(ValueError):
            self.engine.reconcile()

    def test_redeem_disabled_by_default(self):
        self.assertIsNone(self.engine.redeem(make_market()))

    def test_auto_reapprove_when_allowance_low(self):
        engine = LiveEngine(self.broker, ":memory:", 1000.0, "L")
        calls = []
        self.broker.collateral_allowance = lambda: 1.0
        self.broker.ensure_allowance = lambda **kw: calls.append(1) or {"status": "already-approved"}
        self.broker.wait_for_allowance = lambda target, timeout=120: 100.0
        try:
            engine.open_position("m1", "Up", 0.55, 5.0)
            self.assertEqual(calls, [1])
        finally:
            engine.close()

    def test_no_reapprove_when_allowance_enough(self):
        engine = LiveEngine(self.broker, ":memory:", 1000.0, "L")
        calls = []
        self.broker.collateral_allowance = lambda: 100.0
        self.broker.ensure_allowance = lambda **kw: calls.append(1) or {}
        try:
            engine.open_position("m1", "Up", 0.55, 5.0)
            self.assertEqual(calls, [])
        finally:
            engine.close()

    def test_ensure_allowance_dry_run(self):
        import os
        from unittest import mock

        with mock.patch.dict(os.environ, {"LIVE_PRIVATE_KEY": "0x" + "11" * 32}):
            out = self.broker.ensure_allowance(rpc=FakeRPC(0), dry_run=True)
        self.assertEqual(out["status"], "dry-run")
        self.assertEqual(out["spender"], "0x" + "33" * 20)

    def test_ensure_allowance_already_enough(self):
        import os
        from unittest import mock

        with mock.patch.dict(os.environ, {"LIVE_PRIVATE_KEY": "0x" + "11" * 32}):
            out = self.broker.ensure_allowance(rpc=FakeRPC(100_000_000), dry_run=True)
        self.assertEqual(out["status"], "already-approved")

    def test_unverified_fill_keeps_row_for_reconcile(self):
        broker = LiveBroker(LiveLimits(), client=UnverifiedClient(), market_client=FakeMarkets())
        engine = LiveEngine(broker, ":memory:", 1000.0, "L", broker.limits)
        try:
            with self.assertRaises(ValueError):
                engine.open_position("m1", "Up", 0.55, 5.0)
            pos = engine.position_for("m1")
            self.assertEqual(pos["status"], "UNVERIFIED")
            self.assertEqual(engine.balance(), 1000.0)  # belum dipotong
        finally:
            engine.close()

    def test_fill_from_order_fallback(self):
        broker = LiveBroker(LiveLimits(), client=OrderLookupClient(), market_client=FakeMarkets())
        engine = LiveEngine(broker, ":memory:", 1000.0, "L", broker.limits)
        try:
            pid = engine.open_position("m1", "Up", 0.55, 5.0)
            self.assertIsNotNone(pid)
            pos = engine.position_for("m1")
            self.assertEqual(pos["status"], "OPEN")
            self.assertAlmostEqual(pos["shares"], 10.0)
            self.assertAlmostEqual(pos["odds"], 0.5)
        finally:
            engine.close()

    def test_failed_order_marks_failed(self):
        broker = LiveBroker(LiveLimits(), client=BrokenOrderClient(), market_client=FakeMarkets())
        engine = LiveEngine(broker, ":memory:", 1000.0, "L", broker.limits)
        try:
            with self.assertRaises(RuntimeError):
                engine.open_position("m1", "Up", 0.55, 5.0)
            self.assertEqual(engine.position_for("m1")["status"], "FAILED")
        finally:
            engine.close()

    def test_negrisk_redeem_is_refused(self):
        broker = LiveBroker(LiveLimits(), client=NegRiskClient(), market_client=FakeMarkets())
        engine = LiveEngine(broker, ":memory:", 1000.0, "L", broker.limits,
                            redeemer=FakeRedeemer(10_000_000), auto_redeem=True)
        try:
            with self.assertRaises(ValueError):
                engine.redeem(make_market())
        finally:
            engine.close()


class UnverifiedClient(FakeClient):
    def post_order(self, signed, order_type):
        return {"status": "live", "orderID": "abc"}


class OrderLookupClient(FakeClient):
    def post_order(self, signed, order_type):
        return {"status": "live", "orderID": "abc"}

    def get_order(self, order_id):
        return {"size_matched": "10", "price": "0.5"}


class BrokenOrderClient(FakeClient):
    def post_order(self, signed, order_type):
        raise RuntimeError("order ditolak")


class NegRiskClient(FakeClient):
    def get_neg_risk(self, token):
        return True


def make_market(slug="btc-updown-5m-test"):
    return Market(slug=slug, condition_id="0x" + "11" * 32, outcomes=["Up", "Down"],
                  token_ids=["11", "22"], resolved_outcome="Up")


if __name__ == "__main__":
    unittest.main()
