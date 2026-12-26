"""Saved itineraries: everything needed to look at a journey again without searching, using the SAME scoring code as live results.
A saved journey stores its flights (with when each price was observed), its ground legs (as chosen at save time, incl. your manual prices),
the status of each segment (not booked / purchased / cancelled / no longer used) and your booking links."""
from __future__ import annotations

import dataclasses
import json
from dataclasses import asdict
from datetime import datetime
from typing import Optional

import pandas as pd

from flight_engine.base_provider import ProviderError, SearchRequest
from models import Cost, GroundLeg, GroundOption, Itinerary, offer_from_dict, offer_to_json, utcnow
from ranking.explain import dur, eur
from ranking.ranking import score

STATUSES = ("not_booked", "purchased", "cancelled", "unused")
STATUS_LABEL = {"not_booked": "Not booked", "purchased": "Already purchased", "cancelled": "Cancelled", "unused": "No longer intended to be used"}


LINKS_TTL = 30 * 24 * 3600  # booking links cost 1 request each: keep them, but they may stop working (Ignav search ids expire)


def remember_links(storage, offer, links: list) -> dict:
    """Keep booking links fetched on the Details page so saving the journey (from any page) stores them, without a new request."""
    entry = {"fetched_at": utcnow().isoformat(timespec="minutes"), "links": links}
    if offer.provider_ref:
        storage.cache_set("bklinks|" + offer.provider_ref, "booking_links", json.dumps(entry), LINKS_TTL)
    return entry


def known_links(storage, offers) -> dict:
    """{offer_id: {"fetched_at", "links"}} for the offers whose booking links were already fetched (no request is made)."""
    out = {}
    for o in offers:
        hit = storage.cache_get("bklinks|" + o.provider_ref) if o.provider_ref else None
        if hit:
            out[o.offer_id] = json.loads(hit[0])
    return out


def snapshot(sc, res, S, name: str, notes: str = "", fetched_links: Optional[dict] = None) -> dict:
    legs = []
    for i, (sl, (a, b)) in enumerate(zip(sc.itinerary.slices, sc.legs)):
        for side, leg, at, outbound in (("a", a, sl.dep_local, True), ("b", b, sl.arr_local, False)):
            legs.append({"i": i, "side": side, "role": leg.role, "iata": leg.iata, "reference": leg.reference, "preferred": leg.is_preferred,
                         "feasible": leg.feasible, "note": leg.note, "at": at.isoformat(), "outbound": outbound,
                         "option": asdict(leg.option) if leg.option else None})
    return {"name": name, "notes": notes, "saved_at": utcnow().isoformat(timespec="seconds"),
            "dep_label": res.points["dep"].label, "home_label": res.points["home"].label,
            "offers": [json.loads(offer_to_json(o)) for o in sc.itinerary.offers], "legs": legs, "segments": {},
            "booking_links": {o.offer_id: o.booking_url for o in sc.itinerary.offers if o.booking_url},
            "fetched_links": dict(fetched_links or {}),  # links fetched on the Details page (1 request each), with when they were fetched
            "settings": {"value_of_time": S.value_of_time, "passengers": S.passengers}, "messages": []}


def _option(d: Optional[dict]) -> Optional[GroundOption]:
    if not d:
        return None
    d = dict(d)
    d["cost"] = Cost(**d["cost"])
    return GroundOption(**d)


class FrozenResolver:
    """Gives back the ground legs exactly as they were when the itinerary was saved (never re-queries any API)."""

    def __init__(self, legs: list):
        self.map = {(l["role"], l["iata"], l["at"], l["outbound"]): l for l in legs}

    def leg(self, role, iata, at=None, outbound=True):
        l = self.map.get((role, iata.upper(), at.isoformat() if at else None, outbound))
        if not l:
            return GroundLeg(role, iata, None)  # unknown: cost and time stay MISSING
        opt = _option(l["option"])
        return GroundLeg(role, iata, opt, l["reference"], l["feasible"], l["note"], l["preferred"], alternatives=[opt] if opt else [])


def view_settings(S):
    """Filters are switched off when re-opening a saved journey (it was your decision to save it); costs/time settings stay yours."""
    return dataclasses.replace(S, max_stops=9, allow_self_transfer=True, allow_overnight_layover=True, max_layover_hours=999.0, max_trip_hours=999.0,
                               max_budget=0.0, include_incomplete=True, include_expired=True, excluded_dep_airports=[], excluded_home_airports=[],
                               min_trip_days=0, max_trip_days=10 ** 4)


def rescore(payload: dict, S, fx):
    offers = [offer_from_dict(d) for d in payload["offers"]]
    sc, why = score(Itinerary(offers), FrozenResolver(payload["legs"]), view_settings(S), fx, seg=payload.get("segments") or {})
    return sc


def price_age(payload: dict) -> list:
    """[(offer, minutes_old, outdated?)] for each flight: saved prices are never shown as current."""
    out = []
    for d in payload["offers"]:
        o = offer_from_dict(d)
        age = (utcnow() - o.retrieved_at).total_seconds() / 60
        out.append((o, age, o.kind == "live" and age > 120))
    return out


def refresh_flights(payload: dict, S, storage, provider=None) -> tuple:
    """Re-search the flights of a saved itinerary through the existing provider. Only LIVE flight prices can change.
    Your ground legs, manual prices, segment statuses and notes are preserved; a flight that cannot be found again is kept as it was."""
    from flight_engine.ignav import IgnavProvider

    msgs = []
    provider = provider or IgnavProvider(S, storage)
    if not provider.is_configured():
        return payload, ["No live flight provider is configured: prices were not refreshed."]
    for idx, d in enumerate(payload["offers"]):
        o = offer_from_dict(d)
        if o.kind != "live":
            msgs.append(f"{o.provider} offer kept as is (not a live price: re-check it yourself).")
            continue
        sl = o.slices
        rq = SearchRequest(sl[0].origin, sl[0].destination, sl[0].dep_local.date().isoformat(), sl[1].dep_local.date().isoformat() if len(sl) > 1 else None,
                           o.passengers, o.cabin, S.max_stops, S.market, S.allow_self_transfer, o.direction)
        try:
            found = provider.search(rq)  # a real request (counted against your caps); the cache is bypassed on purpose
        except ProviderError as e:
            msgs.append(f"Could not refresh {sl[0].origin}→{sl[0].destination}: {e}. Old price kept.")
            continue
        match = next((f for f in found if f.signature() == o.signature()), None)
        if not match:
            msgs.append(f"{sl[0].origin}→{sl[0].destination}: the exact same flight was not found again; the old price is kept (still marked with its age).")
            continue
        new = dataclasses.replace(match, offer_id=o.offer_id, booking_url=o.booking_url or match.booking_url)
        payload["offers"][idx] = json.loads(offer_to_json(new))
        old_eur, new_eur = o.price, new.price
        msgs.append(f"{sl[0].origin}→{sl[0].destination}: price {'unchanged' if abs(old_eur - new_eur) < 0.5 else f'changed from {old_eur:g} to {new_eur:g} {new.currency}'}.")
    payload["messages"] = msgs
    return payload, msgs


def _ground_text(sc) -> str:
    parts = []
    for (a, b) in sc.legs:
        for leg in (a, b):
            if leg.reference:
                parts.append(f"{leg.iata}: free (reference)")
            elif leg.option:
                c = eur(leg.option.cost.cash) if leg.option.cost.known else "price unknown"
                parts.append(f"{leg.iata}: {leg.option.mode} {dur((leg.option.minutes or 0) / 60)} · {c}")
            else:
                parts.append(f"{leg.iata}: no data")
    return "\n".join(parts)


def _baggage_text(sc) -> str:
    out = []
    for o in sc.itinerary.offers:
        f = lambda v: "unknown" if v is None else str(v)
        out.append(f"checked {f(o.checked_bags_included)}, cabin {f(o.cabin_bags_included)}, personal item {f(o.personal_item_included)}")
    extra = [f"{l.label}: {eur(l.cost.cash)}" for l in sc.lines if l.section == "baggage" and l.cost.known and (l.cost.cash or 0) > 0]
    return "; ".join(out) + ("\nExtra: " + "; ".join(extra) if extra else "")


def comparison_table(items: list) -> tuple:
    """items: [(name, Scored, payload)] -> (DataFrame, rows_that_differ). Differences are shown, not hidden behind one score."""
    rows = {}
    nums = {}

    def add(label, vals, numeric=None):
        rows[label] = vals
        if numeric is not None:
            nums[label] = numeric

    scs = [x[1] for x in items]
    add("You pay (additional cash)", [eur(s.actual_total) + ("+" if not s.complete else "") for s in scs], [s.actual_total for s in scs])
    add("Already paid", [eur(s.already_paid) if s.already_paid else "—" for s in scs])
    add("Effective cost (comparison tool, not a price)", [eur(s.effective) for s in scs], [s.effective for s in scs])
    add("Door-to-door time", [dur(s.hours) for s in scs], [s.hours for s in scs])
    flight = [sum(max(0, sl.duration_min - sum(sl.layovers)) for sl in s.itinerary.slices) / 60 for s in scs]
    add("Time in the air", [dur(h) for h in flight], flight)
    add("Ground transport", [_ground_text(s) for s in scs])
    wait = [sum(t["parts"]["layovers"] + t["parts"]["airport buffer"] + t["parts"]["arrival buffer"] for t in s.slice_times) / 60 for s in scs]
    add("Waiting (layovers, airport time)", [dur(h) for h in wait], wait)
    add("Baggage", [_baggage_text(s) for s in scs])
    add("Connections", [f"{s.n_transfers}" + (" (separate tickets)" if "self-transfer" in s.flags else "") for s in scs], [s.n_transfers for s in scs])
    add("Unknown expenses", [("; ".join(s.details.get("unknown", [])) or "none") for s in scs])
    links = []
    for name, s, payload in items:
        l = [f"{o.provider}: {o.booking_url}" for o in s.itinerary.offers if o.booking_url]
        for f in (payload.get("fetched_links") or {}).values():
            l += [f"{x.get('provider') or '?'}: {x.get('url')} (fetched {f.get('fetched_at', '?')})" for x in f.get("links", [])]
        links.append("\n".join(l) or "—")
    add("Booking links", links)
    best = {}
    df = pd.DataFrame(rows, index=[x[0] for x in items]).T
    differs = [r for r in df.index if df.loc[r].nunique() > 1]
    for label, vals in nums.items():
        if len(set(round(v, 2) for v in vals)) > 1:
            lo = min(vals)
            df.loc[label] = [("✅ " if abs(v - lo) < 1e-9 else "") + str(df.loc[label].iloc[i]) for i, v in enumerate(vals)]
    return df, differs
