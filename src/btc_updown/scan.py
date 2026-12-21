"""Scan konsistensi varian strategi lintas beberapa periode.

Total PnL saja mudah menipu: satu varian bisa untung besar di satu periode
dan rugi di periode lain. Modul ini membagi data menjadi beberapa periode
terpisah, menghitung PnL setelah fee per periode, lalu mengurutkan varian
berdasarkan jumlah periode yang positif.

Jalankan::

    python -m btc_updown.scan --hours 48 --periods 4
"""

import argparse
import time

from .backtest import (
    BASELINE_VARIANT,
    DEFAULT_VARIANTS,
    creative_variants,
    edge_variants,
    extra_variants,
    frontier_variants,
    indicator_variants,
    load_data,
    macd_filter_variants,
    research_variants,
    rsi_bb_variants,
    rsi_variants,
    simulate,
    timing_variants,
)

FEE_RATE = 0.05


def preset_variants(name: str = "all"):
    """Daftar varian untuk satu preset."""
    table = {
        "default": DEFAULT_VARIANTS,
        "rsi": rsi_variants(),
        "rsi-bb": rsi_bb_variants(),
        "extra": extra_variants(),
        "research": research_variants(),
        "indicator": indicator_variants(),
        "timing": timing_variants(),
        "creative": creative_variants(),
        "frontier": frontier_variants(),
        "macdfilter": macd_filter_variants(),
        "edge": edge_variants(),
    }
    if name == "all":
        out = []
        for key in ("default", "rsi", "rsi-bb", "extra", "research", "indicator", "timing", "creative", "frontier", "macdfilter", "edge"):
            out += table[key]
        return out + [BASELINE_VARIANT]
    return table[name] + [BASELINE_VARIANT]


def scan(
    hours: float = 48,
    periods: int = 4,
    stake: float = 10.0,
    preset: str = "all",
    cache: str = "data/btc_cache.json",
    min_n: int = 5,
    progress=print,
) -> list[tuple]:
    """Ranking varian: (periode positif, jumlah periode valid, total, terburuk)."""
    variants = preset_variants(preset)
    progress(f"{len(variants)} varian · {hours:g}h · {periods} periode")
    candles, data = load_data(hours, variants, cache_path=cache)

    first, last = candles[0].ts, candles[-1].ts
    span = (last - first) / periods
    rows = []
    for v in variants:
        result = simulate(candles, data, v, stake)
        buckets: list[list[float]] = [[] for _ in range(periods)]
        for trade in result.trades:
            idx = min(periods - 1, max(0, int((trade.entry_ts - first) // span)))
            buckets[idx].append(trade.pnl - trade.stake * FEE_RATE * (1 - trade.odds))
        pnls = [sum(b) for b in buckets]
        ns = [len(b) for b in buckets]
        valid = [p for p, n in zip(pnls, ns, strict=True) if n >= min_n]
        if not valid:
            continue
        rows.append((
            v.name,
            sum(1 for p in valid if p > 0),
            len(valid),
            sum(pnls),
            min(valid),
            ns,
        ))
    rows.sort(key=lambda r: (-r[1], -r[3]))
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scan konsistensi varian strategi")
    parser.add_argument("--hours", type=float, default=48)
    parser.add_argument("--periods", type=int, default=4)
    parser.add_argument("--stake", type=float, default=10.0)
    parser.add_argument(
        "--preset",
        default="all",
        choices=["all", "default", "rsi", "rsi-bb", "extra", "research", "indicator", "timing", "creative", "frontier", "macdfilter", "edge"],
    )
    parser.add_argument("--cache", default="data/btc_cache.json")
    parser.add_argument("--min-trades", type=int, default=5, help="minimum trade per periode")
    args = parser.parse_args(argv)

    started = time.time()
    rows = scan(
        hours=args.hours,
        periods=args.periods,
        stake=args.stake,
        preset=args.preset,
        cache=args.cache,
        min_n=args.min_trades,
    )
    hdr = f"{'variant':40s}{'periode+':>9s}{'total':>10s}{'terburuk':>10s}{'n/periode':>22s}"
    print("\n" + hdr)
    print("-" * len(hdr))
    for name, positive, valid, total, worst, ns in rows[:30]:
        print(f"{name[:40]:40s}{positive}/{valid:<7d}{total:+10.2f}{worst:+10.2f}   {str(ns):>18s}")
    print(f"\n{len(rows)} varian memenuhi syarat · {time.time() - started:.0f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
