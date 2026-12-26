"""Ground routes between a point and an airport. Providers (all optional, all cached, all capped):
  - estimate : straight-line distance x detour factor / average speed. No key, no network. ALWAYS an estimate.
  - OpenRouteService (free key, no card): real driving time/distance.
  - Google Routes API (optional, needs a Google billing account; OFF by default): public transit time + fare.
Results never invent fares: a transit route without a fare has fare_eur=None."""
from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, replace
from typing import Optional

import requests

from airports.discovery import haversine_km
from config.settings import UserSettings, secret
from data import budget
from models import GeoPoint

ORS_URL = "https://api.openrouteservice.org/v2/directions/driving-car"
GOOGLE_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"
TTL = 30 * 24 * 3600
GOOGLE_MEMORY_S = 3600  # Google answers are kept in memory only (never saved to disk) so page refreshes do not repeat paid calls
_google_memory: dict = {}


@dataclass
class RouteInfo:
    mode: str  # drive | transit
    minutes: float
    distance_km: float
    transfers: int = 0
    fare_eur: Optional[float] = None  # only when the provider really returned a fare
    source: str = "estimate"
    estimated: bool = True
    note: str = ""


def estimate_drive(a: GeoPoint, b: GeoPoint, s: UserSettings) -> RouteInfo:
    km = haversine_km(a.lat, a.lon, b.lat, b.lon) * s.detour_factor
    return RouteInfo("drive", km / s.driving_kmh * 60 + 10, km, source="estimate", estimated=True,
                     note=f"Straight-line x{s.detour_factor} at {s.driving_kmh:.0f} km/h (rough estimate)")


def ors_drive(a: GeoPoint, b: GeoPoint, key: str) -> RouteInfo:
    r = requests.post(ORS_URL, json={"coordinates": [[a.lon, a.lat], [b.lon, b.lat]]},
                      headers={"Authorization": key, "Content-Type": "application/json"}, timeout=20)
    r.raise_for_status()
    sm = r.json()["routes"][0]["summary"]
    return RouteInfo("drive", sm["duration"] / 60, sm["distance"] / 1000, source="OpenRouteService", estimated=False,
                     note="Driving route (no traffic, no tolls)")


def google_transit(a: GeoPoint, b: GeoPoint, key: str, fx=None) -> Optional[RouteInfo]:
    body = {"origin": {"location": {"latLng": {"latitude": a.lat, "longitude": a.lon}}},
            "destination": {"location": {"latLng": {"latitude": b.lat, "longitude": b.lon}}},
            "travelMode": "TRANSIT"}
    mask = "routes.duration,routes.distanceMeters,routes.travelAdvisory.transitFare,routes.legs.steps.travelMode"
    r = requests.post(GOOGLE_URL, json=body, headers={"X-Goog-Api-Key": key, "X-Goog-FieldMask": mask}, timeout=20)
    r.raise_for_status()
    routes = r.json().get("routes") or []
    if not routes:
        return None
    rt = routes[0]
    secs = float(re.sub(r"[^\d.]", "", rt["duration"]))
    steps = [st for lg in rt.get("legs", []) for st in lg.get("steps", []) if st.get("travelMode") == "TRANSIT"]
    fare = None
    tf = (rt.get("travelAdvisory") or {}).get("transitFare")
    if tf:
        amount = float(tf.get("units", 0) or 0) + float(tf.get("nanos", 0) or 0) / 1e9
        cur = tf.get("currencyCode", "EUR")
        fare = fx.to_eur(amount, cur) if fx else (amount if cur == "EUR" else None)
    return RouteInfo("transit", secs / 60, rt.get("distanceMeters", 0) / 1000, max(0, len(steps) - 1), fare, "Google Routes", False,
                     "Public transport (timetable-based)" + ("" if fare is not None else "; NO fare returned"))


def _cached(storage, key, fn):
    if storage:
        hit = storage.cache_get(key)
        if hit:
            d = json.loads(hit[0])
            return RouteInfo(**d) if d else None
    val = fn()
    if storage:
        storage.cache_set(key, "route", json.dumps(asdict(val) if val else None), TTL)
    return val


def _google_once(key, fn):
    hit = _google_memory.get(key)
    if hit and time.monotonic() - hit[0] < GOOGLE_MEMORY_S:
        val = hit[1]
    else:
        val = fn()
        _google_memory[key] = (time.monotonic(), val)
    return replace(val) if val else None


def get_routes(a: GeoPoint, b: GeoPoint, s: UserSettings, storage=None, fx=None) -> list:
    """All available routes a<->b (symmetry assumed for the return direction)."""
    base = f"route|{a.lat:.3f},{a.lon:.3f}|{b.lat:.3f},{b.lon:.3f}"
    routes = []
    drive = None
    ors_key = secret("ORS_API_KEY")
    if ors_key and storage and budget.check("ors", s, storage)[0]:
        def call():
            storage.usage_incr("ors")
            return ors_drive(a, b, ors_key)
        try:
            drive = _cached(storage, base + "|ors", call)
        except Exception:
            drive = None
    routes.append(drive or estimate_drive(a, b, s))
    g_key = secret("GOOGLE_MAPS_API_KEY")
    if s.use_google_transit and g_key and storage and budget.check("google", s, storage)[0]:
        def gcall():
            storage.usage_incr("google")
            return google_transit(a, b, g_key, fx)
        try:
            t = _google_once(base, gcall)
            if t:
                routes.append(t)
        except Exception:
            pass
    return routes
