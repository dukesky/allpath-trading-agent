from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel


class Quote(BaseModel):
    ticker: str
    price: Decimal
    as_of: datetime
    # Optional so every existing constructor call (tests, other DataSource
    # implementations) stays valid without an update; None means "no prior
    # close known" and callers must degrade honestly rather than fabricate a
    # direction (see summarize_strategy in web/routes/dashboard.py).
    previous_close: Decimal | None = None


class Bar(BaseModel):
    ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int


class DataSource(ABC):
    # Whether `get_bars` closes are adjusted for dividends (and splits), so a
    # percent change from them is a total return. None: not known. Read only
    # by the dashboard's index comparison (web/api/benchmarks.py) to say so.
    closes_include_dividends: bool | None = None

    @abstractmethod
    def get_quote(self, ticker: str) -> Quote: ...

    @abstractmethod
    def get_bars(self, ticker: str, days: int = 365) -> list[Bar]: ...

    def get_traded_bars(self, ticker: str, days: int = 365) -> list[Bar]:
        """Daily bars at the prices that were traded, not lowered for later
        dividends (HABITS compares a fill with the close before it). A source
        whose `get_bars` is adjusted overrides this."""
        return self.get_bars(ticker, days)
