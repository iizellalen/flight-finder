"""Orchestration tests with a FAKE provider (no network). Geocoding uses 'lat,lon' text so nothing is fetched."""
import os
from datetime import date, timedelta

import engine
from config.settings import UserSettings
from data.storage import Storage
from flight_engine.base_provider import FlightProvider
from ranking.ranking import run_ranking
from tests.fixtures import offer, sl

SOON = date.today() + timedelta(days=30)  # always in the future: the app never searches past dates


class FakeProvider(FlightProvider):
    name = "fake"
    calls = []

    def __init__(self, s, st):
        self.s = s

    def is_configured(self):
        return True

    def remaining_quota(self):
        return 5

    def search(self, req):
        FakeProvider.calls.append((req.origin, req.destination, req.date, req.direction))
        return [offer(f"{req.origin}{req.destination}{req.date}{req.direction}", 80 + len(FakeProvider.calls),
                      [sl(req.origin, req.destination)], direction=req.direction)]


def settings(**kw):
    base = dict(dep_location="45.764,4.835", home_location="33.573,-7.589", ref_dep_airport="LYS", ref_home_airport="CMN",
                max_alt_airports=2, max_searches_per_run=4, use_live_api=True, use_manual_offers=False)
    base.update(kw)
    return UserSettings(**base)


def test_live_path_respects_caps_uses_cache_and_ranks(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "get_providers", lambda s, st: [FakeProvider(s, st)])
    monkeypatch.setattr("engine.get_fx", lambda st, m: __import__("tests.fixtures", fromlist=["FX"]).FX)
    st = Storage(str(tmp_path / "e.sqlite"))
    FakeProvider.calls.clear()
    s = settings(trip_type="one-way")
    res = engine.run_search(s, st, SOON, None)
    assert len(FakeProvider.calls) == 4 and res.api_calls == 4  # capped at max_searches_per_run
    assert FakeProvider.calls[0][:2] == ("LYS", "CMN")  # reference pair is searched first
    assert any("NOT run" in n for n in res.notes) and any(l["status"].startswith("not searched") for l in res.request_log)  # the cap is reported, not hidden
    n = len(FakeProvider.calls)
    res2 = engine.run_search(s, st, SOON, None)
    assert len(FakeProvider.calls) == n and res2.cache_hits == 4 and all(o.from_cache for o in res2.offers)
    rk = run_ranking(res.offers, res.resolver, s, res.fx)
    assert rk.cheapest and rk.cheapest[0].complete is not None


def test_round_trip_open_jaw_plans_both_directions(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "get_providers", lambda s, st: [FakeProvider(s, st)])
    st = Storage(str(tmp_path / "e.sqlite"))
    FakeProvider.calls.clear()
    s = settings(trip_type="round-trip", allow_open_jaw=True, max_searches_per_run=3)
    engine.run_search(s, st, SOON, SOON + timedelta(days=15))
    assert {c[3] for c in FakeProvider.calls} == {"out", "in"}
