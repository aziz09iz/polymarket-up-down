"""Validasi statistik varian strategi pada data book recorder.

Kriteria riset: **ROI ≥ 10% DAN t ≥ 2** (batas bawah CI 95% > 0), plus
konsistensi antara paruh pertama dan paruh kedua periode rekaman. ROI tinggi
dengan t kecil hanyalah noise.

Jalankan::

    python -m btc_updown.validate --db data/books.db
    python -m btc_updown.validate --db data/books_eth.db --pair eth
"""

import argparse
import math
import sqlite3
import time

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
from .feeds.polymarket import MARKET_PAIRS
from .replay import load_books, load_token_sides, replay, slugs_without_side
from .strategy import MODES

STAKE = 10.0
TARGET_ROI = 10.0
TARGET_T = 2.0


def trade_stats(pnls: list[float], stake: float = STAKE) -> dict | None:
    """ROI, t-stat, dan batas bawah CI 95% dari PnL per trade (net fee)."""
    n = len(pnls)
    if n < 2:
        return None
    mean = sum(pnls) / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in pnls) / (n - 1))
    se = sd / math.sqrt(n)
    return {
        "n": n,
        "mean": mean,
        "roi": mean / stake * 100,
        "t": mean / se if se else 0.0,
        "ci_low": (mean - 1.96 * se) / stake * 100,
    }


def evaluate_variant(trades, stake: float = STAKE, midpoint: int | None = None) -> dict | None:
    """Statistik satu varian; kalau ``midpoint`` diberi, pisahkan dua paruh."""
    net = [t[4] - t[5] for t in trades]
    stats = trade_stats(net, stake)
    if stats is None:
        return None
    won = sum(1 for t in trades if t[3])
    gross_win = sum(x for x in net if x > 0)
    gross_loss = -sum(x for x in net if x < 0)
    stats.update(
        {
            "wr": won / len(trades) * 100,
            "ask": sum(t[2] for t in trades) / len(trades),
            "pnl": sum(net),
            "pf": gross_win / gross_loss if gross_loss else float("inf"),
        }
    )
    if midpoint is not None:
        first = [t[4] - t[5] for t in trades if t[6] <= midpoint]
        second = [t[4] - t[5] for t in trades if t[6] > midpoint]
        a, b = trade_stats(first, stake), trade_stats(second, stake)
        stats["half_a"] = a["roi"] if a else None
        stats["half_b"] = b["roi"] if b else None
    return stats


def daily_roi(trades, stake: float = STAKE) -> dict[str, float]:
    """ROI per hari UTC (rata-rata PnL net per trade / stake)."""
    per_day: dict[str, list[float]] = {}
    for trade in trades:
        day = time.strftime("%Y-%m-%d", time.gmtime(trade[6]))
        per_day.setdefault(day, []).append(trade[4] - trade[5])
    return {day: sum(v) / len(v) / stake * 100 for day, v in per_day.items()}


def all_variants() -> list:
    variants = []
    for group in (
        DEFAULT_VARIANTS, rsi_variants(), rsi_bb_variants(), extra_variants(),
        research_variants(), indicator_variants(), timing_variants(),
        creative_variants(), frontier_variants(), macd_filter_variants(),
        extreme_variants(),
    ):
        variants += [v for v in group if v.mode in MODES]
    return variants


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validasi statistik varian (ROI + t)")
    parser.add_argument("--db", default="data/books.db")
    parser.add_argument(
        "--pair", choices=MARKET_PAIRS, default="btc", help="pair market (default: btc)"
    )
    parser.add_argument(
        "--symbol", default=None, help="simbol Binance (default: <PAIR>USDT)"
    )
    parser.add_argument("--stake", type=float, default=STAKE)
    parser.add_argument("--min-n", type=int, default=50)
    parser.add_argument("--top", type=int, default=20)
    parser.add_argument("--daily", action="store_true", help="tampilkan ROI per hari UTC")
    parser.add_argument("--only", default="", help="filter nama varian (dipisah koma)")
    args = parser.parse_args(argv)
    symbol = args.symbol or f"{args.pair.upper()}USDT"

    conn = sqlite3.connect(args.db)
    conn.execute("PRAGMA busy_timeout = 5000")
    slugs = slugs_without_side(conn)
    token_sides = load_token_sides(slugs, "data/token_sides.json")
    books, resolved = load_books(conn, token_sides)
    first = conn.execute("SELECT MIN(ts) FROM books").fetchone()[0]
    last = conn.execute("SELECT MAX(ts) FROM books").fetchone()[0]
    conn.close()
    if not books:
        print("tidak ada data book dengan resolusi")
        return 1

    candles = fetch_btc_candles(first - 3600, last, symbol=symbol)
    variants = all_variants()
    if args.only:
        keys = [k.strip().lower() for k in args.only.split(",") if k.strip()]
        variants = [v for v in variants if any(k in v.name.lower() for k in keys)]
    results = replay(
        candles, books, resolved, variants, stake=args.stake, pair=args.pair
    )
    midpoint = (first + last) // 2

    rows = []
    for name, res in results.items():
        stats = evaluate_variant(res["trades"], args.stake, midpoint)
        if stats is not None and stats["n"] >= args.min_n:
            rows.append((name, stats))
    rows.sort(key=lambda r: -r[1]["t"])

    print(
        f"pair: {args.pair} ({symbol}) · market: {len(books)} · "
        f"varian n≥{args.min_n}: {len(rows)} · durasi {((last-first)/3600):.1f} jam"
    )
    hdr = (
        f"{'variant':40s}{'N':>5s}{'WR%':>7s}{'ask':>7s}{'PnL':>9s}{'ROI%':>7s}"
        f"{'t':>6s}{'CI-low':>8s}{'PF':>6s}{'paruh1':>8s}{'paruh2':>8s}"
    )
    print(hdr)
    print("-" * len(hdr))
    shown = rows if args.top <= 0 else rows[: args.top]
    for name, s in shown:
        a = f"{s['half_a']:+7.1f}%" if s.get("half_a") is not None else "      -"
        b = f"{s['half_b']:+7.1f}%" if s.get("half_b") is not None else "      -"
        pf = "inf" if s["pf"] == float("inf") else f"{s['pf']:.2f}"
        print(
            f"{name[:40]:40s}{s['n']:5d}{s['wr']:7.2f}{s['ask']:7.4f}"
            f"{s['pnl']:+9.2f}{s['roi']:+6.1f}%{s['t']:+6.2f}"
            f"{s['ci_low']:+7.1f}%{pf:>6s}{a}{b}"
        )

    if args.daily:
        print("\n== ROI per hari (varian teratas) ==")
        for name, _stats in shown:
            per_day = daily_roi(results[name]["trades"], args.stake)
            days = " · ".join(f"{day}: {roi:+.1f}%" for day, roi in sorted(per_day.items()))
            print(f"{name[:36]:36s} {days}")

    hits = [r for r in rows if r[1]["roi"] >= TARGET_ROI and r[1]["t"] >= TARGET_T]
    print(f"\nMemenuhi target ROI ≥{TARGET_ROI:g}% dan t ≥{TARGET_T:g}: {len(hits)}")
    for name, s in hits:
        print(f"  {name}: ROI {s['roi']:+.1f}% · t {s['t']:.2f} · CI-low {s['ci_low']:+.1f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
