"""Search orchestration: locate places -> discover airports (exclusions applied FIRST) -> evaluate ground access ->
plan & run flight searches (flexible dates, cached, capped by your budgets) -> merge with manual/demo offers.
Ranking happens separately (ranking.ranking.run_ranking) so settings like value-of-time can change without any new API call."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from typing import Callable, Optional

from airports.discovery import discover_for_role
from airports.geocoding import location_precision, resolve_location
from airports.selection import drop_excluded_offers, excluded_codes, reference_codes
from config.settings import UserSettings
from data.demo_data import generate_demo_offers
from data.storage import Storage
from flight_engine.base_provider import ProviderError, QuotaExceeded, SearchRequest
from flight_engine.fx import FxRates, get_fx
from flight_engine.ignav import IgnavProvider
from models import offer_from_json, offer_to_json, utcnow
from ranking.dategrid import date_axes, valid_pairs
from transport.costs import AccessResolver


def get_providers(s: UserSettings, storage: Storage) -> list:
    """Register new flight providers here (see README: 'Adding a provider')."""
    return [IgnavProvider(s, storage)]


@dataclass
class SearchResult:
    settings: UserSettings
    points: dict
    candidates: dict  # {"dep": [Candidate], "home": [Candidate]}
    offers: list
    resolver: AccessResolver
    fx: FxRates
    notes: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    api_calls: int = 0
    cache_hits: int = 0
    ran_at: object = field(default_factory=utcnow)
    request_log: list = field(default_factory=list)   # one dict per planned flight request: what happened to it
    dates: tuple = (None, None)
    searched_out: set = field(default_factory=set)
    searched_ret: set = field(default_factory=set)
    searched_pairs: Optional[set] = None              # round-trip FARE searches: exact (out, return) pairs
    precision: dict = field(default_factory=dict)     # {"dep": "address"|"city", "home": ...}
    airport_log: list = field(default_factory=list)   # why each airport was kept or dropped (see airport_report)
    empty_routes: set = field(default_factory=set)    # (origin, destination) pairs known to return nothing


def _mins(resolver, role, iata) -> float:
    m = resolver.leg(role, iata).minutes
    return 1e9 if m is None else m


def _note(log, role, c, kept: bool, reason: str):
    if log is not None:
        log.append({"role": role, "iata": c.iata, "name": c.name, "category": c.category, "km": round(c.distance_km), "kept": kept, "reason": reason})


def shortlist(role: str, point, s: UserSettings, resolver, log: Optional[list] = None, supports=None) -> list:
    """1) discover by category with exclusions already removed  2) keep only airports that are reachable within your ground-time
    limit (this is where routing requests happen, so excluded airports never cost a request)  3) fill each category's quota.
    `log` (optional) receives one entry per airport saying WHY it was kept or dropped. `supports` (optional) is the provider
    airport check: iata -> (True | False | None, note); only a definite False drops an airport."""
    pool = discover_for_role(point, s, role, oversample=2)
    quota = {"nearby": s.max_alt_airports, "regional": s.max_regional_alternatives, "distant": s.max_distant_alternatives}
    kept = [c for c in pool if c.is_reference]
    for c in kept:
        _note(log, role, c, True, "Your reference airport (searched first)")
    for cat, n in quota.items():
        taken = 0
        for c in sorted((c for c in pool if c.category == cat), key=lambda c: _mins(resolver, role, c.iata)):
            leg = resolver.leg(role, c.iata)
            if not leg.feasible:
                _note(log, role, c, False, f"Ground time over your limit ({leg.minutes:.0f} min > {s.max_ground_minutes} min)")
                continue
            if taken >= n:
                _note(log, role, c, False, f"Too far: {n} quicker-to-reach {cat} airport(s) already kept (raise the number of alternatives to include it)")
                continue
            ok, why = supports(c.iata) if supports else (True, "")
            if ok is False:
                _note(log, role, c, False, f"Not served by the flight provider ({why})")
                continue
            kept.append(c)
            taken += 1
            mins = "" if leg.minutes is None else f", about {leg.minutes:.0f} min by ground"
            _note(log, role, c, True, f"Kept: {cat} alternative{mins}" + (f" · provider support unknown ({why})" if ok is None else ""))
    return kept


def known_empty(storage, a: str, b: str) -> bool:
    """A route that returned nothing on 2+ recent searches (and never something). Never assumed to exist or not: it is only searched last."""
    if not storage:
        return False
    good, bad = storage.route_history("ignav", a, b)
    return bad >= 2 and good == 0


def plan_requests(s, dep_cands, home_cands, resolver, dep_date: date, ret_date: Optional[date], limit: int, storage=None) -> tuple:
    """Priority: dates closest to the ones you chose first, then routes that are not known to be empty, then your reference-airport pairs,
    then the airports that are quickest to reach. A reference pair whose route returned nothing on 2+ recent searches therefore drops back,
    but stays ahead of the other known-empty routes. Nothing is ever removed, only re-ordered. Excluded airports are dropped here again BEFORE anything is sent.
    Returns (requests_to_run, requests_skipped)."""
    ex = {"dep": excluded_codes(s, "dep"), "home": excluded_codes(s, "home")}
    outs, rets = date_axes(s, dep_date, ret_date)
    pairs = valid_pairs(s, outs, rets) if ret_date else []
    out_dates = sorted({d for d, _ in pairs}) if ret_date else outs
    ret_dates = sorted({r for _, r in pairs})
    common = (s.passengers, s.cabin, s.max_stops, s.market, s.allow_self_transfer)
    plan = []
    for a in dep_cands:
        for b in home_cands:
            if a.iata in ex["dep"] or b.iata in ex["home"]:
                continue
            not_ref = not (a.is_reference and b.is_reference)
            mins = _mins(resolver, "dep", a.iata) + _mins(resolver, "home", b.iata)
            empty = 1 if known_empty(storage, a.iata, b.iata) else 0  # known-empty routes go to the back of the queue
            if ret_date and not s.allow_open_jaw:
                for d, r in pairs:
                    shift = abs((d - dep_date).days) + abs((r - ret_date).days)
                    plan.append(((shift, empty, not_ref, mins), SearchRequest(a.iata, b.iata, d.isoformat(), r.isoformat(), *common)))
            else:
                for d in out_dates:
                    plan.append(((abs((d - dep_date).days), empty, not_ref, mins), SearchRequest(a.iata, b.iata, d.isoformat(), None, *common, "out")))
                for r in ret_dates:
                    plan.append(((abs((r - ret_date).days), empty, not_ref, mins), SearchRequest(b.iata, a.iata, r.isoformat(), None, *common, "in")))
    plan.sort(key=lambda x: x[0])
    reqs = [r for _, r in plan]
    return reqs[:limit], reqs[limit:]


def preview_requests(s: UserSettings, storage: Storage, dep_date: date, ret_date: Optional[date]) -> dict:
    """How many flight requests a search would need, how many are already cached, and what your budgets allow. Makes NO flight request."""
    points = {r: resolve_location(s, r, storage) for r in ("dep", "home")}
    resolver = AccessResolver(s, points, storage, None)
    sup = _support_check(s, storage, cached_only=True)  # the estimate itself never sends a request
    cands = {r: shortlist(r, points[r], s, resolver, supports=sup) for r in ("dep", "home")}
    rd = ret_date if s.trip_type == "round-trip" else None
    reqs, skipped = plan_requests(s, cands["dep"], cands["home"], resolver, dep_date, rd, 10 ** 6, storage)
    cached = sum(1 for rq in reqs if storage.cache_get(rq.cache_key("ignav")))
    prov = IgnavProvider(s, storage)
    quota = prov.remaining_quota()
    will_run = min(len(reqs), s.max_searches_per_run)
    new = max(0, will_run - min(cached, will_run))
    return {"planned": len(reqs), "cached": cached, "new_requests": new, "run_limit": s.max_searches_per_run, "quota_left": quota,
            "warn": new >= s.warn_requests_threshold or (quota is not None and new > quota),
            "airports": {r: [c.iata for c in cands[r]] for r in cands}}


def _log(status, rq, n=None, cached=False, note=""):
    return {"origin": rq.origin, "destination": rq.destination, "date": rq.date, "return_date": rq.return_date, "direction": rq.direction,
            "status": status, "offers": n, "cached": cached, "note": note}


def run_search(s: UserSettings, storage: Storage, dep_date: date, ret_date: Optional[date],
               progress: Optional[Callable[[float, str], None]] = None) -> SearchResult:
    say = progress or (lambda f, m: None)
    notes, warnings, log = [], [], []
    say(0.05, "Locating your places…")
    points = {r: resolve_location(s, r, storage) for r in ("dep", "home")}
    precision = {r: location_precision(s, r) for r in ("dep", "home")}
    for r, p in points.items():
        if p.source == "airport-dataset":
            warnings.append(f"'{p.label}' was located approximately without internet (airport-dataset fallback).")
    if "city" in precision.values():
        notes.append("No street address given for " + " and ".join("your departure place" if r == "dep" else "your destination" for r, v in precision.items() if v == "city")
                     + ": ground transport times and costs are APPROXIMATE (measured from the middle of the city).")
    fx = get_fx(storage, s.fx_manual)
    resolver = AccessResolver(s, points, storage, fx)
    say(0.2, "Discovering airports and evaluating ground access…")
    alog = []
    for role in ("dep", "home"):
        for code in sorted(excluded_codes(s, role)):
            alog.append({"role": role, "iata": code, "name": "", "category": "excluded", "km": None, "kept": False,
                         "reason": "Excluded by you: removed before any routing or flight request"})
    sup = _support_check(s, storage)
    cands = {r: shortlist(r, points[r], s, resolver, alog, sup) for r in ("dep", "home")}
    empty = {(x.iata, y.iata) for a in cands["dep"] for b in cands["home"] for x, y in ((a, b), (b, a)) if known_empty(storage, x.iata, y.iata)}
    if sup:
        notes.append("Optional airport check with the flight provider is ON (1 request per new airport, cached 180 days).")
    for role in ("dep", "home"):
        wanted = reference_codes(s, role)
        gone = [c for c in wanted if c in excluded_codes(s, role)]
        if gone:
            warnings.append(f"Reference airport {', '.join(gone)} is also in your exclusion list: it is NOT searched (exclusions win).")
        for ref in wanted:
            if ref not in gone and not any(c.iata == ref for c in cands[role]):
                warnings.append(f"Reference airport {ref} is not in the airport dataset (needs an IATA code with scheduled service).")
    offers, api_calls, hits = [], 0, 0
    rd = ret_date if s.trip_type == "round-trip" else None
    outs, rets = date_axes(s, dep_date, rd)
    if (s.flex_days or s.flex_before > 0 or s.flex_after > 0) and len(outs) < 1:
        warnings.append("All flexible dates are in the past: nothing to search.")
    searched_out, searched_ret = set(), set()
    rt_mode = bool(rd) and not s.allow_open_jaw
    searched_pairs = set() if rt_mode else None
    provs = [p for p in get_providers(s, storage) if p.is_configured()] if s.use_live_api else []
    if s.use_live_api and not provs:
        warnings.append("Live API is enabled but no API key is configured (.env): live search skipped. See README.")
    for p in provs:
        quota = p.remaining_quota()
        limit = min(s.max_searches_per_run, quota if quota is not None else s.max_searches_per_run)
        reqs, skipped = plan_requests(s, cands["dep"], cands["home"], resolver, dep_date, rd, limit, storage)
        for rq in skipped:
            log.append(_log("not searched (request limit)", rq))
        if skipped:
            notes.append(f"{len(skipped)} lower-priority searches were NOT run to respect your request limits "
                         f"(max {s.max_searches_per_run} per search, daily/monthly caps). Those dates/airports are shown as 'not searched'.")
        stop = False
        for i, rq in enumerate(reqs):
            if stop:
                log.append(_log("not searched (limit reached)", rq))
                continue
            say(0.3 + 0.6 * i / max(len(reqs), 1), f"Searching {rq.origin}→{rq.destination} {rq.date}…")
            key = rq.cache_key(p.name)
            hit = storage.cache_get(key)
            if hit:
                got = [offer_from_json(j) for j in json.loads(hit[0])]
                for o in got:
                    o.from_cache = True
                hits += 1
                cached = True
            else:
                cached = False
                try:
                    got = p.search(rq)
                    api_calls += 1
                    storage.cache_set(key, "flights", json.dumps([offer_to_json(o) for o in got]), s.flight_cache_minutes * 60)
                    storage.route_seen(p.name, rq.origin, rq.destination, len(got))
                except QuotaExceeded as e:
                    warnings.append(str(e))
                    log.append(_log("not searched (limit reached)", rq, note=str(e)))
                    stop = True
                    continue
                except ProviderError as e:
                    warnings.append(f"{p.name}: {e} ({rq.origin}→{rq.destination})")
                    log.append(_log("failed", rq, note=str(e)))
                    continue
            log.append(_log("results" if got else "no results", rq, len(got), cached))
            if rq.return_date:
                (searched_pairs.add((date.fromisoformat(rq.date), date.fromisoformat(rq.return_date))) if searched_pairs is not None else None)
            (searched_out if rq.direction == "out" else searched_ret).add(date.fromisoformat(rq.date))
            if rq.return_date:
                searched_ret.add(date.fromisoformat(rq.return_date))
            offers += got
    if s.use_manual_offers:
        manual = [o for _, o in storage.list_manual_offers()]
        if manual:
            notes.append(f"{len(manual)} manual offer(s) included.")
        offers += manual
    if s.use_demo_data:
        pairs = valid_pairs(s, outs, rets)[:25] if rd else [(d, None) for d in outs[:7]]
        for d, r in pairs:
            offers += generate_demo_offers([c.iata for c in cands["dep"]], [c.iata for c in cands["home"]], d, r, s.passengers)
        searched_out |= {d for d, _ in pairs}
        searched_ret |= {r for _, r in pairs if r}
        if searched_pairs is not None:
            searched_pairs |= set(pairs)
        warnings.append("DEMO DATA is included: those offers are FICTIONAL.")
    offers, removed = drop_excluded_offers(offers, s)  # manual/demo/cached offers that touch an excluded airport
    if removed:
        notes.append(f"{removed} offer(s) removed because they use an airport you excluded.")
    if not offers:
        warnings.append("No offers to rank. Enable demo data, import a CSV of manual offers, or configure an API key.")
    say(1.0, "Done")
    return SearchResult(s, points, cands, offers, resolver, fx, notes, warnings, api_calls, hits, request_log=log, dates=(dep_date, rd),
                        searched_out=searched_out, searched_ret=searched_ret, searched_pairs=searched_pairs, precision=precision,
                        airport_log=alog, empty_routes=empty)


def _support_check(s: UserSettings, storage, cached_only: bool = False):
    """The optional provider airport check, or None when it is off (default) or no live provider is configured."""
    if not (s.check_airport_support and s.use_live_api):
        return None
    prov = IgnavProvider(s, storage)
    if not prov.is_configured():
        return None
    return lambda iata: prov.airport_supported(iata, cached_only=cached_only)


def airport_report(res: SearchResult) -> list:
    """One row per airport: kept or dropped, and WHY (excluded, ground time, too far, provider check, empty routes, request limit)."""
    rows = []
    for e in res.airport_log:
        why = e["reason"]
        if e["kept"]:
            mine = [r for r in res.request_log if e["iata"] in (r["origin"], r["destination"])]
            ran = [r for r in mine if not r["status"].startswith("not searched")]
            limited = [r for r in mine if r["status"].startswith("not searched")]
            with_res = [r for r in ran if r["status"] == "results"]
            empty = sorted({f"{o}→{d}" for o, d in res.empty_routes if e["iata"] in (o, d)})
            if mine and not ran:
                why += " · NOT searched: request limit reached"
            elif mine:
                why += f" · {len(ran)} flight search(es), {len(with_res)} with results" + (f", {len(limited)} skipped (request limit)" if limited else "")
            if empty:
                why += " · route(s) known to return nothing on 2+ recent searches (" + ", ".join(empty) + ")"
        rows.append({"side": "start" if e["role"] == "dep" else "destination", "airport": e["iata"], "name": e["name"],
                     "km": "—" if e["km"] is None else str(e["km"]), "kept": "✅ kept" if e["kept"] else "❌ dropped", "why": why})
    return rows
