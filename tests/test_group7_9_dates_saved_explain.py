"""Groups 3, 7-9: request prioritisation, flexible dates, date grid, saved itineraries, comparison, plain-English explanations."""
from datetime import date, datetime, timedelta

import pytest

import engine
from config.settings import UserSettings
from data.storage import Storage
from flight_engine.base_provider import FlightProvider, ProviderError, QuotaExceeded
from models import Itinerary, offer_to_json
from ranking.dategrid import build_grid, date_axes, valid_pairs
from ranking.explain import compare, dur, eur, recommend, risks, simple_breakdown, why_this_rank
from ranking.ranking import build_itineraries, run_ranking, score
from ranking.saved import FrozenResolver, comparison_table, price_age, refresh_flights, rescore, snapshot
from tests.fixtures import FX, StubResolver, offer, paid_leg, settings, sl
from tests.test_engine import FakeProvider

TODAY = date.today()
D0, R0 = TODAY + timedelta(days=30), TODAY + timedelta(days=40)


def s_(**kw):
    base = dict(dep_location="45.764,4.835", home_location="33.573,-7.589", ref_dep_airport="LYS", ref_home_airport="CMN", max_alt_airports=1,
                max_regional_alternatives=0, max_distant_alternatives=0, use_manual_offers=False, use_live_api=True, trip_type="round-trip")
    base.update(kw)
    return UserSettings(**base)


# ---------------------------------------------------------------- flexible dates
def test_date_axes_and_valid_pairs_respect_min_max_trip_length():
    s = s_(flex_before=3, flex_after=3, min_trip_days=7, max_trip_days=12)
    outs, rets = date_axes(s, D0, R0)
    assert outs[0] == D0 - timedelta(3) and outs[-1] == D0 + timedelta(3) and len(outs) == 7 and len(rets) == 7
    pairs = valid_pairs(s, outs, rets)
    assert pairs and all(7 <= (r - d).days <= 12 and r > d for d, r in pairs)
    assert (D0, R0) in pairs and (D0 + timedelta(3), R0 - timedelta(3)) not in pairs                 # 4-day trip is too short
    legacy = s_(flex_days=2)
    assert len(date_axes(legacy, D0, R0)[0]) == 5                                                    # old symmetric setting still works
    past = date_axes(s_(flex_before=3), TODAY + timedelta(days=1), None)[0]
    assert all(d >= TODAY for d in past)                                                             # past dates are never searched


def test_plan_prioritises_exact_dates_reference_airports_and_known_empty_routes(tmp_path):
    from airports.discovery import discover_for_role
    from models import GeoPoint
    from transport.costs import AccessResolver
    st = Storage(str(tmp_path / "p.sqlite"))
    s = s_(flex_before=1, flex_after=1, allow_open_jaw=True, max_alt_airports=2)
    pts = {"dep": GeoPoint(45.764, 4.835), "home": GeoPoint(33.573, -7.589)}
    res = AccessResolver(s, pts, st, FX)
    dep, home = engine.shortlist("dep", pts["dep"], s, res), engine.shortlist("home", pts["home"], s, res)
    reqs, skipped = engine.plan_requests(s, dep, home, res, D0, R0, 6, st)
    assert len(reqs) == 6 and skipped
    assert reqs[0].origin == "LYS" and reqs[0].destination == "CMN" and reqs[0].date == D0.isoformat()  # exact date + reference pair first
    assert {r.direction for r in reqs[:2]} == {"out", "in"}
    assert all(abs((date.fromisoformat(r.date) - D0).days) <= 1 or abs((date.fromisoformat(r.date) - R0).days) <= 1 for r in reqs)
    full, _ = engine.plan_requests(s, dep, home, res, D0, R0, 10 ** 6, st)
    n_pairs = len(dep) * len(home)
    assert len(full) == n_pairs * 3 * 2                                                                # 3 outbound + 3 return dates per airport pair
    # route history only demotes NON-reference pairs: your reference airports keep priority by design
    base_order = [(r.origin, r.destination) for r in full if r.date == D0.isoformat() and r.direction == "out"]
    non_ref = [p for p in base_order if p != ("LYS", "CMN")]
    first, second = non_ref[0], non_ref[1]
    for day in ((TODAY - timedelta(days=1)).isoformat(), (TODAY - timedelta(days=2)).isoformat()):   # two recent searches with ZERO results
        st._run("INSERT OR REPLACE INTO route_seen(provider,origin,dest,day,n) VALUES('ignav',?,?,?,0)", (first[0], first[1], day))
    assert st.route_history("ignav", first[0], first[1]) == (0, 2)
    after, _ = engine.plan_requests(s, dep, home, res, D0, R0, 10 ** 6, st)
    order = [(r.origin, r.destination) for r in after if r.date == D0.isoformat() and r.direction == "out"]
    assert order[0] == ("LYS", "CMN")                                                                  # reference pair still first
    assert order.index(first) > order.index(second) and len(order) == len(base_order)                  # known-empty route moved back, NOT removed


def test_known_empty_reference_pair_drops_back_but_stays_ahead_of_other_empty_routes(tmp_path):
    from models import GeoPoint
    from transport.costs import AccessResolver
    st = Storage(str(tmp_path / "q.sqlite"))
    s = s_(allow_open_jaw=True, max_alt_airports=2)
    pts = {"dep": GeoPoint(45.764, 4.835), "home": GeoPoint(33.573, -7.589)}
    res = AccessResolver(s, pts, st, FX)
    dep, home = engine.shortlist("dep", pts["dep"], s, res), engine.shortlist("home", pts["home"], s, res)
    base, _ = engine.plan_requests(s, dep, home, res, D0, None, 10 ** 6, st)
    others = [(r.origin, r.destination) for r in base if (r.origin, r.destination) != ("LYS", "CMN")]
    other_empty = others[0]
    for pair in (("LYS", "CMN"), other_empty):                                                          # both returned nothing twice
        for day in ((TODAY - timedelta(days=1)).isoformat(), (TODAY - timedelta(days=2)).isoformat()):
            st._run("INSERT OR REPLACE INTO route_seen(provider,origin,dest,day,n) VALUES('ignav',?,?,?,0)", (pair[0], pair[1], day))
    after, _ = engine.plan_requests(s, dep, home, res, D0, None, 10 ** 6, st)
    order = [(r.origin, r.destination) for r in after]
    assert order[0] != ("LYS", "CMN")                                                                  # no longer first...
    assert order.index(("LYS", "CMN")) < order.index(other_empty)                                       # ...but first among empty routes
    assert order[-2:] == [("LYS", "CMN"), other_empty] and len(order) == len(base)                     # moved back, never removed


def test_round_trip_fare_mode_searches_only_valid_date_pairs():
    s = s_(allow_open_jaw=False, flex_before=1, flex_after=1, min_trip_days=9, max_trip_days=11)
    from models import GeoPoint
    from transport.costs import AccessResolver
    res = AccessResolver(s, {"dep": GeoPoint(45.764, 4.835), "home": GeoPoint(33.573, -7.589)}, None, FX)
    d, h = engine.shortlist("dep", res.points["dep"], s, res), engine.shortlist("home", res.points["home"], s, res)
    reqs, _ = engine.plan_requests(s, d[:1], h[:1], res, D0, R0, 1000)
    assert reqs and all(r.return_date and 9 <= (date.fromisoformat(r.return_date) - date.fromisoformat(r.date)).days <= 11 for r in reqs)


def test_impossible_date_combinations_are_never_built_and_cheapest_pair_is_a_real_combination():
    s = settings(trip_type="round-trip", min_trip_days=5, max_trip_days=10, value_of_time=0.0)
    d = datetime(2030, 1, 10, 10, 0)
    outs = [offer(f"o{i}", p, [sl("LYS", "CMN", day=0)], direction="out") for i, p in ((0, 50),)]
    o_early = offer("o_early", 40, [sl("LYS", "CMN", day=-2)], direction="out")
    o_late = offer("o_late", 90, [sl("LYS", "CMN", day=0)], direction="out")
    in_short = offer("i_short", 10, [sl("CMN", "LYS", day=2)], direction="in")      # 2 days after outbound: too short
    in_ok = offer("i_ok", 70, [sl("CMN", "LYS", day=7)], direction="in")
    in_long = offer("i_long", 5, [sl("CMN", "LYS", day=30)], direction="in")        # too long
    its = build_itineraries(outs + [o_early, o_late, in_short, in_ok, in_long], s, FX)
    ids = {(i.offers[0].offer_id, i.offers[1].offer_id) for i in its}
    assert ("o0", "i_short") not in ids and ("o0", "i_long") not in ids and ("o0", "i_ok") in ids
    r = run_ranking(outs + [o_early, o_late, in_short, in_ok, in_long], StubResolver(), s, FX)
    best = r.cheapest[0]
    assert best.actual_total == 110                                                                    # cheapest VALID combination: o_early (-2d) + i_ok (+7d) = 9 days
    assert [o.offer_id for o in best.itinerary.offers] == ["o_early", "i_ok"]


def test_date_grid_never_invents_prices():
    s = settings(trip_type="round-trip", value_of_time=0.0)
    d0, r0 = date(2030, 1, 10), date(2030, 1, 20)
    o = offer("rt", 100, [sl("LYS", "CMN", day=0), sl("CMN", "LYS", day=10)])
    o.slices[0].dep_local = datetime(2030, 1, 10, 10, 0); o.slices[0].arr_local = datetime(2030, 1, 10, 13, 0)
    o.slices[1].dep_local = datetime(2030, 1, 20, 10, 0); o.slices[1].arr_local = datetime(2030, 1, 20, 13, 0)
    r = run_ranking([o], StubResolver(), s, FX)
    outs, rets = [d0, d0 + timedelta(1)], [r0, r0 + timedelta(1)]
    df, summ = build_grid(r.scored, outs, rets, {d0}, {r0}, "actual")
    st_ = {(row.out, row.ret): row.status for row in df.itertuples()}
    assert st_[(d0, r0)] == "result" and st_[(d0 + timedelta(1), r0)] == "not searched" and st_[(d0, r0 + timedelta(1))] == "not searched"
    df2, _ = build_grid(r.scored, outs, rets, {d0, d0 + timedelta(1)}, {r0, r0 + timedelta(1)}, "actual")
    assert {row.status for row in df2.itertuples() if (row.out, row.ret) != (d0, r0)} == {"no result"}   # searched but empty: says so
    assert df.loc[df["status"] != "result", "value"].isna().all() and summ["cheapest_actual"] == 100


def test_flexible_search_end_to_end_with_log_and_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "get_providers", lambda s, st: [FakeProvider(s, st)])
    monkeypatch.setattr("engine.get_fx", lambda st, m: FX)
    st = Storage(str(tmp_path / "f.sqlite"))
    FakeProvider.calls.clear()
    s = s_(flex_before=1, flex_after=1, max_searches_per_run=4, allow_open_jaw=True)
    res = engine.run_search(s, st, D0, R0)
    assert len(FakeProvider.calls) == 4 and res.api_calls == 4
    log = {l["status"] for l in res.request_log}
    assert "results" in log and any(x.startswith("not searched") for x in log)                          # the skipped ones are recorded, not hidden
    assert D0 in res.searched_out and all(d >= D0 - timedelta(1) for d in res.searched_out)
    n = len(FakeProvider.calls)
    res2 = engine.run_search(s, st, D0, R0)
    assert len(FakeProvider.calls) == n and res2.cache_hits == 4                                         # identical routes/dates reused, no new requests


def test_preview_makes_no_flight_request_and_counts_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("IGNAV_API_KEY", "dummy-not-a-real-key")
    st = Storage(str(tmp_path / "pv.sqlite"))
    called = []
    monkeypatch.setattr("flight_engine.ignav.requests.post", lambda *a, **k: called.append(1))
    pv = engine.preview_requests(s_(flex_before=1, flex_after=1, allow_open_jaw=True), st, D0, R0)
    assert not called and pv["planned"] >= 6 and pv["cached"] == 0 and pv["new_requests"] <= pv["run_limit"]
    big = engine.preview_requests(s_(flex_before=3, flex_after=3, allow_open_jaw=True, max_searches_per_run=100, warn_requests_threshold=10), st, D0, R0)
    assert big["warn"] is True                                                                            # large searches trigger a warning


class Broken(FlightProvider):
    name = "broken"
    n = 0

    def __init__(self, s, st): pass
    def is_configured(self): return True
    def remaining_quota(self): return 50

    def search(self, req):
        Broken.n += 1
        if Broken.n == 1:
            raise ProviderError("provider down")
        if Broken.n == 3:
            raise QuotaExceeded("daily cap reached")
        return [offer(f"b{Broken.n}", 90, [sl(req.origin, req.destination)], direction=req.direction)]


def test_provider_failures_degrade_gracefully_and_manual_data_survives(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "get_providers", lambda s, st: [Broken(s, st)])
    monkeypatch.setattr("engine.get_fx", lambda st, m: FX)
    st = Storage(str(tmp_path / "g.sqlite"))
    st.add_manual_offers([offer("mine", 77, [sl("LYS", "CMN")], kind="manual")])
    Broken.n = 0
    res = engine.run_search(s_(trip_type="one-way", use_manual_offers=True, max_searches_per_run=6, max_alt_airports=2), st, D0, None)
    assert any("provider down" in w for w in res.warnings) and any("daily cap" in w for w in res.warnings)   # clear warnings, no crash
    assert "mine" in [o.offer_id for o in res.offers]                                                      # manual offer preserved
    assert any(l["status"] == "failed" for l in res.request_log) and any("limit reached" in l["status"] for l in res.request_log)
    assert res.offers and all(o.kind in ("manual", "live") for o in res.offers)                            # nothing fabricated


# ---------------------------------------------------------------- saved itineraries
def scored_one(price=100, minutes=200, stops=0, layovers=None, hour=10, **kw):
    s = settings(value_of_time=10.0, airport_buffer_min=0, arrival_buffer_min=0)
    it = Itinerary([offer(f"o{price}{minutes}", price, [sl(minutes=minutes, stops=stops, layovers=layovers, hour=hour)], **kw)])
    sc, _ = score(it, StubResolver(), s, FX)
    return s, sc


class Res:
    points = {"dep": type("P", (), {"label": "A"})(), "home": type("P", (), {"label": "B"})()}


def test_saved_itinerary_roundtrip_matches_original_score_and_keeps_sources():
    s, sc = scored_one()
    p = snapshot(sc, Res, s, "my trip")
    again = rescore(p, s, FX)
    assert again.actual_total == sc.actual_total and again.effective == pytest.approx(sc.effective) and again.hours == sc.hours
    assert p["offers"][0]["provider"] == "test" and p["offers"][0]["retrieved_at"] and p["legs"] and p["saved_at"]
    import json
    json.dumps(p)                                                                                         # JSON-safe (stored in SQLite)


def test_segment_status_updates_cash_without_double_counting(tmp_path):
    s, sc = scored_one(price=120)
    p = snapshot(sc, Res, s, "t")
    key = f"flight:{sc.itinerary.offers[0].offer_id}"
    p["segments"] = {key: {"status": "purchased", "amount_paid": 110.0, "refundable": "no", "intend": True}}
    paid = rescore(p, s, FX)
    assert paid.actual_total == 0 and paid.already_paid == 110.0 and paid.hours == sc.hours               # time still counts
    p["segments"][key]["refundable"] = "yes"
    ref = rescore(p, s, FX)
    assert ref.actual_total == 110.0 and ref.already_paid == 0
    p["segments"][key] = {"status": "cancelled"}
    c = rescore(p, s, FX)
    assert not c.complete and c.actual_total == 0
    st = Storage(str(tmp_path / "s.sqlite"))
    sid = st.save_itinerary("x", p)
    assert st.get_itinerary(sid)["segments"][key]["status"] == "cancelled" and st.list_itineraries()[0][1] == "x"   # persists


def test_saved_prices_show_age_and_refresh_preserves_manual_data():
    s, sc = scored_one(price=100)
    p = snapshot(sc, Res, s, "t")
    old = datetime(2020, 1, 1)
    p["offers"][0]["retrieved_at"] = old.isoformat()
    ages = price_age(p)
    assert ages[0][1] > 120 and ages[0][2] is True                                                        # flagged as outdated
    p["segments"] = {"ground:0:a": {"status": "purchased", "amount_paid": 5.0, "refundable": "no", "intend": True}}
    p["notes"] = "my note"

    class Prov:
        def is_configured(self): return True
        def search(self, rq):
            o = sc.itinerary.offers[0]
            import dataclasses
            return [dataclasses.replace(o, price=90.0)]

    p["offers"][0]["kind"] = "live"
    p2, msgs = refresh_flights(p, s, None, Prov())
    assert p2["offers"][0]["price"] == 90.0 and p2["segments"] == p["segments"] and p2["notes"] == "my note"  # price updated, your data kept
    assert "changed from" in msgs[0]

    class Missing(Prov):
        def search(self, rq): return []
    p3, m3 = refresh_flights(p2, s, None, Missing())
    assert p3["offers"][0]["price"] == 90.0 and "not found again" in m3[0]                                 # unverifiable: old price kept, not invented

    class Down(Prov):
        def search(self, rq): raise ProviderError("down")
    assert "Old price kept" in refresh_flights(p3, s, None, Down())[1][0]


def test_comparison_table_has_required_criteria_and_marks_differences():
    s, a = scored_one(price=100, minutes=500, stops=1, layovers=[200])
    _, b = scored_one(price=160, minutes=200)
    df, differs = comparison_table([("A", a, {}), ("B", b, {})])
    for row in ("You pay (additional cash)", "Already paid", "Door-to-door time", "Time in the air", "Ground transport", "Waiting (layovers, airport time)", "Baggage",
                "Connections", "Unknown expenses", "Booking links", "Effective cost (comparison tool, not a price)"):
        assert row in df.index
    assert df.loc["You pay (additional cash)", "A"].startswith("✅") and df.loc["Door-to-door time", "B"].startswith("✅")  # each wins somewhere: nothing hidden
    assert "Connections" in differs


# ---------------------------------------------------------------- plain-English explanations
def ranking_of(*specs, **skw):
    s = settings(value_of_time=10.0, airport_buffer_min=0, arrival_buffer_min=0, **skw)
    offers = [offer(n, p, [sl(minutes=m, stops=st_, layovers=lay, hour=h)], **kw) for n, p, m, st_, lay, h, kw in specs]
    return s, run_ranking(offers, StubResolver(), s, FX)


def test_recommendation_uses_real_differences():
    s, rk = ranking_of(("cheap", 100, 700, 2, [200, 200], 7, {}), ("mid", 135, 300, 0, [], 11, {}), ("fast", 200, 200, 0, [], 15, {}))
    rec = recommend(rk, 10.0)
    best, cheap, fast = rk.best[0], rk.cheapest[0], rk.fastest[0]
    assert best.itinerary.offers[0].offer_id == "mid" and cheap.itinerary.offers[0].offer_id == "cheap" and fast.itinerary.offers[0].offer_id == "fast"
    assert "€35 more" in rec["best"] and "earlier" in rec["best"] and "2 fewer connection" in rec["best"]
    assert "worth about" in rec["best"]                                                              # justified by the user's own time value
    assert "least expensive" in rec["cheapest"] and "longer" in rec["cheapest"]
    assert "€65 more" in rec["fastest"] and "paying for time" in rec["fastest"]
    # numbers quoted must be the real ones
    hours_saved = cheap.hours - best.hours
    assert dur(hours_saved) in rec["best"]


def test_no_persuasion_when_time_value_is_zero_and_no_claim_when_best_is_cheapest():
    s = settings(value_of_time=0.0, airport_buffer_min=0, arrival_buffer_min=0)
    offers = [offer("a", 100, [sl(minutes=600)]), offer("b", 150, [sl(minutes=200, hour=12)])]
    rk = run_ranking(offers, StubResolver(), s, FX)
    rec = recommend(rk, 0.0)
    assert "worth about" not in rec["best"]                                                          # no invented justification
    s2, rk2 = ranking_of(("only", 100, 200, 0, [], 10, {}))
    rec2 = recommend(rk2, 10.0)
    assert "no trade-off" in rec2["best"]                                                            # one journey wins everything: says so


def test_close_call_is_reported_as_no_clear_winner():
    s, rk = ranking_of(("a", 100, 200, 0, [], 10, {}), ("b", 103, 200, 0, [], 12, {}))
    assert "no clear winner" in recommend(rk, 10.0)["verdict"]
    s, rk = ranking_of(("a", 100, 200, 0, [], 10, {}), ("b", 300, 200, 0, [], 12, {}))
    assert "verdict" not in recommend(rk, 10.0)


def test_risks_and_estimates_are_mentioned_not_hidden():
    s, rk = ranking_of(("st", 80, 400, 1, [120], 3, {"requires_self_transfer": True}), ("ok", 140, 200, 0, [], 11, {}), allow_self_transfer=True)
    st_ = [x for x in rk.scored if x.itinerary.offers[0].offer_id == "st"][0]
    r = " ".join(risks(st_))
    assert "separate-ticket" in r and "very early departure" in r
    ph = " ".join(compare(st_, [x for x in rk.scored if x.itinerary.offers[0].offer_id == "ok"][0], "the recommended journey"))
    assert "separate-ticket" in ph
    s2 = settings(value_of_time=10.0, need_checked_bag=True, airport_buffer_min=0, arrival_buffer_min=0)
    rk2 = run_ranking([offer("u", 100)], StubResolver(), s2, FX)
    assert "unknown" in " ".join(risks(rk2.best[0]))                                                  # the unknown cost is stated
    assert "estimated or unknown" in recommend(run_ranking([offer("u", 100), offer("v", 130, [sl(hour=12)])], StubResolver(), s2, FX), 10.0)["best"]


def test_simple_breakdown_separates_cash_from_value_of_time():
    s, sc = scored_one(price=120, minutes=300)
    rows = {r[0]: r for r in simple_breakdown(sc, 10.0)}
    assert rows["You pay (extra cash)"][1] == "€120" and rows["Effective cost"][1] == eur(sc.effective)
    assert "Not money you pay" in rows["Value of travel time"][2] and "Not money you pay" in rows["Inconvenience"][2]
    assert "comparison tool" in rows["Effective cost"][2]
    assert "Already paid" not in rows
    p = snapshot(sc, Res, s, "t")
    p["segments"] = {f"flight:{sc.itinerary.offers[0].offer_id}": {"status": "purchased", "amount_paid": 120.0, "refundable": "no", "intend": True}}
    paid = rescore(p, s, FX)
    rows2 = {r[0]: r for r in simple_breakdown(paid, 10.0)}
    assert rows2["Already paid"][1] == "€120" and rows2["You pay (extra cash)"][1] == "€0"


def test_why_this_rank_compares_with_number_one():
    s, rk = ranking_of(("a", 100, 400, 0, [], 10, {}), ("b", 130, 400, 0, [], 12, {}))
    top = rk.cheapest
    assert "lowest extra cash" in why_this_rank(top[0], "cheapest", 1, top[0]).lower()
    t = why_this_rank(top[1], "cheapest", 2, top[0])
    assert "€30 more" in t and "about the same time" in t
