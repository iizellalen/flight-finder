"""Door-to-door time and inconvenience penalties (transparent, configurable).
TIME COST = hours of each kind x value of time x your multiplier for that kind (flight / ground / waiting). Every minute is counted ONCE.
Penalties are EXTRA hassle/risk on top of that: they never re-count the same hours (a long layover's hours are in the time cost;
the penalty only charges the discomfort above a threshold)."""
from __future__ import annotations

from dataclasses import dataclass

COMFORT_MULT = {"cheapest": 0.5, "balanced": 1.0, "comfort": 1.5}


@dataclass
class Penalty:
    label: str
    amount: float
    why: str


def slice_minutes(sl, start_leg, end_leg, s) -> dict:
    a, b = start_leg.minutes, end_leg.minutes
    lay = float(sum(sl.layovers)) if sl.layovers else 0.0
    flight = max(0.0, float(sl.duration_min) - lay)
    parts = {"ground to airport": a or 0.0, "airport buffer": float(s.airport_buffer_min), "flight": flight, "layovers": lay,
             "ground from airport": b or 0.0, "arrival buffer": float(s.arrival_buffer_min)}
    factor = {"ground to airport": s.tv_ground, "ground from airport": s.tv_ground, "flight": s.tv_flight, "layovers": s.tv_wait,
              "airport buffer": s.tv_wait, "arrival buffer": s.tv_wait}
    return {"parts": parts, "total_min": sum(parts.values()), "weighted_min": sum(v * factor[k] for k, v in parts.items()),
            "unknown_access": a is None or b is None}


def compute_penalties(itin, legs, s) -> list:
    m = COMFORT_MULT.get(s.comfort, 1.0)
    out = []

    def add(label, base, why):
        if base > 0:
            out.append(Penalty(label, base * m, f"{why} (x{m} comfort setting)"))

    for i, ((offer, sl), (a, b)) in enumerate(zip(itin.slice_refs, legs)):
        tag = f"{sl.origin}→{sl.destination}"
        if sl.n_stops:
            add(f"{sl.n_stops} connection(s) {tag}", s.pen_per_stop * sl.n_stops, f"{s.pen_per_stop} per connection: hassle & missed-connection exposure")
        if sl.overnight:
            add(f"Overnight layover {tag}", s.pen_overnight, "Disrupted sleep (hotel cost, if any, is counted in actual cost)")
        if sl.dep_local.hour < s.early_departure_hour:
            add(f"Very early departure {tag}", s.pen_early_departure, f"Departs {sl.dep_local:%H:%M}, before {s.early_departure_hour}:00")
        if 0 <= sl.arr_local.hour < 5:
            add(f"Very late arrival {tag}", s.pen_late_arrival, f"Lands {sl.arr_local:%H:%M} (00:00-05:00): limited transport, poor sleep")
        if sl.airport_change:
            add(f"Airport change during connection {tag}", s.pen_airport_change, "Must travel between airports while connecting")
        if sl.n_stops and (offer.requires_self_transfer):
            add(f"Self-transfer {tag}", s.pen_self_transfer, "You must re-check bags / clear security yourself")
            add(f"Separate tickets risk {tag}", s.pen_separate_tickets_risk, "No airline protection if the first flight is late")
        wait_h = sum(max(0.0, l / 60 - s.long_wait_hours) for l in sl.layovers)
        if wait_h:
            add(f"Long wait {tag}", wait_h * s.pen_long_wait_per_hour, f"{wait_h:.1f} h beyond {s.long_wait_hours:g} h threshold, {s.pen_long_wait_per_hour}/h discomfort")
        for leg in (a, b):
            if not leg.reference and (leg.transfers >= 2 or (leg.minutes or 0) > 120):
                add(f"Awkward airport access {leg.iata}", s.pen_hard_access, f"Access needs {leg.transfers} transfer(s) / {leg.minutes or 0:.0f} min")
    return out
