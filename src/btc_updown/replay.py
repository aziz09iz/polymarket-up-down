"""Replay strategi memakai harga ask nyata dari rekaman order book.

Sumber: ``data/books.db`` hasil ``python -m btc_updown.recorder`` dan candle
BTC 1m dari Binance. Berbeda dari backtest biasa (yang memakai harga mid),
entry di sini hanya terjadi kalau ask nyata tersedia saat itu, dengan depth
yang cukup dan fee taker.

Jalankan::

    python -m btc_updown.replay --db data/books.db
"""

import argparse
import bisect
import json
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

from .backtest import (
    DEFAULT_VARIANTS,
    creative_variants,
    extra_variants,
    extreme_variants,
    fetch_btc_candles,
    frontier_variants,
    indicator_variants,
    macd_filter_variants,
    research_variants,
    rsi_bb_variants,
    rsi_variants,
    timing_variants,
)
from .feeds.http import get_json
from .feeds.polymarket import MARKET_PAIRS, aligned_start, market_slug
from .models import DOWN, UP
from .strategy import MODES, evaluate

FEE_RATE = 0.05
MARKET_SECONDS = 300


@dataclass
class TokenBook:
    """Sampling book satu token, terurut waktu."""

    ts: list[int] = field(default_factory=list)
    ask: list[float] = field(default_factory=list)
    levels: list[list[tuple[float, float]]] = field(default_factory=list)

    def add(self, ts: int, ask: float | None, levels: list[tuple[float, float]]) -> None:
        self.ts.append(int(ts))
        self.ask.append(float(ask) if ask is not None else float("nan"))
        self.levels.append(levels)

    def at(self, ts: int, tolerance: int = 15):
        """(ask, levels) sampel terakhir pada/di sebelum ``ts``."""
        i = bisect.bisect_right(self.ts, ts) - 1
        if i < 0 or ts - self.ts[i] > tolerance:
            return None, None
        ask = self.ask[i]
        return (None if ask != ask else ask), self.levels[i]


@dataclass
class MarketBooks:
    up: TokenBook
    down: TokenBook

    def token(self, side: str) -> TokenBook:
        return self.up if side == UP else self.down

    def ask(self, side: str, ts: int) -> float | None:
        return self.token(side).at(ts)[0]

    def depth(self, side: str, ts: int, cap: float) -> float | None:
        _ask, levels = self.token(side).at(ts)
        if levels is None:
            return None
        return sum(size for price, size in levels if price <= cap + 1e-9)


def slugs_without_side(conn: sqlite3.Connection) -> list[str]:
    """Slug yang belum punya kolom ``side`` terisi (perlu lookup Gamma)."""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(books)")]
    if "side" not in cols:
        return [r[0] for r in conn.execute("SELECT DISTINCT slug FROM books")]
    return [
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT slug FROM books "
            "WHERE slug NOT IN (SELECT slug FROM books WHERE side IS NOT NULL)"
        )
    ]


def load_token_sides(slugs, cache_path: str = "") -> dict[str, dict[str, str]]:
    """Peta token -> sisi (Up/Down) dari Gamma, dengan cache JSON opsional."""
    cache: dict[str, dict[str, str]] = {}
    path = Path(cache_path) if cache_path else None
    if path is not None and path.exists():
        try:
            cache = json.loads(path.read_text())
        except (OSError, ValueError):
            cache = {}
    missing = [slug for slug in slugs if slug not in cache]
    for slug in missing:
        try:
            data = get_json(
                "https://gamma-api.polymarket.com/markets",
                {"slug": slug, "closed": "true"},
            ) or []
        except Exception:  # noqa: BLE001 - lewati, market tidak bisa dipetakan
            data = []
        if data:
            tokens, outcomes = data[0].get("clobTokenIds"), data[0].get("outcomes")
            if isinstance(tokens, str):
                tokens = json.loads(tokens)
            if isinstance(outcomes, str):
                outcomes = json.loads(outcomes)
            if tokens and outcomes:
                cache[slug] = {str(t): o for t, o in zip(tokens, outcomes, strict=False)}
        time.sleep(0.15)
    if path is not None and missing:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(cache))
    return cache


def load_books(
    conn: sqlite3.Connection,
    token_sides: dict[str, dict[str, str]] | None = None,
) -> tuple[dict[str, MarketBooks], dict[str, str]]:
    """Baca books + resolusi, petakan token ke sisi Up/Down.

    Pemetaan diambil dari kolom ``side`` (data baru) atau ``token_sides``
    (hasil Gamma). Tanpa pemetaan yang pasti, market dilewati - menebak dari
    harga akhir pernah menukar Up/Down dan membuat hasil replay palsu.
    """
    per_slug: dict[str, dict[str, TokenBook]] = {}
    sides: dict[str, dict[str, str]] = {}
    cols = [r[1] for r in conn.execute("PRAGMA table_info(books)")]
    side_expr = "side" if "side" in cols else "NULL"
    rows = conn.execute(
        f"SELECT slug, token, {side_expr} AS side, ts, best_ask, asks "
        "FROM books ORDER BY slug, ts"
    )
    for slug, token, side, ts, ask, asks in rows:
        try:
            levels = [(float(p), float(s)) for p, s in json.loads(asks or "[]")]
        except (TypeError, ValueError):
            levels = []
        per_slug.setdefault(slug, {}).setdefault(token, TokenBook()).add(ts, ask, levels)
        if side:
            sides.setdefault(slug, {})[token] = side

    resolved = {
        slug: res for slug, res in conn.execute("SELECT slug, resolved FROM markets") if res
    }
    books: dict[str, MarketBooks] = {}
    for slug, tokens in per_slug.items():
        if slug not in resolved:
            continue
        mapping = sides.get(slug) or (token_sides or {}).get(slug) or {}
        up_tok = next((t for t, s in mapping.items() if s == UP), None)
        down_tok = next((t for t, s in mapping.items() if s == DOWN), None)
        if up_tok not in tokens or down_tok not in tokens:
            continue
        books[slug] = MarketBooks(tokens[up_tok], tokens[down_tok])
    return books, resolved


def replay(candles, books, resolved, variants, stake: float = 10.0,
           cutoff: int = 30, fee: float = FEE_RATE, pair: str = "btc",
           window: int | None = 120) -> dict[str, dict]:
    """Putar ulang sinyal dengan ask nyata. Return hasil per varian.

    ``window`` membatasi candle terakhir yang dievaluasi (default 120, sama
    dengan ``runtime.candle_limit`` bot); ``None``/0 berarti seluruh histori.
    """
    results: dict[str, dict] = {
        v.name: {"trades": [], "skip_price": 0, "skip_depth": 0} for v in variants
    }
    done: dict[str, set[str]] = {v.name: set() for v in variants}
    closes: list[float] = []
    opens: list[float] = []
    highs: list[float] = []
    lows: list[float] = []
    volumes: list[float] = []
    timestamps: list[int] = []
    for candle in candles:
        closes.append(candle.close)
        opens.append(candle.open)
        highs.append(candle.high)
        lows.append(candle.low)
        volumes.append(candle.volume)
        timestamps.append(candle.ts)
        start = aligned_start(candle.ts)
        slug = market_slug(candle.ts, pair)
        book = books.get(slug)
        close_ts = candle.ts + 60
        if book is None or close_ts > start + MARKET_SECONDS - cutoff:
            continue
        frac = (close_ts - start) / MARKET_SECONDS
        lo = max(0, len(closes) - window) if window else 0
        w_closes = closes[lo:]
        w_highs = highs[lo:]
        w_lows = lows[lo:]
        w_volumes = volumes[lo:]
        w_opens = opens[lo:]
        w_timestamps = timestamps[lo:]
        for v in variants:
            if slug in done[v.name]:
                continue
            if not (v.entry_min_frac <= frac <= v.entry_max_frac):
                continue

            def ask_for(side, _book=book, _ts=close_ts):
                return _book.ask(side, _ts)

            d = evaluate(
                w_closes, ask_for, v.max_price, v.period, v.mult, v.mode,
                v.low, v.high, v.rsi_period, w_highs, w_lows, w_volumes,
                opens=w_opens, timestamps=w_timestamps,
                pattern=getattr(v, "pattern", ""), reverse=getattr(v, "reverse", False),
            )
            if d.action != "enter" or d.ask is None:
                if d.action == "skip" and d.reason.startswith("odds"):
                    results[v.name]["skip_price"] += 1
                continue
            need = stake / min(v.max_price, 0.99)
            depth = book.depth(d.side, close_ts, v.max_price)
            if depth is not None and depth + 1e-9 < need:
                results[v.name]["skip_depth"] += 1
                continue
            won = d.side == resolved[slug]
            shares = stake / d.ask
            results[v.name]["trades"].append(
                (slug, d.side, d.ask, won, shares - stake if won else -stake,
                 stake * fee * (1 - d.ask), close_ts)
            )
            done[v.name].add(slug)
    return results


def summarize(results: dict[str, dict], stake: float = 10.0) -> list[tuple]:
    rows = []
    for name, res in results.items():
        trades = res["trades"]
        n = len(trades)
        if not n:
            continue
        wins = sum(1 for t in trades if t[3])
        odds = sum(t[2] for t in trades) / n
        pnl = sum(t[4] for t in trades)
        fee = sum(t[5] for t in trades)
        staked = stake * n
        net = [x[4] - x[5] for x in trades]
        gross_win = sum(x for x in net if x > 0)
        gross_loss = -sum(x for x in net if x < 0)
        pf = gross_win / gross_loss if gross_loss else float("inf")
        rows.append((name, n, wins / n * 100, odds, pnl, pnl - fee,
                     (pnl - fee) / staked * 100, pf, res["skip_price"], res["skip_depth"]))
    rows.sort(key=lambda r: -r[5])
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Replay sinyal dengan ask nyata")
    parser.add_argument("--db", default="data/books.db")
    parser.add_argument(
        "--pair", choices=MARKET_PAIRS, default="btc", help="pair market (default: btc)"
    )
    parser.add_argument(
        "--symbol", default=None, help="simbol Binance (default: <PAIR>USDT)"
    )
    parser.add_argument("--stake", type=float, default=10.0)
    parser.add_argument("--only", default="", help="filter nama varian (dipisah koma)")
    args = parser.parse_args(argv)
    symbol = args.symbol or f"{args.pair.upper()}USDT"

    conn = sqlite3.connect(args.db)
    conn.execute("PRAGMA busy_timeout = 5000")  # recorder bisa menulis bersamaan
    slugs = slugs_without_side(conn)
    token_sides = load_token_sides(slugs, "data/token_sides.json")
    books, resolved = load_books(conn, token_sides)
    first = conn.execute("SELECT MIN(ts) FROM books").fetchone()[0]
    last = conn.execute("SELECT MAX(ts) FROM books").fetchone()[0]
    conn.close()
    if not books:
        print("tidak ada data book dengan resolusi")
        return 1
    print(
        f"pair: {args.pair} · market dengan book+resolusi: {len(books)} · "
        f"rentang {first} - {last}"
    )
    candles = fetch_btc_candles(first - 3600, last, symbol=symbol)
    print(f"candle {symbol}: {len(candles)}")

    all_variants = (
        DEFAULT_VARIANTS + rsi_variants() + rsi_bb_variants() + extra_variants()
        + research_variants() + indicator_variants() + timing_variants() + creative_variants() + frontier_variants() + macd_filter_variants() + extreme_variants()
    )
    variants = [v for v in all_variants if v.mode in MODES]
    if args.only:
        keys = [k.strip().lower() for k in args.only.split(",") if k.strip()]
        variants = [v for v in variants if any(k in v.name.lower() for k in keys)]
    results = replay(candles, books, resolved, variants, stake=args.stake, pair=args.pair)

    hdr = (
        f"{'variant':38s}{'N':>5s}{'win%':>6s}{'ask':>6s}{'PnL':>9s}"
        f"{'net':>9s}{'ROI':>7s}{'PF':>6s}{'skipP':>6s}{'skipD':>6s}"
    )
    print("\n" + hdr)
    print("-" * len(hdr))
    for name, n, win, odds, pnl, net, roi, pf, skipp, skipd in summarize(results, args.stake):
        pf_text = "inf" if pf == float("inf") else f"{pf:.2f}"
        print(
            f"{name[:38]:38s}{n:5d}{win:5.1f}%{odds:6.3f}{pnl:+9.2f}{net:+9.2f}"
            f"{roi:+6.1f}%{pf_text:>6s}{skipp:6d}{skipd:6d}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
