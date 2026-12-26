"""Rekam order book CLOB nyata ke SQLite untuk riset (tanpa trading).

Menyimpan tiap detik: best bid/ask, tick size, jumlah level, dan 10 level
teratas kedua sisi untuk setiap token market crypto 5m (BTC, ETH, SOL, XRP,
DOGE, HYPE, BNB) yang aktif. Resolusi market diisi setelah market tutup,
sehingga data bisa dipakai untuk riset dengan harga ask/bid sungguhan (bukan
mid).

Satu pair = satu file SQLite (default: ``data/books.db`` untuk BTC,
``data/books_<pair>.db`` untuk pair lain). Jalankan satu proses per pair::

    python -m btc_updown.recorder --hours 24
    python -m btc_updown.recorder --pair eth --hours 360
"""

import argparse
import json
import signal
import sqlite3
import threading
import time
from pathlib import Path

from .feeds.polymarket import (
    MARKET_INTERVAL_SECONDS,
    MARKET_PAIRS,
    ClobOdds,
    PolymarketClient,
    aligned_start,
    market_slug,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS books (
    ts       INTEGER NOT NULL,
    slug     TEXT NOT NULL,
    token    TEXT NOT NULL,
    side     TEXT,
    best_bid REAL,
    best_ask REAL,
    tick     REAL,
    n_bid    INTEGER,
    n_ask    INTEGER,
    bids     TEXT,
    asks     TEXT,
    PRIMARY KEY (ts, token)
);
CREATE TABLE IF NOT EXISTS markets (
    slug         TEXT PRIMARY KEY,
    start_ts     INTEGER,
    end_ts       INTEGER,
    condition_id TEXT,
    resolved     TEXT,
    finalized_at INTEGER
);
"""

TOP_LEVELS = 10

# Nama kolom eksplisit: DB lama punya kolom side di akhir setelah ALTER TABLE,
# jadi INSERT posisional akan menukar nilai.
INSERT_BOOK = (
    "INSERT OR REPLACE INTO books "
    "(ts, slug, token, side, best_bid, best_ask, tick, n_bid, n_ask, bids, asks) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


def default_db(pair: str = "btc") -> str:
    """Lokasi DB default: BTC tetap di books.db, pair lain di books_<pair>.db."""
    if pair == "btc":
        return "data/books.db"
    return f"data/books_{pair}.db"


def compact(book: dict[float, float], reverse: bool = False) -> list[list[float]]:
    """Level terbaik lebih dulu, dibatasi ``TOP_LEVELS``."""
    levels = sorted(((p, s) for p, s in book.items() if s > 0), reverse=reverse)
    return [[round(p, 6), round(s, 6)] for p, s in levels[:TOP_LEVELS]]


def book_row(
    ts: int,
    slug: str,
    token: str,
    bids: dict[float, float],
    asks: dict[float, float],
    tick: float | None,
    side: str | None = None,
) -> tuple:
    best_bid = max(bids) if bids else None
    best_ask = min(asks) if asks else None
    return (
        ts, slug, token, side, best_bid, best_ask, tick, len(bids), len(asks),
        json.dumps(compact(bids, reverse=True)), json.dumps(compact(asks)),
    )


def finalize_market(conn: sqlite3.Connection, client: PolymarketClient, slug: str) -> None:
    """Isi hasil resmi market yang sudah tutup (kalau tersedia)."""
    try:
        market = client.fetch_market(slug, closed_first=True)
    except Exception:  # noqa: BLE001 - jangan hentikan recorder
        market = None
    resolved = market.resolved_outcome if market is not None else None
    conn.execute(
        "UPDATE markets SET resolved = ?, finalized_at = ? WHERE slug = ?",
        (resolved, int(time.time()), slug),
    )
    conn.commit()


def backfill_markets(
    conn: sqlite3.Connection,
    client: PolymarketClient,
    limit: int = 50,
    min_age: int = 120,
) -> int:
    """Finalisasi market yang sudah tutup tapi hasilnya belum tercatat.

    Resolusi resmi sering belum tersedia tepat saat market berakhir, jadi
    dicek ulang beberapa saat kemudian secara berkala.
    """
    rows = conn.execute(
        "SELECT slug FROM markets WHERE resolved IS NULL AND end_ts < ? "
        "ORDER BY end_ts DESC LIMIT ?",
        (int(time.time()) - min_age, limit),
    ).fetchall()
    for (slug,) in rows:
        finalize_market(conn, client, slug)
    return len(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Rekam order book CLOB Polymarket")
    parser.add_argument(
        "--pair", choices=MARKET_PAIRS, default="btc", help="pair market (default: btc)"
    )
    parser.add_argument(
        "--db",
        default=None,
        help="file SQLite output (default: data/books.db untuk btc, "
        "data/books_<pair>.db untuk pair lain)",
    )
    parser.add_argument("--interval", type=float, default=1.0, help="jeda sampling (detik)")
    parser.add_argument("--hours", type=float, default=0.0, help="berhenti setelah N jam (0 = terus)")
    args = parser.parse_args(argv)
    db_path = args.db or default_db(args.pair)

    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(
        "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; PRAGMA busy_timeout=5000;"
    )
    conn.executescript(SCHEMA)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(books)")]
    if "side" not in cols:  # DB lama sebelum kolom side
        conn.execute("ALTER TABLE books ADD COLUMN side TEXT")
    conn.commit()

    stop = threading.Event()

    def _stop(*_args):
        stop.set()

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    client = PolymarketClient()
    odds = ClobOdds(prefer_ws=True)
    market = None
    last_slug: str | None = None
    last_fetch = 0.0
    deadline = time.time() + args.hours * 3600 if args.hours > 0 else None
    last_backfill = 0.0
    print(f"recorder mulai ({args.pair}) -> {db_path}", flush=True)

    try:
        while not stop.is_set():
            if deadline is not None and time.time() >= deadline:
                break
            now = time.time()
            if now - last_backfill >= 300:  # hasil resmi menyusul beberapa menit
                last_backfill = now
                backfill_markets(conn, client)
            slug = market_slug(now, args.pair)
            if market is None or slug != last_slug or now - last_fetch > 30:
                if last_slug and slug != last_slug:
                    start = int(last_slug.rsplit("-", 1)[-1])
                    conn.execute(
                        "UPDATE markets SET end_ts = ? WHERE slug = ? AND end_ts IS NULL",
                        (start + MARKET_INTERVAL_SECONDS, last_slug),
                    )
                    finalize_market(conn, client, last_slug)
                market = client.fetch_market(slug)
                last_fetch = now
                if market is not None:
                    odds.update_market(market)
                    conn.execute(
                        "INSERT OR IGNORE INTO markets (slug, start_ts, end_ts, condition_id) "
                        "VALUES (?, ?, ?, ?)",
                        (
                            slug,
                            market.start_ts or aligned_start(now),
                            market.end_ts or aligned_start(now) + MARKET_INTERVAL_SECONDS,
                            market.condition_id,
                        ),
                    )
                    conn.commit()
                last_slug = slug

            if market is not None and odds.stream is not None:
                ts = int(now)
                written = False
                sides = dict(zip(market.token_ids, market.outcomes, strict=False))
                for token in market.token_ids:
                    snap = odds.stream.snapshot(token)
                    if snap is None:
                        continue
                    bids, asks, tick = snap
                    conn.execute(
                        INSERT_BOOK,
                        book_row(ts, slug, token, bids, asks, tick, sides.get(token)),
                    )
                    written = True
                if written:
                    conn.commit()
            stop.wait(max(0.2, args.interval))
    finally:
        odds.stop()
        if last_slug:
            finalize_market(conn, client, last_slug)
        conn.close()
    print(f"recorder {args.pair} berhenti", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
