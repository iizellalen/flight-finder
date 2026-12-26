"""Phase 3.1: booking links fetched on the Details page are kept and stored with saved journeys. FICTIONAL data, fake HTTP only."""
import json

from data.storage import Storage
from flight_engine import ignav
from flight_engine.ignav import IgnavProvider
from models import Itinerary
from ranking.ranking import score
from ranking.saved import comparison_table, known_links, remember_links, rescore, snapshot
from tests.fixtures import FX, StubResolver, offer, settings, sl

LINKS_REPLY = {"booking_options": [{"legs": 1, "links": [{"provider_name": "Fictional Travel", "fare_name": "Basic", "price": 50, "url": "https://example.test/book/1"}]}]}


class Res:
    points = {"dep": type("P", (), {"label": "A"})(), "home": type("P", (), {"label": "B"})()}


def test_fetched_links_are_reused_and_saved_with_the_journey(tmp_path, monkeypatch):
    monkeypatch.setenv("IGNAV_API_KEY", "FAKE")
    calls = []

    class R:
        status_code = 200

        def json(self):
            return LINKS_REPLY
    monkeypatch.setattr(ignav.requests, "post", lambda *a, **k: calls.append(a) or R())
    st = Storage(str(tmp_path / "t.sqlite"))
    s = settings()
    o = offer("o1", 50.0, [sl()], provider="ignav", provider_ref="fict-ref")
    assert known_links(st, [o]) == {}                                                       # nothing fetched yet: no request made
    entry = remember_links(st, o, IgnavProvider(s, st).booking_links(o.provider_ref))
    assert entry["links"][0]["url"] == "https://example.test/book/1" and entry["fetched_at"]
    assert known_links(st, [o]) == {"o1": entry} and len(calls) == 1                         # second look-up: from storage, no new request
    assert st.usage_get("ignav") == 1
    sc, _ = score(Itinerary([o]), StubResolver(), s, FX)
    p = snapshot(sc, Res, s, "trip", fetched_links=known_links(st, sc.itinerary.offers))
    sid = st.save_itinerary("trip", p)
    back = st.get_itinerary(sid)
    assert back["fetched_links"]["o1"]["links"][0]["provider"] == "Fictional Travel"         # survives saving and re-opening
    df, _ = comparison_table([("trip", rescore(back, s, FX), back)])
    assert "https://example.test/book/1" in df.loc["Booking links"].iloc[0]
    json.dumps(back)


def test_old_saved_journeys_without_links_still_open():
    s = settings()
    sc, _ = score(Itinerary([offer("o2", 80.0, [sl()])]), StubResolver(), s, FX)
    p = snapshot(sc, Res, s, "old")
    p.pop("fetched_links")                                                                 # saved before this change
    df, _ = comparison_table([("old", rescore(p, s, FX), p)])
    assert df.loc["Booking links"].iloc[0] == "—"
