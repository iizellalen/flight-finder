"""Phase 3.2-3.3: optional provider airport check, and WHY each airport was kept or dropped. Fake HTTP / fake provider only."""
from datetime import date

import pytest

import engine
from config.settings import UserSettings
from data.storage import Storage
from flight_engine import ignav
from flight_engine.ignav import IgnavProvider, airport_codes
from models import GeoPoint
from tests.fixtures import FX
from tests.test_engine import SOON, FakeProvider
from transport.costs import AccessResolver

LYON, CASA = GeoPoint(45.764, 4.835, "Lyon"), GeoPoint(33.573, -7.589, "Casa")


class Resp:
    def __init__(self, payload, status=200):
        self.payload, self.status_code = payload, status

    def json(self):
        return self.payload


def test_airport_answer_parser_never_guesses():
    assert airport_codes([{"iata": "aaa"}, {"code": "BBB"}]) == {"AAA", "BBB"}
    assert airport_codes({"airports": [{"iata_code": "CCC"}]}) == {"CCC"}
    assert airport_codes({"airports": []}) == set()                    # a clear empty answer
    assert airport_codes({"something": "else"}) is None                # format not understood
    assert airport_codes([{"name": "No code field"}]) is None          # results without a known field: no conclusion


def test_airport_check_is_counted_capped_and_cached(tmp_path, monkeypatch):
    monkeypatch.setenv("IGNAV_API_KEY", "FAKE")
    calls = []
    monkeypatch.setattr(ignav.requests, "get", lambda *a, **k: calls.append(k["params"]) or Resp([{"iata": "AAA"}]))
    st = Storage(str(tmp_path / "a.sqlite"))
    s = UserSettings(ignav_daily_cap=1)
    p = IgnavProvider(s, st)
    assert p.airport_supported("ZZZ", cached_only=True) == (None, "not checked yet") and calls == []
    assert p.airport_supported("AAA")[0] is True and st.usage_get("ignav") == 1
    assert p.airport_supported("AAA")[0] is True and len(calls) == 1           # cached: no second request
    ok, why = p.airport_supported("BBB")                                        # daily cap of 1 reached
    assert ok is None and "limit" in why and len(calls) == 1
    s.ignav_daily_cap = 5
    monkeypatch.setattr(ignav.requests, "get", lambda *a, **k: Resp({"weird": 1}))
    assert p.airport_supported("CCC")[0] is None                                # not understood -> unknown, airport kept
    assert st.cache_get("ignav-airport|CCC") is None                            # unknown answers are not cached


def test_shortlist_explains_every_decision():
    s = UserSettings(ref_dep_airport="LYS", max_ground_minutes=90, max_alt_airports=1, max_regional_alternatives=1, max_distant_alternatives=0)
    res = AccessResolver(s, {"dep": LYON, "home": CASA}, None, FX)
    plain = engine.shortlist("dep", LYON, s, res)
    first_alt = next(c.iata for c in plain if not c.is_reference and c.category == "nearby")
    log = []
    kept = engine.shortlist("dep", LYON, s, res, log, supports=lambda i: (False, "test") if i == first_alt else (True, ""))
    assert first_alt not in {c.iata for c in kept}                             # dropped by the provider check, quota filled by the next one
    reasons = {e["iata"]: e for e in log}
    assert reasons["LYS"]["kept"] and "reference" in reasons["LYS"]["reason"]
    assert not reasons[first_alt]["kept"] and "Not served by the flight provider" in reasons[first_alt]["reason"]
    texts = " | ".join(e["reason"] for e in log if not e["kept"])
    assert "Ground time over your limit" in texts or "Too far" in texts
    assert all(e["kept"] == (e["iata"] in {c.iata for c in kept}) for e in log)
    unknown = engine.shortlist("dep", LYON, s, res, [], supports=lambda i: (None, "not checked"))
    assert {c.iata for c in unknown} == {c.iata for c in plain}                 # unknown never drops an airport


def test_run_search_report_excluded_limit_and_empty_routes(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "get_providers", lambda s, st: [FakeProvider(s, st)])
    monkeypatch.setattr("engine.get_fx", lambda st, m: FX)
    monkeypatch.setattr(ignav.requests, "get", lambda *a, **k: pytest.fail("airport check is OFF by default"))
    st = Storage(str(tmp_path / "r.sqlite"))
    from datetime import timedelta
    from models import utcnow
    for back in (1, 2):                                                        # this route returned nothing on two recent days
        day = (utcnow() - timedelta(days=back)).strftime("%Y-%m-%d")
        st._run("INSERT OR REPLACE INTO route_seen(provider,origin,dest,day,n) VALUES('ignav','LYS','CMN',?,0)", (day,))
    FakeProvider.calls.clear()
    s = UserSettings(dep_location="45.764,4.835", home_location="33.573,-7.589", ref_dep_airport="LYS", ref_home_airport="CMN",
                     max_alt_airports=2, max_searches_per_run=1, use_live_api=True, use_manual_offers=False, trip_type="one-way",
                     excluded_dep_airports=["GVA"])
    res = engine.run_search(s, st, SOON, None)
    rows = engine.airport_report(res)
    by = {(r["side"], r["airport"]): r for r in rows}
    assert by[("start", "GVA")]["kept"] == "❌ dropped" and "Excluded by you" in by[("start", "GVA")]["why"]
    assert all("GVA" not in c[:2] for c in FakeProvider.calls)
    assert any("request limit reached" in r["why"] for r in rows if r["kept"] == "✅ kept")
    assert "known to return nothing" in by[("start", "LYS")]["why"] and "LYS→CMN" in by[("start", "LYS")]["why"]
