"""Uji strategi momentum menit terakhir memakai ask nyata dari book recorder.

Latar belakang: resolusi market BTC Up/Down 5m memakai TWAP 60 detik Chainlink
di akhir window vs TWAP 60 detik di awal window. TWAP awal adalah rata-rata
menit *sebelum* market mulai, jadi kalau harga naik di menit itu (momentum),
referensi awal berada di bawah harga entry dan sisi Up punya keunggulan
mekanis. Pertanyaan di sini: apakah win rate momentum itu sudah di-pricing
oleh ask market, sehingga masih ada EV setelah fee?

Sinyal:
- ``ret_bps`` = (close - open) / open x 10.000 dari candle 1m ``[start-60, start)``
- ``ret_bps > 0`` -> beli Up; ``ret_bps < 0`` -> beli Down (opsional ambang
  ``|ret_bps| >= threshold``)
- entry di ask pertama yang terekam di ``[start, start + max_offset]``
- menang kalau resolusi market = sisi yang dibeli
- fee taker Polymarket: ``shares x fee_rate x p x (1 - p)``

Jalankan::

    python -m btc_updown.momentum --db data/books.db --csv-1m data/btc_1m.csv
    python -m btc_updown.momentum --db data/books.db --csv-1m data/btc_1m.csv --thresholds 0,2,5,10
"""

import argparse
import math
import sqlite3
import time
from dataclasses import dataclass

from .candle_patterns import load_csv, twap_proxy_outcome
from .models import DOWN, UP, Candle

FEE_RATE = 0.05
STAKE = 10.0


# --------------------------------------------------------------------------
# Data recorder
# --------------------------------------------------------------------------
def load_markets(conn: sqlite3.Connection) -> list[tuple[str, int, int, str]]:
    """(slug, start_ts, end_ts, resolved) untuk market yang sudah resolved."""
    return [
        (slug, int(start_ts), int(end_ts), resolved)
        for slug, start_ts, end_ts, resolved in conn.execute(
            "SELECT slug, start_ts, end_ts, resolved FROM markets "
            "WHERE resolved IS NOT NULL AND start_ts IS NOT NULL ORDER BY start_ts"
        )
    ]


def load_first_asks(
    conn: sqlite3.Connection,
    markets: list[tuple[str, int, int, str]],
    max_offset: int = 60,
) -> dict[tuple[str, str], tuple[int, float]]:
    """Ask pertama per (slug, side) di rentang ``[start_ts, start_ts + max_offset]``."""
    start_by_slug = {slug: start_ts for slug, start_ts, _end_ts, _resolved in markets}
    first: dict[tuple[str, str], tuple[int, float]] = {}
    for slug, side, ts, ask in conn.execute(
        "SELECT slug, side, ts, best_ask FROM books ORDER BY ts"
    ):
        start = start_by_slug.get(slug)
        if start is None or ts < start or ts > start + max_offset or ask is None:
            continue
        key = (slug, side)
        if key not in first:
            first[key] = (int(ts), float(ask))
    return first


# --------------------------------------------------------------------------
# Sinyal & eksekusi
# --------------------------------------------------------------------------
def index_1m(candles: list[Candle]) -> dict[int, Candle]:
    return {c.ts: c for c in candles}


def momentum_return(candles_1m: dict[int, Candle], start_ts: int) -> float | None:
    """Return candle 1m terakhir sebelum market mulai, dalam bps."""
    candle = candles_1m.get(start_ts - 60)
    if candle is None or candle.open <= 0:
        return None
    return (candle.close - candle.open) / candle.open * 10_000


def momentum_side(ret_bps: float | None, threshold_bps: float = 0.0) -> str | None:
    """Sisi yang diisyaratkan momentum; None kalau nol atau di bawah ambang."""
    if ret_bps is None or ret_bps == 0:
        return None
    if abs(ret_bps) < threshold_bps:
        return None
    return UP if ret_bps > 0 else DOWN


def taker_fee(stake: float, odds: float, fee_rate: float = FEE_RATE) -> float:
    """Fee taker: shares x fee_rate x p x (1 - p) = stake x fee_rate x (1 - p)."""
    return stake * fee_rate * (1 - odds)


def trade_pnl(
    ask: float,
    won: bool,
    stake: float = STAKE,
    fee_rate: float = FEE_RATE,
) -> float:
    """PnL net per trade: payout - stake - fee (rugi = -stake - fee)."""
    shares = stake / ask
    fee = shares * fee_rate * ask * (1 - ask)
    return (shares - stake if won else -stake) - fee


def trade_stats(pnls: list[float], stake: float = STAKE) -> dict | None:
    """ROI rata-rata per trade, t-stat, dan batas bawah CI 95%."""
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
        "ci_high": (mean + 1.96 * se) / stake * 100,
    }


@dataclass
class Opportunity:
    slug: str
    start_ts: int
    resolved: str
    ret_bps: float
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


def build_opportunities(
    markets: list[tuple[str, int, int, str]],
    first_asks: dict[tuple[str, str], tuple[int, float]],
    candles_1m: dict[int, Candle],
    threshold_bps: float = 0.0,
) -> list[Opportunity]:
    """Pasangkan sinyal momentum dengan ask nyata dan resolusi."""
    out: list[Opportunity] = []
    for slug, start_ts, _end_ts, resolved in markets:
        ret = momentum_return(candles_1m, start_ts)
        side = momentum_side(ret, threshold_bps)
        if ret is None or side is None:
            continue
        up = first_asks.get((slug, UP))
        down = first_asks.get((slug, DOWN))
        picked = up if side == UP else down
        if picked is None or picked[1] <= 0:
            continue
        ts, ask = picked
        out.append(
            Opportunity(
                slug=slug,
                start_ts=start_ts,
                resolved=resolved,
                ret_bps=ret,
                side=side,
                ask=ask,
                proxy=twap_proxy_outcome(candles_1m, start_ts),
                ask_offset=ts - start_ts,
            )
        )
    return out


def build_baselines(
    markets: list[tuple[str, int, int, str]],
    first_asks: dict[tuple[str, str], tuple[int, float]],
    candles_1m: dict[int, Candle],
) -> dict[str, list[Opportunity]]:
    """Pembanding tanpa momentum: selalu Up, selalu Down, sisi lebih murah/mahal."""
    out: dict[str, list[Opportunity]] = {
        "selalu Up": [],
        "selalu Down": [],
        "sisi lebih murah": [],
        "sisi lebih mahal": [],
    }
    for slug, start_ts, _end_ts, resolved in markets:
        up = first_asks.get((slug, UP))
        down = first_asks.get((slug, DOWN))
        if up is None or down is None or up[1] <= 0 or down[1] <= 0:
            continue
        proxy = twap_proxy_outcome(candles_1m, start_ts)
        candidates = {
            "selalu Up": (UP, up),
            "selalu Down": (DOWN, down),
            "sisi lebih murah": (UP, up) if up[1] <= down[1] else (DOWN, down),
            "sisi lebih mahal": (UP, up) if up[1] >= down[1] else (DOWN, down),
        }
        for label, (side, (ts, ask)) in candidates.items():
            out[label].append(
                Opportunity(
                    slug=slug,
                    start_ts=start_ts,
                    resolved=resolved,
                    ret_bps=0.0,
                    side=side,
                    ask=ask,
                    proxy=proxy,
                    ask_offset=ts - start_ts,
                )
            )
    return out


def evaluate(
    opps: list[Opportunity],
    stake: float = STAKE,
    fee_rate: float = FEE_RATE,
) -> dict | None:
    """Ringkasan statistik: WR, ask rata-rata, PnL, ROI, t, CI-low."""
    if not opps:
        return None
    pnls = [
        trade_pnl(o.ask, o.won, stake=stake, fee_rate=fee_rate)
        for o in opps
    ]
    stats = trade_stats(pnls, stake)
    if stats is None:
        return None
    wins = sum(1 for o in opps if o.won)
    stats.update(
        {
            "wr": wins / len(opps) * 100,
            "ask": sum(o.ask for o in opps) / len(opps),
            "pnl": sum(pnls),
            "staked": stake * len(opps),
        }
    )
    proxy_known = [o for o in opps if o.proxy is not None]
    if proxy_known:
        stats["proxy_wr"] = sum(1 for o in proxy_known if o.proxy_won) / len(proxy_known) * 100
    return stats


def by_abs_return(
    opps: list[Opportunity],
    cuts: tuple[float, ...] = (3, 5, 10, 20),
    stake: float = STAKE,
    fee_rate: float = FEE_RATE,
) -> list[tuple[str, dict]]:
    """Kelompokkan berdasarkan |ret_bps| berurutan: [0,c1), [c1,c2), ..."""
    edges = [0.0, *cuts, float("inf")]
    out: list[tuple[str, dict]] = []
    for lo, hi in zip(edges, edges[1:], strict=False):
        subset = [o for o in opps if lo <= abs(o.ret_bps) < hi]
        stats = evaluate(subset, stake=stake, fee_rate=fee_rate)
        if stats is not None:
            label = f"[{lo:g},{hi:g})" if hi != float("inf") else f"[{lo:g},inf)"
            out.append((label, stats))
    return out


def by_ask(
    opps: list[Opportunity],
    cuts: tuple[float, ...] = (0.5, 0.55, 0.6, 0.65, 0.7),
    stake: float = STAKE,
    fee_rate: float = FEE_RATE,
) -> list[tuple[str, dict]]:
    """Kelompokkan berdasarkan ask saat entry (kalibrasi harga vs hasil)."""
    edges = [0.0, *cuts, 1.01]
    out: list[tuple[str, dict]] = []
    for lo, hi in zip(edges, edges[1:], strict=False):
        subset = [o for o in opps if lo <= o.ask < hi]
        stats = evaluate(subset, stake=stake, fee_rate=fee_rate)
        if stats is not None:
            out.append((f"[{lo:g},{hi:g})", stats))
    return out


# --------------------------------------------------------------------------
# Format
# --------------------------------------------------------------------------
HEADER = (
    f"{'label':20s}{'N':>6s}{'WR%':>7s}{'proxy%':>8s}{'ask':>7s}"
    f"{'PnL':>10s}{'ROI%':>8s}{'t':>7s}{'CI-low%':>9s}"
)


def format_row(label: str, stats: dict) -> str:
    proxy = f"{stats['proxy_wr']:7.2f}" if stats.get("proxy_wr") is not None else "      -"
    return (
        f"{label:20s}{stats['n']:6d}{stats['wr']:7.2f}{proxy}{stats['ask']:7.4f}"
        f"{stats['pnl']:+10.2f}{stats['roi']:+8.2f}{stats['t']:+7.2f}{stats['ci_low']:+9.2f}"
    )


def format_time(ts: int) -> str:
    return time.strftime("%m-%d %H:%M", time.gmtime(ts))


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Uji momentum menit terakhir vs ask nyata")
    parser.add_argument("--db", default="data/books.db")
    parser.add_argument("--csv-1m", default="data/btc_1m.csv")
    parser.add_argument("--stake", type=float, default=STAKE)
    parser.add_argument("--fee-rate", type=float, default=FEE_RATE)
    parser.add_argument("--max-offset", type=int, default=60, help="maks detik setelah market start untuk ask entry")
    parser.add_argument("--thresholds", default="0,2,5,10", help="ambang |ret| (bps), dipisah koma")
    args = parser.parse_args(argv)

    conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True, timeout=5)
    markets = load_markets(conn)
    first_asks = load_first_asks(conn, markets, max_offset=args.max_offset)
    conn.close()
    if not markets:
        print("tidak ada market resolved di database")
        return 1

    candles_1m = index_1m(load_csv(args.csv_1m))
    opps = build_opportunities(markets, first_asks, candles_1m)
    if not opps:
        print("tidak ada market yang bisa dipasangkan dengan candle 1m + ask")
        return 1
    used = [m for m in markets if (m[0], UP) in first_asks and (m[0], DOWN) in first_asks]
    offsets = sorted(o.ask_offset for o in opps)
    proxy_ok = sum(1 for o in opps if o.proxy is not None and o.proxy == o.resolved)
    proxy_n = sum(1 for o in opps if o.proxy is not None)
    print(
        f"market resolved: {len(markets)} · dengan ask Up+Down: {len(used)} · momentum |ret|>0: {len(opps)}"
    )
    if used:
        print(f"periode market terpakai: {format_time(used[0][1])} - {format_time(used[-1][1])} UTC")
    print(
        f"ask entry offset: min {offsets[0]}s · median {offsets[len(offsets) // 2]}s · max {offsets[-1]}s"
    )
    print(f"proxy TWAP vs resolusi: {proxy_ok}/{proxy_n} = {proxy_ok / proxy_n * 100:.2f}%" if proxy_n else "proxy: -")

    print("\n== Threshold momentum (resolusi Polymarket asli, fee taker) ==")
    print(HEADER)
    print("-" * len(HEADER))
    thresholds = [float(x) for x in args.thresholds.split(",") if x.strip()]
    for th in thresholds:
        subset = [o for o in opps if abs(o.ret_bps) >= th]
        stats = evaluate(subset, stake=args.stake, fee_rate=args.fee_rate)
        if stats is not None:
            print(format_row(f">={th:g} bps", stats))

    print("\n== Berdasarkan |return| menit terakhir ==")
    print(HEADER)
    print("-" * len(HEADER))
    for label, stats in by_abs_return(opps, stake=args.stake, fee_rate=args.fee_rate):
        print(format_row(label, stats))

    print("\n== Kalibrasi ask vs hasil (semua momentum) ==")
    print(HEADER)
    print("-" * len(HEADER))
    for label, stats in by_ask(opps, stake=args.stake, fee_rate=args.fee_rate):
        print(format_row(label, stats))

    all_stats = evaluate(opps, stake=args.stake, fee_rate=args.fee_rate)
    if all_stats is not None:
        print("\n== Semua momentum |ret|>0 ==")
        print(HEADER)
        print("-" * len(HEADER))
        print(format_row("all", all_stats))

    print("\n== Pembanding tanpa momentum ==")
    print(HEADER)
    print("-" * len(HEADER))
    for label, subset in build_baselines(markets, first_asks, candles_1m).items():
        stats = evaluate(subset, stake=args.stake, fee_rate=args.fee_rate)
        if stats is not None:
            print(format_row(label, stats))
    print(
        "\nCatatan: ROI% = PnL net / stake; t = mean(PnL per trade) / (std/sqrt(n)); "
        "CI-low% = batas bawah CI 95% ROI. Target riset: ROI >= 10% dan t >= 2."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
