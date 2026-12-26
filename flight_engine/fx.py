"""Exchange rates. Source: Frankfurter (free, no key; European Central Bank reference rates, updated on working days).
ECB does not publish every currency (e.g. MAD is missing): enter such rates manually in Settings (fx_manual)."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Optional

import requests

URL = "https://api.frankfurter.dev/v1/latest"


@dataclass
class FxRates:
    rates: dict = field(default_factory=dict)  # units of currency per 1 EUR
    date: str = ""
    source: str = "none"
    manual: dict = field(default_factory=dict)

    def per_eur(self, cur: str) -> Optional[float]:
        cur = (cur or "EUR").upper()
        if cur == "EUR":
            return 1.0
        if cur in self.manual and self.manual[cur]:
            return float(self.manual[cur])
        return self.rates.get(cur)

    def to_eur(self, amount: Optional[float], cur: str) -> Optional[float]:
        if amount is None:
            return None
        r = self.per_eur(cur)
        return None if not r else amount / r

    def from_eur(self, amount: float, cur: str) -> Optional[float]:
        r = self.per_eur(cur)
        return None if not r else amount * r

    def describe(self) -> str:
        m = f"; manual rates: {self.manual}" if self.manual else ""
        return f"ECB reference rates via Frankfurter, dated {self.date}{m}" if self.rates else f"no online rates available{m}"


def get_fx(storage=None, manual: Optional[dict] = None) -> FxRates:
    manual = {k.upper(): v for k, v in (manual or {}).items()}
    key = "fx|EUR"
    if storage:
        hit = storage.cache_get(key)
        if hit:
            d = json.loads(hit[0])
            return FxRates(d["rates"], d["date"], "cache (Frankfurter/ECB)", manual)
    try:
        r = requests.get(URL, params={"base": "EUR"}, timeout=10)
        r.raise_for_status()
        d = r.json()
        fx = FxRates(d["rates"], d["date"], "Frankfurter/ECB", manual)
        if storage:
            storage.cache_set(key, "fx", json.dumps({"rates": d["rates"], "date": d["date"]}), 24 * 3600)
        return fx
    except Exception:
        return FxRates({}, "", "unavailable", manual)
