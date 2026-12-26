"""Provider interface. To add a flight source: subclass FlightProvider, return normalized FlightOffer objects
(see models.py), register the class in engine.py::get_providers(). The ranking engine never sees provider formats."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional


class ProviderError(Exception):
    pass


class QuotaExceeded(ProviderError):
    pass


@dataclass
class SearchRequest:
    origin: str
    destination: str
    date: str  # YYYY-MM-DD
    return_date: Optional[str] = None  # set => round-trip fare search
    passengers: int = 1
    cabin: str = "economy"
    max_stops: int = 2
    market: str = "FR"
    allow_self_transfer: bool = False
    direction: str = "out"  # for one-way searches: "out" (A->B) or "in" (B->A)

    def cache_key(self, provider: str) -> str:
        return "|".join(str(x) for x in (provider, self.origin, self.destination, self.date, self.return_date, self.passengers,
                                         self.cabin, self.max_stops, self.market, self.allow_self_transfer, self.direction))


class FlightProvider(ABC):
    name: str = "base"
    kind: str = "live"

    @abstractmethod
    def is_configured(self) -> bool: ...

    @abstractmethod
    def search(self, req: SearchRequest) -> list: ...

    def remaining_quota(self) -> Optional[int]:
        return None  # None = unlimited / unknown
