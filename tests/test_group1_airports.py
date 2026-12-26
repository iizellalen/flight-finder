"""Group 1: airport exclusions, categorised discovery, data cleaning. Fictional airports use made-up country codes (nothing is hardcoded)."""
from datetime import timedelta

import pandas as pd

import engine
from airports.airport_data import clean_airports, get_airport, load_airports, search_airports
from airports.discovery import discover_for_role
from airports.selection import drop_excluded_offers, first_excluded_airport, parse_codes
from config.settings import UserSettings
from data.storage import Storage
from models import GeoPoint, Itinerary
from ranking.ranking import run_ranking
from tests.fixtures import FX, StubResolver, offer, settings, sl
from tests.test_engine import SOON, FakeProvider
from transport.costs import AccessResolver


def fake_df():
    rows = [("REF", "Home Field", "A", "ZZ", 10.00, 10.00, "medium_airport"),
            ("NRA", "Near One", "B", "ZZ", 10.30, 10.00, "medium_airport"),     # ~33 km
            ("NRB", "Near Two", "C", "ZZ", 10.00, 10.60, "large_airport"),      # ~66 km
            ("RGA", "Regional One", "D", "ZZ", 11.50, 10.00, "medium_airport"),  # ~166 km
            ("RGS", "Regional Small", "E", "ZZ", 11.40, 10.00, "small_airport"),  # small: never regional
            ("DSA", "Distant Hub", "F", "YY", 14.00, 10.00, "large_airport"),   # ~445 km
            ("DSB", "Distant Medium", "G", "YY", 14.10, 10.00, "medium_airport"),  # medium: never distant
            ("FAR", "Far Away", "H", "XX", 40.00, 80.00, "large_airport")]
    return pd.DataFrame(rows, columns=["iata", "name", "city", "country", "lat", "lon", "type"])


def s_(**kw):
    base = dict(ref_dep_airport="REF", nearby_km=100, search_radius_km=250, distant_radius_km=600, max_alt_airports=5,
                max_regional_alternatives=3, max_distant_alternatives=3)
    base.update(kw)
    return UserSettings(**base)


P = GeoPoint(10.0, 10.0, "somewhere")


def codes(cands, cat=None):
    return [c.iata for c in cands if cat is None or c.category == cat]


def test_parse_codes():
    assert parse_codes("lys, GVA;cmn  lys") == ["LYS", "GVA", "CMN"]
    assert parse_codes("") == [] and parse_codes(None) == [] and parse_codes("XY, 12A, TOOLONG") == []
    assert parse_codes(["ber", "ber", "ZRH"]) == ["BER", "ZRH"]


def test_discovery_categories_and_quotas_work_for_any_country():
    c = discover_for_role(P, s_(), "dep", df=fake_df())
    assert codes(c, "reference") == ["REF"]
    assert set(codes(c, "nearby")) == {"NRA", "NRB"}
    assert codes(c, "regional") == ["RGA"]          # small airport excluded from regional
    assert codes(c, "distant") == ["DSA"]           # only large hubs are 'distant'; FAR is out of range
    assert "FAR" not in codes(c)
    one = discover_for_role(P, s_(max_alt_airports=1, max_regional_alternatives=0, max_distant_alternatives=0), "dep", oversample=1, df=fake_df())
    assert len(codes(one, "nearby")) == 1 and not codes(one, "regional") and not codes(one, "distant")


def test_excluded_airports_never_discovered_and_exclusion_beats_reference():
    c = discover_for_role(P, s_(excluded_dep_airports=["NRA", "dsa", "REF"]), "dep", df=fake_df())
    assert not {"NRA", "DSA", "REF"} & set(codes(c))
    # exclusions are per side: the same code is still allowed on the other side of the trip
    other = discover_for_role(P, s_(excluded_dep_airports=["NRA"], ref_home_airport=""), "home", df=fake_df())
    assert "NRA" in codes(other)


def test_exclusions_apply_before_any_routing_or_flight_request(tmp_path, monkeypatch):
    routed, FakeProvider.calls = [], []
    orig = AccessResolver.options
    monkeypatch.setattr(AccessResolver, "options", lambda self, role, iata: routed.append((role, iata)) or orig(self, role, iata))
    monkeypatch.setattr(engine, "get_providers", lambda s, st: [FakeProvider(s, st)])
    st = Storage(str(tmp_path / "g1.sqlite"))
    s = UserSettings(dep_location="45.764,4.835", home_location="33.573,-7.589", ref_dep_airport="LYS", ref_home_airport="CMN",
                     excluded_dep_airports=["GVA", "GNB"], excluded_home_airports=["RBA"], max_searches_per_run=40,
                     trip_type="round-trip", allow_open_jaw=True, use_manual_offers=False, max_ground_minutes=400, max_alt_airports=5)
    res = engine.run_search(s, st, SOON, SOON + timedelta(days=15))
    assert FakeProvider.calls, "the fake provider should have been called"
    assert not any(r in (("dep", "GVA"), ("dep", "GNB"), ("home", "RBA")) for r in routed)  # no routing request for excluded airports
    for o_, d_, _, direction in FakeProvider.calls:  # no flight request for excluded airports, outbound or return
        dep_side, home_side = (o_, d_) if direction == "out" else (d_, o_)
        assert dep_side not in ("GVA", "GNB") and home_side != "RBA"
    assert all(c.iata not in ("GVA", "GNB") for c in res.candidates["dep"]) and all(c.iata != "RBA" for c in res.candidates["home"])


def test_manual_and_demo_offers_touching_excluded_airports_are_removed(tmp_path):
    st = Storage(str(tmp_path / "g1b.sqlite"))
    st.add_manual_offers([offer("bad", 50, [sl("GVA", "CMN")], kind="manual"), offer("good", 60, [sl("LYS", "CMN")], kind="manual")])
    s = UserSettings(dep_location="45.764,4.835", home_location="33.573,-7.589", excluded_dep_airports=["GVA"], use_live_api=False, use_manual_offers=True)
    res = engine.run_search(s, st, SOON, None)
    ids = [o.offer_id for o in res.offers]
    assert ids == ["good"] and any("removed" in n for n in res.notes)


def test_ranking_safety_net_blocks_excluded_airports_including_return_leg():
    s = settings(trip_type="round-trip", excluded_dep_airports=["GVA"])
    rt = offer("rt", 100, [sl("LYS", "CMN"), sl("CMN", "GVA", day=7)])  # RETURN lands at an excluded departure-side airport
    r = run_ranking([rt, offer("ok", 120, [sl("LYS", "CMN"), sl("CMN", "LYS", day=7)])], StubResolver(), s, FX)
    assert [x.itinerary.offers[0].offer_id for x in r.best] == ["ok"]
    assert "GVA" in r.excluded[0][1]
    assert first_excluded_airport([sl("LYS", "GVA")], settings(excluded_dep_airports=["GVA"])) is None  # GVA is on the arrival side here
    kept, removed = drop_excluded_offers([offer("a", 1, [sl("GVA", "CMN")])], settings(excluded_dep_airports=["GVA"]))
    assert kept == [] and removed == 1


def test_exclusions_persist_between_sessions(tmp_path):
    path = str(tmp_path / "g1c.sqlite")
    s = UserSettings(excluded_dep_airports=["GVA", "GNB"])
    Storage(path).save_settings(s)
    assert Storage(path).load_settings().excluded_dep_airports == ["GVA", "GNB"]  # a fresh Storage = 'reopened app'


def test_airport_data_cleaning_and_search():
    dirty = pd.DataFrame([("lys", "Lyon", "Lyon", "FR", "45.7", "5.09", "medium_airport"), ("LYS", "Lyon Big", "Lyon", "FR", "45.7", "5.09", "large_airport"),
                          ("12", "Bad", "x", "FR", "1", "1", "large_airport"), ("BBB", "NoCoords", "x", "FR", "abc", "1", "large_airport"),
                          ("CCC", "OutOfRange", "x", "FR", "95", "1", "large_airport")], columns=["iata", "name", "city", "country", "lat", "lon", "type"])
    clean = clean_airports(dirty)
    assert list(clean["iata"]) == ["LYS"] and clean.iloc[0]["type"] == "large_airport"  # duplicate resolved, junk rows dropped
    df = load_airports()
    assert not df["iata"].duplicated().any() and get_airport("WDH")["country"] == "NA"  # Namibia's "NA" must not become NaN
    assert any(r["iata"] == "CMN" for r in search_airports("casablanca")) and any(r["iata"] == "LYS" for r in search_airports("lys"))
    assert df["country"].nunique() > 150  # worldwide dataset


def test_unreachable_far_airports_are_dropped_by_ground_time_limit():
    pts = {"dep": GeoPoint(45.764, 4.835, "Lyon"), "home": GeoPoint(33.573, -7.589, "Casa")}
    s = UserSettings(ref_dep_airport="LYS", max_ground_minutes=60, max_alt_airports=5, max_regional_alternatives=3, max_distant_alternatives=2)
    res = AccessResolver(s, pts, None, FX)
    kept = engine.shortlist("dep", pts["dep"], s, res)
    assert "LYS" in codes(kept)  # your reference airport is never dropped
    assert all(res.leg("dep", c.iata).feasible for c in kept)
    assert all((res.leg("dep", c.iata).minutes or 0) <= 60 for c in kept if not c.is_reference)
