"""FICTIONAL demo offers so the app works with no API keys. Every offer is flagged kind='demo' and the UI labels it DEMO.
Prices/schedules here are generated, not real. Never use for booking decisions."""
from __future__ import annotations

import hashlib
import random
from datetime import date, datetime, timedelta

from airports.airport_data import get_airport
from airports.discovery import haversine_km
from models import FlightOffer, Slice, utcnow

HUBS = ["MAD", "BCN", "CDG", "FCO", "LIS"]


def _slice(o, d, day: date, rng, dist_km: float, direct: bool) -> Slice:
    dep = datetime(day.year, day.month, day.day, rng.choice([5, 7, 9, 11, 14, 17, 20]), rng.choice([0, 15, 30, 45]))
    fly = int(dist_km / 750 * 60 + 35)
    if direct:
        return Slice(o, d, dep, dep + timedelta(minutes=fly), fly, 0, [], False, False, "Demo Air", f"DM{rng.randint(100, 999)}")
    lay = rng.choice([75, 90, 120, 180, 240, 300, 600 if rng.random() < 0.25 else 150])
    dur = fly + lay + 60
    arr = dep + timedelta(minutes=dur)
    return Slice(o, d, dep, arr, dur, 1, [lay], arr.date() != (dep + timedelta(minutes=fly // 2 + 30)).date() or lay >= 480,
                 False, "Demo Air", f"DM{rng.randint(100, 999)}/DM{rng.randint(100, 999)}")


def generate_demo_offers(origins: list, dests: list, dep_day: date, ret_day: date | None, passengers: int = 1) -> list:
    out = []
    for o in origins:
        for d in dests:
            ao, ad = get_airport(o), get_airport(d)
            if not ao or not ad:
                continue
            dist = haversine_km(float(ao["lat"]), float(ao["lon"]), float(ad["lat"]), float(ad["lon"]))
            for direction, (a, b, day) in {"out": (o, d, dep_day), "in": (d, o, ret_day)}.items():
                if day is None:
                    continue
                for variant in range(2):
                    seed = int(hashlib.sha1(f"{a}{b}{day}{variant}".encode()).hexdigest()[:8], 16)
                    rng = random.Random(seed)
                    direct = rng.random() < (0.5 if variant == 0 else 0.15)
                    sl = _slice(a, b, day, rng, dist, direct)
                    price = (28 + dist * 0.05 * rng.uniform(0.7, 1.5) + (0 if direct else -10)) * passengers
                    out.append(FlightOffer(f"demo-{seed}-{direction}", "DEMO", "demo", [sl], round(price, 2), "EUR", passengers, "economy", direction,
                                           "demo", rng.choice([0, 0, 1]), rng.choice([0, 1]), None, None, None, None, None,
                                           requires_self_transfer=(not direct and rng.random() < 0.2), retrieved_at=utcnow(),
                                           notes=["FICTIONAL DEMO OFFER: not a real fare."]))
    # round-trip fares for same-airport pairs (slightly cheaper than two one-ways)
    ones = {(x.slices[0].origin, x.slices[0].destination, x.direction, x.offer_id): x for x in out}
    if ret_day:
        for x in [v for v in out if v.direction == "out"]:
            for y in [v for v in out if v.direction == "in" and v.slices[0].origin == x.slices[0].destination and v.slices[0].destination == x.slices[0].origin][:1]:
                out.append(FlightOffer(f"demo-rt-{x.offer_id}-{y.offer_id}", "DEMO", "demo", [x.slices[0], y.slices[0]], round((x.price + y.price) * 0.92, 2), "EUR",
                                       passengers, "economy", "out", "demo", x.checked_bags_included, x.cabin_bags_included,
                                       requires_self_transfer=x.requires_self_transfer or y.requires_self_transfer, notes=["FICTIONAL DEMO OFFER: not a real fare."]))
    return out
