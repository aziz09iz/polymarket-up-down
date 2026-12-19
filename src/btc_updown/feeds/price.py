"""Harga BTC/USDT gratis: WebSocket Binance sebagai sumber utama, REST fallback.

WebSocket dipakai untuk update real-time candle 1 menit. Kalau paket
``websockets`` tidak terpasang atau koneksi mati, bot otomatis memakai REST
(Binance, lalu OKX/Coinbase).
"""

import json
import threading
import time
from typing import Any

from ..models import Candle
from .http import HttpError, get_json

ws_connect: Any = None
try:  # pragma: no cover - tergantung environment
    from websockets.sync.client import connect as _ws_connect

    ws_connect = _ws_connect
    WS_AVAILABLE = True
except ImportError:  # pragma: no cover
    WS_AVAILABLE = False

BINANCE_WS = "wss://stream.binance.com:9443/stream?streams=btcusdt@kline_1m"


def parse_binance_kline(raw: str | bytes) -> Candle | None:
    """Parse pesan kline Binance menjadi Candle."""
    try:
        msg = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return None
    data = msg.get("data") if isinstance(msg, dict) else None
    k = (data or {}).get("k") or {}
    if k.get("t") is None or k.get("c") is None:
        return None
    if k.get("s") not in (None, "BTCUSDT"):
        return None
    try:
        return Candle(
            ts=int(k["t"]) // 1000,
            open=float(k["o"]),
            high=float(k["h"]),
            low=float(k["l"]),
            close=float(k["c"]),
            volume=float(k.get("v", 0) or 0),
        )
    except (KeyError, TypeError, ValueError):
        return None


class CandleStore:
    """Penyimpanan candle thread-safe, keyed by open time."""

    def __init__(self):
        self._lock = threading.Lock()
        self._candles: dict[int, Candle] = {}
        self.last_update = 0.0

    def upsert(self, candle: Candle) -> None:
        with self._lock:
            self._candles[candle.ts] = candle
            self.last_update = time.time()

    def replace(self, candles) -> None:
        with self._lock:
            self._candles = {c.ts: c for c in candles}
            self.last_update = time.time()

    def all(self, limit: int | None = None) -> list[Candle]:
        with self._lock:
            items = sorted(self._candles.values(), key=lambda c: c.ts)
        return items[-limit:] if limit else items


class BinanceKlineStream:
    """Thread WebSocket Binance -> CandleStore, dengan reconnect otomatis."""

    def __init__(self, store: CandleStore, url: str = BINANCE_WS):
        self.store = store
        self.url = url
        self.wake_event: threading.Event | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._conn: Any = None
        self._conn_lock = threading.Lock()

    def start(self) -> bool:
        if ws_connect is None:
            return False
        self._thread = threading.Thread(target=self._run, name="binance-kline-ws", daemon=True)
        self._thread.start()
        return True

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

    def _run(self) -> None:
        backoff = 1
        while not self._stop.is_set():
            try:
                with ws_connect(self.url, open_timeout=10, close_timeout=2, max_size=2**20) as ws:
                    with self._conn_lock:
                        self._conn = ws
                    backoff = 1
                    last_ts = None
                    for raw in ws:
                        if self._stop.is_set():
                            break
                        candle = parse_binance_kline(raw)
                        if candle is not None:
                            self.store.upsert(candle)
                            # Candle baru muncul = candle sebelumnya sudah closed.
                            if last_ts is not None and candle.ts != last_ts and self.wake_event is not None:
                                self.wake_event.set()
                            last_ts = candle.ts
            except Exception:  # noqa: BLE001 - reconnect
                pass
            finally:
                with self._conn_lock:
                    self._conn = None
            if self._stop.wait(backoff):
                break
            backoff = min(backoff * 2, 30)


class PriceFeed:
    """Candle BTC 1m: WebSocket utama, REST untuk bootstrap & fallback."""

    def __init__(
        self,
        provider: str = "binance",
        prefer_ws: bool = True,
        timeout: float = 15,
        ws_stale_seconds: float = 90.0,
    ):
        self.provider = (provider or "binance").lower()
        self.timeout = timeout
        self.ws_stale_seconds = ws_stale_seconds
        self.store = CandleStore()
        self.ws = BinanceKlineStream(self.store) if (prefer_ws and WS_AVAILABLE) else None
        self._started = False
        self._rest_lock = threading.Lock()
        self._last_rest = 0.0

    @property
    def websocket_available(self) -> bool:
        return ws_connect is not None

    @property
    def websocket_active(self) -> bool:
        return self.ws is not None

    def set_wake_event(self, event) -> bool:
        """Bangunkan loop utama saat candle 1m baru (candle lama closed)."""
        if self.ws is None:
            return False
        self.ws.wake_event = event
        return True

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> None:
        if self._started:
            return
        self._started = True
        try:
            self._refresh_rest(force=True)
        except RuntimeError:
            pass  # WS mungkin masih bisa jalan
        if self.ws is not None:
            self.ws.start()

    def stop(self) -> None:
        if self.ws is not None:
            self.ws.stop()

    # -- REST --------------------------------------------------------------
    def _provider_candles(self, name: str, limit: int) -> list[Candle]:
        if name == "binance":
            rows = get_json(
                "https://api.binance.com/api/v3/klines",
                {"symbol": "BTCUSDT", "interval": "1m", "limit": limit},
                timeout=self.timeout,
            )
            return [
                Candle(int(r[0]) // 1000, float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5]))
                for r in rows
            ]
        if name == "okx":
            payload = get_json(
                "https://www.okx.com/api/v5/market/candles",
                {"instId": "BTC-USDT", "bar": "1m", "limit": min(limit, 300)},
                timeout=self.timeout,
            )
            rows = [
                Candle(int(r[0]) // 1000, float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5]))
                for r in payload.get("data", [])
            ]
            return sorted(rows, key=lambda c: c.ts)
        if name == "coinbase":
            rows = get_json(
                "https://api.exchange.coinbase.com/products/BTC-USD/candles",
                {"granularity": 60},
                timeout=self.timeout,
            )
            rows = sorted(rows, key=lambda r: r[0])[-limit:]
            # Coinbase: [time, low, high, open, close, volume]
            return [
                Candle(int(r[0]), float(r[3]), float(r[2]), float(r[1]), float(r[4]), float(r[5]))
                for r in rows
            ]
        raise ValueError(f"provider tidak dikenal: {name}")

    def _fetch_rest(self, limit: int = 200) -> list[Candle]:
        names = []
        for name in (self.provider, "binance", "okx", "coinbase"):
            if name and name not in names:
                names.append(name)
        errors = []
        for name in names:
            try:
                candles = self._provider_candles(name, limit)
            except (HttpError, OSError, ValueError, KeyError) as exc:
                errors.append(f"{name}: {exc}")
                continue
            if candles:
                return candles
        raise RuntimeError("semua price provider gagal: " + "; ".join(errors))

    def _refresh_rest(self, force: bool = False) -> None:
        with self._rest_lock:
            if not force and time.time() - self._last_rest < 60:
                return
            self._last_rest = time.time()
        self.store.replace(self._fetch_rest())

    # -- public ------------------------------------------------------------
    def get_candles(self, limit: int = 120) -> list[Candle]:
        if not self._started:
            self.start()
        stale = self.ws is None or (time.time() - self.store.last_update) > self.ws_stale_seconds
        if stale:
            try:
                self._refresh_rest()
            except RuntimeError:
                pass  # pakai data terakhir yang ada
        return self.store.all(limit)

    def closed_candles(self, limit: int = 120) -> list[Candle]:
        return [c for c in self.get_candles(limit) if c.closed]

    def last_price(self) -> float:
        candles = self.get_candles(2)
        if not candles:
            raise RuntimeError("harga BTC tidak tersedia")
        return candles[-1].close
