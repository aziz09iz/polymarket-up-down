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
