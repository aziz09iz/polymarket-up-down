"""Eksekusi order nyata di Polymarket CLOB dengan guardrail ketat.

Hanya dipakai kalau:
- ``live.enabled: true`` di config.yaml,
- credential live diisi di ``.env`` (JANGAN commit; pakai wallet terpisah),
- dijalankan dengan flag ``--live``.

Tanpa itu semua, bot tetap paper-only. Catatan penting:
- Posisi live dicatat dari fill aktual CLOB (diverifikasi lewat order id).
- Kemenangan di-redeem on-chain lewat ``redeem.py`` (opsional, default mati).
- Kode ini harus diuji dengan stake minimum sebelum dinaikkan.
"""

import os
import time
from dataclasses import dataclass

from .engine import PaperEngine
from .feeds.polymarket import PolymarketClient
from .models import DOWN, UP
from .redeem import position_balance

try:  # pragma: no cover - tergantung environment
    from py_clob_client.client import ClobClient
    from py_clob_client.clob_types import (
        ApiCreds,
        AssetType,
        BalanceAllowanceParams,
        MarketOrderArgs,
        OrderType,
    )
    from py_clob_client.order_builder.constants import BUY

    CLOB_AVAILABLE = True
except ImportError:  # pragma: no cover
    CLOB_AVAILABLE = False


class LiveError(RuntimeError):
    pass


@dataclass
class LiveLimits:
    max_stake: float = 5.0
    max_daily_loss: float = 25.0
    max_open_positions: int = 2
    signature_type: int = 0  # 0=EOA, 1=email/magic, 2=browser wallet


def parse_fill(resp: dict) -> tuple[float, float] | None:
    """(usdc_spent, shares) dari respons order. None kalau tidak filled.

    Respons CLOB memakai satuan dasar 6 desimal.
    """
    if not isinstance(resp, dict):
        return None
    status = str(resp.get("status") or "").lower()
    if status not in ("matched", "filled"):
        return None
    try:
        spent = float(resp.get("makingAmount") or 0) / 1_000_000
        shares = float(resp.get("takingAmount") or 0) / 1_000_000
    except (TypeError, ValueError):
        return None
    if spent <= 0 or shares <= 0:
        return None
    return spent, shares


class LiveBroker:
    """Wrapper py-clob-client: preflight, limit, order FOK."""

    def __init__(self, limits: LiveLimits | None = None, client=None, market_client=None):
        self.limits = limits or LiveLimits()
        self.client = client or self._build_client()
        self.markets = market_client or PolymarketClient()
        try:
            self.address = self.client.get_address()
        except Exception:  # noqa: BLE001 - info best effort
            self.address = "?"

    def _build_client(self):
        if not CLOB_AVAILABLE:
            raise LiveError("py-clob-client belum terpasang (pip install py-clob-client)")
        private_key = os.environ.get("LIVE_PRIVATE_KEY", "").strip()
        if not private_key:
            raise LiveError("LIVE_PRIVATE_KEY belum diisi di .env")
        host = os.environ.get("CLOB_HOST", "https://clob.polymarket.com")
        funder = os.environ.get("LIVE_FUNDER") or None
        client = ClobClient(
            host,
            chain_id=137,
            key=private_key,
            signature_type=self.limits.signature_type,
            funder=funder,
        )
        api_key = os.environ.get("LIVE_API_KEY", "").strip()
        if api_key:
            client.set_api_creds(
                ApiCreds(
                    api_key,
                    os.environ.get("LIVE_API_SECRET", ""),
                    os.environ.get("LIVE_API_PASSPHRASE", ""),
                )
            )
        else:
            client.set_api_creds(client.create_or_derive_api_creds())
        return client

    # -- preflight ---------------------------------------------------------
    def collateral_balance(self) -> float:
        resp = self.client.get_balance_allowance(
            BalanceAllowanceParams(asset_type=AssetType.COLLATERAL)
        ) or {}
        try:
            return int(resp.get("balance", 0)) / 1_000_000
        except (TypeError, ValueError):
            return 0.0

    def collateral_allowance(self) -> float | None:
        """Allowance USDC ke exchange (None kalau tidak diketahui)."""
        resp = self.client.get_balance_allowance(
            BalanceAllowanceParams(asset_type=AssetType.COLLATERAL)
        ) or {}
        allowances = resp.get("allowances") if isinstance(resp, dict) else None
        if not isinstance(allowances, dict) or not allowances:
            return None
        try:
            return max(int(v) for v in allowances.values()) / 1_000_000
        except (TypeError, ValueError):
            return None

    def preflight(self) -> dict:
        balance = self.collateral_balance()
        allowance = self.collateral_allowance()
        ready = balance >= self.limits.max_stake and (
            allowance is None or allowance >= self.limits.max_stake
        )
        return {
            "address": self.address,
            "collateral_usdc": balance,
            "allowance_usdc": allowance,
            "ready": ready,
            "max_stake": self.limits.max_stake,
        }

    # -- market ------------------------------------------------------------
    def token_for(self, market_slug: str, side: str) -> str:
        market = self.markets.fetch_market(market_slug)
        if market is None:
            raise LiveError(f"market {market_slug} tidak ditemukan")
        token = market.token_for(side)
        if not token:
            raise LiveError(f"token sisi {side} tidak tersedia")
        return token

    def best_ask(self, token_id: str) -> float | None:
        book = self.client.get_order_book(token_id)
        prices = []
        for level in getattr(book, "asks", None) or []:
            try:
                price, size = float(level.price), float(level.size)
            except (TypeError, ValueError):
                continue
            if size > 0 and 0 < price < 1:
                prices.append(price)
        return min(prices) if prices else None

    # -- order -------------------------------------------------------------
    def buy(self, token_id: str, amount: float, price: float) -> dict:
        """Market buy FOK (isi atau batal), dibatasi max_stake."""
        if amount > self.limits.max_stake:
            raise LiveError(f"stake {amount} melebihi batas live {self.limits.max_stake}")
        if not (0 < price < 1):
            raise LiveError(f"harga tidak valid: {price}")
        fee_bps = 0
        try:
            fee_bps = int(self.client.get_fee_rate_bps(token_id) or 0)
        except Exception:  # noqa: BLE001 - opsional
            pass
        args = MarketOrderArgs(
            token_id=token_id,
            amount=amount,
            side=BUY,
            price=price,
            fee_rate_bps=fee_bps,
            order_type=OrderType.FOK,
        )
        signed = self.client.create_market_order(args)
        return self.client.post_order(signed, OrderType.FOK)

    def cancel_all(self) -> dict:
        return self.client.cancel_all()

    def fill_from_order(self, order_id: str) -> tuple[float, float] | None:
        """(usdc_spent, shares) dari status order, untuk verifikasi fill."""
        if not order_id:
            return None
        try:
            order = self.client.get_order(order_id)
        except Exception:  # noqa: BLE001 - order mungkin sudah tidak ada
            return None
        if not isinstance(order, dict):
            return None
        try:
            matched = float(order.get("size_matched") or 0)
            price = float(order.get("price") or 0)
        except (TypeError, ValueError):
            return None
        if matched <= 0 or price <= 0:
            return None
        return matched * price, matched

    def is_neg_risk(self, market) -> bool:
        token = market.token_ids[0] if market.token_ids else None
        if not token:
            return False
        try:
            return bool(self.client.get_neg_risk(token))
        except Exception:  # noqa: BLE001 - anggap standar kalau tidak diketahui
            return False

    # -- allowance ---------------------------------------------------------
    def exchange_address(self) -> str:
        try:
            return self.client.get_exchange_address()
        except Exception as exc:  # noqa: BLE001
            raise LiveError(f"exchange address tidak tersedia: {exc}") from None

    def ensure_allowance(self, amount: float | None = None, rpc=None, dry_run: bool = False) -> dict:
        """Siapkan allowance USDC agar order bisa jalan.

        - EOA (signature_type 0): approve on-chain, jumlahnya dibatasi
          (default ``max(25, max_stake * 20)`` USDC) agar risiko wallet kecil.
        - Proxy (1/2): minta CLOB menyegarkan allowance lewat endpoint resmi.
        """
        amount = amount or max(25.0, self.limits.max_stake * 20)
        if self.limits.signature_type != 0:
            try:
                resp = self.client.update_balance_allowance(
                    BalanceAllowanceParams(asset_type=AssetType.COLLATERAL)
                )
            except Exception as exc:  # noqa: BLE001
                raise LiveError(f"gagal menyegarkan allowance: {exc}") from None
            return {"status": "server", "response": str(resp)[:200]}

        from .redeem import PolygonRPC, approve_usdc

        return approve_usdc(
            rpc or PolygonRPC(),
            os.environ.get("LIVE_PRIVATE_KEY", ""),
            self.exchange_address(),
            amount,
            dry_run=dry_run,
        )

    def wait_for_allowance(self, target: float, timeout: float = 120) -> float | None:
        """Tunggu transaksi approval terkonfirmasi (poll allowance)."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            value = self.collateral_allowance()
            if value is None or value >= target:
                return value
            time.sleep(5)
        return self.collateral_allowance()


class LiveEngine(PaperEngine):
    """Ledger akun live: order nyata lewat LiveBroker, dicatat dari fill aktual."""

    live = True  # dipakai Bot: menunggu resolusi resmi, tidak pakai fallback spot

    def __init__(
        self,
        broker: LiveBroker,
        db_path: str,
        start_balance: float,
        account: str,
        limits: LiveLimits | None = None,
        redeemer=None,
        auto_redeem: bool = False,
    ):
        super().__init__(db_path, start_balance, account)
        self.broker = broker
        self.limits = limits or broker.limits
        self.redeemer = redeemer
        self.auto_redeem = auto_redeem

    def redeem(self, market, dry_run: bool = False) -> dict | None:
        """Redeem posisi on-chain setelah market resolved (jika diaktifkan)."""
        if not self.auto_redeem or self.redeemer is None:
            return None
        if self.broker.is_neg_risk(market):
            raise ValueError("market NegRisk belum didukung redeem otomatis - redeem manual di UI")
        return self.redeemer.redeem(market, dry_run=dry_run)

    def reconcile(self) -> dict:
        """Bandingkan shares on-chain vs posisi OPEN di ledger."""
        if self.redeemer is None:
            raise ValueError("reconcile butuh redeemer (aktifkan live.auto_redeem)")
        mismatches = []
        checked = 0
        rows = self.db.execute(
            "SELECT * FROM positions WHERE account = ? AND status IN ('OPEN', 'UNVERIFIED') ORDER BY id",
            (self.account,),
        ).fetchall()
        for pos in rows:
            market = self.broker.markets.fetch_market(pos["market_slug"])
            if market is None:
                continue
            token = market.token_for(pos["side"])
            if not token:
                continue
            try:
                onchain = position_balance(self.redeemer.rpc, self.redeemer.owner, token) / 1_000_000
            except Exception as exc:  # noqa: BLE001 - laporkan, jangan crash
                mismatches.append(
                    {"market": pos["market_slug"], "side": pos["side"], "error": str(exc)[:120]}
                )
                continue
            ledger = float(pos["shares"])
            checked += 1
            if abs(onchain - ledger) > 0.01:
                mismatches.append(
                    {"market": pos["market_slug"], "side": pos["side"],
                     "ledger": ledger, "onchain": onchain}
                )
        return {
            "checked": checked,
            "mismatches": mismatches,
            "usdc_onchain": self.broker.collateral_balance(),
            "cash_ledger": self.balance(),
        }

    def guard(self, stake: float) -> None:
        if stake > self.limits.max_stake:
            raise ValueError(f"stake {stake} > batas live {self.limits.max_stake}")
        if len(self.open_positions()) >= self.limits.max_open_positions:
            raise ValueError("jumlah posisi open menyentuh batas live")
        today_pnl = sum(row["pnl"] for row in self.daily_stats(1))
        if today_pnl <= -self.limits.max_daily_loss:
            raise ValueError(
                f"batas rugi harian tercapai ({today_pnl:+.2f} <= -{self.limits.max_daily_loss})"
            )

    def _insert_intent(
        self,
        market_slug: str,
        side: str,
        odds: float,
        stake: float,
        candle_ts: int | None,
        btc_price: float | None,
        bb: tuple[float, float, float] | None,
    ) -> int:
        """Catat niat order (PENDING) SEBELUM order dikirim.

        Ini mencegah order kedua kalau proses crash setelah order terkirim:
        baris PENDING sudah ada sehingga market dianggap sudah ditradingkan.
        """
        bb_close, bb_mid, bb_upper, bb_lower = bb if bb else (None, None, None, None)
        cur = self.db.execute(
            """INSERT INTO positions
               (account, market_slug, side, odds, stake, shares, fee, entry_ts, candle_ts,
                btc_price, bb_close, bb_mid, bb_upper, bb_lower, status)
               VALUES (?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?, ?, ?, 'PENDING')""",
            (
                self.account, market_slug, side, odds, stake, int(time.time()),
                candle_ts, btc_price, bb_close, bb_mid, bb_upper, bb_lower,
            ),
        )
        self.db.commit()
        return int(cur.lastrowid)

    def _set_status(self, pid: int, status: str) -> None:
        self.db.execute("UPDATE positions SET status = ? WHERE id = ?", (status, pid))
        self.db.commit()

    def _apply_fill(self, pid: int, spent: float, shares: float) -> None:
        effective_odds = spent / shares
        self.db.execute(
            "UPDATE positions SET odds = ?, stake = ?, shares = ?, status = 'OPEN' WHERE id = ?",
            (effective_odds, spent, shares, pid),
        )
        self.db.execute(
            "UPDATE accounts SET balance = balance - ? WHERE name = ?", (spent, self.account)
        )
        self.db.commit()

    def _ensure_allowance(self, stake: float) -> None:
        """Approve otomatis kalau allowance USDC tidak cukup untuk order ini.

        Dipanggil sebelum setiap order, jadi bot tidak perlu di-restart saat
        allowance habis.
        """
        try:
            allowance = self.broker.collateral_allowance()
        except Exception:  # noqa: BLE001 - jangan blok order kalau tidak diketahui
            return
        if allowance is None or allowance >= stake:
            return
        result = self.broker.ensure_allowance()
        if result.get("status") == "sent":
            self.broker.wait_for_allowance(stake)

    def open_position(
        self,
        market_slug: str,
        side: str,
        odds: float,
        stake: float,
        candle_ts: int | None = None,
        btc_price: float | None = None,
        bb: tuple[float, float, float] | None = None,
        fee_rate: float | None = None,
        fee_bps: float = 0.0,
        **kwargs,
    ) -> int | None:
        if self.position_for(market_slug) is not None:
            return None
        self.guard(stake)
        self._ensure_allowance(stake)

        token = self.broker.token_for(market_slug, side)
        ask = self.broker.best_ask(token) or odds

        # 1) catat niat dulu, 2) kirim order, 3) verifikasi fill, 4) buka posisi.
        pid = self._insert_intent(market_slug, side, ask, stake, candle_ts, btc_price, bb)
        try:
            response = self.broker.buy(token, stake, ask)
        except Exception:
            self._set_status(pid, "FAILED")
            raise

        fill = parse_fill(response)
        if fill is None:
            order_id = ""
            if isinstance(response, dict):
                order_id = response.get("orderID") or response.get("orderId") or ""
            fill = self.broker.fill_from_order(order_id)
        if fill is None:
            # Order mungkin sudah terisi tapi tidak bisa diverifikasi.
            # Jangan hapus baris - biarkan UNVERIFIED agar terlihat & direkonsiliasi.
            self._set_status(pid, "UNVERIFIED")
            raise ValueError(
                f"order #{pid} terkirim tapi fill tidak bisa diverifikasi - cek /reconcile"
            )

        self._apply_fill(pid, *fill)
        return pid
