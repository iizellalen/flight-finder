from ranking.fatigue_model import compute_penalties, slice_minutes
from models import Itinerary
from tests.fixtures import StubResolver, offer, paid_leg, settings, sl


def legs():
    r = StubResolver()
    return [(r.leg("dep", "LYS"), r.leg("home", "CMN"))]


def test_door_to_door_includes_access_buffers_and_flight():
    s = settings(airport_buffer_min=120, arrival_buffer_min=30)
    a, b = paid_leg("dep", "GVA", 10, minutes=90), paid_leg("home", "RAK", 10, minutes=45)
    t = slice_minutes(sl(minutes=200), a, b, s)
    assert t["total_min"] == 90 + 120 + 200 + 45 + 30


def test_reference_airport_has_zero_access_time():
    t = slice_minutes(sl(minutes=200), *legs()[0], settings(airport_buffer_min=0, arrival_buffer_min=0))
    assert t["total_min"] == 200 and not t["unknown_access"]


def test_early_departure_and_late_arrival_penalties():
    s = settings()
    early = compute_penalties(Itinerary([offer("e", 10, [sl(hour=5, minutes=120)])]), legs(), s)
    late = compute_penalties(Itinerary([offer("l", 10, [sl(hour=22, minutes=200)])]), legs(), s)  # lands 01:20
    assert any("early" in p.label.lower() for p in early) and any("late" in p.label.lower() for p in late)


def test_comfort_multiplier_scales_penalties_only():
    it = Itinerary([offer("x", 10, [sl(minutes=300, stops=1, layovers=[60])])])
    p1 = sum(p.amount for p in compute_penalties(it, legs(), settings(comfort="balanced")))
    p2 = sum(p.amount for p in compute_penalties(it, legs(), settings(comfort="comfort")))
    assert p2 == 1.5 * p1
