"""Turns routes into cost/time options and resolves the access leg (place <-> airport) for the ranking engine.
Sources of ground options for a leg, all labelled by origin:
  estimates (straight line / OpenRouteService driving / taxi formula), Google transit (optional),
  train/bus timetables from transport.data.gouv.fr (times only; price comes from YOUR manual entries), manual journeys.
Rules: ground transport is computed for EVERY airport, including reference airports (unless you set `reference_airports_free`).
Unknown prices stay MISSING (never zero)."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from airports.airport_data import get_airport
from airports.selection import reference_codes
from config.settings import UserSettings
from models import ESTIMATE, USER, VERIFIED, Cost, GeoPoint, GroundLeg, GroundOption
from transport import datagouv, manual_prices
from transport.routes import RouteInfo, get_routes

PUBLIC = {"transit", "train", "bus"}


def options_from_routes(routes: list, s: UserSettings) -> list:
    opts = []
    for r in routes:
        if r.mode == "drive":
            fuel = r.distance_km * s.fuel_l_per_100km / 100 * s.fuel_price_per_l
            if s.car_extras_known:
                car = Cost(fuel + r.distance_km * s.toll_per_100km / 100, ESTIMATE,
                           f"Fuel {fuel:.2f} + tolls at {s.toll_per_100km}/100 km (your assumptions); parking is added once per trip")
            else:
                car = Cost.missing("Car: fuel is estimated but tolls/parking not entered (Settings > Ground transport)")
            opts.append(GroundOption("car", r.minutes, r.distance_km, car, 0, r.source, r.note))
            taxi = Cost(s.taxi_base + s.taxi_per_km * r.distance_km, ESTIMATE,
                        f"Taxi estimate {s.taxi_base} + {s.taxi_per_km}/km x {r.distance_km:.0f} km (NOT a quote)")
            opts.append(GroundOption("taxi", r.minutes, r.distance_km, taxi, 0, r.source, r.note))
        elif r.mode == "transit":
            cost = Cost(r.fare_eur, VERIFIED, "Fare returned by the routing provider") if r.fare_eur is not None \
                else Cost.missing("Transit fare unavailable: enter it manually")
            opts.append(GroundOption("transit", r.minutes, r.distance_km, cost, 0 if r.transfers is None else r.transfers, r.source, r.note))
    return opts


def _score(o: GroundOption, s: UserSettings) -> float:
    return (o.cost.cash or 0.0) + (o.minutes or 0) / 60 * s.value_of_time


def choose_option(options: list, s: UserSettings) -> Optional[GroundOption]:
    if not options:
        return None
    pool = options
    if s.ground_mode != "auto":
        wanted = PUBLIC if s.ground_mode == "transit" else {s.ground_mode}
        pool = [o for o in options if o.mode in wanted] or options
    elif s.prefer_public_transport and any(o.mode in PUBLIC for o in options):
        pool = [o for o in options if o.mode in PUBLIC]  # a real timetable beats a taxi guess; a missing fare makes the result "incomplete"
    known = [o for o in pool if o.cost.known]
    if known:
        return min(known, key=lambda o: _score(o, s))
    return min(pool, key=lambda o: o.minutes if o.minutes is not None else 1e9)


def apply_manual(base: Optional[GroundOption], override: Optional[dict]) -> Optional[GroundOption]:
    if not override or (override.get("cost") is None and override.get("minutes") is None):
        return base
    cost = Cost(float(override["cost"]), USER, "Entered manually by you") if override.get("cost") is not None \
        else (base.cost if base else Cost.missing())
    minutes = override["minutes"] if override.get("minutes") is not None else (base.minutes if base else None)
    return GroundOption("manual", minutes, base.distance_km if base else None, cost, base.transfers if base else 0, "manual", "User override")


class AccessResolver:
    """leg(role, iata, at, outbound) -> GroundLeg.  role 'dep' = around the place you start, 'home' = around your destination.
    `at` = the flight's departure time (outbound=True: you travel TO the airport) or arrival time (outbound=False: FROM the airport);
    it lets timetables be checked for the right date and time."""

    def __init__(self, s: UserSettings, points: dict, storage=None, fx=None, entries: Optional[list] = None):
        self.s, self.points, self.storage, self.fx = s, points, storage, fx
        self.refs = {"dep": set(reference_codes(s, "dep")), "home": set(reference_codes(s, "home"))}
        self.entries = entries if entries is not None else (storage.list_entries() if storage else [])
        self._cache = {}

    def options(self, role: str, iata: str) -> list:
        ap = get_airport(iata)
        if not ap:
            return []
        b = GeoPoint(float(ap["lat"]), float(ap["lon"]), iata)
        return options_from_routes(get_routes(self.points[role], b, self.s, self.storage, self.fx), self.s)

    def _timetable_options(self, role: str, iata: str, at: Optional[datetime], outbound: bool) -> tuple:
        s, opts, notes = self.s, [], []
        ap = get_airport(iata)
        if s.use_datagouv and self.storage and at is not None and ap:
            b = GeoPoint(float(ap["lat"]), float(ap["lon"]), iata)
            src, dst = (self.points[role], b) if outbound else (b, self.points[role])
            js, jn = datagouv.journeys_between(self.storage, s, src, dst, at.date())
            notes += jn
            if js:
                if outbound:
                    limit = at - timedelta(minutes=s.airport_buffer_min)
                    ok = sorted([j for j in js if j["arr"] <= limit], key=lambda j: j["arr"], reverse=True)
                else:
                    ready = at + timedelta(minutes=s.arrival_buffer_min)
                    ok = sorted([j for j in js if j["dep"] >= ready], key=lambda j: j["dep"])
                if s.use_realtime:
                    datagouv.apply_realtime(self.storage, s, ok[:25])
                    gone = [j for j in ok if j.get("realtime") and j["realtime"]["cancelled"]]
                    if gone:
                        notes.append(f"{len(gone)} trip(s) are cancelled in the real-time feed and were ignored.")
                    ok = [j for j in ok if j not in gone]
                if not ok:
                    notes.append("Trains/buses exist that day, but none gets you to the airport in time" if outbound
                                 else "Trains/buses exist that day, but none leaves after you land and clear the airport")
                for mode in ("train", "bus", "transit"):
                    cand = [j for j in ok if j["mode"] == mode]
                    if not cand:
                        continue
                    j = cand[0]
                    delay = ((j.get("realtime") or {}).get("delay_min") or 0) if s.use_realtime else 0
                    wait = ((limit - j["arr"]) if outbound else (j["dep"] - ready)).total_seconds() / 60
                    e, why = manual_prices.match_price(self.entries, j, at.date())
                    cost = manual_prices.entry_cost(e, s.passengers, self.fx) if e else \
                        Cost.missing("Train/bus fares are not in public timetable data: enter your price on the Transport page")
                    minutes = j["minutes"] + s.gtfs_access_buffer_min + max(0.0, wait) + max(0.0, delay)
                    rt = j.get("realtime")
                    note = f"{j['agency'] or mode} {j['route']}".strip() + f" {j['dep']:%H:%M}→{j['arr']:%H:%M}; timetable data, {j['freshness']}"
                    note += (f"; real-time: delay {delay:+.0f} min (as of {rt['as_of']})" if rt else ("; no real-time data for this trip" if s.use_realtime else ""))
                    opts.append(GroundOption(mode, minutes, None, cost, 0, "transport.data.gouv.fr", note, entry_id=e.entry_id if e else None,
                                             detail={"from": j["from_name"], "to": j["to_name"], "dep": f"{j['dep']:%H:%M}", "arr": f"{j['arr']:%H:%M}",
                                                     "operator": j["agency"], "route": j["route"], "key": j["key"], "date": str(at.date()), "price_match": why,
                                                     "other_departures": [f"{x['dep']:%H:%M}" for x in cand[1:6]], "feed": j["feed_title"], "freshness": j["freshness"]}))
        opts += manual_prices.journey_options(self.entries, role, iata, at, outbound, s.passengers, self.fx)
        return opts, notes

    def leg(self, role: str, iata: str, at: Optional[datetime] = None, outbound: bool = True) -> GroundLeg:
        iata = iata.upper()
        k = (role, iata, at, outbound)
        if k in self._cache:
            return self._cache[k]
        preferred = iata in self.refs.get(role, set())
        if preferred and self.s.reference_airports_free:  # optional old rule: reference airport = 0 EUR, 0 min
            leg = GroundLeg(role, iata, None, reference=True, note="Reference airport (free by your setting)", is_preferred=True)
        else:
            opts = self.options(role, iata)
            extra, notes = self._timetable_options(role, iata, at, outbound)
            opts = opts + extra
            opt = apply_manual(choose_option(opts, self.s), self.s.manual_ground.get(f"{role}|{iata}"))
            ok = preferred or opt is None or opt.minutes is None or opt.minutes <= self.s.max_ground_minutes
            note = "" if ok else f"Exceeds max ground time ({self.s.max_ground_minutes} min)"
            leg = GroundLeg(role, iata, opt, False, ok, " · ".join(x for x in [note] + notes if x), is_preferred=preferred, alternatives=opts)
        self._cache[k] = leg
        return leg
