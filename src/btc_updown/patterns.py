"""Penambangan pola statistik dari hasil market dan book recorder.

Bukan indikator: yang diuji adalah statistik market itu sendiri, misalnya
"setelah 3 window Down berturut-turut, berapa peluang window berikutnya Up?"
atau "kalau ask Up 0.40 di menit ke-2, berapa win rate sebenarnya?"

Semua angka dibandingkan dengan base rate dan diberi z-score binomial supaya
pola dengan n kecil tidak dianggap edge.

Jalankan::

    python -m btc_updown.patterns --db data/books.db
"""

import argparse
import json
import math
import sqlite3
from collections import defaultdict
from pathlib import Path

MARKET_SECONDS = 300
OFFSETS = (60, 120, 180, 240)  # detik setelah window mulai
BUCKET = 0.05


def binomial_z(wins: int, n: int, base: float) -> float:
    """z-score jumlah kemenangan vs base rate (aproksimasi normal)."""
    if n <= 0 or not (0 < base < 1):
        return 0.0
    se = math.sqrt(base * (1 - base) / n)
    return (wins / n - base) / se if se else 0.0


def load_series(conn: sqlite3.Connection, token_sides: dict) -> list[dict]:
    """Urutan market resolved + seri ask Up-nya, terurut waktu."""
    markets = []
    for slug, start_ts, resolved in conn.execute(
        "SELECT slug, start_ts, resolved FROM markets WHERE resolved IS NOT NULL ORDER BY start_ts"
    ):
        start = start_ts or int(slug.rsplit("-", 1)[-1])
        rows = conn.execute(
            "SELECT ts, token, side, best_ask FROM books WHERE slug = ? ORDER BY ts", (slug,)
        ).fetchall()
        mapping = token_sides.get(slug) or {}
        up = []
        for ts, token, side, ask in rows:
            label = side or mapping.get(token)
            if label == "Up" and ask is not None:
                up.append((ts, float(ask)))
        markets.append({"slug": slug, "start": int(start), "resolved": resolved, "up": up})
    return markets


def streak_stats(
    markets: list[dict], max_k: int = 5, min_n: int = 20
) -> tuple[list[tuple], float]:
    """(k, arah sebelumnya, hasil berikutnya, n, p, base, z)."""
    ordered = sorted(markets, key=lambda m: m["start"])
    outcomes = [(m["start"], m["resolved"]) for m in ordered]
    base_up = sum(1 for _s, r in outcomes if r == "Up") / len(outcomes) if outcomes else 0.0
    rows = []
    for k in range(1, max_k + 1):
        for prev in ("Up", "Down"):
            counts: dict[str, int] = defaultdict(int)
            for i in range(k, len(outcomes)):
                # hanya window yang benar-benar berurutan (tanpa lubang)
                if outcomes[i - k][0] != outcomes[i][0] - k * MARKET_SECONDS:
                    continue
                window = [r for _s, r in outcomes[i - k:i]]
                if all(r == prev for r in window):
                    counts[outcomes[i][1]] += 1
            n = sum(counts.values())
            if n < min_n:
                continue
            for nxt in ("Up", "Down"):
                p = counts[nxt] / n
                base = base_up if nxt == "Up" else 1 - base_up
                rows.append((k, prev, nxt, n, p, base, binomial_z(counts[nxt], n, base)))
    return rows, base_up


def calibration(
    markets: list[dict], offsets=OFFSETS, bucket: float = BUCKET, min_n: int = 15
) -> list[tuple]:
    """(offset, bucket harga, n, win rate Up, z vs harga bucket)."""
    rows = []
    for offset in offsets:
        cells: dict[float, list[int]] = defaultdict(lambda: [0, 0])
        for m in markets:
            target = m["start"] + offset
            sample = None
            for ts, ask in m["up"]:
                if ts <= target:
                    sample = ask
                else:
                    break
            if sample is None or target - next(
                (ts for ts, _a in reversed(m["up"]) if ts <= target), target
            ) > 20:
                continue
            key = round(sample / bucket) * bucket
            cells[key][0] += 1
            cells[key][1] += 1 if m["resolved"] == "Up" else 0
        for key, (n, wins) in sorted(cells.items()):
            if n < min_n or not (0 < key < 1):
                continue
            rows.append((offset, key, n, wins / n, binomial_z(wins, n, key)))
    return rows


def hour_stats(markets: list[dict], min_n: int = 20) -> list[tuple]:
    """(jam UTC, n, win rate Up, z vs base rate)."""
    base_up = sum(1 for m in markets if m["resolved"] == "Up") / len(markets) if markets else 0.0
    cells: dict[int, list[int]] = defaultdict(lambda: [0, 0])
    for m in markets:
        hour = (m["start"] // 3600) % 24
        cells[hour][0] += 1
        cells[hour][1] += 1 if m["resolved"] == "Up" else 0
    return [
        (hour, n, wins / n, binomial_z(wins, n, base_up))
        for hour, (n, wins) in sorted(cells.items())
        if n >= min_n
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pola statistik market dari book recorder")
    parser.add_argument("--db", default="data/books.db")
    parser.add_argument("--min-n", type=int, default=20)
    parser.add_argument("--top", type=int, default=15)
    args = parser.parse_args(argv)

    conn = sqlite3.connect(args.db)
    conn.execute("PRAGMA busy_timeout = 5000")
    cache_path = Path("data/token_sides.json")
    token_sides = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    markets = load_series(conn, token_sides)
    conn.close()
    if len(markets) < 30:
        print(f"butuh lebih banyak market resolved (ada {len(markets)})")
        return 1

    streak, base_up = streak_stats(markets, min_n=args.min_n)
    print(f"market: {len(markets)} · base rate Up: {base_up * 100:.1f}%")
    print("\n== Pola streak (window berurutan) ==")
    hdr = f"{'k':>2s}{'sebelum':>8s}{'berikut':>9s}{'n':>6s}{'peluang':>9s}{'base':>7s}{'z':>7s}"
    print(hdr)
    print("-" * len(hdr))
    for k, prev, nxt, n, p, base, z in sorted(streak, key=lambda r: -abs(r[6]))[: args.top]:
        print(f"{k:2d}{prev:>8s}{nxt:>9s}{n:6d}{p * 100:8.1f}%{base * 100:6.1f}%{z:+7.2f}")

    print("\n== Kalibrasi harga ask Up vs hasil (offset detik) ==")
    hdr = f"{'offset':>6s}{'bucket':>8s}{'n':>6s}{'win Up':>9s}{'z':>7s}"
    print(hdr)
    print("-" * len(hdr))
    for offset, key, n, p, z in sorted(calibration(markets, min_n=args.min_n), key=lambda r: -abs(r[4]))[: args.top]:
        print(f"{offset:6d}{key:8.2f}{n:6d}{p * 100:8.1f}%{z:+7.2f}")

    print("\n== Per jam UTC ==")
    for hour, n, p, z in hour_stats(markets, min_n=args.min_n):
        print(f"{hour:02d}:00  n={n:4d}  Up {p * 100:5.1f}%  z={z:+.2f}")
    print(
        "\nCatatan: dengan banyak sel yang diuji, |z| < 2.5 bisa muncul dari kebetulan. "
        "Pola dianggap kandidat hanya kalau |z| besar DAN konsisten di beberapa offset/periode."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
