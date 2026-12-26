"""FICTIONAL fixtures for tests only. Never used in live results."""
from datetime import datetime, timedelta

from config.settings import UserSettings
from flight_engine.fx import FxRates
from models import Cost, FlightOffer, GroundLeg, GroundOption, Slice, USER, ESTIMATE

FX = FxRates({"USD": 1.1}, "2026-01-01", "test")
DEP = datetime(2026, 12, 5, 10, 0)


def sl(o="LYS", d="CMN", minutes=180, stops=0, layovers=None, overnight=False, hour=10, day=0, change=False) -> Slice:
    dep = DEP.replace(hour=hour) + timedelta(days=day)
    return Slice(o, d, dep, dep + timedelta(minutes=minutes), minutes, stops, layovers or [], overnight, change, "Testair", "TA1")


def offer(oid="o1", price=100.0, slices=None, cur="EUR", kind="live", **kw) -> FlightOffer:
    return FlightOffer(oid, kw.pop("provider", "test"), kind, slices or [sl()], price, cur, kw.pop("passengers", 1), "economy", kw.pop("direction", "out"),
                       kw.pop("price_status", "verified"), **kw)


class StubResolver:
    """role/iata -> leg. Default: every airport is a free reference airport (0 cost, 0 min)."""

    def __init__(self, table=None, default_reference=True):
        self.table, self.dr = table or {}, default_reference

    def leg(self, role, iata, at=None, outbound=True):
        if (role, iata) in self.table:
            return self.table[(role, iata)]
        return GroundLeg(role, iata, None, reference=True) if self.dr else GroundLeg(role, iata, None)


def paid_leg(role, iata, cost, minutes=60, transfers=0, status=ESTIMATE):
    return GroundLeg(role, iata, GroundOption("taxi", minutes, 50, Cost(cost, status, "test"), transfers))


def settings(**kw) -> UserSettings:
    base = dict(trip_type="one-way", value_of_time=0.0, airport_buffer_min=0, arrival_buffer_min=0, max_trip_hours=100.0, max_stops=2)
    base.update(kw)
    return UserSettings(**base)
