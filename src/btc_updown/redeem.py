"""Redeem otomatis posisi market live yang sudah resolved (Polygon on-chain).

Hanya untuk wallet EOA (``live.signature_type: 0``) yang memegang posisi sendiri.
Proxy wallet (email/magic/browser) butuh relayer Polymarket dan belum didukung.

Alur: setelah market resolved dan posisi disettle di ledger, bot memanggil
ConditionalTokens.redeemPositions(...) sehingga shares yang menang ditukar
menjadi USDC kembali ke wallet.

Butuh paket ``eth_abi``/``eth_account``/``eth_utils`` (ikut terpasang bersama
``py-clob-client``). Default nonaktif: ``live.auto_redeem: false``.
"""

import os
from dataclasses import dataclass, field

from .feeds.http import HttpError, post_json
from .models import Market

try:  # pragma: no cover - tergantung environment
    from eth_abi import encode
    from eth_account import Account
    from eth_utils import keccak

    ETH_AVAILABLE = True
except ImportError:  # pragma: no cover
    encode = Account = keccak = None
    ETH_AVAILABLE = False

try:  # pragma: no cover - opsional, untuk proxy wallet
    from py_builder_relayer_client.client import RelayClient
    from py_builder_relayer_client.models import RelayerTxType, Transaction
    from py_builder_signing_sdk.config import BuilderConfig
    from py_builder_signing_sdk.sdk_types import BuilderApiKeyCreds

    RELAYER_AVAILABLE = True
except ImportError:  # pragma: no cover
    RelayClient = RelayerTxType = Transaction = BuilderConfig = BuilderApiKeyCreds = None
    RELAYER_AVAILABLE = False

CTF_ADDRESS = "0x4D97DCd97eC945f40cF65F87097ACe5EA0476045"  # ConditionalTokens (Polygon)
USDC_ADDRESS = "0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174"  # collateral USDC.e
DEFAULT_RPC = "https://polygon-bor-rpc.publicnode.com"
DEFAULT_RELAYER = "https://relayer-v2.polymarket.com"


class RedeemError(RuntimeError):
    pass


def _selector(signature: str) -> bytes:
    if not ETH_AVAILABLE:
        raise RedeemError("butuh paket eth (install py-clob-client)")
    return keccak(text=signature)[:4]


class PolygonRPC:
    """JSON-RPC minimal ke Polygon (tanpa web3), dengan endpoint backup."""

    def __init__(self, url: str | None = None, timeout: float = 20):
        primary = url or os.environ.get("POLYGON_RPC_URL") or DEFAULT_RPC
        backup = os.environ.get("POLYGON_RPC_URL_2") or ""
        self.urls = [u for u in (primary, backup) if u]
        self.url = self.urls[0]
        self.timeout = timeout
        self._id = 0

    def call(self, method: str, params: list):
        self._id += 1
        payload = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}
        errors = []
        for url in self.urls:
            try:
                resp = post_json(url, payload, timeout=self.timeout)
            except Exception as exc:  # noqa: BLE001 - coba endpoint berikutnya
                errors.append(f"{url}: {exc}")
                continue
            if not isinstance(resp, dict) or resp.get("error"):
                err = resp.get("error") if isinstance(resp, dict) else resp
                errors.append(f"{url}: RPC error {method}: {err}")
                continue
            self.url = url  # endpoint yang berhasil dipakai berikutnya
            return resp.get("result")
        raise RedeemError("RPC gagal di semua endpoint: " + " | ".join(errors))

    def eth_call(self, to: str, data: str):
        return self.call("eth_call", [{"to": to, "data": data}, "latest"])

    def chain_id(self) -> int:
        return int(self.call("eth_chainId", []), 16)

    def nonce(self, address: str) -> int:
        return int(self.call("eth_getTransactionCount", [address, "pending"]), 16)

    def gas_price(self) -> int:
        return int(self.call("eth_gasPrice", []), 16)

    def estimate_gas(self, tx: dict) -> int:
        return int(self.call("eth_estimateGas", [tx]), 16)

    def send_raw(self, raw_hex: str) -> str:
        return self.call("eth_sendRawTransaction", [raw_hex])


def position_balance(rpc, owner: str, position_id: str) -> int:
    """Saldo share on-chain (ERC1155 CTF) untuk satu position id."""
    data = "0x" + (
        _selector("balanceOf(address,uint256)") + encode(["address", "uint256"], [owner, int(position_id)])
    ).hex()
    result = rpc.eth_call(CTF_ADDRESS, data)
    if not result or result == "0x":
        return 0
    return int(result, 16)


def redeem_calldata(condition_id: str, collateral: str = USDC_ADDRESS) -> str:
    """Calldata redeemPositions untuk market biner (indexSets [1, 2])."""
    cid = condition_id[2:] if condition_id.startswith("0x") else condition_id
    condition = bytes.fromhex(cid.rjust(64, "0"))
    payload = encode(
        ["address", "bytes32", "bytes32", "uint256[]"],
        [collateral, bytes(32), condition, [1, 2]],
    )
    return "0x" + (_selector("redeemPositions(address,bytes32,bytes32,uint256[])") + payload).hex()


def usdc_allowance(rpc, owner: str, spender: str, collateral: str = USDC_ADDRESS) -> int:
    """Allowance USDC (satuan dasar) dari owner ke spender."""
    data = "0x" + (
        _selector("allowance(address,address)") + encode(["address", "address"], [owner, spender])
    ).hex()
    result = rpc.eth_call(collateral, data)
    if not result or result == "0x":
        return 0
    return int(result, 16)


def approve_usdc(
    rpc,
    private_key: str,
    spender: str,
    amount_usdc: float,
    collateral: str = USDC_ADDRESS,
    dry_run: bool = False,
) -> dict:
    """Approve USDC ke exchange Polymarket sekali, supaya order bisa jalan.

    Hanya untuk wallet EOA (private key biasa). Amount dibatasi (bukan unlimited)
    agar risiko wallet tetap kecil.
    """
    if not ETH_AVAILABLE:
        raise RedeemError("butuh paket eth (install py-clob-client)")
    if not private_key:
        raise RedeemError("LIVE_PRIVATE_KEY belum diisi")
    owner = Account.from_key(private_key).address
    target = int(round(amount_usdc * 1_000_000))

    current = usdc_allowance(rpc, owner, spender, collateral)
    if current >= target:
        return {"status": "already-approved", "owner": owner, "spender": spender,
                "allowance": current / 1_000_000}

    data = "0x" + (
        _selector("approve(address,uint256)") + encode(["address", "uint256"], [spender, target])
    ).hex()
    gas = 70_000
    try:
        gas = int(rpc.estimate_gas({"from": owner, "to": collateral, "data": data}) * 1.2)
    except RedeemError:
        pass

    if dry_run:
        return {"status": "dry-run", "owner": owner, "spender": spender,
                "amount": amount_usdc, "gas": gas}

    tx = {
        "to": collateral,
        "data": data,
        "value": 0,
        "chainId": rpc.chain_id(),
        "nonce": rpc.nonce(owner),
        "gas": gas,
        "gasPrice": rpc.gas_price(),
    }
    signed = Account.sign_transaction(tx, private_key)
    raw = getattr(signed, "raw_transaction", None) or signed.rawTransaction
    raw_hex = raw.hex() if isinstance(raw, bytes) else raw
    if not raw_hex.startswith("0x"):
        raw_hex = "0x" + raw_hex
    return {"status": "sent", "owner": owner, "spender": spender,
            "amount": amount_usdc, "tx": rpc.send_raw(raw_hex)}


@dataclass
class RedeemInfo:
    market: str
    condition_id: str
    balances: dict[str, int] = field(default_factory=dict)
    redeemable: bool = False


class Redeemer:
    def __init__(
        self,
        rpc=None,
        private_key: str | None = None,
        collateral: str = USDC_ADDRESS,
        signature_type: int = 0,
        funder: str = "",
        relayer_url: str | None = None,
        builder_config=None,
    ):
        self.rpc = rpc or PolygonRPC()
        self.private_key = (
            private_key if private_key is not None else os.environ.get("LIVE_PRIVATE_KEY", "")
        )
        self.collateral = collateral
        self.signature_type = int(signature_type or 0)
        self.funder = funder or os.environ.get("LIVE_FUNDER", "")
        self.relayer_url = relayer_url or os.environ.get("RELAYER_URL") or DEFAULT_RELAYER
        self.builder_config = builder_config

    @property
    def address(self) -> str:
        if not self.private_key:
            raise RedeemError("LIVE_PRIVATE_KEY belum diisi")
        return Account.from_key(self.private_key).address

    def _relay_client(self):
        if not RELAYER_AVAILABLE:
            raise RedeemError("butuh py-builder-relayer-client (pip install py-builder-relayer-client)")
        if not self.private_key:
            raise RedeemError("LIVE_PRIVATE_KEY belum diisi")
        builder = self.builder_config
        if builder is None:
            key = os.environ.get("BUILDER_API_KEY", "")
            secret = os.environ.get("BUILDER_API_SECRET", "")
            passphrase = os.environ.get("BUILDER_API_PASSPHRASE", "")
            if not (key and secret and passphrase):
                raise RedeemError(
                    "builder credentials (BUILDER_API_KEY/SECRET/PASSPHRASE) diperlukan "
                    "untuk redeem proxy wallet"
                )
            builder = BuilderConfig(
                local_builder_creds=BuilderApiKeyCreds(
                    key=key, secret=secret, passphrase=passphrase
                )
            )
        relay_type = RelayerTxType.SAFE if self.signature_type == 2 else RelayerTxType.PROXY
        return RelayClient(
            self.relayer_url,
            137,
            private_key=self.private_key,
            builder_config=builder,
            relay_tx_type=relay_type,
        )

    @property
    def owner(self) -> str:
        """Alamat pemegang share: EOA sendiri atau proxy/safe wallet."""
        if self.signature_type == 0:
            return self.address
        if self.funder:
            return self.funder
        relay = self._relay_client()
        expected = (
            relay.get_expected_safe() if self.signature_type == 2 else relay.get_expected_proxy_wallet()
        )
        if not expected:
            raise RedeemError("alamat proxy wallet tidak diketahui (isi LIVE_FUNDER)")
        return expected

    def check(self, market: Market) -> RedeemInfo:
        owner = self.owner
        info = RedeemInfo(market.slug, market.condition_id)
        for side, token in zip(market.outcomes, market.token_ids):
            try:
                info.balances[side] = position_balance(self.rpc, owner, token)
            except (RedeemError, HttpError, ValueError):
                info.balances[side] = 0
        info.redeemable = market.resolved_outcome is not None and any(info.balances.values())
        return info

    def redeem(self, market: Market, dry_run: bool = True) -> dict:
        if market.resolved_outcome is None:
            raise RedeemError("market belum resolved")
        if not market.condition_id:
            raise RedeemError("condition id tidak tersedia")

        info = self.check(market)
        if not any(info.balances.values()):
            return {"status": "nothing-to-redeem", "market": market.slug, "balances": info.balances}

        data = redeem_calldata(market.condition_id, self.collateral)

        if self.signature_type != 0:
            if dry_run:
                return {
                    "status": "dry-run",
                    "market": market.slug,
                    "via": "relayer",
                    "owner": self.owner,
                    "balances": info.balances,
                }
            relay = self._relay_client()
            response = relay.execute([Transaction(to=CTF_ADDRESS, data=data, value="0")])
            return {
                "status": "sent",
                "market": market.slug,
                "via": "relayer",
                "tx": str(response)[:300],
                "balances": info.balances,
            }

        owner = self.address
        gas = 200_000
        try:
            gas = int(self.rpc.estimate_gas({"from": owner, "to": CTF_ADDRESS, "data": data}) * 1.2)
        except RedeemError:
            pass

        if dry_run:
            return {
                "status": "dry-run",
                "market": market.slug,
                "to": CTF_ADDRESS,
                "data": data,
                "gas": gas,
                "balances": info.balances,
            }

        tx = {
            "to": CTF_ADDRESS,
            "data": data,
            "value": 0,
            "chainId": self.rpc.chain_id(),
            "nonce": self.rpc.nonce(owner),
            "gas": gas,
            "gasPrice": self.rpc.gas_price(),
        }
        signed = Account.sign_transaction(tx, self.private_key)
        raw = getattr(signed, "raw_transaction", None) or signed.rawTransaction
        raw_hex = raw.hex() if isinstance(raw, bytes) else raw
        if not raw_hex.startswith("0x"):
            raw_hex = "0x" + raw_hex
        tx_hash = self.rpc.send_raw(raw_hex)
        return {"status": "sent", "market": market.slug, "tx": tx_hash, "balances": info.balances}
