"""Geocoding with a persistent cache. Order: 'lat,lon' text -> IATA code -> cache -> Nominatim (OpenStreetMap, free)
-> offline fallback using city names in the airport dataset (approximate!)."""
from __future__ import annotations

import json
import os
import re
import threading
import time

import requests

from airports.airport_data import get_airport, load_airports
from models import GeoPoint

NOMINATIM = "https://nominatim.openstreetmap.org/search"
TTL = 90 * 24 * 3600
MIN_INTERVAL_S = 1.1  # Nominatim usage policy: at most 1 request per second
_lock = threading.Lock()
_last_call = [0.0]


def _nominatim(params: dict) -> list:
    """One request to Nominatim: identifies the app and waits so that requests are never less than MIN_INTERVAL_S apart."""
    ua = "flight-finder-personal/0.1 " + (f"({os.getenv('NOMINATIM_EMAIL')})" if os.getenv("NOMINATIM_EMAIL") else "(personal use)")
    with _lock:
        wait = MIN_INTERVAL_S - (time.monotonic() - _last_call[0])
        if wait > 0:
            time.sleep(wait)
        try:
            r = requests.get(NOMINATIM, params={**params, "format": "json", "limit": 1}, headers={"User-Agent": ua}, timeout=15)
        finally:
            _last_call[0] = time.monotonic()
    r.raise_for_status()
    return r.json()


class GeocodeError(Exception):
    pass


def geocode(query: str, storage=None) -> GeoPoint:
    q = (query or "").strip()
    if not q:
        raise GeocodeError("Empty location.")
    m = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*[,;]\s*(-?\d+(?:\.\d+)?)\s*", q)
    if m:
        return GeoPoint(float(m[1]), float(m[2]), q, "coordinates")
    if re.fullmatch(r"[A-Za-z]{3}", q):
        a = get_airport(q)
        if a:
            return GeoPoint(float(a["lat"]), float(a["lon"]), f"{a['name']} ({a['iata']})", "airport-dataset")
    key = "geo|" + q.lower()
    if storage:
        hit = storage.cache_get(key)
        if hit:
            d = json.loads(hit[0])
            return GeoPoint(d["lat"], d["lon"], d["label"], "cache")
    try:
        data = _nominatim({"q": q})
        if data:
            p = GeoPoint(float(data[0]["lat"]), float(data[0]["lon"]), data[0].get("display_name", q), "nominatim")
            if storage:
                storage.cache_set(key, "geocode", json.dumps({"lat": p.lat, "lon": p.lon, "label": p.label}), TTL)
            return p
    except Exception:  # network problems -> offline fallback below
        pass
    df = load_airports()
    name = q.split(",")[0].strip().lower()
    hit = df[df["city"].str.lower().str.contains(name, regex=False) | df["name"].str.lower().str.contains(name, regex=False)]
    if not hit.empty:
        row = hit.iloc[0]
        return GeoPoint(float(row["lat"]), float(row["lon"]), f"{q} (≈ position of {row['iata']}; offline approximation)", "airport-dataset")
    raise GeocodeError(f"Could not locate '{q}'. Enter 'latitude,longitude' (e.g. 45.76,4.83) or check your internet connection.")


def geocode_place(country: str, city: str, address: str, storage=None) -> GeoPoint:
    """Country + city are enough. A street address is optional and only makes the point (and the ground-transport figures) more precise.
    `precise` is True only when the street address itself was found."""
    country, city, address = (country or "").strip(), (city or "").strip(), (address or "").strip()
    key = "geo2|" + "|".join(x.lower() for x in (country, city, address))
    if storage:
        hit = storage.cache_get(key)
        if hit:
            d = json.loads(hit[0])
            return GeoPoint(d["lat"], d["lon"], d["label"], "cache", d.get("precise", False))

    def ask(**params):
        try:
            return _nominatim(params)
        except Exception:
            return []

    found, precise = [], False
    if address:
        found = ask(street=address, city=city, country=country)
        precise = bool(found)
    if not found:
        found = ask(city=city, country=country) if city else ask(country=country)
    if found:
        p = GeoPoint(float(found[0]["lat"]), float(found[0]["lon"]), found[0].get("display_name", f"{city}, {country}"), "nominatim", precise)
        if storage:
            storage.cache_set(key, "geocode", json.dumps({"lat": p.lat, "lon": p.lon, "label": p.label, "precise": precise}), TTL)
        return p
    df = load_airports()  # offline fallback: approximate position of an airport in that city (country code only if you typed 2 letters)
    q = city.lower()
    hit = df[df["city"].str.lower().str.contains(q, regex=False) | df["name"].str.lower().str.contains(q, regex=False)] if city else df.iloc[0:0]
    if len(country) == 2 and not hit.empty:
        hit = hit[hit["country"].str.upper() == country.upper()] if (hit["country"].str.upper() == country.upper()).any() else hit
    if not hit.empty:
        row = hit.iloc[0]
        return GeoPoint(float(row["lat"]), float(row["lon"]), f"{city}, {country} (≈ position of {row['iata']}; offline approximation)", "airport-dataset", False)
    raise GeocodeError(f"Could not locate '{city}, {country}'. Check the spelling, your internet connection, or type 'latitude,longitude' in the city box.")


def location_precision(s, role: str) -> str:
    """'address' when a street address is configured, else 'city' (approximate ground transport)."""
    return "address" if (s.dep_address if role == "dep" else s.home_address).strip() else "city"


def resolve_location(s, role: str, storage=None) -> GeoPoint:
    country, city, addr = (s.dep_country, s.dep_city, s.dep_address) if role == "dep" else (s.home_country, s.home_city, s.home_address)
    if (country or city or addr).strip():
        if re.fullmatch(r"\s*-?\d+(\.\d+)?\s*[,;]\s*-?\d+(\.\d+)?\s*", city or ""):
            return geocode(city, storage)  # coordinates typed into the city box
        return geocode_place(country, city, addr, storage)
    return geocode(s.dep_location if role == "dep" else s.home_location, storage)
