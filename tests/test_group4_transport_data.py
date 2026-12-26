"""Groups 2-4: locations, request budgets, transport.data.gouv.fr parsing, dataset caching, freshness. FICTIONAL data only."""
import json
import time
from datetime import date, datetime, timedelta

import pytest

from config.settings import UserSettings
from data import budget
from data.storage import Storage
from models import GeoPoint, utcnow
from transport import datagouv
from transport.gtfs import GtfsFeed, mode_of
from tests.gtfs_fixture import FakeHttp, FakeResp, make_zip

MON = date(2026, 12, 7)  # a Monday


@pytest.fixture
def feed(tmp_path):
    return GtfsFeed(make_zip(str(tmp_path / "f.zip")) and str(tmp_path / "f.zip"))


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("FF_GTFS_DIR", str(tmp_path / "gtfs"))
    monkeypatch.setattr(datagouv, "MIN_INTERVAL_S", 0)
    return Storage(str(tmp_path / "t.sqlite")), UserSettings(use_datagouv=True)


DATASET = {"id": "ds1", "title": "Fictional Network", "publisher": "Op Z", "resources": [{"id": "r1", "format": "gtfs", "url": "https://x/r1", "updated": "2026-12-01"},
                                                                                 {"id": "r2", "format": "gtfs-rt", "url": "https://x/rt"}]}


def test_gtfs_parsing_stops_validity_and_modes(feed):
    assert feed.is_valid() == (True, "")
    assert {s["id"] for s in feed.stops()} == {"S_A", "S_AIR", "S_FAR", "S_ENT"}
    assert feed.validity() == (date(2026, 1, 1), date(2026, 12, 31))
    assert mode_of(2) == "train" and mode_of(3) == "bus" and mode_of(101) == "train" and mode_of(0) == "transit"
    near = feed.near(10.0, 10.0, 2000)
    assert [s["id"] for s in near] == ["S_A"]  # entrances (type 2) ignored, airport stop is ~7 km away
    assert feed.by_name("alpha")[0]["id"] == "S_A"


def test_gtfs_services_and_direct_connections(feed):
    assert feed.service_ids_on(MON) == {"WEEK", "OTHER"}            # calendar_dates adds OTHER on that day
    assert feed.service_ids_on(date(2026, 12, 25)) == set()          # Dec 25: WEEK removed by exception
    assert feed.service_ids_on(date(2026, 12, 5)) == set()           # Saturday
    js = feed.connections(["S_A"], ["S_AIR"], MON)
    assert [j["trip_id"] for j in js] == ["T1", "T4", "T2", "T5"]  # sorted by departure; T3 runs the other way
    t1 = js[0]
    assert t1["dep"] == datetime(2026, 12, 7, 7, 0) and t1["arr"] == datetime(2026, 12, 7, 7, 40) and t1["minutes"] == 40
    assert t1["mode"] == "train" and t1["agency"] == "Rail Zeta" and js[1]["mode"] == "bus"
    assert feed.connections(["S_A"], ["S_FAR"], MON) == []            # no service: nothing is invented
    assert feed.connections(["S_AIR"], ["S_A"], MON)[0]["trip_id"] == "T3"
    assert feed.connections(["S_A"], ["S_AIR"], date(2026, 12, 5)) == []


def test_slim_catalogue_record_and_search():
    raw = {"id": "d9", "title": "Bus de Test", "publisher": {"name": "Op Z"}, "type": "public-transit", "page_url": "u", "updated": "2026-01-01",
           "covered_area": [{"nom": "Testville"}], "resources": [{"id": 1, "format": "GTFS", "url": "u1", "is_available": True}, {"id": 2, "format": "NeTEx"}, {"id": 3, "format": "SIRI Lite", "url": "u3"}]}
    rec = datagouv.slim_record(raw)
    assert [r["format"] for r in rec["resources"]] == ["GTFS", "SIRI Lite"] and rec["areas"] == ["Testville"]
    assert datagouv.slim_record({"id": "x", "title": "Bikes", "resources": [{"format": "gbfs"}]}) is None  # no timetable: not offered
    assert datagouv.search_datasets([rec], "testville bus") == [rec] and datagouv.search_datasets([rec], "paris") == []


def test_catalogue_is_cached_and_provider_errors_are_explicit(env):
    st, s = env
    raw = [{"id": "d9", "title": "T", "publisher": {"name": "P"}, "resources": [{"id": 1, "format": "GTFS", "url": "u"}]}]
    http = FakeHttp(lambda url, kw: FakeResp(payload=raw))
    recs, info = datagouv.load_catalogue(st, s, http=http)
    assert len(recs) == 1 and not info["from_cache"] and st.usage_get("datagouv-catalogue") == 1
    recs2, info2 = datagouv.load_catalogue(st, s, http=http)
    assert info2["from_cache"] and len(http.calls) == 1                # second call: no request
    bad = FakeHttp(lambda url, kw: (_ for _ in ()).throw(ConnectionError("down")))
    with pytest.raises(datagouv.DataGouvError):
        datagouv.load_catalogue(st, s, force=True, http=bad)


def test_dataset_download_cache_conditional_request_and_limits(env, tmp_path):
    st, s = env
    data = make_zip()
    http = FakeHttp(lambda url, kw: FakeResp(data, 200, {"ETag": "abc", "Content-Length": str(len(data))}))
    info, msg = datagouv.ensure_feed(st, s, DATASET, DATASET["resources"][0], http=http)
    assert info and info.n_stops == 4 and info.valid_to == "2026-12-31" and info.rt_urls == ["https://x/rt"] and len(http.calls) == 1
    again, msg2 = datagouv.ensure_feed(st, s, DATASET, DATASET["resources"][0], http=http)
    assert again.sha256 == info.sha256 and len(http.calls) == 1 and "no request" in msg2   # fresh file reused: NO request
    http2 = FakeHttp(lambda url, kw: FakeResp(b"", 304))
    forced, msg3 = datagouv.ensure_feed(st, s, DATASET, DATASET["resources"][0], force=True, http=http2)
    assert http2.calls[0][1].get("If-None-Match") == "abc" and "not changed" in msg3        # conditional request
    assert [f.resource_id for f in datagouv.list_feeds(st)] == ["r1"]
    # invalid download is rejected and does not replace anything
    junk = FakeHttp(lambda url, kw: FakeResp(b"not a zip", 200, {}))
    res = {"id": "r7", "format": "gtfs", "url": "https://x/r7"}
    bad, m = datagouv.ensure_feed(st, s, {**DATASET, "id": "d7"}, res, http=junk)
    assert bad is None and "not a usable GTFS" in m and not [f for f in datagouv.list_feeds(st) if f.resource_id == "r7"]
    # size limit
    s2 = UserSettings(gtfs_max_mb=0)
    big = FakeHttp(lambda url, kw: FakeResp(data, 200, {"Content-Length": str(len(data))}))
    none, m2 = datagouv.ensure_feed(st, s2, {**DATASET, "id": "d8"}, {"id": "r8", "format": "gtfs", "url": "u"}, http=big)
    assert none is None and "larger than your limit" in m2


def test_download_daily_cap_is_respected(env):
    st, s = env
    s.datagouv_daily_downloads = 1
    st.usage_incr("datagouv-download")
    http = FakeHttp(lambda url, kw: FakeResp(make_zip(), 200, {}))
    info, msg = datagouv.ensure_feed(st, s, DATASET, DATASET["resources"][0], http=http)
    assert info is None and not http.calls and "cap" in msg


def test_freshness_never_presents_old_or_out_of_range_data_as_current(env):
    st, s = env
    info, _ = datagouv.ensure_feed(st, s, DATASET, DATASET["resources"][0], http=FakeHttp(lambda u, k: FakeResp(make_zip(), 200, {})))
    assert datagouv.freshness(info, s, MON)[0] == "fresh"
    assert datagouv.freshness(info, s, date(2027, 3, 1))[0] == "outside"
    info.downloaded_at = (utcnow() - timedelta(days=30)).isoformat()
    assert datagouv.freshness(info, s, MON)[0] == "old"


def test_journeys_between_uses_downloaded_feed_and_states_limits(env):
    st, s = env
    a, b = GeoPoint(10.0, 10.0), GeoPoint(10.05, 10.05)
    js, notes = datagouv.journeys_between(st, s, a, b, MON)
    assert js == [] and "No downloaded public timetable" in notes[0]             # nothing downloaded: explicit, no invention
    datagouv.ensure_feed(st, s, DATASET, DATASET["resources"][0], http=FakeHttp(lambda u, k: FakeResp(make_zip(), 200, {})))
    js, notes = datagouv.journeys_between(st, s, a, b, MON)
    assert len(js) == 4 and js[0]["feed_title"] == "Fictional Network"
    js2, _ = datagouv.journeys_between(st, s, a, b, MON)                         # second call served from the cache
    assert [j["key"] for j in js2] == [j["key"] for j in js]
    js3, notes3 = datagouv.journeys_between(st, s, a, b, date(2027, 6, 1))
    assert js3 == [] and "does NOT cover" in notes3[0]
    far, notes4 = datagouv.journeys_between(st, s, GeoPoint(40, 40), GeoPoint(40.1, 40.1), MON)
    assert far == [] and "No downloaded public timetable covers" in notes4[0]


def test_realtime_only_when_genuinely_available(env):
    # The real-time package is optional (see requirements.txt): skip, don't crash, when it isn't installed.
    gtfs_realtime_pb2 = pytest.importorskip("google.transit.gtfs_realtime_pb2")
    st, s = env
    s.use_realtime = True
    j = {"trip_id": "T1", "rt_urls": ["https://x/rt"]}
    stale = gtfs_realtime_pb2.FeedMessage()
    stale.header.gtfs_realtime_version = "2.0"
    stale.header.timestamp = int(time.time()) - 3600
    ok = FakeHttp(lambda u, k: FakeResp(stale.SerializeToString()))
    d, msg = datagouv.fetch_realtime(st, s, "https://x/rt", http=ok)
    assert d is None and "ignored" in msg                                        # an hour-old feed is NOT used
    fresh = gtfs_realtime_pb2.FeedMessage()
    fresh.header.gtfs_realtime_version = "2.0"
    fresh.header.timestamp = int(time.time())
    e = fresh.entity.add()
    e.id = "1"
    e.trip_update.trip.trip_id = "T1"
    u = e.trip_update.stop_time_update.add()
    u.arrival.delay = 600
    e2 = fresh.entity.add()
    e2.id = "2"
    e2.trip_update.trip.trip_id = "T4"
    e2.trip_update.trip.schedule_relationship = 3
    st.cache_clear("rt")
    http = FakeHttp(lambda u_, k: FakeResp(fresh.SerializeToString()))
    js = [{"trip_id": "T1", "rt_urls": ["https://x/rt"]}, {"trip_id": "T4", "rt_urls": ["https://x/rt"]}, {"trip_id": "T9", "rt_urls": ["https://x/rt"]}]
    monkey = datagouv.fetch_realtime
    datagouv.fetch_realtime = lambda storage, s_, url, http_=http: monkey(storage, s_, url, http=http)
    try:
        datagouv.apply_realtime(st, s, js)
    finally:
        datagouv.fetch_realtime = monkey
    assert js[0]["realtime"]["delay_min"] == 10 and js[1]["realtime"]["cancelled"] is True and js[2]["realtime"] is None  # unknown trip: no data, not 'on time'


def test_request_budget_daily_and_monthly(tmp_path):
    st = Storage(str(tmp_path / "b.sqlite"))
    s = UserSettings(ignav_monthly_cap=100, ignav_daily_cap=3)
    assert budget.remaining("ignav", s, st) == 3
    for _ in range(3):
        st.usage_incr("ignav")
    ok, why = budget.check("ignav", s, st)
    assert not ok and "cap" in why and budget.remaining("ignav", s, st) == 0
    assert budget.check("nominatim", s, st)[0] is True                         # no cap configured => allowed, never invented
    rows = budget.table(s, st)
    assert any("No numeric quota" in r["Limits"] for r in rows) and st.usage_day_get("ignav") == 3


def test_saved_locations_crud_and_privacy_of_storage(tmp_path):
    st = Storage(str(tmp_path / "l.sqlite"))
    st.save_location("Family home", {"country": "Japan", "city": "Kyoto", "address": "1 Test St"})
    (lid, name, data), = st.list_locations()
    assert name == "Family home" and data["country"] == "Japan"                  # any country works
    st.save_location("Family home", {"country": "Japan", "city": "Osaka", "address": ""}, lid)  # edit
    assert st.list_locations()[0][2]["city"] == "Osaka"
    st.delete_location(lid)
    assert st.list_locations() == []


def test_structured_geocoding_precision_cache_and_offline_fallback(tmp_path, monkeypatch):
    from airports import geocoding
    st = Storage(str(tmp_path / "g.sqlite"))
    calls = []

    def fake_get(url, params=None, headers=None, timeout=0):
        calls.append(dict(params))
        if params.get("street"):
            return FakeResp(payload=[{"lat": "35.01", "lon": "135.77", "display_name": "1 Test St, Kyoto"}])
        return FakeResp(payload=[{"lat": "35.0", "lon": "135.7", "display_name": "Kyoto"}])

    monkeypatch.setattr(geocoding.requests, "get", fake_get)
    p = geocoding.geocode_place("Japan", "Kyoto", "1 Test St", st)
    assert p.precise and p.source == "nominatim" and calls[0]["street"] == "1 Test St" and calls[0]["country"] == "Japan"
    q = geocoding.geocode_place("Japan", "Kyoto", "", st)
    assert not q.precise                                                         # city-level = approximate
    again = geocoding.geocode_place("Japan", "Kyoto", "1 Test St", st)
    assert again.source == "cache" and len(calls) == 2                            # cached: no new request
    monkeypatch.setattr(geocoding.requests, "get", lambda *a, **k: (_ for _ in ()).throw(ConnectionError()))
    off = geocoding.geocode_place("France", "Lyon", "", None)
    assert off.source == "airport-dataset" and not off.precise
    with pytest.raises(geocoding.GeocodeError):
        geocoding.geocode_place("Nowhere", "Zzzzzz", "", None)
    s = UserSettings(dep_country="Japan", dep_city="Kyoto", dep_address="x", home_country="", home_city="", home_address="")
    assert geocoding.location_precision(s, "dep") == "address" and geocoding.location_precision(s, "home") == "city"
