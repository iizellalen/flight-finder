"""check_live.py helpers, tested with FICTIONAL data and fake HTTP only (no real request is ever made here)."""
from datetime import date

import pytest

import check_live
from data import storage as storage_mod
from transport import datagouv
from tests.gtfs_fixture import FakeHttp, FakeResp, make_zip

GOOD = {"id": "ds1", "title": "Fictional Lyon Network", "page_url": "https://x/ds1", "publisher": {"name": "Op Z"}, "updated": "2026-10-01",
        "covered_area": [{"nom": "Lyon"}],
        "resources": [{"id": "r1", "format": "GTFS", "url": "https://x/r1.zip", "updated": "2026-10-01", "is_available": True, "filesize": 4000},
                      {"id": "r2", "format": "GTFS", "url": "https://x/r2.zip", "updated": "2026-10-01", "is_available": True, "filesize": 90_000_000},
                      {"id": "r3", "format": "gtfs-rt", "url": "https://x/rt", "updated": "2026-10-01", "is_available": True}]}
OTHER = {**GOOD, "id": "ds2", "title": "Fictional Brest Bus", "covered_area": [{"nom": "Brest"}], "publisher": {"name": "Op Y"}}


@pytest.fixture
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(storage_mod, "DEFAULT_DB", str(tmp_path / "t.sqlite"))
    monkeypatch.setenv("FF_GTFS_DIR", str(tmp_path / "gtfs"))
    monkeypatch.setattr(datagouv, "MIN_INTERVAL_S", 0)
    monkeypatch.setattr(check_live, "OUT_DIR", str(tmp_path / "live"))
    return tmp_path


def test_catalogue_shape_accepts_expected_json():
    rep = check_live.catalogue_shape([GOOD, OTHER])
    assert rep["is_list"] and rep["records"] == 2 and rep["kept"] == 2 and rep["slim_errors"] == 0
    assert rep["missing_dataset"] == {} and rep["missing_resource"] == {}


def test_catalogue_shape_reports_mismatches_instead_of_crashing():
    odd = {"id": "x", "title": "Odd", "covered_area": {"type": "aom", "aom": {"name": "Z"}}, "publisher": "a string",
           "resources": [{"id": "r", "format": "GTFS", "url": "https://x"}]}
    rep = check_live.catalogue_shape([odd])
    assert rep["slim_errors"] == 1 and rep["slim_error_example"]           # the mismatch is reported, the script carries on
    assert rep["missing_dataset"]["page_url"] == 1 and rep["missing_resource"]["is_available"] == 1
    assert rep["covered_area_types"] == {"dict": 1} and rep["publisher_types"] == {"str": 1}
    assert check_live.catalogue_shape({"not": "a list"})["is_list"] is False


def test_area_search_and_smallest_known_size():
    found = check_live.area_datasets([GOOD, OTHER])
    assert [f["dataset"]["id"] for f in found] == ["ds1"]
    assert [r["size"] for r in found[0]["gtfs"]] == [4000, 90_000_000]
    ds, res = check_live.pick_smallest(found, max_mb=15)
    assert res["id"] == "r1"
    assert check_live.pick_smallest(found, max_mb=0.001) is None
    unknown = [{"dataset": GOOD, "gtfs": [{"id": "z", "size": None}]}]
    assert check_live.pick_smallest(unknown, 15) is None                    # an unknown size is never guessed


def test_ignav_and_ors_shape():
    resp = {"observed_at": "2026-10-31T10:00:00Z", "itineraries": [{"ignav_id": "i1", "price": {"amount": 99, "currency": "EUR"}, "bags": {},
            "outbound": {"segments": [{"departure_airport": "AAA", "arrival_airport": "BBB", "departure_time_local": "x", "arrival_time_local": "y"}]}}]}
    sh = check_live.ignav_shape(resp)
    assert sh["n_itineraries"] == 1 and sh["expected_missing"] == [] and sh["observed_at"]
    bad = check_live.ignav_shape({"itineraries": [{"cost": 1, "outbound": {"segments": [{"from": "AAA"}]}}]})
    assert "price" in bad["expected_missing"] and "departure_airport" in bad["expected_missing"]
    assert check_live.ors_shape({"routes": [{"summary": {"duration": 1800, "distance": 25000}}]})["ok"]
    assert not check_live.ors_shape({"features": []})["ok"]


def test_catalogue_check_with_fake_http_counts_usage(tmp_db):
    rep = check_live.Report()
    http = FakeHttp(lambda u, k: FakeResp(b"[]", 200, {"X-RateLimit-Limit": "100"}, payload=[GOOD]))
    raw = check_live.check_catalogue(rep, http=http)
    assert raw == [GOOD] and [r[1] for r in rep.rows] == ["PASS", "PASS"]
    assert storage_mod.Storage().usage_day_get("datagouv-catalogue") == 1   # counted like the app does
    fail = check_live.Report()
    assert check_live.check_catalogue(fail, http=FakeHttp(lambda u, k: FakeResp(b"", 503))) is None and fail.rows[0][1] == "FAIL"


def test_gtfs_check_with_fictional_feed(tmp_db):
    rep = check_live.Report()
    found = [{"dataset": {**datagouv.slim_record(GOOD)}, "gtfs": [{"id": "r1", "format": "GTFS", "url": "https://x/r1.zip", "size": 4000}]}]
    http = FakeHttp(lambda u, k: FakeResp(make_zip(), 200, {}))
    check_live.check_gtfs(rep, found, 15, http=http, today=date(2026, 12, 6))
    assert [r[1] for r in rep.rows] == ["PASS"] * 6, rep.rows               # download, stops, validity, index, 2 connection searches
    assert len(http.calls) == 1


def test_paid_checks_skip_without_key_or_confirmation(tmp_db, monkeypatch, capsys):
    monkeypatch.delenv("IGNAV_API_KEY", raising=False)
    monkeypatch.delenv("ORS_API_KEY", raising=False)
    rep = check_live.Report()
    check_live.check_ignav(rep, "AAA-BBB", ask=lambda _: pytest.fail("must not ask without a key"))
    check_live.check_ors(rep, ask=lambda _: pytest.fail("must not ask without a key"))
    assert [r[1] for r in rep.rows] == ["SKIP", "SKIP"]
    monkeypatch.setenv("IGNAV_API_KEY", "FAKE-SECRET-123")
    monkeypatch.setattr(check_live.requests, "post", lambda *a, **k: pytest.fail("no request without YES"))
    rep2 = check_live.Report()
    check_live.check_ignav(rep2, "AAA-BBB", ask=lambda _: "no")
    assert rep2.rows[0][1] == "SKIP" and storage_mod.Storage().usage_get("ignav") == 0
    assert "FAKE-SECRET-123" not in capsys.readouterr().out                 # the key is never printed


def test_ignav_check_with_fake_response_never_prints_key(tmp_db, monkeypatch, capsys):
    monkeypatch.setenv("IGNAV_API_KEY", "FAKE-SECRET-123")
    from flight_engine import ignav
    resp = {"observed_at": "2026-10-31T10:00:00Z", "itineraries": [{"ignav_id": "i1", "price": {"amount": 99.0, "currency": "EUR", "status": "verified"},
            "bags": {"checked": 0, "carry_on": 1}, "outbound": {"segments": [{"marketing_carrier_code": "ZZ", "flight_number": 1,
            "departure_airport": "AAA", "arrival_airport": "BBB", "departure_time_local": "2026-12-01T08:00:00", "arrival_time_local": "2026-12-01T10:00:00",
            "duration_minutes": 120}]}}]}

    class R:
        status_code = 200

        def json(self):
            return resp
    monkeypatch.setattr(ignav.requests, "post", lambda *a, **k: R())
    rep = check_live.Report()
    check_live.check_ignav(rep, "AAA-BBB", ask=lambda _: "YES")
    assert rep.rows[0][1] == "PASS", rep.rows
    assert storage_mod.Storage().usage_get("ignav") == 1                    # counted against the app's caps
    assert "FAKE-SECRET-123" not in capsys.readouterr().out


def test_ignav_airport_check_with_fake_answer(tmp_db, monkeypatch, capsys):
    monkeypatch.setenv("IGNAV_API_KEY", "FAKE-SECRET-123")
    from flight_engine import ignav

    class R:
        status_code = 200

        def json(self):
            return [{"iata": "LYS", "name": "Fictional"}]
    monkeypatch.setattr(ignav.requests, "get", lambda *a, **k: R())
    rep = check_live.Report()
    check_live.check_ignav_airport(rep, "LYS", ask=lambda _: "YES")
    assert rep.rows[0][1] == "PASS" and storage_mod.Storage().usage_get("ignav") == 1
    assert "FAKE-SECRET-123" not in capsys.readouterr().out


def test_unknown_sizes_are_asked_with_head_and_resource_can_be_chosen(tmp_db, monkeypatch):
    monkeypatch.setattr(check_live.time, "sleep", lambda x: None)
    raw = [{**GOOD, "resources": [{**r, "filesize": None} for r in GOOD["resources"]]}]

    class Http(FakeHttp):
        def head(self, url, **kw):
            self.calls.append(("HEAD", url))
            return FakeResp(b"", 200, {"Content-Length": "4000"} if url.endswith("r1.zip") else {})
    http = Http(lambda u, k: FakeResp(make_zip(), 200, {}))
    rep = check_live.Report()
    found = check_live.show_area(rep, raw, http=http)
    sizes = {r["id"]: r["size"] for r in found[0]["gtfs"]}
    assert sizes == {"r1": 4000, "r2": None}                                   # server size used; unknown stays unknown
    assert all(c[0] == "HEAD" for c in http.calls)                             # nothing downloaded just to learn a size
    rep2 = check_live.Report()
    check_live.check_gtfs(rep2, found, 15, http=http, today=date(2026, 12, 6), resource_id="nope")
    assert rep2.rows[0][1] == "SKIP" and "not in the list" in rep2.rows[0][3]
    rep3 = check_live.Report()
    check_live.check_gtfs(rep3, found, 0.001, http=http, today=date(2026, 12, 6), resource_id="r1")   # chosen explicitly
    assert rep3.rows[0][1] == "PASS"
