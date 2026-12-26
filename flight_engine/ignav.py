"""Ignav provider (https://ignav.com/docs). Self-serve API key, no credit card; the documented pricing is
'first 1,000 requests free, then $2 per 1,000 successful requests'. This app counts its own calls and HARD-STOPS at your cap.
Coverage: whatever Ignav's sources return - NOT every airline. Prices are indicative until confirmed on the booking page."""
from __future__ import annotations

import json
from typing import Optional

import requests

from config.settings import UserSettings, secret
from data import budget
from flight_engine.base_provider import FlightProvider, ProviderError, QuotaExceeded, SearchRequest
from flight_engine.normalizer import ignav_to_offers

BASE = "https://ignav.com/api"


class IgnavProvider(FlightProvider):
    name = "ignav"

    def __init__(self, s: UserSettings, storage):
        self.s, self.storage = s, storage

    def is_configured(self) -> bool:
        return bool(secret("IGNAV_API_KEY"))

    def remaining_quota(self):
        return budget.remaining("ignav", self.s, self.storage)

    def _post(self, path: str, body: dict) -> dict:
        if self.remaining_quota() <= 0:
            raise QuotaExceeded(f"Ignav request limit reached (monthly cap {self.s.ignav_monthly_cap}, daily cap {self.s.ignav_daily_cap}). Raise it in Settings only if you accept the risk of charges.")
        self.storage.usage_incr("ignav")  # count before the call: conservative
        try:
            r = requests.post(BASE + path, json=body, headers={"X-Api-Key": secret("IGNAV_API_KEY"), "Content-Type": "application/json"}, timeout=60)
        except requests.RequestException as e:
            raise ProviderError(f"Ignav network error: {type(e).__name__}")
        if r.status_code != 200:
            raise ProviderError(f"Ignav HTTP {r.status_code} (details hidden; check key and parameters)")
        return r.json()

    def search(self, req: SearchRequest) -> list:
        body = {"origin": req.origin, "destination": req.destination, "departure_date": req.date, "adults": 1,
                "cabin_class": req.cabin, "market": req.market, "allow_self_transfer": req.allow_self_transfer}
        if req.max_stops in (0, 1, 2):
            body["max_stops"] = req.max_stops
        if req.return_date:
            body["return_date"] = req.return_date
            return ignav_to_offers(self._post("/fares/round-trip", body), req)
        return ignav_to_offers(self._post("/fares/one-way", body), req)

    def booking_links(self, ignav_id: str) -> list:
        """One extra billable request, only when the user clicks 'Get booking link'. ignav_id is account-scoped and
        may stop working for old searches."""
        data = self._post("/fares/booking-links", {"ignav_id": ignav_id})
        links = []
        for opt in data.get("booking_options", []):
            for l in opt.get("links", []):
                links.append({"legs": opt.get("legs"), "provider": l.get("provider_name"), "fare": l.get("fare_name"),
                              "price": l.get("price"), "url": l.get("url")})
        return links

    SUPPORT_TTL = 180 * 24 * 3600

    def airport_supported(self, iata: str, cached_only: bool = False) -> tuple:
        """OPTIONAL check (setting 'check_airport_support', off by default) that Ignav knows an airport.
        Returns (True | False | None, note). None = unknown: the airport is then KEPT, never dropped on a guess.
        Uses 1 counted request per airport the first time; the answer is cached for 180 days."""
        iata = (iata or "").upper()
        key = "ignav-airport|" + iata
        hit = self.storage.cache_get(key)
        if hit:
            return json.loads(hit[0]), "cached provider check"
        if cached_only:
            return None, "not checked yet"
        try:
            data = self._get("/airports", {"q": iata, "limit": 10})
        except QuotaExceeded:
            return None, "not checked: request limit reached"
        except ProviderError as e:
            return None, f"not checked: {e}"
        codes = airport_codes(data)
        if codes is None:
            return None, "provider answer not understood: kept"
        ok = iata in codes
        self.storage.cache_set(key, "airport_support", json.dumps(ok), self.SUPPORT_TTL)
        return ok, "checked with the flight provider"

    def test_connection(self) -> str:
        """Uses ONE request (airport search) to check that your key works."""
        data = self._get("/airports", {"q": "lyon", "limit": 1})
        return "OK: key accepted." if data is not None else "No data returned."

    def _get(self, path: str, params: dict):
        if self.remaining_quota() <= 0:
            raise QuotaExceeded("Ignav monthly cap reached.")
        self.storage.usage_incr("ignav")
        try:
            r = requests.get(BASE + path, params=params, headers={"X-Api-Key": secret("IGNAV_API_KEY")}, timeout=30)
        except requests.RequestException as e:
            raise ProviderError(f"Ignav network error: {type(e).__name__}")
        if r.status_code != 200:
            raise ProviderError(f"Ignav HTTP {r.status_code} (check your key in .env)")
        return r.json()


def airport_codes(data) -> Optional[set]:
    """IATA codes found in an airport-search answer, or None when the format is not recognised (then nothing is concluded)."""
    items = data if isinstance(data, list) else None
    if isinstance(data, dict):
        items = next((data[k] for k in ("airports", "data", "results", "items") if isinstance(data.get(k), list)), None)
    if items is None:
        return None
    codes = set()
    for it in items:
        if isinstance(it, dict):
            for k in ("iata", "iata_code", "code", "airport_code"):
                v = it.get(k)
                if isinstance(v, str) and len(v.strip()) == 3:
                    codes.add(v.strip().upper())
    if items and not codes:
        return None  # results exist but carry no field we know: do not conclude "not served"
    return codes
