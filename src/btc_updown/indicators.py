"""Indikator teknikal sederhana (tanpa numpy)."""

from statistics import pstdev


def sma(values) -> float:
    values = list(values)
    if not values:
        raise ValueError("sma() butuh minimal satu nilai")
    return sum(values) / len(values)


def bollinger(values, period: int = 20, mult: float = 2.0):
    """Bollinger Band dari ``period`` nilai terakhir.

    Return ``(middle, upper, lower)`` atau ``None`` kalau data belum cukup.
    Standar: SMA periode 20 dan 2x standar deviasi populasi.
    """
    if period <= 0 or len(values) < period:
        return None
    window = list(values)[-period:]
    mid = sum(window) / period
    sd = pstdev(window)
    return mid, mid + mult * sd, mid - mult * sd


def ema(values, period: int) -> float | None:
    """Exponential Moving Average (seed SMA), nilai terakhir."""
    values = list(values)
    if period <= 0 or len(values) < period:
        return None
    k = 2.0 / (period + 1)
    e = sum(values[:period]) / period
    for value in values[period:]:
        e = value * k + e * (1 - k)
    return e


def roc(values, period: int) -> float | None:
    """Rate of Change: (now - period lalu) / period lalu."""
    values = list(values)
    if period <= 0 or len(values) <= period:
        return None
    base = values[-period - 1]
    if base == 0:
        return None
    return (values[-1] - base) / base


def stochastic(highs, lows, closes, period: int = 14, smooth: int = 3):
    """Stochastic oscillator: ``(%K, %D)`` terakhir atau ``None``.

    %K mentah = (close - lowest low) / (highest high - lowest low) * 100,
    %D = SMA(%K, ``smooth``).
    """
    highs, lows, closes = list(highs), list(lows), list(closes)
    n = min(len(highs), len(lows), len(closes))
    if period <= 0 or smooth <= 0 or n < period + smooth - 1:
        return None
    ks = []
    for end in range(n - smooth + 1, n + 1):
        hh = max(highs[end - period:end])
        ll = min(lows[end - period:end])
        close = closes[end - 1]
        rng = hh - ll
        ks.append(50.0 if rng == 0 else (close - ll) / rng * 100.0)
    return ks[-1], sum(ks) / len(ks)


def williams_r(highs, lows, closes, period: int = 14) -> float | None:
    """Williams %R (-100..0) terakhir, atau ``None`` kalau data kurang."""
    highs, lows, closes = list(highs), list(lows), list(closes)
    n = min(len(highs), len(lows), len(closes))
    if period <= 0 or n < period:
        return None
    hh = max(highs[-period:])
    ll = min(lows[-period:])
    rng = hh - ll
    if rng == 0:
        return -50.0
    return (hh - closes[-1]) / rng * -100.0


def cci(highs, lows, closes, period: int = 20) -> float | None:
    """Commodity Channel Index terakhir, atau ``None`` kalau data kurang."""
    highs, lows, closes = list(highs), list(lows), list(closes)
    n = min(len(highs), len(lows), len(closes))
    if period <= 0 or n < period:
        return None
    typical = [
        (highs[i] + lows[i] + closes[i]) / 3.0 for i in range(n - period, n)
    ]
    mean = sum(typical) / period
    mean_dev = sum(abs(x - mean) for x in typical) / period
    if mean_dev == 0:
        return 0.0
    return (typical[-1] - mean) / (0.015 * mean_dev)


def _ema_series(values: list[float], period: int) -> list[float | None]:
    """EMA sejajar dengan input (None sampai data cukup)."""
    if period <= 0 or len(values) < period:
        return [None] * len(values)
    k = 2.0 / (period + 1)
    e = sum(values[:period]) / period
    out: list[float | None] = [None] * (period - 1) + [e]
    for value in values[period:]:
        e = value * k + e * (1 - k)
        out.append(e)
    return out


def macd(values, fast: int = 12, slow: int = 26, signal: int = 9):
    """``(macd, signal, histogram)`` terakhir atau ``None``."""
    values = list(values)
    if fast <= 0 or slow <= 0 or signal <= 0 or len(values) < slow + signal:
        return None
    fast_s = _ema_series(values, fast)
    slow_s = _ema_series(values, slow)
    line = [
        f - s if f is not None and s is not None else None
        for f, s in zip(fast_s, slow_s, strict=True)
    ]
    clean = [x for x in line if x is not None]
    sig_series = _ema_series(clean, signal)
    if not sig_series or sig_series[-1] is None:
        return None
    return clean[-1], sig_series[-1], clean[-1] - sig_series[-1]


def rsi(values, period: int = 14) -> float | None:
    """Relative Strength Index (Wilder) dari nilai terakhir.

    Return 0-100 atau ``None`` kalau data kurang dari ``period + 1``.
    """
    values = list(values)
    if period <= 0 or len(values) < period + 1:
        return None

    gains = losses = 0.0
    for i in range(1, period + 1):
        delta = values[i] - values[i - 1]
        gains += max(delta, 0.0)
        losses += max(-delta, 0.0)
    avg_gain = gains / period
    avg_loss = losses / period

    for i in range(period + 1, len(values)):
        delta = values[i] - values[i - 1]
        avg_gain = (avg_gain * (period - 1) + max(delta, 0.0)) / period
        avg_loss = (avg_loss * (period - 1) + max(-delta, 0.0)) / period

    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)
