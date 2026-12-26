"""Safety rules: no real keys or network in tests, polite geocoding, no Google data on disk, safe downloads, local-only server."""
import os
import socket
import tomllib
from pathlib import Path

import pytest

from airports import geocoding
from config.settings import UserSettings, key_status
from data.storage import Storage
from models import GeoPoint
from tests.gtfs_fixture import FakeHttp, FakeResp, make_zip
from transport import datagouv, gtfs, routes


def test_tests_never_see_real_keys_or_the_network():
    assert not any(key_status().values())
    with pytest.raises(OSError):
        socket.create_connection(("example.com", 443), timeout=1)


def test_nominatim_requests_are_spaced_out(monkeypatch):
    clock, sleeps = [100.0], []

    def sleep(s):
        sleeps.append(s)
        clock[0] += s
    monkeypatch.setattr(geocoding.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(geocoding.time, "sleep", sleep)
    monkeypatch.setattr(geocoding, "MIN_INTERVAL_S", 1.1)
    monkeypatch.setattr(geocoding, "_last_call", [0.0])
    monkeypatch.setattr(geocoding.requests, "get", lambda *a, **k: FakeResp(payload=[]))
    geocoding._nominatim({"q": "a"})
    geocoding._nominatim({"q": "b"})
    assert sleeps == [pytest.approx(1.1)]


def test_google_routes_are_not_saved_to_disk_and_not_paid_twice(tmp_path, monkeypatch):
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "dummy-not-a-real-key")
    calls = []
    monkeypatch.setattr(routes, "google_transit", lambda *a: calls.append(1) or routes.RouteInfo("transit", 42, 20, source="Google Routes"))
    st, s = Storage(str(tmp_path / "g.sqlite")), UserSettings(use_google_transit=True)
    a, b = GeoPoint(48.85, 2.35, "A"), GeoPoint(49.0, 2.55, "B")
    for _ in range(2):
        assert routes.get_routes(a, b, s, st)[-1].minutes == 42
    assert len(calls) == 1 and st.usage_get("google") == 1
    assert st._run("SELECT COUNT(*) FROM cache", fetch="one")[0] == 0


def test_unsafe_timetables_are_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("FF_GTFS_DIR", str(tmp_path / "gtfs"))
    monkeypatch.setattr(datagouv, "MIN_INTERVAL_S", 0)
    st, s = Storage(str(tmp_path / "t.sqlite")), UserSettings()
    http = FakeHttp(lambda url, kw: FakeResp(make_zip(), 200, {}))
    ds = {"id": "d", "title": "T", "resources": []}
    info, msg = datagouv.ensure_feed(st, s, ds, {"id": "../../evil", "url": "https://x"}, http=http)
    assert info is None and "unexpected id" in msg and not http.calls
    monkeypatch.setattr(gtfs, "MAX_UNZIPPED_BYTES", 10)
    info, msg = datagouv.ensure_feed(st, s, ds, {"id": "ok1", "url": "https://x"}, http=http)
    assert info is None and "too large once unzipped" in msg and os.listdir(tmp_path / "gtfs") == []


def test_server_only_listens_on_this_computer():
    cfg = tomllib.loads((Path(__file__).parent.parent / ".streamlit" / "config.toml").read_text())
    assert cfg["server"]["address"] == "localhost"
