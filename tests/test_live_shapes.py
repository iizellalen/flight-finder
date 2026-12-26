"""Shapes seen in REAL responses during the live check of 31 Oct 2026, re-created with FICTIONAL values (no real data, no network)."""
from datetime import datetime

from flight_engine.base_provider import SearchRequest
from flight_engine.normalizer import ignav_to_offers
from ranking.cost_calculator import baggage_lines
from tests.fixtures import FX, settings
from transport.datagouv import slim_record

# Real Ignav one-way response: NO "bags" key at all, observed_at with microseconds, flight_number as a string.
REAL_SHAPE = {"origin": "AAA", "destination": "BBB", "departure_date": "2026-12-01", "observed_at": "2026-11-01T21:46:04.205470Z",
              "itineraries": [{"price": {"amount": 32.0, "currency": "EUR", "status": "verified"},
                               "outbound": {"carrier": "Zeta Air", "duration_minutes": 85, "segments": [
                                   {"marketing_carrier_code": "ZZ", "flight_number": "8129", "operating_carrier_name": "Zeta Air",
                                    "departure_airport": "AAA", "departure_time_local": "2026-12-01T18:35:00", "departure_timezone": "Europe/Paris",
                                    "departure_time_utc": "2026-12-01T17:35:00Z", "arrival_airport": "BBB", "arrival_time_local": "2026-12-01T20:00:00",
                                    "arrival_timezone": "Europe/Madrid", "arrival_time_utc": "2026-12-01T19:00:00Z", "duration_minutes": 85,
                                    "aircraft": "Fictional 1"}]},
                               "cabin_class": "economy", "requires_self_transfer": False, "ignav_id": "fict1"}]}


def test_real_ignav_shape_without_bags_gives_unknown_baggage_never_zero():
    o = ignav_to_offers(REAL_SHAPE, SearchRequest("AAA", "BBB", "2026-12-01"))[0]
    assert o.price == 32.0 and o.currency == "EUR" and o.price_status == "verified"
    assert o.checked_bags_included is None and o.cabin_bags_included is None          # not in the response => unknown
    assert o.retrieved_at == datetime(2026, 11, 1, 21, 46, 4, 205470)
    assert o.slices[0].duration_min == 85 and o.slices[0].flight_numbers == "ZZ8129"
    s = settings(need_checked_bag=True, assume_bag_fee_if_unknown=False)
    line = baggage_lines(o, s, FX)[0]
    assert "unknown" in line.label and line.cost.amount is None                       # labelled unknown, not €0


def test_catalogue_resource_without_format_is_ignored_not_a_crash():
    d = {"id": "d", "title": "Fictional", "publisher": {"name": "P"}, "covered_area": [{"nom": "Z"}],
         "resources": [{"id": "a", "url": "https://x/a"}, {"id": "b", "format": "GTFS", "url": "https://x/b"}]}
    rec = slim_record(d)
    assert [r["id"] for r in rec["resources"]] == ["b"]
