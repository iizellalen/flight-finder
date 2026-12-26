"""Airport discovery: which airports around a point are worth searching?
Distance only *nominates* candidates; real accessibility (time/cost) is evaluated separately in transport/.
Nothing here is country-specific: it works for any location on Earth."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional

import numpy as np
import pandas as pd

from airports.airport_data import load_airports
from airports.selection import excluded_codes, parse_codes, reference_codes
from models import GeoPoint

CATEGORY_LABEL = {"reference": "⭐ Your reference airport", "nearby": "Nearby alternative", "regional": "Regional alternative",
                  "distant": "More distant alternative"}


def haversine_km(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0088 * math.asin(math.sqrt(a))


@dataclass
class Candidate:
    iata: str
    name: str
    city: str
    country: str
    lat: float
    lon: float
    distance_km: float
    type: str
    is_reference: bool = False
    category: str = "nearby"  # reference | nearby | regional | distant


def _to_candidate(row, dist: float, ref: bool, category: str) -> Candidate:
    return Candidate(row["iata"], row["name"], row["city"], row["country"], float(row["lat"]), float(row["lon"]), float(dist), row["type"],
                     ref, "reference" if ref else category)


def _with_distance(df: pd.DataFrame, point: GeoPoint) -> pd.DataFrame:
    d = df.copy()
    lat1, lon1 = np.radians(point.lat), np.radians(point.lon)
    lat2, lon2 = np.radians(d["lat"].astype(float).values), np.radians(d["lon"].astype(float).values)
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    d["distance_km"] = 2 * 6371.0088 * np.arcsin(np.sqrt(a))
    d["score"] = d["distance_km"] * np.where(d["type"] == "large_airport", 0.8, 1.0)  # big hubs usually have far more routes
    return d


def discover_airports(point: GeoPoint, radius_km: float, pool_size: int, reference=None, include_small: bool = False,
                      df: Optional[pd.DataFrame] = None, excluded=()) -> list:
    """Simple discovery (kept for compatibility): reference airport(s) plus the `pool_size` best airports within radius_km.
    Excluded airports are never returned, even if they are also listed as reference airports."""
    df = load_airports() if df is None else df
    d = _with_distance(df, point)
    ex = set(parse_codes(excluded))
    refs = [r for r in parse_codes(reference) if r not in ex]
    out = [_to_candidate(r, r["distance_km"], True, "reference") for _, r in d[d["iata"].isin(refs)].iterrows()]
    allowed = ["large_airport", "medium_airport"] + (["small_airport"] if include_small else [])
    pool = d[(d["distance_km"] <= radius_km) & d["type"].isin(allowed) & ~d["iata"].isin(set(refs) | ex)]
    out += [_to_candidate(r, r["distance_km"], False, "nearby") for _, r in pool.sort_values("score").head(pool_size).iterrows()]
    return out


def discover_for_role(point: GeoPoint, s, role: str, oversample: int = 2, df: Optional[pd.DataFrame] = None) -> list:
    """Candidates around one end of the journey, in four categories (all limits are user settings):
      reference : the airports the user typed (optional; skipped if the user also excluded them)
      nearby    : within `nearby_km`, up to `max_alt_airports`
      regional  : between `nearby_km` and `search_radius_km`, up to `max_regional_alternatives` (medium/large airports only)
      distant   : between `search_radius_km` and `distant_radius_km`, up to `max_distant_alternatives` (large hubs only)
    `oversample` returns extra candidates so the caller can drop unreachable ones and still fill each quota.
    Excluded airports are removed HERE, so no routing or flight request is ever made for them."""
    df = load_airports() if df is None else df
    d = _with_distance(df, point)
    ex = excluded_codes(s, role)
    refs = [r for r in reference_codes(s, role) if r not in ex]
    out = [_to_candidate(r, r["distance_km"], True, "reference") for _, r in d[d["iata"].isin(refs)].iterrows()]
    taken = set(refs) | ex
    medium_up = ["large_airport", "medium_airport"]
    bands = (("nearby", 0, s.nearby_km, s.max_alt_airports, medium_up + (["small_airport"] if s.include_small_airports else [])),
             ("regional", s.nearby_km, s.search_radius_km, s.max_regional_alternatives, medium_up),
             ("distant", s.search_radius_km, s.distant_radius_km, s.max_distant_alternatives, ["large_airport"]))
    for cat, lo, hi, quota, types in bands:
        if quota <= 0:
            continue
        pool = d[(d["distance_km"] > lo if lo else d["distance_km"] >= 0) & (d["distance_km"] <= hi) & d["type"].isin(types) & ~d["iata"].isin(taken)]
        for _, r in pool.sort_values("score").head(quota * max(1, oversample)).iterrows():
            out.append(_to_candidate(r, r["distance_km"], False, cat))
    return out
