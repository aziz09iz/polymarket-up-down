"""Backtest library pola candlestick memakai book recorder (ask + resolusi asli).

Candle Binance BTCUSDT 5m disamakan dengan market di ``data/books.db``:
- window pola = ``pattern.lookback`` candle 5m sebelum market mulai
  (``start_ts - 300*k``, urut lama -> baru; candle terakhir berakhir tepat di
  ``start_ts``)
- sinyal diketahui di ``start_ts``; entry di ask pertama yang terekam pada
  ``[start_ts, start_ts + max_offset]`` untuk sisi yang diisyaratkan pola
- hasil = resolusi Polymarket asli (``markets.resolved``), fee taker 5%,
  stake $10
- ``proxy`` = proxy TWAP 60 detik dari candle 1m (pembanding resolusi)

Jalankan::

    python -m btc_updown.pattern_backtest --db data/books.db \\
        --csv-5m data/btc_5m.csv --csv-1m data/btc_1m.csv
"""

import argparse
import math
import sqlite3
from dataclasses import dataclass

from .candle_patterns import (
    PATTERNS,
    Pattern,
    load_csv,
    twap_proxy_outcome,
    wilson_interval,
)
from .models import DOWN, UP, Candle
from .momentum import (
    FEE_RATE,
    STAKE,
    format_time,
    load_first_asks,
    load_markets,
    trade_pnl,
    trade_stats,
)

LOOKBACK_SECONDS = 300


@dataclass
class PatternTrade:
    """Satu market yang kena sinyal pola dan berhasil dipasangkan dengan ask."""

    slug: str
    start_ts: int
    resolved: str
    side: str
    ask: float
    proxy: str | None = None
    ask_offset: int = 0

    @property
    def won(self) -> bool:
        return self.resolved == self.side

    @property
    def proxy_won(self) -> bool | None:
        return None if self.proxy is None else self.proxy == self.side


def reverse_pattern(pattern: Pattern) -> Pattern:
    """Pola yang sama tapi bertaruh ke sisi berlawanan (uji mean reversion)."""
    return Pattern(
        pattern.name,
        DOWN if pattern.side == UP else UP,
        pattern.lookback,
        pattern.check,
    )


def index_5m(candles: list[Candle]) -> dict[int, Candle]:
    return {c.ts: c for c in candles}


def pattern_window(
    candles_5m: dict[int, Candle], start_ts: int, lookback: int
) -> tuple[Candle, ...] | None:
    """Candle 5m terakhir sebelum ``start_ts``, urut lama -> baru."""
    window: list[Candle] = []
    for k in range(lookback, 0, -1):
        candle = candles_5m.get(start_ts - LOOKBACK_SECONDS * k)
        if candle is None:
            return None
        window.append(candle)
    return tuple(window)


def build_trades(
    markets: list[tuple[str, int, int, str]],
    first_asks: dict[tuple[str, str], tuple[int, float]],
    candles_5m: dict[int, Candle],
    candles_1m: dict[int, Candle],
    pattern: Pattern,
    max_offset: int = 60,
) -> list[PatternTrade]:
    """Pasangkan sinyal pola dengan ask nyata dan resolusi market."""
    out: list[PatternTrade] = []
    for slug, start_ts, _end_ts, resolved in markets:
        window = pattern_window(candles_5m, start_ts, pattern.lookback)
        if window is None or not pattern.check(window):
            continue
        picked = first_asks.get((slug, pattern.side))
        if picked is None or picked[1] <= 0:
            continue
        ts, ask = picked
        offset = ts - start_ts
        if offset < 0 or offset > max_offset:
            continue
        out.append(
            PatternTrade(
                slug=slug,
                start_ts=start_ts,
                resolved=resolved,
                side=pattern.side,
                ask=ask,
                proxy=twap_proxy_outcome(candles_1m, start_ts),
                ask_offset=offset,
            )
        )
    return out


def evaluate(
    trades: list[PatternTrade],
    stake: float = STAKE,
    fee_rate: float = FEE_RATE,
) -> dict | None:
    """Ringkasan: N, WR (resolusi asli & proxy), ask, PnL, ROI, t, CI-low."""
    if not trades:
        return None
    pnls = [trade_pnl(t.ask, t.won, stake=stake, fee_rate=fee_rate) for t in trades]
    stats = trade_stats(pnls, stake)
    if stats is None:
        return None
    wins = sum(1 for t in trades if t.won)
    stats.update(
        {
            "wr": wins / len(trades) * 100,
            "ask": sum(t.ask for t in trades) / len(trades),
            "pnl": sum(pnls),
            "staked": stake * len(trades),
        }
    )
    proxy_known = [t for t in trades if t.proxy is not None]
    if proxy_known:
        stats["proxy_wr"] = sum(1 for t in proxy_known if t.proxy_won) / len(proxy_known) * 100
    return stats


def run_patterns(
    markets: list[tuple[str, int, int, str]],
    first_asks: dict[tuple[str, str], tuple[int, float]],
    candles_5m: dict[int, Candle],
    candles_1m: dict[int, Candle],
    patterns: dict[str, Pattern] | None = None,
    stake: float = STAKE,
    fee_rate: float = FEE_RATE,
    max_offset: int = 60,
) -> list[tuple[Pattern, list[PatternTrade], dict | None]]:
    """Jalankan semua pola; return (pattern, trades, stats) sesuai registry."""
    selected = patterns if patterns is not None else PATTERNS
    out: list[tuple[Pattern, list[PatternTrade], dict | None]] = []
    for pattern in selected.values():
        trades = build_trades(
            markets,
            first_asks,
            candles_5m,
            candles_1m,
            pattern,
            max_offset=max_offset,
        )
        stats = evaluate(trades, stake=stake, fee_rate=fee_rate)
        out.append((pattern, trades, stats))
    return out


def format_result_row(name: str, side: str, stats: dict) -> str:
    proxy = f"{stats['proxy_wr']:7.2f}" if stats.get("proxy_wr") is not None else "      -"
    wins = round(stats["n"] * stats["wr"] / 100)
    ci_low, ci_high = wilson_interval(wins, stats["n"])
    return (
        f"{name:24s}{side:5s}{stats['n']:5d}{stats['wr']:8.2f}{proxy}"
        f"{stats['ask']:8.4f}{stats['pnl']:+10.2f}{stats['roi']:+8.2f}"
        f"{stats['t']:+7.2f}{stats['ci_low']:+9.2f}"
        f"  [{ci_low:4.1f},{ci_high:4.1f}]"
    )


HEADER = (
    f"{'pattern':24s}{'side':5s}{'N':>5s}{'WR%':>8s}{'proxy%':>8s}"
    f"{'ask':>8s}{'PnL':>10s}{'ROI%':>8s}{'t':>7s}{'CI-low%':>9s}  WR95%"
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Backtest library pola candlestick memakai book recorder"
    )
    parser.add_argument("--db", default="data/books.db")
    parser.add_argument("--csv-5m", default="data/btc_5m.csv")
    parser.add_argument("--csv-1m", default="data/btc_1m.csv")
    parser.add_argument("--stake", type=float, default=STAKE)
    parser.add_argument("--fee-rate", type=float, default=FEE_RATE)
    parser.add_argument("--max-offset", type=int, default=60)
    parser.add_argument("--min-n", type=int, default=10, help="minimal trade untuk ranking")
    parser.add_argument("--pattern", default="", help="nama pola, dipisah koma (default: semua)")
    parser.add_argument(
        "--reverse",
        action="store_true",
        help="taruhan ke sisi berlawanan dari pola (uji mean reversion)",
    )
    parser.add_argument("--by-ask", action="store_true", help="pecah bucket ask per pola")
    args = parser.parse_args(argv)

    pattern_names = [p.strip() for p in args.pattern.split(",") if p.strip()]
    unknown = [p for p in pattern_names if p not in PATTERNS]
    if unknown:
        print(f"pola tidak dikenal: {', '.join(unknown)}")
        return 1
    selected = {name: PATTERNS[name] for name in pattern_names} if pattern_names else PATTERNS
    if args.reverse:
        selected = {name: reverse_pattern(p) for name, p in selected.items()}

    conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True, timeout=5)
    markets = load_markets(conn)
    first_asks = load_first_asks(conn, markets, max_offset=args.max_offset)
    conn.close()
    if not markets:
        print("tidak ada market resolved di database")
        return 1

    candles_5m = index_5m(load_csv(args.csv_5m))
    candles_1m = {c.ts: c for c in load_csv(args.csv_1m)}
    used = [m for m in markets if (m[0], UP) in first_asks and (m[0], "Down") in first_asks]
    proxy_ok = sum(
        1
        for slug, start_ts, _end_ts, resolved in used
        if twap_proxy_outcome(candles_1m, start_ts) == resolved
    )
    print(
        f"market resolved: {len(markets)} · dengan ask Up+Down: {len(used)} · "
        f"pola diuji: {len(selected)}"
    )
    if used:
        print(f"periode market terpakai: {format_time(used[0][1])} - {format_time(used[-1][1])} UTC")
    if used:
        print(f"proxy TWAP vs resolusi (sisi Up): {proxy_ok}/{len(used)} = {proxy_ok / len(used) * 100:.2f}%")

    results = run_patterns(
        markets,
        first_asks,
        candles_5m,
        candles_1m,
        patterns=selected,
        stake=args.stake,
        fee_rate=args.fee_rate,
        max_offset=args.max_offset,
    )
    with_stats = [(p, t, s) for p, t, s in results if s is not None]
    without_stats = [p.name for p, _t, s in results if s is None]

    print("\n== Semua pola (urut t-stat menurun) ==")
    print(HEADER)
    print("-" * len(HEADER))
    for pattern, _trades, stats in sorted(
        with_stats, key=lambda r: (r[2]["t"] if r[2] else -math.inf), reverse=True
    ):
        if stats is None:
            continue
        print(format_result_row(pattern.name, pattern.side, stats))
    if without_stats:
        print(f"n < 2 (tidak bisa dihitung): {', '.join(without_stats)}")

    print(f"\n== Ranking (min N={args.min_n}) ==")
    ranked = [r for r in with_stats if r[2] is not None and r[2]["n"] >= args.min_n]
    if not ranked:
        print("belum ada pola dengan N cukup")
    else:
        print(HEADER)
        print("-" * len(HEADER))
        for pattern, _trades, stats in sorted(
            ranked, key=lambda r: (r[2]["roi"] if r[2] else -math.inf), reverse=True
        ):
            if stats is None:
                continue
            print(format_result_row(pattern.name, pattern.side, stats))

    targets = [
        r
        for r in ranked
        if r[2] is not None and r[2]["roi"] >= 10.0 and r[2]["t"] >= 2.0 and r[2]["ci_low"] > 0
    ]
    print(
        f"\nPola dengan ROI >= 10%, t >= 2, CI-low > 0: "
        f"{len(targets)}"
        + (f" ({', '.join(p.name for p, _t, _s in targets)})" if targets else "")
    )

    if args.by_ask:
        print("\n== Rincian bucket ask per pola ==")
        for pattern, trades, stats in with_stats:
            if stats is None or stats["n"] < args.min_n:
                continue
            print(f"\n{pattern.name} -> {pattern.side} (N={stats['n']})")
            print(f"{'bucket':12s}{'N':>5s}{'WR%':>8s}{'ask':>8s}{'ROI%':>8s}{'t':>7s}{'CI-low%':>9s}")
            for lo, hi in ((0.0, 0.4), (0.4, 0.5), (0.5, 0.6), (0.6, 0.7), (0.7, 1.01)):
                subset = [t for t in trades if lo <= t.ask < hi]
                sub_stats = evaluate(subset, stake=args.stake, fee_rate=args.fee_rate)
                label = f"[{lo:g},{hi:g})"
                if sub_stats is None:
                    print(f"{label:12s}{len(subset):5d}{'':8s}{'':8s}{'':8s}{'':7s}{'':9s}")
                else:
                    print(
                        f"{label:12s}{sub_stats['n']:5d}{sub_stats['wr']:8.2f}"
                        f"{sub_stats['ask']:8.4f}{sub_stats['roi']:+8.2f}"
                        f"{sub_stats['t']:+7.2f}{sub_stats['ci_low']:+9.2f}"
                    )

    print(
        "\nCatatan: ROI% = PnL net / stake; t = mean(PnL per trade) / (std/sqrt(n)); "
        "CI-low% = batas bawah CI 95% ROI. Target riset: ROI >= 10% dan t >= 2."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
