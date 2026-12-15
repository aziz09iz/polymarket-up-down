"""Dataclass inti yang dipakai lintas modul."""

import time
from dataclasses import dataclass, field

UP = "Up"
DOWN = "Down"
OUTCOMES = (UP, DOWN)


@dataclass(frozen=True)
class Candle:
    """Satu candle OHLC 1 menit."""

    ts: int  # open time, detik
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0

    @property
    def closed(self) -> bool:
        return self.ts + 60 <= time.time()


@dataclass
class Market:
    """Market crypto Up/Down dari Polymarket Gamma."""

    slug: str
    condition_id: str = ""
    question: str = ""
    outcomes: list[str] = field(default_factory=lambda: [UP, DOWN])
    token_ids: list[str] = field(default_factory=list)
    outcome_prices: list[float] = field(default_factory=list)
    best_bid: float | None = None
    best_ask: float | None = None
    tick_size: float | None = None
    start_ts: int = 0
    end_ts: int = 0
    active: bool = False
    closed: bool = False
    resolved_outcome: str | None = None

    def token_for(self, side: str) -> str | None:
        try:
            idx = self.outcomes.index(side)
        except ValueError:
            return None
        return self.token_ids[idx] if idx < len(self.token_ids) else None

    def price_for(self, side: str) -> float | None:
        try:
            idx = self.outcomes.index(side)
        except ValueError:
            return None
        return self.outcome_prices[idx] if idx < len(self.outcome_prices) else None
