"""Eksekusi order nyata di Polymarket lewat SDK resmi ``polymarket-client``.

Akun trading adalah **Deposit Wallet** (smart wallet) milik signer, bukan EOA
langsung. Semua transaksi wallet (approval, redeem) dikirim gasless lewat
relayer Polymarket.

Credential di ``.env``:
- ``LIVE_PRIVATE_KEY``: owner Deposit Wallet (dipakai saat setup session key).
- ``LIVE_SESSION_PRIVATE_KEY``: session key yang sudah diotorisasi; dipakai bot
  saat trading supaya owner key tidak perlu disimpan di proses bot.
- ``LIVE_WALLET``: alamat Deposit Wallet (opsional; SDK menurunkannya dari signer).
- ``RELAYER_API_KEY`` / ``RELAYER_API_KEY_ADDRESS``: otorisasi relayer gasless.

Hanya dipakai kalau ``live.enabled: true`` di config.yaml dan dijalankan dengan
flag ``--live``.
"""

import os
import time
from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_UP, Decimal
from fractions import Fraction

from .engine import PaperEngine
from .feeds.polymarket import PolymarketClient

try:  # pragma: no cover - tergantung environment
    from eth_account import Account
    from polymarket import PolymarketError, RelayerApiKey, SecureClient, SessionKeyKnownScope

    POLYMARKET_AVAILABLE = True
except ImportError:  # pragma: no cover
    Account = None
    PolymarketError = RelayerApiKey = SecureClient = SessionKeyKnownScope = None
    POLYMARKET_AVAILABLE = False


class LiveError(ValueError):
    """Order/akun live gagal.

    Turunan ``ValueError`` supaya Bot dapat menanganinya lewat jalur yang sama
    dengan kegagalan entry paper (notifikasi error, bot tetap hidup).
    """

    kind = "error"


class LiveNoFill(LiveError):
    """Order tidak mendapat match (likuiditas habis/bergeser) - bukan error."""

    kind = "no_fill"


@dataclass
class LiveLimits:
    max_stake: float = 5.0
    max_daily_loss: float = 25.0
    max_open_positions: int = 2


# -- helpers ---------------------------------------------------------------
def env_api_key():
    """RelayerApiKey dari .env, atau None kalau belum diisi."""
    key = os.environ.get("RELAYER_API_KEY", "").strip()
    address = os.environ.get("RELAYER_API_KEY_ADDRESS", "").strip()
    if not (key and address):
        return None
    if RelayerApiKey is None:
        raise LiveError("polymarket-client belum terpasang (pip install polymarket-client)")
    return RelayerApiKey(key=key, address=address)


def floor_to_tick(price: float, tick: float = 0.01) -> float:
    """Bulatkan harga ke bawah ke grid tick (SDK menolak harga di luar tick)."""
    step = Decimal(str(tick))
    if step <= 0:
        return price
    steps = (Decimal(str(price)) / step).to_integral_value(rounding=ROUND_DOWN)
    return float(steps * step)


def _has_at_most(value: Decimal, places: int) -> bool:
    return value == value.quantize(Decimal(1).scaleb(-places))


def resting_size(amount: float, price: float) -> float:
    """Ukuran shares terbesar ≤ amount/price dengan maker amount ≤ 2 desimal."""
    price_f = Fraction(str(price))
    step = (price_f / 100).denominator  # S (dalam 1e-4) agar size*price 2 desimal
    max_s = int(Decimal(str(amount)) * 10000 / Decimal(str(price)))
    s = max_s - max_s % step
    return s / 10000 if s > 0 else 0.0


def plan_resting(
    amount: float,
    price: float,
    min_price: float | None = None,
    tick: float = 0.001,
) -> tuple[float, float] | None:
    """(size, harga) untuk limit GTC, atau None kalau tidak ada yang valid."""
    p = Decimal(str(price))
    floor_p = Decimal(str(min_price)) if min_price else Decimal("0.01")
    step = Decimal(str(tick)) if tick else Decimal("0.001")
    while p >= floor_p:
        size = resting_size(amount, float(p))
        if size > 0:
            return size, float(p)
        p = (p - step).quantize(step)
    return None


def fit_order_amounts(
    amount: float,
    price: float,
    min_price: float | None = None,
    tick: float = 0.001,
    max_decimals: int = 4,
) -> tuple[float, float]:
    """Pilih (amount, harga) yang taker amount-nya ≤ max_decimals.

    Exchange menolak market BUY dengan taker amount > 4 desimal, sedangkan SDK
    membulatkan ke 5 desimal untuk market bertick 0.001. Amount (2 desimal)
    diturunkan minimal, harga dipilih setinggi mungkin di antara ``min_price``
    dan batas awal, sehingga order tetap dapat match.
    """
    amount_d, price_d = Decimal(str(amount)), Decimal(str(price))
    if _has_at_most(amount_d / price_d, max_decimals):
        return float(amount_d), float(price_d)
    floor_d = Decimal(str(min_price)) if min_price else Decimal("0.01")
    step = Decimal(str(tick)) if tick else Decimal("0.01")
    max_m = int((amount_d * 100).to_integral_value(rounding=ROUND_DOWN))
    # Utamakan harga setinggi mungkin (peluang match lebih besar), baru
    # turunkan amount sesedikit mungkin.
    p = price_d
    while p >= floor_d:
        m = max_m
        while m > 0:
            amt = Decimal(m) / 100
            if _has_at_most(amt / p, max_decimals):
                return float(amt), float(p)
            m -= 1
        p = (p - step).quantize(step)
    return float(amount_d), float(price_d)


def ceil_to_tick(price: float, tick: float = 0.01) -> float:
    """Bulatkan harga ke atas ke grid tick.

    Dipakai untuk ``max_price`` order beli: kalau dibulatkan ke bawah, harga
    ask yang diamati bisa berada di atas batas dan order tidak dapat match.
    """
    step = Decimal(str(tick))
    if step <= 0:
        return price
    steps = (Decimal(str(price)) / step).to_integral_value(rounding=ROUND_UP)
    return float(steps * step)


def _base_units(value) -> float:
    """Nilai ERC20/ERC1155 (satuan dasar 6 desimal) -> jumlah token."""
    try:
        return float(value) / 1_000_000
    except (TypeError, ValueError):
        return 0.0


def parse_fill(resp) -> tuple[float, float] | None:
    """(pUSD dibelanjakan, shares) dari respons order. None kalau tidak filled.

    Mendukung model SDK ``AcceptedOrder`` (making/taking_amount) maupun dict
    respons CLOB mentah. Keduanya memakai satuan dasar 6 desimal.
    """
    if resp is None:
        return None
    if isinstance(resp, dict):
        # Respons CLOB mentah: satuan dasar 6 desimal.
        if str(resp.get("status") or "").lower() not in ("matched", "filled"):
            return None
        making, taking = resp.get("makingAmount"), resp.get("takingAmount")
        scale = 1_000_000
    else:
        # AcceptedOrder SDK: amount sudah dalam satuan token.
        if getattr(resp, "ok", True) is False:
            return None
        making = getattr(resp, "making_amount", None)
        taking = getattr(resp, "taking_amount", None)
        scale = 1
    try:
        spent = float(making) / scale
        shares = float(taking) / scale
    except (TypeError, ValueError):
        return None
    if spent <= 0 or shares <= 0:
        return None
    return spent, shares


def reject_reason(resp) -> str:
    """Pesan ringkas dari RejectedOrder (SDK) atau respons gagal."""
    code = getattr(resp, "code", None)
    message = getattr(resp, "message", None)
    if code or message:
        return f"{code or 'rejected'}: {message or '-'}"
    if isinstance(resp, dict):
        return str(resp.get("errorMsg") or resp.get("error") or resp)[:200]
    return "order ditolak"


# -- broker ----------------------------------------------------------------
class LiveBroker:
    """Wrapper SDK Polymarket: preflight, batas, order market FOK."""

    def __init__(self, limits: LiveLimits | None = None, client=None, market_client=None):
        self.limits = limits or LiveLimits()
        self.client = client or self._build_client()
        self.markets = market_client or PolymarketClient()
        try:
            self.address = str(self.client.wallet)
        except Exception:  # noqa: BLE001 - info best effort
            self.address = "?"

    def _build_client(self):
        if not POLYMARKET_AVAILABLE:
            raise LiveError("polymarket-client belum terpasang (pip install polymarket-client)")
        session_key = os.environ.get("LIVE_SESSION_PRIVATE_KEY", "").strip()
        owner_key = os.environ.get("LIVE_PRIVATE_KEY", "").strip()
        private_key = session_key or owner_key
        if not private_key:
            raise LiveError(
                "isi LIVE_SESSION_PRIVATE_KEY (hasil --setup-session) "
                "atau LIVE_PRIVATE_KEY di .env"
            )
        wallet = os.environ.get("LIVE_WALLET", "").strip() or None
        try:
            return SecureClient.create(
                private_key=private_key,
                wallet=wallet,
                api_key=env_api_key(),
            )
        except PolymarketError as exc:
            hint = (
                " (session key mungkin kedaluwarsa - jalankan --setup-session)"
                if session_key
                else ""
            )
            raise LiveError(f"gagal membuat client: {type(exc).__name__}: {exc}{hint}") from None

    # -- account -----------------------------------------------------------
    def collateral_balance(self) -> float:
        """Saldo pUSD di Deposit Wallet."""
        resp = self.client.get_balance_allowance(asset_type="COLLATERAL")
        return _base_units(getattr(resp, "balance", 0))

    def collateral_allowances(self) -> dict[str, float]:
        resp = self.client.get_balance_allowance(asset_type="COLLATERAL")
        raw = getattr(resp, "allowances", None) or {}
        return {str(k): _base_units(v) for k, v in raw.items()}

    def preflight(self) -> dict:
        balance = self.collateral_balance()
        allowances = self.collateral_allowances()
        best_allowance = max(allowances.values()) if allowances else 0.0
        return {
            "address": self.address,
            "collateral_usdc": balance,
            "allowances": allowances,
            "allowance_usdc": best_allowance,
            "ready": balance >= self.limits.max_stake and best_allowance >= self.limits.max_stake,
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

    def market_price(self, token_id: str) -> tuple[float | None, float]:
        """(ask terbaik, tick size) langsung dari order book SDK.

        Sumber otoritatif: dipakai exchange untuk memvalidasi order, jadi tick
        tidak bergantung pada metadata Gamma yang bisa telat.
        """
        book = self.client.get_order_book(asset_id=token_id)
        prices = []
        for level in getattr(book, "asks", None) or []:
            try:
                price, size = float(level.price), float(level.size)
            except (TypeError, ValueError):
                continue
            if size > 0 and 0 < price < 1:
                prices.append(price)
        tick = float(getattr(book, "tick_size", 0.01) or 0.01)
        return (min(prices) if prices else None), tick

    def best_ask(self, token_id: str) -> float | None:
        ask, tick = self.market_price(token_id)
        return floor_to_tick(ask, tick) if ask is not None else None

    # -- order -------------------------------------------------------------
    def buy(
        self,
        token_id: str,
        amount: float,
        price: float,
        floor_price: float | None = None,
        tick: float | None = None,
    ):
        """Market buy FAK (isi sebanyak tersedia, sisa dibatalkan), dibatasi max_stake.

        FAK dipakai, bukan FOK: dengan stake kecil di market 5m, order FOK sering
        ditolak total hanya karena likuiditas di harga itu kurang dari stake.
        """
        if amount > self.limits.max_stake:
            raise LiveError(f"stake {amount} melebihi batas live {self.limits.max_stake}")
        if tick is not None and float(tick) < 0.01:
            amount, price = fit_order_amounts(amount, price, floor_price, float(tick))
        price = ceil_to_tick(price, tick or 0.01)
        if not (0 < price < 1):
            raise LiveError(f"harga tidak valid: {price}")
        try:
            resp = self.client.place_market_order(
                asset_id=token_id,
                side="BUY",
                amount=amount,
                max_price=price,
                order_type="FAK",
            )
        except PolymarketError as exc:  # SDK: tidak match, allowance, rate limit, dll.
            text = str(exc).lower()
            if "no orders found to match" in text or "couldn't be fully filled" in text:
                raise LiveNoFill(f"{type(exc).__name__}: {exc}") from None
            raise LiveError(f"{type(exc).__name__}: {exc}") from None
        if getattr(resp, "ok", True) is False:
            raise LiveError(f"order ditolak: {reject_reason(resp)}")
        return resp

    def place_resting(
        self,
        token_id: str,
        amount: float,
        price: float,
        floor_price: float | None = None,
        tick: float | None = None,
    ) -> dict:
        """Pasang limit BUY GTC sebagai backup saat FAK tidak match."""
        plan = plan_resting(amount, price, floor_price, tick or 0.001)
        if plan is None:
            raise LiveError("tidak ada ukuran limit order yang valid")
        size, limit_price = plan
        try:
            resp = self.client.place_limit_order(
                asset_id=token_id, price=limit_price, size=size, side="BUY"
            )
        except PolymarketError as exc:
            raise LiveError(f"{type(exc).__name__}: {exc}") from None
        if getattr(resp, "ok", True) is False:
            raise LiveError(f"limit ditolak: {reject_reason(resp)}")
        return {"order_id": str(resp.order_id), "size": size, "price": limit_price}

    def order_state(self, order_id: str) -> dict:
        order = self.client.get_order(order_id=order_id)
        return {
            "matched": float(getattr(order, "size_matched", 0) or 0),
            "price": float(getattr(order, "price", 0) or 0),
            "status": str(getattr(order, "status", "") or "").upper(),
        }

    def cancel_order(self, order_id: str):
        return self.client.cancel_order(order_id=order_id)

    def open_order_ids(self) -> list[str]:
        page = self.client.list_open_orders()
        items = page.iter_items() if hasattr(page, "iter_items") else page
        return [str(getattr(order, "id", "")) for order in items if getattr(order, "id", "")]

    def cancel_orphan_orders(self, known: set[str]) -> list[str]:
        """Batalkan order terbuka yang tidak dilacak ledger (mis. setelah crash).

        Order yang cocok dengan baris RESTING dibiarkan berjalan.
        """
        cancelled = []
        for order_id in self.open_order_ids():
            if order_id in known:
                continue
            try:
                self.client.cancel_order(order_id=order_id)
                cancelled.append(order_id)
            except PolymarketError:
                continue
        return cancelled

    def cancel_all(self):
        return self.client.cancel_all()

    def fill_from_order(self, order_id: str) -> tuple[float, float] | None:
        """(pUSD dibelanjakan, shares) dari status order, untuk verifikasi fill."""
        if not order_id:
            return None
        try:
            order = self.client.get_order(order_id=order_id)
        except Exception:  # noqa: BLE001 - order mungkin sudah tidak ada
            return None
        try:
            matched = float(getattr(order, "size_matched", 0))
            price = float(getattr(order, "price", 0))
        except (TypeError, ValueError):
            return None
        if matched <= 0 or price <= 0:
            return None
        return matched * price, matched

    def conditional_balance(self, token_id: str) -> float:
        """Saldo share posisi (V2 PositionManager, fallback CTF V1)."""
        for asset_type in ("CONDITIONAL-V2", "CONDITIONAL"):
            try:
                resp = self.client.get_balance_allowance(
                    asset_type=asset_type, asset_id=token_id
                )
            except Exception:  # noqa: BLE001 - coba tipe berikutnya
                continue
            return _base_units(getattr(resp, "balance", 0))
        raise LiveError(f"saldo posisi {token_id} tidak bisa dibaca")


class LiveRiskGroup:
    """Guard gabungan untuk beberapa akun live di satu wallet.

    Tiap strategi tetap punya ledger sendiri (atribusi PnL), tapi batas rugi
    harian dan jumlah posisi dihitung untuk seluruh wallet.
    """

    def __init__(self, max_daily_loss: float):
        self.max_daily_loss = max_daily_loss
        self.engines: list["LiveEngine"] = []

    def register(self, engine: "LiveEngine") -> None:
        self.engines.append(engine)

    def daily_pnl(self) -> float:
        return sum(sum(row["pnl"] for row in e.daily_stats(1)) for e in self.engines)

    def open_positions(self) -> int:
        return sum(len(e.open_positions()) for e in self.engines)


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
        auto_redeem: bool = False,
    ):
        super().__init__(db_path, start_balance, account)
        self.broker = broker
        self.limits = limits or broker.limits
        self.auto_redeem = auto_redeem
        self.risk: LiveRiskGroup | None = None  # guard gabungan antar strategi

    def entry_stake(self, stake: float) -> float:
        """Stake live tidak boleh melebihi batas akun."""
        return min(stake, self.limits.max_stake)

    def redeem(self, market, dry_run: bool = False) -> dict | None:
        """Redeem posisi market yang sudah resolved lewat SDK (gasless).

        Memakai ``position_id`` token pemenang: SDK tidak perlu mencari market
        dari condition id (lookup itu sering gagal untuk market yang baru tutup).
        Posisi yang kalah tidak di-redeem karena payout-nya nol.
        """
        if not self.auto_redeem:
            return None
        pos = self.position_for(market.slug)
        if pos is None or pos["status"] != "WON":
            return None
        outcome = market.resolved_outcome or pos["side"]
        token = market.token_for(outcome)
        if not token:
            raise ValueError(f"token pemenang {outcome} tidak tersedia")
        if dry_run:
            return {"status": "dry-run", "market": market.slug, "position_id": token}
        try:
            handle = self.broker.client.redeem_positions(position_id=token)
        except PolymarketError as exc:
            text = str(exc).lower()
            # AutoRedeemer Polymarket biasanya sudah mengembalikan pUSD lebih dulu.
            if "no balance to redeem" in text or "no market found" in text:
                return {"status": "nothing-to-redeem", "market": market.slug,
                        "reason": str(exc)[:120]}
            raise
        result = handle.wait() if hasattr(handle, "wait") else handle
        tx = getattr(result, "transaction_hash", None) or str(result)
        return {"status": "sent", "market": market.slug, "tx": str(tx)[:300]}

    def reconcile(self) -> dict:
        """Bandingkan shares on-chain vs posisi OPEN di ledger."""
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
                onchain = self.broker.conditional_balance(token)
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
        if self.risk is not None:
            open_count = self.risk.open_positions()
            today_pnl = self.risk.daily_pnl()
        else:
            open_count = len(self.open_positions())
            today_pnl = sum(row["pnl"] for row in self.daily_stats(1))
        if open_count >= self.limits.max_open_positions:
            raise ValueError("jumlah posisi open menyentuh batas live")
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
        values = (
            side, odds, stake, int(time.time()),
            candle_ts, btc_price, bb_close, bb_mid, bb_upper, bb_lower,
        )
        # Baris FAILED (mis. FOK tidak terisi) boleh dicoba lagi di market yang
        # sama; UNIQUE(account, market_slug) membuat kita memakai ulang barisnya.
        row = self.position_for(market_slug)
        if row is not None:
            self.db.execute(
                """UPDATE positions SET side = ?, odds = ?, stake = ?, shares = 0, fee = 0,
                   entry_ts = ?, candle_ts = ?, btc_price = ?, bb_close = ?, bb_mid = ?,
                   bb_upper = ?, bb_lower = ?, status = 'PENDING' WHERE id = ?""",
                (*values, row["id"]),
            )
            self.db.commit()
            return int(row["id"])
        cur = self.db.execute(
            """INSERT INTO positions
               (account, market_slug, side, odds, stake, shares, fee, entry_ts, candle_ts,
                btc_price, bb_close, bb_mid, bb_upper, bb_lower, status)
               VALUES (?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?, ?, ?, 'PENDING')""",
            (self.account, market_slug, *values),
        )
        self.db.commit()
        return int(cur.lastrowid)

    def _set_status(self, pid: int, status: str) -> None:
        self.db.execute("UPDATE positions SET status = ? WHERE id = ?", (status, pid))
        self.db.commit()

    def _place_resting(
        self, pid: int, token: str, stake: float, cap: float,
        floor: float, tick: float | None,
    ) -> tuple[dict | None, str]:
        try:
            info = self.broker.place_resting(
                token, stake, cap, floor_price=floor, tick=tick
            )
        except LiveError as exc:
            return None, str(exc)
        self.db.execute(
            "UPDATE positions SET status = 'RESTING', order_id = ?, odds = ? WHERE id = ?",
            (info["order_id"], info["price"], pid),
        )
        self.db.commit()
        return info, ""

    def sync_resting(self, cutoff_seconds: int = 30, fee_rate: float | None = None) -> list[dict]:
        """Lacak limit GTC: catat fill, batalkan sisa, atau buang saat cutoff."""
        rows = self.db.execute(
            "SELECT * FROM positions WHERE account = ? AND status = 'RESTING' "
            "AND order_id IS NOT NULL ORDER BY id",
            (self.account,),
        ).fetchall()
        events: list[dict] = []
        now = time.time()
        for pos in rows:
            slug = pos["market_slug"]
            suffix = slug.rsplit("-", 1)[-1]
            deadline = int(suffix) + 300 - cutoff_seconds if suffix.isdigit() else None
            try:
                state = self.broker.order_state(pos["order_id"])
            except Exception as exc:  # noqa: BLE001 - order bisa sudah tidak ada
                events.append({"type": "error", "market": slug, "error": str(exc)[:120]})
                continue
            matched, price = state["matched"], state["price"]
            expired = deadline is not None and now >= deadline
            terminal = state["status"] in (
                "CANCELED", "CANCELLED", "EXPIRED", "FILLED", "MATCHED",
            )
            if matched > 0 and price > 0:
                try:  # sisa order tidak dilanjutkan
                    self.broker.cancel_order(pos["order_id"])
                except Exception:  # noqa: BLE001 - mungkin sudah selesai
                    pass
                try:  # angka terakhir setelah cancel
                    latest = self.broker.order_state(pos["order_id"])
                    if latest["matched"] > matched:
                        matched, price = latest["matched"], latest["price"]
                except Exception:  # noqa: BLE001
                    pass
                spent = matched * price
                fee = round(matched * fee_rate * price * (1 - price), 6) if fee_rate else 0.0
                self._apply_fill(pos["id"], spent, matched, fee=fee)
                events.append(
                    {"type": "filled", "market": slug, "shares": matched, "spent": spent}
                )
            elif expired or terminal:
                if expired:
                    try:
                        self.broker.cancel_order(pos["order_id"])
                    except Exception:  # noqa: BLE001
                        pass
                self._set_status(pos["id"], "FAILED")
                events.append({"type": "cancelled", "market": slug})
        return events

    def _apply_fill(self, pid: int, spent: float, shares: float, fee: float = 0.0) -> None:
        effective_odds = spent / shares
        self.db.execute(
            "UPDATE positions SET odds = ?, stake = ?, shares = ?, fee = ?, status = 'OPEN' WHERE id = ?",
            (effective_odds, spent, shares, fee, pid),
        )
        self.db.execute(
            "UPDATE accounts SET balance = balance - ? WHERE name = ?", (spent + fee, self.account)
        )
        self.db.commit()

    def open_position(
        self,
        market_slug: str,
        side: str,
        odds: float,
        stake: float,
        candle_ts: int | None = None,
        btc_price: float | None = None,
        bb: tuple[float, float, float] | None = None,
        **kwargs,
    ) -> int | None:
        existing = self.position_for(market_slug)
        if existing is not None and existing["status"] != "FAILED":
            return None
        stake = self.entry_stake(stake)
        self.guard(stake)

        # Token sudah dipilih Bot dari market yang sama; hindari request Gamma
        # dan baca order book tambahan tepat sebelum order.
        token = kwargs.get("token") or self.broker.token_for(market_slug, side)
        try:
            book_ask, tick = self.broker.market_price(token)
        except Exception:  # noqa: BLE001 - pakai data strategi kalau book gagal
            book_ask, tick = None, kwargs.get("tick")
        ask = book_ask or odds

        # 1) catat niat dulu, 2) kirim order, 3) verifikasi fill, 4) buka posisi.
        pid = self._insert_intent(market_slug, side, ask, stake, candle_ts, btc_price, bb)
        # Pakai batas harga strategi sebagai max_price order (bukan ask yang
        # diamati): aturan strategi sudah lolos, jadi entry boleh terisi selama
        # masih ada ask di bawah batasnya. Harga final tetap dari fill aktual.
        cap = min(float(kwargs.get("max_price") or ask), 0.99)
        try:
            response = self.broker.buy(token, stake, cap, floor_price=ask, tick=tick)
        except LiveNoFill as exc:
            # Backup: pasang limit GTC yang menunggu di book.
            info, limit_error = self._place_resting(pid, token, stake, cap, ask, tick)
            if info is not None:
                return pid
            self._set_status(pid, "FAILED")
            raise LiveError(f"{exc} (backup limit gagal: {limit_error})") from None
        except Exception:
            self._set_status(pid, "FAILED")
            raise

        fill = parse_fill(response)
        if fill is None:
            order_id = str(getattr(response, "order_id", "") or "")
            if not order_id and isinstance(response, dict):
                order_id = response.get("orderID") or response.get("orderId") or ""
            fill = self.broker.fill_from_order(order_id)
        if fill is None:
            # Order mungkin sudah terisi tapi tidak bisa diverifikasi.
            # Jangan hapus baris - biarkan UNVERIFIED agar terlihat & direkonsiliasi.
            self._set_status(pid, "UNVERIFIED")
            raise ValueError(
                f"order #{pid} terkirim tapi fill tidak bisa diverifikasi - cek /reconcile"
            )

        # Fee taker tidak ada di respons order; pakai formula resmi dari fill.
        fee = 0.0
        fee_rate = kwargs.get("fee_rate")
        if fee_rate:
            price = fill[0] / fill[1]
            fee = round(fill[1] * fee_rate * price * (1 - price), 6)
        self._apply_fill(pid, *fill, fee=fee)
        return pid


# -- session key -----------------------------------------------------------
def setup_session_key(session_private_key: str | None = None) -> dict:
    """Buat & otorisasi session key untuk Deposit Wallet (gasless via relayer).

    Owner key (``LIVE_PRIVATE_KEY``) menandatangani otorisasi; relayer API key
    mengirim transaksinya. Session key yang dihasilkan dipakai bot untuk
    trading sehingga owner key tidak perlu ada di proses bot.
    """
    if not POLYMARKET_AVAILABLE:
        raise LiveError("polymarket-client belum terpasang (pip install polymarket-client)")
    owner_key = os.environ.get("LIVE_PRIVATE_KEY", "").strip()
    if not owner_key:
        raise LiveError("LIVE_PRIVATE_KEY (owner Deposit Wallet) belum diisi di .env")
    api_key = env_api_key()
    if api_key is None:
        raise LiveError("RELAYER_API_KEY / RELAYER_API_KEY_ADDRESS belum diisi di .env")

    if session_private_key:
        session = Account.from_key(session_private_key)
    else:
        session = Account.create()

    client = SecureClient.create(
        private_key=owner_key,
        wallet=os.environ.get("LIVE_WALLET", "").strip() or None,
        api_key=api_key,
    )
    try:
        result = client.authorize_session_key(
            address=session.address,
            scopes=(SessionKeyKnownScope.CLOB,),
        )
    finally:
        client.close()
    return {
        "session_address": session.address,
        "session_private_key": "0x" + session.key.hex().removeprefix("0x"),
        "scopes": tuple(getattr(result.session_key, "scopes", ())),
        "valid_until": getattr(result.session_key, "valid_until", None),
        "transaction": getattr(result, "transaction", None),
    }
