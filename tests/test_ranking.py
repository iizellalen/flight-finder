import json
from datetime import datetime, timedelta

import pytest

from data.storage import Storage
from flight_engine.base_provider import QuotaExceeded, SearchRequest
from flight_engine.ignav import IgnavProvider
from flight_engine.normalizer import csv_template, ignav_to_offers, parse_csv
from models import offer_from_json, offer_to_json
from ranking.ranking import build_itineraries, run_ranking
from tests.fixtures import FX, StubResolver, offer, settings, sl

IGNAV_SAMPLE = {  # shape copied from Ignav's documentation (fictional values)
    "origin": "LYS", "destination": "CMN", "departure_date": "2026-12-05", "observed_at": "2026-11-01T12:00:00Z",
    "itineraries": [
        {"price": {"amount": 120, "currency": "EUR", "status": "verified"}, "cabin_class": "economy", "requires_self_transfer": False,
         "ignav_id": "abc", "bags": {"carry_on": 1, "checked": 0},
         "outbound": {"carrier": "Testair", "duration_minutes": 475, "segments": [
             {"marketing_carrier_code": "TA", "flight_number": "1", "operating_carrier_name": "Testair", "departure_airport": "LYS",
              "departure_time_local": "2026-12-05T21:00:00", "departure_timezone": "Europe/Paris", "departure_time_utc": "2026-12-05T20:00:00Z",
              "arrival_airport": "MAD", "arrival_time_local": "2026-12-05T22:50:00", "arrival_timezone": "Europe/Madrid",
              "arrival_time_utc": "2026-12-05T21:50:00Z", "duration_minutes": 110, "aircraft": "A320"},
             {"marketing_carrier_code": "TA", "flight_number": "2", "operating_carrier_name": "Testair", "departure_airport": "MAD",
              "departure_time_local": "2026-12-06T06:30:00", "departure_timezone": "Europe/Madrid", "departure_time_utc": "2026-12-06T05:30:00Z",
              "arrival_airport": "CMN", "arrival_time_local": "2026-12-06T07:55:00", "arrival_timezone": "Africa/Casablanca",
              "arrival_time_utc": "2026-12-06T06:55:00Z", "duration_minutes": 145, "aircraft": "A320"}]}},
        {"price": {"amount": 0, "currency": "EUR", "status": "unverified"}, "outbound": {"segments": []}, "cabin_class": "economy", "requires_self_transfer": False, "ignav_id": "x"},
    ]}


def test_ignav_normalisation():
    req = SearchRequest("LYS", "CMN", "2026-12-05", passengers=2)
    offers = ignav_to_offers(IGNAV_SAMPLE, req)
    assert len(offers) == 1  # zero-price placeholder is never turned into a fare
    o = offers[0]
    sl_ = o.slices[0]
    assert o.price == 240 and o.passengers == 2 and o.price_status == "verified"
    assert sl_.n_stops == 1 and sl_.layovers == [460] and sl_.overnight  # 22:50 -> 06:30 next day, same airport clock
    assert o.checked_bags_included == 0 and o.cabin_bags_included == 1
    assert o.retrieved_at == datetime(2026, 11, 1, 12, 0) and o.provider_ref == "abc"


def test_offer_json_roundtrip():
    o = ignav_to_offers(IGNAV_SAMPLE, SearchRequest("LYS", "CMN", "2026-12-05"))[0]
    o2 = offer_from_json(offer_to_json(o))
    assert o2.signature() == o.signature() and o2.slices[0].layovers == o.slices[0].layovers


def test_csv_template_is_ignored_and_valid_row_is_imported_through_same_ranking():
    assert parse_csv(csv_template()) == ([], [])
    header = csv_template().splitlines()[0]
    cols = header.split(",")
    row = {c: "" for c in cols}
    row.update({"offer_label": "mine", "price_total_all_passengers": "77", "out_origin": "lys", "out_destination": "cmn",
                "out_depart_local": "2026-12-05 09:00", "out_arrive_local": "2026-12-05 12:00", "out_duration_min": "180", "out_stops": "0"})
    text = header + "\n" + ",".join(row[c] for c in cols) + "\n" + header.replace("offer_label", "x") + "\n"
    offers, errs = parse_csv(header + "\n" + ",".join(row[c] for c in cols) + "\n")
    assert len(offers) == 1 and offers[0].kind == "manual" and offers[0].slices[0].origin == "LYS"
    r = run_ranking(offers + [offer("api", 100, [sl(hour=15)])], StubResolver(), settings(), FX)
    assert r.cheapest[0].itinerary.offers[0].kind == "manual"
    bad = ",".join(row[c] if c != "price_total_all_passengers" else "" for c in cols)
    assert parse_csv(header + "\n" + bad + "\n")[1]  # error reported, not guessed


def test_expired_offers_are_excluded():
    old = offer("old", 50, expires_at=datetime(2020, 1, 1))
    r = run_ranking([old], StubResolver(), settings(), FX)
    assert not r.best and r.excluded[0][1] == "offer expired"


def test_open_jaw_combination_and_toggle():
    out_o = offer("o", 50, [sl("LYS", "CMN", day=0)], direction="out")
    in_o = offer("i", 60, [sl("RAK", "GVA", day=10)], direction="in")  # different airports
    assert len(build_itineraries([out_o, in_o], settings(trip_type="round-trip", allow_open_jaw=True), FX)) == 1
    assert len(build_itineraries([out_o, in_o], settings(trip_type="round-trip", allow_open_jaw=False), FX)) == 0


def test_budget_filter_uses_actual_cash():
    r = run_ranking([offer("a", 500)], StubResolver(), settings(max_budget=300), FX)
    assert not r.best and "budget" in r.excluded[0][1]


def test_ignav_monthly_cap_blocks_calls(tmp_path, monkeypatch):
    monkeypatch.setenv("IGNAV_API_KEY", "dummy-not-a-real-key")
    st = Storage(str(tmp_path / "t.sqlite"))
    s = settings(ignav_monthly_cap=1)
    p = IgnavProvider(s, st)
    calls = []

    class R:
        status_code = 200
        def json(self): return IGNAV_SAMPLE

    monkeypatch.setattr("flight_engine.ignav.requests.post", lambda *a, **k: calls.append(1) or R())
    assert len(p.search(SearchRequest("LYS", "CMN", "2026-12-05"))) == 1
    with pytest.raises(QuotaExceeded):
        p.search(SearchRequest("LYS", "CMN", "2026-12-06"))
    assert len(calls) == 1 and st.usage_get("ignav") == 1


def test_storage_cache_expiry_and_settings_roundtrip(tmp_path):
    st = Storage(str(tmp_path / "t.sqlite"))
    st.cache_set("k", "x", "v", 3600)
    assert st.cache_get("k")[0] == "v"
    st.cache_set("old", "x", "v", -1)
    assert st.cache_get("old") is None
    s = settings(ref_dep_airport="GVA", value_of_time=17.5)
    st.save_settings(s)
    assert st.load_settings().ref_dep_airport == "GVA" and st.load_settings().value_of_time == 17.5
