"""Riset pola candlestick untuk market BTC Up/Down 5m.

Pertanyaan yang diuji: kalau candle 5m sebelum market mulai membentuk pola
tertentu (engulfing, hammer, morning star, dsb), apakah candle 5m berikutnya
(market entry) lebih sering ditutup di arah yang diisyaratkan pola? Ini hanya
mengukur **win rate arah**, belum memakai odds ask maupun fee. Registry semua
pola ada di ``PATTERNS`` (lihat ``Pattern``); backtest yang sudah dipasangkan
dengan book recorder ada di ``btc_updown.pattern_backtest``.

Definisi (candle 1 = sebelumnya, candle 2 = terakhir):
- Bullish engulfing: candle 1 bearish, candle 2 bullish, dan body candle 2
  menutup seluruh body candle 1 (``open2 <= close1`` dan ``close2 >= open1``).
- Bearish engulfing: kebalikannya.
- ``strict``: memakai ketidaksamaan tegas (``open2 < close1`` dan
  ``close2 > open1``), bukan ``<=`` / ``>=``.
- ``full_range``: tambahan syarat wick candle 2 juga menutup high/low candle 1.
- ``body_ratio``: body candle 2 minimal sekian kali body candle 1.

Outcome candle entry = ``close > open`` (Up) atau ``close < open`` (Down).

Catatan penting: market Polymarket BTC Up/Down 5m resolve memakai TWAP 60 detik
Chainlink (lihat deskripsi market di Gamma), bukan open/close candle Binance.
Pada data rekaman 19-22 Des 2026, arah ``close vs open`` candle 5m hanya cocok
~87% dengan hasil market, sedangkan proxy TWAP 60 detik (rata-rata OHLC menit
sebelum start vs menit terakhir window) cocok ~96%.

Jalankan::

    python -m btc_updown.candle_patterns --csv data/btc_5m.csv
    python -m btc_updown.candle_patterns --refresh-days 730
"""

import argparse
import csv
import math
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .feeds.http import get_json
from .models import DOWN, UP, Candle

BINANCE_KLINES = "https://api.binance.com/api/v3/klines"
INTERVAL_SECONDS = {"1m": 60, "5m": 300}


# --------------------------------------------------------------------------
# Data
# --------------------------------------------------------------------------
def fetch_klines(
    interval: str = "5m",
    start_ts: int = 0,
    end_ts: int | None = None,
    symbol: str = "BTCUSDT",
) -> list[Candle]:
    """Ambil candle Binance [start_ts, end_ts) dengan pagination 1000 bar."""
    step_ms = INTERVAL_SECONDS[interval] * 1000
    end_ms = (end_ts if end_ts is not None else int(time.time())) * 1000
    cursor = start_ts * 1000
    candles: list[Candle] = []
    while cursor < end_ms:
        rows = get_json(
            BINANCE_KLINES,
            {
                "symbol": symbol,
                "interval": interval,
                "startTime": cursor,
                "endTime": end_ms,
                "limit": 1000,
            },
        )
        if not rows:
            break
        for r in rows:
            candles.append(
                Candle(
                    int(r[0]) // 1000,
                    float(r[1]),
                    float(r[2]),
                    float(r[3]),
                    float(r[4]),
                    float(r[5]),
                )
            )
        cursor = int(rows[-1][0]) + step_ms
        if len(rows) < 1000:
            break
    return candles


def load_csv(path: str | Path) -> list[Candle]:
    """Baca candle dari CSV (kolom: ts, open, high, low, close, volume)."""
    candles: list[Candle] = []
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            candles.append(
                Candle(
                    int(row["ts"]),
                    float(row["open"]),
                    float(row["high"]),
                    float(row["low"]),
                    float(row["close"]),
                    float(row.get("volume") or 0.0),
                )
            )
    return candles


def save_csv(path: str | Path, candles: list[Candle]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["ts", "open", "high", "low", "close", "volume"])
        for c in candles:
            writer.writerow([c.ts, c.open, c.high, c.low, c.close, c.volume])


def refresh_csv(path: str | Path, days: int, interval: str = "5m", symbol: str = "BTCUSDT") -> list[Candle]:
    """Fetch ``days`` terakhir dari Binance lalu gabungkan dengan cache CSV."""
    path = Path(path)
    step = INTERVAL_SECONDS[interval]
    cached = load_csv(path) if path.exists() else []
    now = int(time.time())
    start = now - days * 86400
    if cached:
        start = max(start, cached[-1].ts + step)
    fetched = fetch_klines(interval, start, now, symbol)
    merged = {c.ts: c for c in cached}
    for c in fetched:
        merged[c.ts] = c
    candles = [merged[ts] for ts in sorted(merged) if ts + step <= now]
    save_csv(path, candles)
    return candles


def candles_5m_from_1m(
    timestamps: list[int],
    opens: list[float],
    highs: list[float],
    lows: list[float],
    closes: list[float],
    volumes: list[float],
    count: int = 3,
) -> list[Candle] | None:
    """Agregasi ``count`` candle 5m lengkap terakhir dari candle 1m.

    Candle 1m terakhir harus berakhir tepat di batas 5 menit (``ts + 60``
    habis dibagi 300) dan tiap bucket harus punya 5 candle 1m berurutan.
    Return ``None`` kalau data tidak lengkap / tidak sejajar, supaya sinyal
    pola tidak muncul di tengah window 5m.
    """
    n = len(closes)
    if n == 0 or count <= 0:
        return None
    if not (
        len(timestamps) == len(opens) == len(highs) == len(lows) == len(volumes) == n
    ):
        return None
    last_end = timestamps[-1] + 60
    if last_end % 300 != 0:
        return None
    by_ts = {ts: i for i, ts in enumerate(timestamps)}
    out: list[Candle] = []
    for k in range(count, 0, -1):
        bucket = last_end - 300 * k
        idxs = [by_ts.get(bucket + 60 * j) for j in range(5)]
        if any(i is None for i in idxs):
            return None
        ids = [i for i in idxs if i is not None]
        out.append(
            Candle(
                ts=bucket,
                open=opens[ids[0]],
                high=max(highs[i] for i in ids),
                low=min(lows[i] for i in ids),
                close=closes[ids[-1]],
                volume=sum(volumes[i] for i in ids),
            )
        )
    return out


# --------------------------------------------------------------------------
# Pola
# --------------------------------------------------------------------------
def candle_direction(candle: Candle) -> str | None:
    """Arah candle: Up (close > open), Down (close < open), None kalau sama."""
    if candle.close > candle.open:
        return UP
    if candle.close < candle.open:
        return DOWN
    return None


def bullish_engulfing(
    prev: Candle, cur: Candle, strict: bool = False, full_range: bool = False
) -> bool:
    """Candle 1 bearish, candle 2 bullish, body candle 2 menutup body candle 1."""
    if not (prev.close < prev.open and cur.close > cur.open):
        return False
    if strict:
        if not (cur.open < prev.close and cur.close > prev.open):
            return False
    elif not (cur.open <= prev.close and cur.close >= prev.open):
        return False
    if full_range and not (cur.high >= prev.high and cur.low <= prev.low):
        return False
    return True


def bearish_engulfing(
    prev: Candle, cur: Candle, strict: bool = False, full_range: bool = False
) -> bool:
    """Candle 1 bullish, candle 2 bearish, body candle 2 menutup body candle 1."""
    if not (prev.close > prev.open and cur.close < cur.open):
        return False
    if strict:
        if not (cur.open > prev.close and cur.close < prev.open):
            return False
    elif not (cur.open >= prev.close and cur.close <= prev.open):
        return False
    if full_range and not (cur.high >= prev.high and cur.low <= prev.low):
        return False
    return True


def engulfing_signal(
    prev: Candle, cur: Candle, strict: bool = False, full_range: bool = False
) -> str | None:
    """Sisi yang diisyaratkan pola: Up untuk bullish engulfing, Down untuk bearish."""
    if bullish_engulfing(prev, cur, strict=strict, full_range=full_range):
        return UP
    if bearish_engulfing(prev, cur, strict=strict, full_range=full_range):
        return DOWN
    return None


def is_engulfing(
    prev: Candle,
    cur: Candle,
    kind: str,
    strict: bool = False,
    full_range: bool = False,
    body_ratio: float = 0.0,
) -> bool:
    """Cek pola ``bullish`` atau ``bearish`` termasuk filter ``body_ratio``."""
    prev_body = abs(prev.close - prev.open)
    cur_body = abs(cur.close - cur.open)
    if prev_body <= 0 or cur_body <= 0:
        return False
    if body_ratio > 0 and cur_body < body_ratio * prev_body:
        return False
    if kind == "bullish":
        return bullish_engulfing(prev, cur, strict=strict, full_range=full_range)
    if kind == "bearish":
        return bearish_engulfing(prev, cur, strict=strict, full_range=full_range)
    raise ValueError(f"jenis pola tidak dikenal: {kind!r}")


# --------------------------------------------------------------------------
# Library pola candlestick
# --------------------------------------------------------------------------
TOLERANCE = 0.0005  # 5 bps: toleransi "sejajar" untuk tweezer


@dataclass(frozen=True)
class Pattern:
    """Definisi pola: nama, sisi yang diisyaratkan, jumlah candle, dan fungsi cek.

    ``check`` menerima window candle ``lookback`` terakhir sebelum candle entry,
    urut dari yang paling lama (``w[-1]`` = candle paling baru, tepat sebelum
    market mulai).
    """

    name: str
    side: str
    lookback: int
    check: Callable[[tuple[Candle, ...]], bool]


def body(candle: Candle) -> float:
    return abs(candle.close - candle.open)


def candle_range(candle: Candle) -> float:
    return candle.high - candle.low


def upper_wick(candle: Candle) -> float:
    return candle.high - max(candle.open, candle.close)


def lower_wick(candle: Candle) -> float:
    return min(candle.open, candle.close) - candle.low


def is_doji(candle: Candle, max_body_ratio: float = 0.1) -> bool:
    rng = candle_range(candle)
    return rng > 0 and body(candle) <= max_body_ratio * rng


def _is_bull(candle: Candle) -> bool:
    return candle.close > candle.open


def _is_bear(candle: Candle) -> bool:
    return candle.close < candle.open


def _mid(candle: Candle) -> float:
    return (candle.open + candle.close) / 2


def _hammer_shape(candle: Candle) -> bool:
    return (
        body(candle) > 0
        and lower_wick(candle) >= 2 * body(candle)
        and upper_wick(candle) <= body(candle)
    )


def _inverted_hammer_shape(candle: Candle) -> bool:
    return (
        body(candle) > 0
        and upper_wick(candle) >= 2 * body(candle)
        and lower_wick(candle) <= body(candle)
    )


def _check_hammer(w: tuple[Candle, ...]) -> bool:
    return _is_bear(w[0]) and _hammer_shape(w[1])


def _check_hanging_man(w: tuple[Candle, ...]) -> bool:
    return _is_bull(w[0]) and _hammer_shape(w[1])


def _check_inverted_hammer(w: tuple[Candle, ...]) -> bool:
    return _is_bear(w[0]) and _inverted_hammer_shape(w[1])


def _check_shooting_star(w: tuple[Candle, ...]) -> bool:
    return _is_bull(w[0]) and _inverted_hammer_shape(w[1])


def _check_dragonfly_doji(w: tuple[Candle, ...]) -> bool:
    c = w[0]
    rng = candle_range(c)
    return rng > 0 and body(c) <= 0.1 * rng and lower_wick(c) >= 0.6 * rng and upper_wick(c) <= 0.1 * rng


def _check_gravestone_doji(w: tuple[Candle, ...]) -> bool:
    c = w[0]
    rng = candle_range(c)
    return rng > 0 and body(c) <= 0.1 * rng and upper_wick(c) >= 0.6 * rng and lower_wick(c) <= 0.1 * rng


def _check_bullish_marubozu(w: tuple[Candle, ...]) -> bool:
    c = w[0]
    rng = candle_range(c)
    return rng > 0 and _is_bull(c) and body(c) >= 0.9 * rng


def _check_bearish_marubozu(w: tuple[Candle, ...]) -> bool:
    c = w[0]
    rng = candle_range(c)
    return rng > 0 and _is_bear(c) and body(c) >= 0.9 * rng


def _check_bullish_harami(w: tuple[Candle, ...]) -> bool:
    prev, cur = w
    return (
        _is_bear(prev)
        and _is_bull(cur)
        and 0 < body(cur) < body(prev)
        and cur.open >= prev.close
        and cur.close <= prev.open
    )


def _check_bearish_harami(w: tuple[Candle, ...]) -> bool:
    prev, cur = w
    return (
        _is_bull(prev)
        and _is_bear(cur)
        and 0 < body(cur) < body(prev)
        and cur.open <= prev.close
        and cur.close >= prev.open
    )


def _check_piercing_line(w: tuple[Candle, ...]) -> bool:
    prev, cur = w
    return (
        _is_bear(prev)
        and _is_bull(cur)
        and cur.open <= prev.close
        and _mid(prev) < cur.close < prev.open
    )


def _check_dark_cloud_cover(w: tuple[Candle, ...]) -> bool:
    prev, cur = w
    return (
        _is_bull(prev)
        and _is_bear(cur)
        and cur.open >= prev.close
        and prev.open < cur.close < _mid(prev)
    )


def _check_tweezer_bottom(w: tuple[Candle, ...]) -> bool:
    prev, cur = w
    return (
        _is_bear(prev)
        and _is_bull(cur)
        and prev.low > 0
        and abs(prev.low - cur.low) <= TOLERANCE * prev.low
    )


def _check_tweezer_top(w: tuple[Candle, ...]) -> bool:
    prev, cur = w
    return (
        _is_bull(prev)
        and _is_bear(cur)
        and prev.high > 0
        and abs(prev.high - cur.high) <= TOLERANCE * prev.high
    )


def _check_bullish_kicker(w: tuple[Candle, ...]) -> bool:
    prev, cur = w
    return _is_bear(prev) and _is_bull(cur) and cur.open > prev.open


def _check_bearish_kicker(w: tuple[Candle, ...]) -> bool:
    prev, cur = w
    return _is_bull(prev) and _is_bear(cur) and cur.open < prev.open


def _check_morning_star(w: tuple[Candle, ...]) -> bool:
    c1, c2, c3 = w
    return (
        _is_bear(c1)
        and body(c1) > 0
        and body(c2) <= 0.5 * body(c1)
        and max(c2.open, c2.close) < c1.close
        and _is_bull(c3)
        and c3.close > _mid(c1)
    )


def _check_evening_star(w: tuple[Candle, ...]) -> bool:
    c1, c2, c3 = w
    return (
        _is_bull(c1)
        and body(c1) > 0
        and body(c2) <= 0.5 * body(c1)
        and min(c2.open, c2.close) > c1.close
        and _is_bear(c3)
        and c3.close < _mid(c1)
    )


def _check_morning_doji_star(w: tuple[Candle, ...]) -> bool:
    c1, c2, c3 = w
    return (
        _is_bear(c1)
        and is_doji(c2)
        and max(c2.open, c2.close) < c1.close
        and _is_bull(c3)
        and c3.close > _mid(c1)
    )


def _check_evening_doji_star(w: tuple[Candle, ...]) -> bool:
    c1, c2, c3 = w
    return (
        _is_bull(c1)
        and is_doji(c2)
        and min(c2.open, c2.close) > c1.close
        and _is_bear(c3)
        and c3.close < _mid(c1)
    )


def _check_three_white_soldiers(w: tuple[Candle, ...]) -> bool:
    c1, c2, c3 = w
    return (
        all(_is_bull(c) and upper_wick(c) <= body(c) for c in w)
        and c1.open <= c2.open <= c1.close
        and c2.open <= c3.open <= c2.close
        and c1.close < c2.close < c3.close
    )


def _check_three_black_crows(w: tuple[Candle, ...]) -> bool:
    c1, c2, c3 = w
    return (
        all(_is_bear(c) and lower_wick(c) <= body(c) for c in w)
        and c1.close <= c2.open <= c1.open
        and c2.close <= c3.open <= c2.open
        and c1.close > c2.close > c3.close
    )


def _check_three_inside_up(w: tuple[Candle, ...]) -> bool:
    c1, c2, c3 = w
    return _check_bullish_harami((c1, c2)) and _is_bull(c3) and c3.close > c2.close


def _check_three_inside_down(w: tuple[Candle, ...]) -> bool:
    c1, c2, c3 = w
    return _check_bearish_harami((c1, c2)) and _is_bear(c3) and c3.close < c2.close


def _check_three_outside_up(w: tuple[Candle, ...]) -> bool:
    c1, c2, c3 = w
    return bullish_engulfing(c1, c2) and _is_bull(c3) and c3.close > c2.close


def _check_three_outside_down(w: tuple[Candle, ...]) -> bool:
    c1, c2, c3 = w
    return bearish_engulfing(c1, c2) and _is_bear(c3) and c3.close < c2.close


def _check_bullish_abandoned_baby(w: tuple[Candle, ...]) -> bool:
    c1, c2, c3 = w
    return (
        _is_bear(c1)
        and is_doji(c2)
        and c2.high < c1.low
        and _is_bull(c3)
        and c3.open > c2.high
        and c3.close > _mid(c1)
    )


def _check_bearish_abandoned_baby(w: tuple[Candle, ...]) -> bool:
    c1, c2, c3 = w
    return (
        _is_bull(c1)
        and is_doji(c2)
        and c2.low > c1.high
        and _is_bear(c3)
        and c3.open < c2.low
        and c3.close < _mid(c1)
    )


PATTERNS: dict[str, Pattern] = {
    p.name: p
    for p in (
        # 1 candle (dengan konteks arah candle sebelumnya untuk pola reversal)
        Pattern("hammer", UP, 2, _check_hammer),
        Pattern("hanging_man", DOWN, 2, _check_hanging_man),
        Pattern("inverted_hammer", UP, 2, _check_inverted_hammer),
        Pattern("shooting_star", DOWN, 2, _check_shooting_star),
        Pattern("dragonfly_doji", UP, 1, _check_dragonfly_doji),
        Pattern("gravestone_doji", DOWN, 1, _check_gravestone_doji),
        Pattern("bullish_marubozu", UP, 1, _check_bullish_marubozu),
        Pattern("bearish_marubozu", DOWN, 1, _check_bearish_marubozu),
        # 2 candle
        Pattern("bullish_engulfing", UP, 2, lambda w: bullish_engulfing(w[0], w[1])),
        Pattern("bearish_engulfing", DOWN, 2, lambda w: bearish_engulfing(w[0], w[1])),
        Pattern("bullish_harami", UP, 2, _check_bullish_harami),
        Pattern("bearish_harami", DOWN, 2, _check_bearish_harami),
        Pattern("piercing_line", UP, 2, _check_piercing_line),
        Pattern("dark_cloud_cover", DOWN, 2, _check_dark_cloud_cover),
        Pattern("tweezer_bottom", UP, 2, _check_tweezer_bottom),
        Pattern("tweezer_top", DOWN, 2, _check_tweezer_top),
        Pattern("bullish_kicker", UP, 2, _check_bullish_kicker),
        Pattern("bearish_kicker", DOWN, 2, _check_bearish_kicker),
        # 3 candle
        Pattern("morning_star", UP, 3, _check_morning_star),
        Pattern("evening_star", DOWN, 3, _check_evening_star),
        Pattern("morning_doji_star", UP, 3, _check_morning_doji_star),
        Pattern("evening_doji_star", DOWN, 3, _check_evening_doji_star),
        Pattern("three_white_soldiers", UP, 3, _check_three_white_soldiers),
        Pattern("three_black_crows", DOWN, 3, _check_three_black_crows),
        Pattern("three_inside_up", UP, 3, _check_three_inside_up),
        Pattern("three_inside_down", DOWN, 3, _check_three_inside_down),
        Pattern("three_outside_up", UP, 3, _check_three_outside_up),
        Pattern("three_outside_down", DOWN, 3, _check_three_outside_down),
        Pattern("bullish_abandoned_baby", UP, 3, _check_bullish_abandoned_baby),
        Pattern("bearish_abandoned_baby", DOWN, 3, _check_bearish_abandoned_baby),
    )
}


# --------------------------------------------------------------------------
# Statistik
# --------------------------------------------------------------------------
def wilson_interval(wins: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """CI 95% Wilson untuk proporsi (persen)."""
    if n <= 0:
        return 0.0, 0.0
    p = wins / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (center - half) * 100, (center + half) * 100


def twap_proxy_outcome(candles_1m: dict[int, Candle], entry_ts: int) -> str | None:
    """Proxy hasil market Polymarket BTC Up/Down dari candle 1m Binance.

    Market BTC Up/Down 5m resolve dengan membandingkan TWAP 60 detik Chainlink
    di akhir window vs 60 detik sebelum window mulai (deskripsi market Gamma).
    Proxy: rata-rata OHLC menit ``[entry_ts-60, entry_ts)`` vs
    ``[entry_ts+240, entry_ts+300)``, Up kalau TWAP akhir >= TWAP awal.
    """
    start = candles_1m.get(entry_ts - 60)
    end = candles_1m.get(entry_ts + 240)
    if start is None or end is None:
        return None
    start_twap = (start.open + start.high + start.low + start.close) / 4
    end_twap = (end.open + end.high + end.low + end.close) / 4
    return UP if end_twap >= start_twap else DOWN


def candle_outcome(candle: Candle) -> str | None:
    """Outcome candle entry apa adanya: close > open = Up, close < open = Down."""
    return candle_direction(candle)


def engulfing_stats(
    candles: list[Candle],
    kind: str = "bullish",
    strict: bool = False,
    full_range: bool = False,
    body_ratio: float = 0.0,
    outcome_fn=None,
) -> dict | None:
    """Win rate arah candle entry setelah pola engulfing.

    ``outcome_fn(candle) -> 'Up'/'Down'/None`` menentukan cara menilai candle
    entry. Default: ``candle_outcome`` (open vs close candle 5m). Bisa diganti
    ``twap_proxy_outcome`` (butuh 1m candle, lihat ``with_twap_proxy``) atau
    fungsi sendiri.

    Return ``None`` kalau tidak ada kejadian. Kunci hasil:
    ``n``, ``wins``, ``losses``, ``ties``, ``win_rate`` (%), ``base_rate`` (%),
    ``diff`` (poin persen), ``z`` (z-score binomial vs base rate),
    ``ci_low``/``ci_high`` (CI 95% Wilson untuk win rate).
    """
    expected = UP if kind == "bullish" else DOWN
    outcome = outcome_fn or candle_outcome
    step = INTERVAL_SECONDS["5m"]
    wins = losses = ties = 0
    for i in range(2, len(candles)):
        prev, cur, entry = candles[i - 2], candles[i - 1], candles[i]
        # lewati kalau ada lubang data (bukan tiga candle 5m berurutan)
        if prev.ts + step != cur.ts or cur.ts + step != entry.ts:
            continue
        if not is_engulfing(prev, cur, kind, strict=strict, full_range=full_range, body_ratio=body_ratio):
            continue
        direction = outcome(entry)
        if direction is None:
            ties += 1
        elif direction == expected:
            wins += 1
        else:
            losses += 1

    decided = wins + losses
    if decided == 0:
        return None
    base = base_rate(candles, expected, outcome_fn=outcome)
    win_rate = wins / decided * 100
    ci_low, ci_high = wilson_interval(wins, decided)
    se = math.sqrt((base / 100) * (1 - base / 100) / decided)
    z = (win_rate - base) / (se * 100) if se else 0.0
    return {
        "kind": kind,
        "expected": expected,
        "n": decided,
        "wins": wins,
        "losses": losses,
        "ties": ties,
        "win_rate": win_rate,
        "base_rate": base,
        "diff": win_rate - base,
        "z": z,
        "ci_low": ci_low,
        "ci_high": ci_high,
    }


def pattern_stats(
    candles: list[Candle],
    pattern: Pattern,
    outcome_fn=None,
) -> dict | None:
    """Statistik win rate umum untuk satu ``Pattern``.

    Window ``pattern.lookback`` candle sebelum candle entry harus berurutan
    (tanpa lubang 5m). Return bentuk yang sama dengan ``engulfing_stats``,
    ditambah ``name``.
    """
    outcome = outcome_fn or candle_outcome
    step = INTERVAL_SECONDS["5m"]
    wins = losses = ties = 0
    for i in range(pattern.lookback, len(candles)):
        window = candles[i - pattern.lookback:i]
        if any(window[j].ts + step != window[j + 1].ts for j in range(len(window) - 1)):
            continue
        if window[-1].ts + step != candles[i].ts:
            continue
        if not pattern.check(tuple(window)):
            continue
        direction = outcome(candles[i])
        if direction is None:
            ties += 1
        elif direction == pattern.side:
            wins += 1
        else:
            losses += 1

    decided = wins + losses
    if decided == 0:
        return None
    base = base_rate(candles, pattern.side, outcome_fn=outcome)
    win_rate = wins / decided * 100
    ci_low, ci_high = wilson_interval(wins, decided)
    se = math.sqrt((base / 100) * (1 - base / 100) / decided)
    z = (win_rate - base) / (se * 100) if se else 0.0
    return {
        "name": pattern.name,
        "kind": pattern.name,
        "side": pattern.side,
        "expected": pattern.side,
        "n": decided,
        "wins": wins,
        "losses": losses,
        "ties": ties,
        "win_rate": win_rate,
        "base_rate": base,
        "diff": win_rate - base,
        "z": z,
        "ci_low": ci_low,
        "ci_high": ci_high,
    }


def all_pattern_stats(candles: list[Candle], outcome_fn=None) -> list[dict]:
    """Statistik semua pola di ``PATTERNS``, urut sesuai registry."""
    out: list[dict] = []
    for pattern in PATTERNS.values():
        stats = pattern_stats(candles, pattern, outcome_fn=outcome_fn)
        if stats is not None:
            out.append(stats)
    return out


def format_pattern_stats(stats: dict) -> str:
    """Baris ringkas: nama, sisi, n, WR, base, diff, z, CI95."""
    return (
        f"{stats['name']:24s} {stats['side']:4s} n={stats['n']:6d} "
        f"W={stats['wins']:6d} L={stats['losses']:6d} tie={stats['ties']:3d} "
        f"WR={stats['win_rate']:6.2f}% base={stats['base_rate']:5.2f}% "
        f"diff={stats['diff']:+5.2f} z={stats['z']:+5.2f} "
        f"CI95=[{stats['ci_low']:4.1f},{stats['ci_high']:4.1f}]"
    )


def base_rate(candles: list[Candle], side: str, outcome_fn=None) -> float:
    """Proporsi candle yang outcome-nya ``side`` dari seluruh candle valid."""
    outcome = outcome_fn or candle_outcome
    counts = {UP: 0, DOWN: 0}
    for c in candles:
        result = outcome(c)
        if result in counts:
            counts[result] += 1
    total = counts[UP] + counts[DOWN]
    if not total:
        return 0.0
    return counts[side] / total * 100


def with_twap_proxy(candles_1m: list[Candle]):
    """Buat ``outcome_fn(candle_5m)`` yang menilai entry dengan proxy TWAP."""
    by_ts = {c.ts: c for c in candles_1m}

    def outcome(candle: Candle) -> str | None:
        return twap_proxy_outcome(by_ts, candle.ts)

    return outcome


def stats_by_year(
    candles: list[Candle],
    kind: str,
    strict: bool = False,
    full_range: bool = False,
    body_ratio: float = 0.0,
    outcome_fn=None,
) -> dict[int, dict]:
    """Pecah statistik per tahun UTC untuk cek konsistensi periode."""
    per_year: dict[int, list[Candle]] = defaultdict(list)
    for c in candles:
        per_year[time.gmtime(c.ts).tm_year].append(c)
    out: dict[int, dict] = {}
    for year, subset in sorted(per_year.items()):
        stats = engulfing_stats(
            subset, kind, strict=strict, full_range=full_range, body_ratio=body_ratio, outcome_fn=outcome_fn
        )
        if stats is not None:
            out[year] = stats
    return out


def format_stats(label: str, stats: dict) -> str:
    return (
        f"{label:44s} n={stats['n']:6d} W={stats['wins']:6d} L={stats['losses']:6d} "
        f"tie={stats['ties']:3d} WR={stats['win_rate']:6.2f}% base={stats['base_rate']:5.2f}% "
        f"diff={stats['diff']:+5.2f} z={stats['z']:+5.2f} "
        f"CI95=[{stats['ci_low']:4.1f},{stats['ci_high']:4.1f}]"
    )


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Riset pola engulfing pada candle BTCUSDT 5m")
    parser.add_argument("--csv", default="data/btc_5m.csv", help="cache candle 5m")
    parser.add_argument("--twap-csv", default="", help="cache candle 1m untuk proxy resolusi TWAP")
    parser.add_argument("--refresh-days", type=int, default=0, help="fetch/update N hari terakhir dari Binance")
    parser.add_argument("--days", type=int, default=0, help="hanya analisa N hari terakhir (0 = semua)")
    parser.add_argument("--strict", action="store_true", help="pakai ketidaksamaan tegas untuk body engulf")
    parser.add_argument("--full-range", action="store_true", help="syarat tambahan: wick juga engulf")
    parser.add_argument("--body-ratio", type=float, default=0.0, help="body candle 2 >= rasio x body candle 1")
    parser.add_argument("--by-year", action="store_true", help="tampilkan rincian per tahun")
    parser.add_argument("--variants", action="store_true", help="bandingkan semua varian definisi")
    parser.add_argument("--all", action="store_true", help="jalankan semua pola di library PATTERNS")
    parser.add_argument("--pattern", default="", help="nama pola di library, dipisah koma")
    args = parser.parse_args(argv)

    if args.refresh_days:
        candles = refresh_csv(args.csv, args.refresh_days)
    else:
        candles = load_csv(args.csv)
    if args.days:
        cutoff = candles[-1].ts - args.days * 86400
        candles = [c for c in candles if c.ts >= cutoff]
    if len(candles) < 3:
        print("butuh lebih banyak candle")
        return 1

    first = time.strftime("%Y-%m-%d %H:%M", time.gmtime(candles[0].ts))
    last = time.strftime("%Y-%m-%d %H:%M", time.gmtime(candles[-1].ts))
    print(f"candle: {len(candles)} ({first} - {last} UTC)")
    print(f"base rate Up: {base_rate(candles, UP):.2f}% · Down: {base_rate(candles, DOWN):.2f}%")

    proxy_fn = with_twap_proxy(load_csv(args.twap_csv)) if args.twap_csv else None
    if proxy_fn is not None:
        print(
            f"proxy TWAP (1m): base rate Up {base_rate(candles, UP, outcome_fn=proxy_fn):.2f}% "
            f"· Down {base_rate(candles, DOWN, outcome_fn=proxy_fn):.2f}%"
        )

    if args.all or args.pattern:
        names = (
            list(PATTERNS)
            if args.all
            else [name.strip() for name in args.pattern.split(",") if name.strip()]
        )
        unknown = [name for name in names if name not in PATTERNS]
        if unknown:
            print(f"pola tidak dikenal: {', '.join(unknown)}")
            return 1
        print("\n== Library pola candlestick ==")
        for name in names:
            pattern = PATTERNS[name]
            stats = pattern_stats(candles, pattern)
            if stats is not None:
                print(format_pattern_stats(stats))
            else:
                print(f"{name:24s} {pattern.side:4s} n=0")
            if proxy_fn is not None:
                proxy_stats = pattern_stats(candles, pattern, outcome_fn=proxy_fn)
                if proxy_stats is not None:
                    line = format_pattern_stats(proxy_stats)
                    print(line.replace(f"{name:24s}", f"{name + ' [TWAP]':24s}", 1))
        return 0

    print("\n== Hasil utama (body engulf) ==")
    for kind, label in (("bullish", "bullish engulfing -> entry Up"), ("bearish", "bearish engulfing -> entry Down")):
        stats = engulfing_stats(
            candles, kind, strict=args.strict, full_range=args.full_range, body_ratio=args.body_ratio
        )
        if stats is not None:
            print(format_stats(label, stats))
        if proxy_fn is not None:
            proxy_stats = engulfing_stats(
                candles,
                kind,
                strict=args.strict,
                full_range=args.full_range,
                body_ratio=args.body_ratio,
                outcome_fn=proxy_fn,
            )
            if proxy_stats is not None:
                print(format_stats(label + " [TWAP proxy]", proxy_stats))

    if args.variants:
        print("\n== Perbandingan varian definisi ==")
        for strict in (False, True):
            for full in (False, True):
                for ratio in (0.0, 1.5, 2.0):
                    for kind, side in (("bullish", "Up"), ("bearish", "Down")):
                        stats = engulfing_stats(
                            candles, kind, strict=strict, full_range=full, body_ratio=ratio
                        )
                        if stats is None:
                            continue
                        label = (
                            f"{kind[:4]} strict={int(strict)} full={int(full)} "
                            f"ratio>={ratio:g} -> {side}"
                        )
                        print(format_stats(label, stats))
                        if proxy_fn is not None:
                            proxy_stats = engulfing_stats(
                                candles,
                                kind,
                                strict=strict,
                                full_range=full,
                                body_ratio=ratio,
                                outcome_fn=proxy_fn,
                            )
                            if proxy_stats is not None:
                                print(format_stats(label + " [TWAP]", proxy_stats))

    if args.by_year:
        print("\n== Per tahun ==")
        for kind, side in (("bullish", "Up"), ("bearish", "Down")):
            per_year = stats_by_year(
                candles, kind, strict=args.strict, full_range=args.full_range, body_ratio=args.body_ratio
            )
            text = " · ".join(
                f"{year}: {s['win_rate']:.1f}% ({s['n']})" for year, s in per_year.items()
            )
            print(f"{kind}->{side:4s} {text}")
            if proxy_fn is not None:
                per_year = stats_by_year(
                    candles,
                    kind,
                    strict=args.strict,
                    full_range=args.full_range,
                    body_ratio=args.body_ratio,
                    outcome_fn=proxy_fn,
                )
                text = " · ".join(
                    f"{year}: {s['win_rate']:.1f}% ({s['n']})" for year, s in per_year.items()
                )
                print(f"{kind}->{side:4s} [TWAP] {text}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
