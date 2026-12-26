"""Builds itineraries from offers, scores them and produces the three rankings. ONE scoring path is used everywhere:
search results, flexible-date grids and saved itineraries all go through `score()`."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from airports.selection import first_excluded_airport
from flight_engine.normalizer import dedupe_offers
from models import Itinerary, utcnow
from ranking.cost_calculator import compute_lines, totals, totals_detail
from ranking.fatigue_model import compute_penalties, slice_minutes

COMBO_MIN, COMBO_MAX = 12, 60  # cheapest N one-way offers per direction combined into round trips (grows with the number of dates)


@dataclass
class Scored:
    itinerary: Itinerary
    lines: list
    legs: list
    actual_total: float        # ADDITIONAL CASH still to pay (known part). "You pay"
    complete: bool
    missing: list
    slice_times: list
    hours: float
    time_unknown: bool
    time_cost: float
    penalties: list
    penalty_total: float
    effective: float
    flags: list = field(default_factory=list)
    reasons: list = field(default_factory=list)
    ranks: dict = field(default_factory=dict)
    details: dict = field(default_factory=dict)  # totals_detail(): cash / already_paid / estimated / confirmed / unknown

    @property
    def n_transfers(self) -> int:
        return sum(sl.n_stops for sl in self.itinerary.slices)

    @property
    def already_paid(self) -> float:
        return self.details.get("already_paid", 0.0)

    @property
    def dates(self) -> tuple:
        sl = self.itinerary.slices
        return sl[0].dep_local.date(), (sl[-1].dep_local.date() if len(sl) > 1 else None)


@dataclass
class RankingResult:
    cheapest: list
    best: list
    fastest: list
    excluded: list  # (Itinerary, reason)
    considered: int
    scored: list = field(default_factory=list)  # every valid itinerary (used by the date grid)


# ------------------------------------------------------------------ itineraries
def _trip_days_ok(sa, sb, s) -> bool:
    days = (sb.dep_local.date() - sa.dep_local.date()).days
    return s.min_trip_days <= days <= s.max_trip_days


def build_itineraries(offers: list, s, fx) -> list:
    offers = dedupe_offers(offers, fx)
    rt = s.trip_type == "round-trip"
    out = []
    ones = {"out": [], "in": []}
    for o in offers:
        if rt and len(o.slices) == 2:
            a, b = o.slices
            if (s.allow_open_jaw or (b.origin == a.destination and b.destination == a.origin)) and _trip_days_ok(a, b, s):
                out.append(Itinerary([o]))
        elif len(o.slices) == 1:
            ones[o.direction if o.direction in ones else "out"].append(o)
    if not rt:
        out += [Itinerary([o]) for o in ones["out"]]
        return out
    key = lambda o: (fx.to_eur(o.price, o.currency) is None, fx.to_eur(o.price, o.currency) or 0)
    n_dates = len({o.slices[0].dep_local.date() for o in ones["out"]} | {o.slices[0].dep_local.date() for o in ones["in"]})
    limit = min(COMBO_MAX, max(COMBO_MIN, 4 * n_dates))
    outs, ins = sorted(ones["out"], key=key)[:limit], sorted(ones["in"], key=key)[:limit]
    for a in outs:
        for b in ins:
            sa, sb = a.slices[0], b.slices[0]
            if sb.dep_local <= sa.arr_local or not _trip_days_ok(sa, sb, s):  # impossible or out-of-range date combinations are never built
                continue
            if not s.allow_open_jaw and not (sb.origin == sa.destination and sb.destination == sa.origin):
                continue
            out.append(Itinerary([a, b]))
    return out


# ------------------------------------------------------------------ scoring
def _legs_for(itin, resolver) -> list:
    legs = []
    for i, sl in enumerate(itin.slices):
        a_role, b_role = ("dep", "home") if i % 2 == 0 else ("home", "dep")
        legs.append((resolver.leg(a_role, sl.origin, at=sl.dep_local, outbound=True), resolver.leg(b_role, sl.destination, at=sl.arr_local, outbound=False)))
    return legs


def score(itin: Itinerary, resolver, s, fx, now=None, seg: Optional[dict] = None) -> tuple:
    """Returns (Scored | None, exclusion_reason | None)."""
    now = now or utcnow()
    for o in itin.offers:
        if o.is_expired(now) and not s.include_expired:
            return None, "offer expired"
    bad = first_excluded_airport(itin.slices, s)  # safety net: an excluded airport must NEVER reach the results
    if bad:
        return None, f"airport {bad} is excluded by you"
    for o, sl in itin.slice_refs:
        if sl.n_stops > s.max_stops:
            return None, f"{sl.n_stops} stops > max {s.max_stops}"
        if o.requires_self_transfer and not s.allow_self_transfer and sl.n_stops:
            return None, "requires self-transfer (not allowed)"
        if sl.overnight and not s.allow_overnight_layover:
            return None, "overnight layover (not allowed)"
        if sl.layovers and max(sl.layovers) > s.max_layover_hours * 60:
            return None, f"layover longer than {s.max_layover_hours:g} h"
    legs = _legs_for(itin, resolver)
    for a, b in legs:
        for leg in (a, b):
            if not leg.feasible:
                return None, f"airport access to {leg.iata} too long ({leg.note})"
    times = [slice_minutes(sl, a, b, s) for sl, (a, b) in zip(itin.slices, legs)]
    if any(t["total_min"] / 60 > s.max_trip_hours for t in times):
        return None, f"door-to-door time > {s.max_trip_hours:g} h"
    lines = compute_lines(itin, legs, s, fx, seg)
    actual, complete, missing = totals(lines)
    if s.max_budget and actual > s.max_budget:
        return None, f"actual cost {actual:.0f} > budget {s.max_budget:.0f}"
    if not complete and not s.include_incomplete:
        return None, "incomplete cost information"
    hours = sum(t["total_min"] for t in times) / 60
    time_cost = sum(t["weighted_min"] for t in times) / 60 * s.value_of_time
    pens = compute_penalties(itin, legs, s)
    ptot = sum(p.amount for p in pens)
    sc = Scored(itin, lines, legs, actual, complete, missing, times, hours, any(t["unknown_access"] for t in times), time_cost, pens, ptot,
                actual + time_cost + ptot, details=totals_detail(lines))
    if not complete:
        sc.flags.append("incomplete")
    if sc.time_unknown:
        sc.flags.append("time-unknown")
    if any(o.requires_self_transfer and sl.n_stops for o, sl in itin.slice_refs):
        sc.flags.append("self-transfer")
    if ptot >= 0.25 * max(sc.effective, 1) and ptot > 20:
        sc.flags.append("inconvenient")
    if sc.already_paid > 0:
        sc.flags.append("has-paid")
    for o in itin.offers:
        sc.flags.append(o.kind)
    return sc, None


# ------------------------------------------------------------------ rankings
def run_ranking(offers: list, resolver, s, fx, top_n: int = 10, now=None) -> RankingResult:
    itins = build_itineraries(offers, s, fx)
    scored, excluded = [], []
    for it in itins:
        sc, why = score(it, resolver, s, fx, now)
        (scored.append(sc) if sc else excluded.append((it, why)))
    keys = {"cheapest": lambda x: (not x.complete, x.actual_total, x.effective),
            "best": lambda x: (not x.complete, x.effective, x.hours),
            "fastest": lambda x: (x.time_unknown, x.hours, x.actual_total)}
    res = {}
    for kind, k in keys.items():
        top = sorted(scored, key=k)[:top_n]
        for i, sc in enumerate(top):
            sc.ranks[kind] = i + 1
        res[kind] = top
    for kind, badge in (("cheapest", "cheapest"), ("best", "best-overall"), ("fastest", "fastest")):
        if res[kind]:
            res[kind][0].flags.append(badge)
    return RankingResult(res["cheapest"], res["best"], res["fastest"], excluded, len(itins), scored)
