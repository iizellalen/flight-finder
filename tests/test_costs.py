import pytest

from airports.discovery import discover_airports
from config.settings import UserSettings
from flight_engine.normalizer import dedupe_offers
from models import ESTIMATE, MISSING, REFERENCE, Cost, GeoPoint, Itinerary
from ranking.cost_calculator import compute_lines, totals
from ranking.ranking import run_ranking
from tests.fixtures import FX, StubResolver, offer, paid_leg, settings, sl
from transport.costs import AccessResolver

LYON = GeoPoint(45.764, 4.835, "Lyon")
CASA = GeoPoint(33.573, -7.589, "Casablanca")


def real_resolver(**kw):
    s = UserSettings(ref_dep_airport="LYS", ref_home_airport="CMN", **kw)
    return s, AccessResolver(s, {"dep": LYON, "home": CASA}, storage=None, fx=FX)


def test_1_reference_departure_airport_is_free_only_when_you_ask_for_it():
    _, r = real_resolver(reference_airports_free=True)  # optional old rule
    leg = r.leg("dep", "LYS")
    assert leg.reference and leg.is_preferred and leg.cost.amount == 0 and leg.cost.status == REFERENCE and leg.minutes == 0


def test_2_reference_home_airport_is_free_only_when_you_ask_for_it():
    _, r = real_resolver(reference_airports_free=True)
    leg = r.leg("home", "CMN")
    assert leg.reference and leg.cost.amount == 0 and leg.minutes == 0


def test_2b_by_default_reference_airports_still_count_ground_transport():
    _, r = real_resolver()  # default: NOT free
    leg = r.leg("dep", "LYS")
    assert not leg.reference and leg.is_preferred and leg.minutes > 0 and leg.cost.known and leg.cost.amount > 0


def test_3_alternative_airport_adds_real_access_cost():
    _, r = real_resolver()
    leg = r.leg("dep", "GVA")  # Geneva: not the reference airport
    assert not leg.reference and leg.cost.known and leg.cost.amount > 0 and leg.minutes > 0
    assert leg.cost.status == ESTIMATE  # no routing API: honestly labelled estimate


def test_4_round_trip_access_costs_follow_actual_airports():
    s = settings(trip_type="round-trip")
    # outbound LYS->RAK (home-side access RAK 25) ; return CMN->GVA (dep-side access GVA 30)
    res = StubResolver({("home", "RAK"): paid_leg("home", "RAK", 25), ("dep", "GVA"): paid_leg("dep", "GVA", 30)})
    it = Itinerary([offer("rt", 200, [sl("LYS", "RAK"), sl("CMN", "GVA", day=10)])])
    legs = [(res.leg("dep", "LYS"), res.leg("home", "RAK")), (res.leg("home", "CMN"), res.leg("dep", "GVA"))]
    lines = compute_lines(it, legs, s, FX)
    access = sum(l.cost.amount for l in lines if l.section == "access")
    assert access == 55  # 25 + 30: each leg priced on its own airport, nothing doubled


def test_5_missing_transport_fare_is_not_zero():
    s = settings()
    res = StubResolver({("dep", "GVA"): paid_leg("dep", "GVA", None)})  # fare unknown
    r = run_ranking([offer("a", 100, [sl("GVA", "CMN")])], res, s, FX)
    sc = r.best[0]
    assert not sc.complete and "incomplete" in sc.flags
    assert sc.actual_total == 100  # the unknown is NOT silently added as 0 ... and the result says so:
    assert any("Ground to GVA" in m for m in sc.missing)


def test_5b_incomplete_never_outranks_complete():
    s = settings()
    res = StubResolver({("dep", "GVA"): paid_leg("dep", "GVA", None)})
    r = run_ranking([offer("cheap-incomplete", 50, [sl("GVA", "CMN")]), offer("full", 120, [sl("LYS", "CMN", hour=11)])], res, s, FX)
    assert r.cheapest[0].complete and r.cheapest[0].actual_total == 120
    assert not r.cheapest[1].complete


def test_6_baggage_costs():
    s = settings(need_checked_bag=True, checked_bag_fee_estimate=30)
    base = StubResolver()
    it0 = Itinerary([offer("a", 100, checked_bags_included=0)])
    it1 = Itinerary([offer("b", 100, checked_bags_included=1)])
    itu = Itinerary([offer("c", 100)])  # unknown allowance
    itf = Itinerary([offer("d", 100, checked_bags_included=0, checked_bag_fee=22.0)])
    legs = [(base.leg("dep", "LYS"), base.leg("home", "CMN"))]
    assert totals(compute_lines(it0, legs, s, FX))[0] == 130  # estimate fee added
    assert totals(compute_lines(it1, legs, s, FX))[0] == 100  # included
    tot, complete, missing = totals(compute_lines(itu, legs, s, FX))
    assert not complete and tot == 100 and "allowance unknown" in missing[0]
    assert totals(compute_lines(itf, legs, s, FX))[0] == 122  # offer-provided fee wins over estimate


def test_7_value_of_time_changes_ranking():
    slow_cheap = offer("slow", 100, [sl(minutes=600)])
    fast_pricey = offer("fast", 160, [sl(minutes=240, hour=11)])
    res = StubResolver()
    r0 = run_ranking([slow_cheap, fast_pricey], res, settings(value_of_time=0.0), FX)
    r20 = run_ranking([slow_cheap, fast_pricey], res, settings(value_of_time=20.0), FX)
    assert r0.best[0].itinerary.offers[0].offer_id == "slow"   # 100 vs 160
    assert r20.best[0].itinerary.offers[0].offer_id == "fast"  # 100+200=300 vs 160+80=240
    assert r20.best[0].time_cost == pytest.approx(4 * 20)


def test_8_layover_penalties():
    s = settings(pen_per_stop=15, long_wait_hours=4, pen_long_wait_per_hour=4, comfort="balanced", allow_overnight_layover=True, pen_overnight=40)
    from ranking.fatigue_model import compute_penalties
    it = Itinerary([offer("x", 100, [sl(minutes=500, stops=1, layovers=[300], overnight=True)])])
    legs = [(StubResolver().leg("dep", "LYS"), StubResolver().leg("home", "CMN"))]
    pens = {p.label.split(" ")[0]: p.amount for p in compute_penalties(it, legs, s)}
    assert pens["1"] == 15  # one connection
    assert pens["Overnight"] == 40
    assert pens["Long"] == pytest.approx(4)  # 5h layover - 4h threshold = 1h x 4


def test_9_self_transfer_penalties_and_filter():
    from ranking.fatigue_model import compute_penalties
    o = offer("st", 80, [sl(minutes=400, stops=1, layovers=[120])], requires_self_transfer=True)
    legs = [(StubResolver().leg("dep", "LYS"), StubResolver().leg("home", "CMN"))]
    s = settings(allow_self_transfer=True, pen_self_transfer=40, pen_separate_tickets_risk=30)
    pens = compute_penalties(Itinerary([o]), legs, s)
    amount = lambda prefix: [p.amount for p in pens if p.label.startswith(prefix)]
    assert amount("Self-transfer") == [40] and amount("Separate tickets risk") == [30]
    r = run_ranking([o], StubResolver(), settings(allow_self_transfer=False), FX)
    assert not r.best and "self-transfer" in r.excluded[0][1]


def test_10_three_rankings_differ():
    cheap_slow = offer("cheap", 60, [sl(minutes=900, stops=2, layovers=[200, 200], hour=7)])
    fast_pricey = offer("fast", 300, [sl(minutes=150, hour=9)])
    balanced = offer("mid", 130, [sl(minutes=240, hour=12)])
    s = settings(value_of_time=10.0, max_layover_hours=6)
    r = run_ranking([cheap_slow, fast_pricey, balanced], StubResolver(), s, FX)
    top = lambda lst: lst[0].itinerary.offers[0].offer_id
    assert (top(r.cheapest), top(r.best), top(r.fastest)) == ("cheap", "mid", "fast")


def test_11_unknown_data_labelled():
    s = settings(need_cabin_bag=True)
    r = run_ranking([offer("u", 90)], StubResolver(), s, FX)
    sc = r.cheapest[0]
    assert not sc.complete
    assert any(l.cost.status == MISSING for l in sc.lines)


def test_12_duplicates_keep_cheapest_across_sources_and_currencies():
    a = offer("a", 100, provider="p1")
    b = offer("b", 90, provider="p2")
    c = offer("c", 99, cur="USD", provider="p3")  # 99 USD = 90.0 EUR  -> ties with b -> deterministic
    d = offer("d", 95, [sl(hour=15)])
    out = dedupe_offers([a, b, c, d], FX)
    assert len(out) == 2
    same = [o for o in out if o.signature() == a.signature()][0]
    assert same.offer_id in ("b", "c")
    assert FX.to_eur(99, "USD") == pytest.approx(90.0)


def test_discovery_includes_reference_even_if_outside_radius_and_respects_radius():
    import pandas as pd
    df = pd.DataFrame([("AAA", "A", "x", "FR", 45.7, 5.0, "large_airport"), ("BBB", "B", "y", "FR", 46.2, 6.1, "medium_airport"),
                       ("CCC", "C", "z", "FR", 43.0, 1.0, "large_airport"), ("DDD", "D", "w", "FR", 45.8, 5.1, "small_airport")],
                      columns=["iata", "name", "city", "country", "lat", "lon", "type"])
    c = discover_airports(GeoPoint(45.76, 4.83), 150, 5, "CCC", df=df)
    assert [x.iata for x in c][0] == "CCC" and c[0].is_reference
    assert {x.iata for x in c} == {"CCC", "AAA", "BBB"}  # DDD small excluded, CCC far but reference
