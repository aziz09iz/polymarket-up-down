"""Klien Polymarket publik: Gamma (market) + CLOB (order book, REST & WebSocket).

Tanpa API key. WebSocket CLOB dipakai sebagai sumber odds utama; REST menjadi
fallback.
"""

import json
import threading
import time
from datetime import datetime
from typing import Any

from ..models import Market
from .http import HttpError, get_json

ws_connect: Any = None
try:  # pragma: no cover - tergantung environment
    from websockets.sync.client import connect as _ws_connect

    ws_connect = _ws_connect
    WS_AVAILABLE = True
except ImportError:  # pragma: no cover
    WS_AVAILABLE = False

GAMMA_URL = "https://gamma-api.polymarket.com"
CLOB_URL = "https://clob.polymarket.com"
CLOB_WS_URL = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
MARKET_INTERVAL_SECONDS = 300  # market crypto up/down 5 menit
MARKET_PAIRS = ("btc", "eth", "sol", "xrp", "doge", "hype", "bnb")


# -- helpers ---------------------------------------------------------------
def aligned_start(ts: float | None = None) -> int:
    ts = int(ts if ts is not None else time.time())
    return ts - ts % MARKET_INTERVAL_SECONDS


def market_slug(ts: float | None = None, pair: str = "btc") -> str:
    return f"{pair}-updown-5m-{aligned_start(ts)}"


def _as_list(value) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.strip().startswith("["):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return []
    return []


def _as_float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_iso(value: str | None) -> int:
    if not value:
        return 0
    try:
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return 0


def parse_market(raw: dict) -> Market:
    """Parse respons Gamma menjadi Market."""
    slug = str(raw.get("slug") or "")
    outcomes = [str(x) for x in _as_list(raw.get("outcomes"))]
    prices = [p for p in (_as_float(x) for x in _as_list(raw.get("outcomePrices"))) if p is not None]
    tokens = [str(x) for x in _as_list(raw.get("clobTokenIds"))]

    start_ts = 0
    suffix = slug.rsplit("-", 1)[-1]
    if suffix.isdigit():
        start_ts = int(suffix)
    end_ts = _parse_iso(raw.get("endDate")) or (
        start_ts + MARKET_INTERVAL_SECONDS if start_ts else 0
    )

    closed = bool(raw.get("closed"))
    resolved = None
    if (
        closed
        and len(prices) == len(outcomes)
        and prices.count(1.0) == 1
        and all(p in (0.0, 1.0) for p in prices)
    ):
        resolved = outcomes[prices.index(1.0)]

    return Market(
        slug=slug,
        condition_id=str(raw.get("conditionId") or ""),
        question=str(raw.get("question") or ""),
        outcomes=outcomes,
        token_ids=tokens,
        outcome_prices=prices,
        best_bid=_as_float(raw.get("bestBid")),
        best_ask=_as_float(raw.get("bestAsk")),
        tick_size=_as_float(raw.get("orderPriceMinTickSize")),
        start_ts=start_ts,
        end_ts=end_ts,
        active=bool(raw.get("active")),
        closed=closed,
        resolved_outcome=resolved,
    )


# -- REST client ------------------------------------------------------------
class PolymarketClient:
    def fetch_market(self, slug: str, closed_first: bool = False) -> Market | None:
        """Ambil market berdasarkan slug. None kalau tidak ada.

        Gamma hanya mengembalikan market terbuka secara default, jadi market
        yang sudah tutup dicari dengan ``closed=true`` (dibutuhkan untuk
        settlement dan backtest). ``closed_first`` melewati percobaan pertama.
        """
        params = [{"slug": slug}]
        if closed_first:
            params = [{"slug": slug, "closed": "true"}, {"slug": slug}]
        else:
            params = [{"slug": slug}, {"slug": slug, "closed": "true"}]
        data = []
        for query in params:
            try:
                data = get_json(f"{GAMMA_URL}/markets", query)
            except HttpError as exc:
                if exc.status == 404:
                    return None
                raise
            if data:
                break
        if not data:
            return None
        return parse_market(data[0])

    def fetch_best_ask(self, token_id: str) -> float | None:
        """Harga ask terendah dari order book CLOB (REST)."""
        try:
            book = get_json(f"{CLOB_URL}/book", {"token_id": token_id})
        except HttpError:
            return None
        prices = []
        for level in book.get("asks") or []:
            try:
                size = float(level.get("size", 0))
                price = float(level.get("price"))
            except (TypeError, ValueError):
                continue
            if size > 0 and 0 < price < 1:
                prices.append(price)
        return min(prices) if prices else None

    def entry_ask(self, market: Market, side: str) -> tuple[float | None, str]:
        """Harga entry untuk sisi tertentu: (harga, sumber)."""
        token = market.token_for(side)
        if token:
            ask = self.fetch_best_ask(token)
            if ask is not None:
                return ask, "clob-rest"
        price = market.price_for(side)
        if price is not None:
            return price, "gamma-mid"
        return None, "none"


# -- CLOB WebSocket ---------------------------------------------------------
def apply_clob_message(
    asks: dict[str, dict[float, float]],
    msg: dict,
    ticks: dict[str, float] | None = None,
    cursors: dict[str, tuple[str, int]] | None = None,
    resync: set[str] | None = None,
    bids: dict[str, dict[float, float]] | None = None,
    updated: dict[str, float] | None = None,
) -> set[str]:
    """Update state order book dari satu pesan CLOB market channel.

    ``cursors`` menyimpan ``(epoch, seq)`` per asset dan ``resync`` asset yang
    book-nya tidak bisa dipercaya lagi (gap sequence / epoch berubah). Return
    asset yang perlu resync; pemanggil yang mengirim unsubscribe/subscribe
    atau reconnect.
    """
    need: set[str] = set()
    if not isinstance(msg, dict):
        return need
    etype = msg.get("event_type")
    if etype == "price_change":
        # Format sejak Sep 2025: price_changes[] berisi asset_id per level;
        # tidak ada asset_id di level atas pesan.
        for change in msg.get("price_changes") or []:
            asset = str(change.get("asset_id") or "")
            if not asset or (resync is not None and asset in resync):
                continue
            if cursors is not None:
                if asset not in asks:
                    continue  # belum ada snapshot book - entry dibuang
                epoch = str(change.get("epoch") or "")
                seq = change.get("seq")
                cursor = cursors.get(asset)
                if not epoch:
                    # Entry tanpa sequence hanya boleh dipakai kalau cursor juga
                    # belum sequenced (mis. setelah snapshot).
                    if cursor and cursor[0]:
                        need.add(asset)
                        asks.pop(asset, None)
                        continue
                elif cursor is None or not cursor[0]:
                    cursors[asset] = (epoch, int(seq or 0))
                elif cursor[0] != epoch:
                    need.add(asset)
                    asks.pop(asset, None)
                    continue
                elif seq is not None and int(seq) <= cursor[1]:
                    continue  # duplikat
                elif seq is not None and int(seq) == cursor[1] + 1:
                    cursors[asset] = (epoch, int(seq))
                else:
                    need.add(asset)
                    asks.pop(asset, None)
                    continue
            is_sell = str(change.get("side", "")).upper() == "SELL"
            if not is_sell and bids is None:
                continue  # BUY = sisi bid; dilewati kalau bid tidak dilacak
            target = asks if is_sell else bids
            if target is None:
                continue
            book = target.get(asset)
            if book is None:
                continue  # tanpa snapshot book, entry tidak bisa dipakai
            try:
                price = float(change["price"])
                size = float(change.get("size", 0))
            except (KeyError, TypeError, ValueError):
                continue
            if size <= 0:
                book.pop(price, None)
            else:
                book[price] = size
            if updated is not None:
                updated[asset] = time.time()
        if resync is not None:
            resync.update(need)
        return need

    asset = str(msg.get("asset_id") or "")
    if not asset:
        return need
    if etype == "tick_size_change" and ticks is not None:
        try:
            ticks[asset] = float(msg["new_tick_size"])
        except (KeyError, TypeError, ValueError):
            pass
        return need
    if etype == "book":
        epoch = str(msg.get("epoch") or "")
        seq = int(msg.get("seq") or 0)
        if cursors is not None:
            cursor = cursors.get(asset)
            if epoch and cursor and cursor[0] == epoch and seq < cursor[1]:
                return need  # book lebih lama dari cursor - abaikan
            cursors[asset] = (epoch, seq)
            if resync is not None:
                resync.discard(asset)
        snapshot_book: dict[float, float] = {}
        for level in msg.get("asks") or []:
            try:
                snapshot_book[float(level["price"])] = float(level.get("size", 0))
            except (KeyError, TypeError, ValueError):
                continue
        asks[asset] = snapshot_book
        if bids is not None:
            bid_book: dict[float, float] = {}
            for level in msg.get("bids") or []:
                try:
                    bid_book[float(level["price"])] = float(level.get("size", 0))
                except (KeyError, TypeError, ValueError):
                    continue
            bids[asset] = bid_book
        if updated is not None:
            updated[asset] = time.time()
        if ticks is not None and msg.get("tick_size") is not None:
            try:
                ticks[asset] = float(msg["tick_size"])
            except (TypeError, ValueError):
                pass
    return need


class ClobBookStream:
    """Thread WebSocket CLOB market channel untuk token aktif."""

    def __init__(self, url: str = CLOB_WS_URL):
        self.url = url
        self._lock = threading.Lock()
        self._asks: dict[str, dict[float, float]] = {}
        self._bids: dict[str, dict[float, float]] = {}
        self._ticks: dict[str, float] = {}
        self._updated: dict[str, float] = {}  # waktu update terakhir per asset
        self._cursors: dict[str, tuple[str, int]] = {}  # (epoch, seq) per asset
        self._resync: set[str] = set()
        self._tokens: tuple[str, ...] = ()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._conn: Any = None
        self._conn_lock = threading.Lock()

    def set_tokens(self, token_ids) -> None:
        tokens = tuple(str(t) for t in token_ids if t)
        with self._lock:
            if tokens == self._tokens:
                return
            self._tokens = tokens
        self._restart()

    def _restart(self) -> None:
        self._stop.set()
        with self._conn_lock:
            conn = self._conn
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001 - best effort
                pass
        if self._thread is not None:
            self._thread.join(timeout=3)
        self._stop = threading.Event()
        with self._lock:
            tokens = self._tokens
        if not tokens or ws_connect is None:
            return
        self._thread = threading.Thread(target=self._run, name="clob-market-ws", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        backoff = 1
        while not self._stop.is_set():
            with self._lock:
                tokens = list(self._tokens)
            if not tokens:
                return
            try:
                with ws_connect(self.url, open_timeout=10, close_timeout=2, max_size=2**22) as ws:
                    with self._conn_lock:
                        self._conn = ws
                    ws.send(json.dumps({"assets_ids": tokens, "type": "market"}))
                    backoff = 1
                    last_ping = time.monotonic()
                    with self._lock:
                        self._asks.clear()  # book lama tidak valid setelah reconnect
                        self._bids.clear()
                        self._ticks.clear()
                        self._updated.clear()
                        self._cursors.clear()
                        self._resync.clear()
                    need_resync = False
                    last_rx = time.monotonic()
                    while not self._stop.is_set():
                        now = time.monotonic()
                        # Koneksi half-open tidak mengirim close. PING dikirim
                        # tiap 10 detik dan server menjawab PONG, jadi diam >15
                        # detik berarti PONG hilang -> reconnect (tanpa request
                        # tambahan, cadence PING tetap sesuai aturan).
                        if now - last_rx > 15:
                            print(
                                time.strftime("%H:%M:%S"),
                                "[clob-ws] tidak ada data >15s - reconnect",
                                flush=True,
                            )
                            break
                        # Server meminta PING tiap 10 detik agar koneksi hidup.
                        if now - last_ping >= 10:
                            ws.send("PING")
                            last_ping = now
                        try:
                            raw = ws.recv(timeout=1)
                        except TimeoutError:
                            continue
                        last_rx = time.monotonic()
                        if raw == "PONG":
                            continue
                        try:
                            payload = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        messages = payload if isinstance(payload, list) else [payload]
                        with self._lock:
                            for msg in messages:
                                apply_clob_message(
                                    self._asks, msg, self._ticks, self._cursors,
                                    self._resync, self._bids, self._updated,
                                )
                            # Gap sequence / epoch berubah: reconnect agar dapat
                            # snapshot book baru (sesuai spesifikasi resmi).
                            need_resync = bool(self._resync)
                        if need_resync:
                            print(
                                time.strftime("%H:%M:%S"),
                                "[clob-ws] sequence gap - reconnect",
                                flush=True,
                            )
                            break
            except Exception:  # noqa: BLE001 - reconnect
                pass
            finally:
                with self._conn_lock:
                    self._conn = None
                with self._lock:
                    self._asks.clear()  # jangan pakai book basi setelah putus
                    self._bids.clear()
                    self._ticks.clear()
                    self._updated.clear()
                    self._cursors.clear()
                    self._resync.clear()
            if self._stop.wait(backoff):
                return
            backoff = min(backoff * 2, 30)

    def best_ask(self, token_id: str) -> float | None:
        with self._lock:
            book = self._asks.get(str(token_id)) or {}
            prices = [p for p, size in book.items() if size > 0]
        return min(prices) if prices else None

    def tick_size(self, token_id: str) -> float | None:
        with self._lock:
            return self._ticks.get(str(token_id))

    def snapshot(self, token_id: str):
        """Salinan (bids, asks, tick) untuk satu token, atau None kalau belum ada."""
        token = str(token_id)
        with self._lock:
            asks = dict(self._asks.get(token) or {})
            bids = dict(self._bids.get(token) or {})
            tick = self._ticks.get(token)
        if not asks and not bids:
            return None
        return bids, asks, tick

    def snapshot_age(self, token_id: str) -> float | None:
        """Umur update terakhir book token (detik), atau None kalau belum ada."""
        with self._lock:
            seen = self._updated.get(str(token_id))
        return (time.time() - seen) if seen else None

    def depth_up_to(self, token_id: str, price: float) -> float | None:
        """Total size ask di harga ≤ price (None kalau book belum ada)."""
        with self._lock:
            book = self._asks.get(str(token_id))
            if book is None:
                return None
            return sum(size for p, size in book.items() if size > 0 and p <= price + 1e-9)

    def stop(self) -> None:
        self._stop.set()
        with self._conn_lock:
            conn = self._conn
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001 - best effort
                pass
        if self._thread is not None:
            self._thread.join(timeout=3)


class ClobOdds:
    """Odds provider: WebSocket CLOB utama, fallback REST Gamma/CLOB."""

    def __init__(self, client: PolymarketClient | None = None, prefer_ws: bool = True):
        self.client = client or PolymarketClient()
        self.stream = ClobBookStream() if (prefer_ws and WS_AVAILABLE) else None

    @property
    def websocket_active(self) -> bool:
        return self.stream is not None

    def update_market(self, market: Market) -> None:
        if self.stream is not None:
            self.stream.set_tokens(market.token_ids)

    def entry_ask(self, market: Market, side: str) -> tuple[float | None, str]:
        token = market.token_for(side)
        if self.stream is not None and token:
            ask = self.stream.best_ask(token)
            if ask is not None:
                return ask, "clob-ws"
        return self.client.entry_ask(market, side)

    def tick_for(self, token_id: str | None) -> float | None:
        """Tick size market dari pesan WS (None kalau belum diketahui)."""
        if self.stream is None or not token_id:
            return None
        return self.stream.tick_size(token_id)

    def depth_for(self, token_id: str | None, price: float) -> float | None:
        """Depth ask di harga ≤ price dari book WS (None kalau tidak ada)."""
        if self.stream is None or not token_id:
            return None
        return self.stream.depth_up_to(token_id, price)

    def book_snapshot(
        self, token_id: str | None, max_price: float | None = None, max_age: float | None = None
    ) -> tuple[float | None, float, float] | None:
        """(ask terbaik, tick, depth ≤ max_price) dari book WS yang masih segar.

        Return None kalau stream tidak ada, book belum ada, atau umur book
        melebihi ``max_age`` — pemanggil harus fallback ke SDK REST.
        """
        if self.stream is None or not token_id:
            return None
        if max_age is not None:
            age = self.stream.snapshot_age(token_id)
            if age is None or age > max_age:
                return None
        snap = self.stream.snapshot(token_id)
        if snap is None:
            return None
        _bids, asks, tick = snap
        levels = [
            (price, size)
            for price, size in asks.items()
            if size > 0 and 0 < price < 1
        ]
        ask = min((price for price, _size in levels), default=None)
        bound = max_price if max_price is not None else (ask if ask is not None else 1.0)
        depth = sum(size for price, size in levels if price <= bound + 1e-9)
        return ask, float(tick or 0.01), depth

    def stop(self) -> None:
        if self.stream is not None:
            self.stream.stop()
