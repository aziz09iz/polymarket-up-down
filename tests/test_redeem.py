"""Unit test redeem on-chain dengan RPC tiruan (tanpa network)."""

import os
import unittest
from unittest import mock

from btc_updown.models import Market
from btc_updown.redeem import (
    CTF_ADDRESS,
    RedeemError,
    Redeemer,
    approve_usdc,
    position_balance,
    redeem_calldata,
    usdc_allowance,
)

try:
    from eth_account import Account

    ETH_AVAILABLE = True
except ImportError:  # pragma: no cover - tergantung environment
    Account = None
    ETH_AVAILABLE = False


class FakeRPC:
    def __init__(self, balances=None):
        self.balances = balances or {}
        self.sent = []

    def eth_call(self, to, data):
        position = int(data[-64:], 16)
        return hex(self.balances.get(str(position), 0))

    def chain_id(self):
        return 137

    def nonce(self, address):
        return 7

    def gas_price(self):
        return 30_000_000_000

    def estimate_gas(self, tx):
        return 100_000

    def send_raw(self, raw):
        self.sent.append(raw)
        return "0x" + "ab" * 32


KEY = Account.create().key.hex() if ETH_AVAILABLE else ""
ADDRESS = Account.from_key(KEY).address if ETH_AVAILABLE else ""


class AllowanceRPC:
    def __init__(self, value):
        self.value = value

    def eth_call(self, to, data):
        return hex(self.value)

    def estimate_gas(self, tx):
        return 70_000


def make_market(resolved="Up", condition="0x" + "11" * 32):
    return Market(
        slug="btc-updown-5m-test",
        condition_id=condition,
        outcomes=["Up", "Down"],
        token_ids=["111", "222"],
        resolved_outcome=resolved,
    )


@unittest.skipUnless(ETH_AVAILABLE, "butuh py-clob-client / eth-account")
class TestRedeem(unittest.TestCase):
    def test_calldata_contains_condition(self):
        data = redeem_calldata("0x" + "11" * 32)
        self.assertTrue(data.startswith("0x"))
        self.assertIn("11" * 32, data)
        self.assertGreater(len(data), 10 + 64 * 4)

    def test_position_balance(self):
        rpc = FakeRPC({"111": 10})
        self.assertEqual(position_balance(rpc, ADDRESS, "111"), 10)
        self.assertEqual(position_balance(rpc, ADDRESS, "999"), 0)

    def test_check(self):
        info = Redeemer(rpc=FakeRPC({"111": 10}), private_key=KEY).check(make_market())
        self.assertEqual(info.balances["Up"], 10)
        self.assertTrue(info.redeemable)

    def test_nothing_to_redeem(self):
        out = Redeemer(rpc=FakeRPC(), private_key=KEY).redeem(make_market())
        self.assertEqual(out["status"], "nothing-to-redeem")

    def test_dry_run_does_not_send(self):
        rpc = FakeRPC({"111": 10})
        out = Redeemer(rpc=rpc, private_key=KEY).redeem(make_market(), dry_run=True)
        self.assertEqual(out["status"], "dry-run")
        self.assertEqual(rpc.sent, [])

    def test_sends_signed_transaction(self):
        rpc = FakeRPC({"111": 10})
        out = Redeemer(rpc=rpc, private_key=KEY).redeem(make_market(), dry_run=False)
        self.assertEqual(out["status"], "sent")
        self.assertEqual(len(rpc.sent), 1)
        raw_hex = rpc.sent[0]
        raw = bytes.fromhex(raw_hex[2:] if raw_hex.startswith("0x") else raw_hex)
        self.assertEqual(Account.recover_transaction(raw), ADDRESS)
        self.assertIn(CTF_ADDRESS.lower()[2:], raw_hex.lower())

    def test_unresolved_market_rejected(self):
        with self.assertRaises(RedeemError):
            Redeemer(rpc=FakeRPC({"111": 10}), private_key=KEY).redeem(make_market(resolved=None))

    def test_proxy_dry_run(self):
        redeemer = Redeemer(rpc=FakeRPC({"111": 10}), private_key=KEY, signature_type=1, funder="0x" + "22" * 20)
        out = redeemer.redeem(make_market(), dry_run=True)
        self.assertEqual(out["status"], "dry-run")
        self.assertEqual(out["via"], "relayer")
        self.assertEqual(out["owner"], "0x" + "22" * 20)

    def test_proxy_redeem_requires_builder_creds(self):
        redeemer = Redeemer(rpc=FakeRPC({"111": 10}), private_key=KEY, signature_type=1, funder="0x" + "22" * 20)
        env = {"BUILDER_API_KEY": "", "BUILDER_API_SECRET": "", "BUILDER_API_PASSPHRASE": ""}
        with mock.patch.dict(os.environ, env):
            with self.assertRaises(RedeemError):
                redeemer.redeem(make_market(), dry_run=False)

    def test_rpc_failover_to_backup(self):
        from btc_updown.redeem import PolygonRPC

        calls = []

        def fake_post(url, payload, timeout=20):
            calls.append(url)
            if "primary" in url:
                raise OSError("connection reset")
            return {"jsonrpc": "2.0", "id": payload["id"], "result": "0x89"}

        env = {"POLYGON_RPC_URL": "https://primary.invalid", "POLYGON_RPC_URL_2": "https://backup.invalid"}
        with mock.patch.dict(os.environ, env), mock.patch("btc_updown.redeem.post_json", fake_post):
            self.assertEqual(PolygonRPC().chain_id(), 137)
        self.assertEqual(calls, ["https://primary.invalid", "https://backup.invalid"])

    def test_rpc_all_endpoints_fail(self):
        from btc_updown.redeem import PolygonRPC

        def fake_post(url, payload, timeout=20):
            raise OSError("down")

        env = {"POLYGON_RPC_URL": "https://a.invalid", "POLYGON_RPC_URL_2": "https://b.invalid"}
        with mock.patch.dict(os.environ, env), mock.patch("btc_updown.redeem.post_json", fake_post):
            with self.assertRaises(RedeemError):
                PolygonRPC().chain_id()

    def test_usdc_allowance(self):
        self.assertEqual(usdc_allowance(AllowanceRPC(5_000_000), ADDRESS, "0x" + "33" * 20), 5_000_000)

    def test_approve_already_enough(self):
        out = approve_usdc(AllowanceRPC(50_000_000), KEY, "0x" + "33" * 20, 25)
        self.assertEqual(out["status"], "already-approved")

    def test_approve_dry_run(self):
        out = approve_usdc(AllowanceRPC(0), KEY, "0x" + "33" * 20, 25, dry_run=True)
        self.assertEqual(out["status"], "dry-run")
        self.assertEqual(out["amount"], 25)

    def test_approve_sends_transaction(self):
        rpc = FakeRPC({})
        out = approve_usdc(rpc, KEY, "0x" + "33" * 20, 25, dry_run=False)
        self.assertEqual(out["status"], "sent")
        raw = bytes.fromhex(rpc.sent[0][2:] if rpc.sent[0].startswith("0x") else rpc.sent[0])
        self.assertEqual(Account.recover_transaction(raw), ADDRESS)

    def test_missing_private_key(self):
        with self.assertRaises(RedeemError):
            Redeemer(rpc=FakeRPC(), private_key="").address


if __name__ == "__main__":
    unittest.main()
