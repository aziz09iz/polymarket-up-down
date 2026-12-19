"""Statistik order book dari rekaman ``books.db`` (tanpa trading).

Menjawab tiga pertanyaan riset:
1. Pola struktural: ask murah yang benar-benar tersedia vs hantu (umur level).
2. Peluang fill nyata untuk order 1 pUSD di berbagai batas harga.
3. Spread & kedalaman ask nyata vs harga mid (bias backtest lama).

Jalankan::

    python -m btc_updown.bookstats --db data/books.db
"""

import argparse
import json
import sqlite3
from collections import defaultdict
from pathlib import Path

CAPS = (0.30, 0.40, 0.50, 0.52, 0.55, 0.60, 0.70, 0.80, 0.90, 0.99)
STAKE = 1.0
SURVIVAL_THRESHOLDS = (0.10, 0.20, 0.30, 0.50)


def parse_levels(raw: str | None) -> list[tuple[float, float]]:
    try:
        return [(float(p), float(s)) for p, s in json.loads(raw or "[]")]
    except (TypeError, ValueError):
        return []


def fill_vwap(levels, cap: float, stake: float = STAKE) -> float | None:
    """Harga rata-rata untuk menghabiskan ``stake`` di level ≤ cap, atau None."""
    remaining, shares = stake, 0.0
    for price, size in sorted(levels):
        if price > cap + 1e-9:
            break
        take = min(size, remaining / price)
        if take <= 0:
            continue
        shares += take
        remaining -= take * price
        if remaining <= 1e-9:
            return stake / shares
    return None


def _sides_for(slug: str, rows, cache: dict) -> dict:
    sides = {token: side for token, side in rows if side}
    if len(sides) < 2:
        sides = {tok: s for tok, s in (cache.get(slug) or {}).items()}
    return sides


def analyze(db_path: str) -> dict:
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA busy_timeout = 5000")  # recorder bisa menulis bersamaan
    cache_path = Path("data/token_sides.json")
    cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}

    spreads: list[float] = []
    sums: list[float] = []
    fill_n: dict[float, int] = defaultdict(int)
    fill_vwaps = defaultdict(list)
    samples = 0
    runs = defaultdict(list)  # threshold -> durasi (detik)
    active: dict[str, float] = {}  # (token,threshold) -> start ts
    last_ts: dict[str, int] = {}

    slugs = [r[0] for r in conn.execute("SELECT DISTINCT slug FROM books")]
    for slug in slugs:
        rows = conn.execute(
            "SELECT ts, token, side, best_bid, best_ask, asks FROM books WHERE slug = ? ORDER BY ts",
            (slug,),
        ).fetchall()
        sides = _sides_for(slug, [(r[1], r[2]) for r in rows], cache)
        by_ts: dict[int, dict[str, float]] = defaultdict(dict)
        for ts, token, _side, bid, ask, levels_raw in rows:
            if ask is None:
                continue
            samples += 1
            if bid is not None and 0 < bid < ask < 1:
                spreads.append(ask - bid)
            side = sides.get(token)
            if side:
                by_ts[ts][side] = ask
            levels = parse_levels(levels_raw)
            for cap in CAPS:
                vwap = fill_vwap(levels, cap)
                if vwap is not None:
                    fill_n[cap] += 1
                    fill_vwaps[cap].append(vwap)
            # umur level: berapa lama best ask bertahan di bawah threshold
            for thr in SURVIVAL_THRESHOLDS:
                key = f"{token}:{thr}"
                if ask <= thr:
                    active.setdefault(key, ts)
                elif key in active:
                    runs[thr].append(ts - active.pop(key))
                if key in active and ts - last_ts.get(key, ts) > 5:
                    runs[thr].append(last_ts.get(key, ts) - active.pop(key))
                last_ts[key] = ts
        for asks in by_ts.values():
            if "Up" in asks and "Down" in asks:
                sums.append(asks["Up"] + asks["Down"])
    conn.close()

    def quant(values, q):
        if not values:
            return 0.0
        data = sorted(values)
        return data[min(len(data) - 1, int(q * (len(data) - 1)))]

    return {
        "samples": samples,
        "spread": {
            "n": len(spreads),
            "mean": sum(spreads) / len(spreads) if spreads else 0.0,
            "median": quant(spreads, 0.5),
            "p10": quant(spreads, 0.1),
            "p90": quant(spreads, 0.9),
            "ask_minus_mid_mean": (sum(spreads) / len(spreads) / 2) if spreads else 0.0,
        },
        "sum_asks": {
            "n": len(sums),
            "median": quant(sums, 0.5),
            "min": min(sums) if sums else 0.0,
            "p10": quant(sums, 0.1),
            "p90": quant(sums, 0.9),
            "below_1": sum(1 for s in sums if s < 1.0),
            "above_1_05": sum(1 for s in sums if s > 1.05),
        },
        "fill": {
            cap: {
                "rate": fill_n[cap] / samples if samples else 0.0,
                "median_vwap": quant(fill_vwaps[cap], 0.5),
            }
            for cap in CAPS
        },
        "survival": {
            thr: {
                "runs": len(runs[thr]),
                "median_s": quant(runs[thr], 0.5),
                "short_pct": (
                    sum(1 for d in runs[thr] if d < 2) / len(runs[thr]) * 100
                    if runs[thr] else 0.0
                ),
            }
            for thr in SURVIVAL_THRESHOLDS
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Statistik order book dari books.db")
    parser.add_argument("--db", default="data/books.db")
    args = parser.parse_args(argv)
    info = analyze(args.db)

    print(f"sampel book: {info['samples']:,}")
    sp = info["spread"]
    print("\n== Spread & bias mid ==")
    print(f"n={sp['n']:,} spread mean={sp['mean']:.4f} median={sp['median']:.4f} "
          f"p10={sp['p10']:.4f} p90={sp['p90']:.4f}")
    print(f"rata-rata (ask - mid) = {sp['ask_minus_mid_mean']:.4f} per share")
    sa = info["sum_asks"]
    print("\n== Struktur Up + Down (ask) ==")
    print(f"n={sa['n']:,} median={sa['median']:.4f} min={sa['min']:.4f} "
          f"p10={sa['p10']:.4f} p90={sa['p90']:.4f}")
    print(f"< 1.00 (arb): {sa['below_1']}  ·  > 1.05 (lebar): {sa['above_1_05']}")
    print("\n== Peluang fill 1 pUSD per batas harga ==")
    for cap, st in info["fill"].items():
        print(f"cap {cap:.2f}: fillable {st['rate']*100:5.1f}% · median VWAP {st['median_vwap']:.4f}")
    print("\n== Umur best ask di bawah threshold (detik) ==")
    for thr, st in info["survival"].items():
        print(f"≤ {thr:.2f}: {st['runs']:,} run · median {st['median_s']:.0f}s · "
              f"< 2 detik: {st['short_pct']:.0f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
