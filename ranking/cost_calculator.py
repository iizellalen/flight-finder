"""ADDITIONAL CASH = flights + ground transport + baggage + seat + booking/payment fees + mandatory charges + accommodation + other.
Already-paid tickets (non-refundable and used) are tracked separately and never added again. Optional extras are shown, never added.
Every line carries a provenance status. Unknown => MISSING (None), never zero."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from models import ESTIMATE, USER, VERIFIED, Cost, FlightOffer


@dataclass
class CostLine:
    section: str  # flight | access | baggage | seat | fees | mandatory | accommodation | other | optional
    label: str
    cost: Cost
    key: Optional[str] = None  # segment key (for saved itineraries: mark as purchased / cancelled ...)
    optional: bool = False


def _eur(x, offer, fx, note, status=USER) -> Cost:
    if x is None:
        return Cost.missing(note)
    v = fx.to_eur(x, offer.currency)
    return Cost.missing(f"No exchange rate for {offer.currency}: add it in Settings") if v is None else Cost(v, status, note)


def flight_cost(offer: FlightOffer, fx) -> Cost:
    status = {"verified": VERIFIED, "user": USER}.get(offer.price_status, ESTIMATE)
    note = {"verified": f"Fare from {offer.provider}", "unverified": f"Indicative, UNVERIFIED fare from {offer.provider}",
            "user": "Price entered by you", "demo": "FICTIONAL DEMO PRICE"}.get(offer.price_status, offer.price_status)
    if offer.currency != "EUR":
        note += f" ({offer.price:.2f} {offer.currency} converted)"
    return _eur(offer.price, offer, fx, note, status)


def apply_segment(cost: Cost, seg: Optional[dict], label: str) -> Cost:
    """Apply the status of a saved segment (not booked / purchased / cancelled / no longer used)."""
    if not seg or seg.get("status", "not_booked") == "not_booked":
        return cost
    st = seg["status"]
    if st in ("cancelled", "unused") or (st == "purchased" and seg.get("intend", True) is False):
        word = {"cancelled": "cancelled", "unused": "no longer intended to be used", "purchased": "bought but no longer intended to be used"}[st]
        return Cost.missing(f"{label}: {word}; another way to cover this leg is needed")
    paid = seg.get("amount_paid")
    amount = paid if paid is not None else cost.amount
    if amount is None:
        return Cost.missing(f"{label}: marked as purchased but the amount paid is not entered")
    if seg.get("refundable") == "yes":
        return Cost(amount, USER, f"Already bought (refundable): counted as a cost, because using it means not claiming the refund", ref=cost.ref)
    extra = "" if seg.get("refundable") == "no" else " (refundability unknown: treated as non-refundable)"
    return Cost(amount, USER, f"Already paid{extra}: not counted as extra cash; its travel time still counts", already_paid=True, ref=cost.ref)


def baggage_lines(offer, s, fx) -> list:
    lines, n_sl, pax = [], len(offer.slices), offer.passengers
    for need, incl, fee, est, name in ((s.need_checked_bag, offer.checked_bags_included, offer.checked_bag_fee, s.checked_bag_fee_estimate, "Checked bag"),
                                       (s.need_cabin_bag, offer.cabin_bags_included, offer.cabin_bag_fee, s.cabin_bag_fee_estimate, "Cabin bag")):
        if not need:
            continue
        if incl is None and not s.assume_bag_fee_if_unknown and fee is None:
            lines.append(CostLine("baggage", f"{name}: allowance unknown", Cost.missing("The source did not state the baggage allowance")))
        elif incl is not None and incl >= 1:
            lines.append(CostLine("baggage", f"{name}: included in fare", Cost(0.0, VERIFIED if offer.kind == "live" else USER, "Included in fare")))
        elif fee is not None:
            lines.append(CostLine("baggage", f"{name} fee", _eur(fee * pax * n_sl, offer, fx, f"{fee} per bag x {pax} pax x {n_sl} direction(s)")))
        else:
            lines.append(CostLine("baggage", f"{name} fee (estimate)", Cost(est * pax * n_sl, ESTIMATE, f"Your estimate {est} per bag x {pax} pax x {n_sl} direction(s)")))
    if s.need_personal_item:
        pi = offer.personal_item_included
        if pi is None:
            lines.append(CostLine("baggage", "Personal item: allowance unknown", Cost.missing("The source did not state the personal item allowance")))
        elif pi >= 1:
            lines.append(CostLine("baggage", "Personal item: included", Cost(0.0, VERIFIED if offer.kind == "live" else USER, "Included in fare")))
        else:
            lines.append(CostLine("baggage", "Personal item: not included", Cost.missing("Not included and its fee is unknown: enter it manually")))
    return lines


def compute_lines(itin, legs, s, fx, seg: Optional[dict] = None) -> list:
    """legs: list of (start_leg, end_leg) parallel to itin.slices.  seg: {segment_key: status dict} for saved itineraries."""
    seg = seg or {}
    lines, seen = [], set()
    for o in itin.offers:
        tag = f"{o.provider}" + (f" ({o.signature().split('#')[0][:40]})" if len(itin.offers) > 1 else "")
        key = f"flight:{o.offer_id}"
        fc = apply_segment(flight_cost(o, fx), seg.get(key), f"Flight {tag}")
        lines.append(CostLine("flight", f"Flight ticket(s) — {tag}", fc, key))
        lines += baggage_lines(o, s, fx)
        if o.mandatory_charges is not None:
            lines.append(CostLine("mandatory", "Mandatory charges not in the fare",
                                  _eur(o.mandatory_charges, o, fx, o.mandatory_note or "Compulsory charge stated by the source", VERIFIED if o.kind == "live" else USER)))
        if s.include_seat:
            n = len(o.slices)
            lines.append(CostLine("seat", "Seat selection", _eur(o.seat_fee * o.passengers * n, o, fx, f"{o.seat_fee} per pax per direction") if o.seat_fee is not None
                                  else Cost(s.seat_fee_estimate * o.passengers * n, ESTIMATE, f"Your estimate {s.seat_fee_estimate} per pax per direction")))
        if o.booking_fee is not None:
            lines.append(CostLine("fees", "Booking fee (offer)", _eur(o.booking_fee, o, fx, "Stated by the offer")))
        if s.payment_fee_pct and fc.known and not fc.already_paid:
            lines.append(CostLine("fees", f"Payment fee {s.payment_fee_pct}%", Cost(fc.amount * s.payment_fee_pct / 100, USER, "Percentage you set for your card")))
        nights = sum(1 for sl in o.slices if sl.overnight)
        if o.accommodation_cost is not None:
            lines.append(CostLine("accommodation", "Accommodation (offer)", _eur(o.accommodation_cost, o, fx, "Entered with the offer")))
        elif nights:
            lines.append(CostLine("accommodation", f"Overnight layover hotel x{nights}", Cost(s.overnight_hotel_cost * nights, ESTIMATE, f"Your estimate {s.overnight_hotel_cost} per night")))
        if o.other_costs is not None:
            lines.append(CostLine("other", "Other costs (offer)", _eur(o.other_costs, o, fx, "Entered with the offer")))
        for ex in o.optional_extras or []:  # shown for information only
            lines.append(CostLine("optional", f"Optional: {ex.get('label', 'extra')}", _eur(ex.get("amount"), o, fx, "Optional extra: NOT added to your total"), optional=True))
    for i, (sl, (a, b)) in enumerate(zip(itin.slices, legs)):
        d = "outbound" if i == 0 else f"leg {i + 1}"
        for side, leg, where in (("a", a, f"to {sl.origin}"), ("b", b, f"from {sl.destination}")):
            c = leg.cost
            mode = "reference airport" if leg.reference else (leg.option.mode if leg.option else "no data")
            key = f"ground:{i}:{side}"
            label = f"Ground {where} ({d}, {mode})"
            c = apply_segment(c, seg.get(key), label)
            if c.ref and c.ref in seen:  # the same manual ticket must never be counted twice
                c = Cost(0.0, c.status, "Same ticket as another line above: already counted", already_paid=c.already_paid, ref=c.ref)
            elif c.ref:
                seen.add(c.ref)
            lines.append(CostLine("access", label, c, key))
    first_start = legs[0][0] if legs else None
    if first_start and first_start.option and first_start.option.mode == "car" and s.car_extras_known and s.car_parking_total:
        lines.append(CostLine("access", "Parking (car to first airport)", Cost(s.car_parking_total, USER, "Parking total you entered")))
    return lines


def totals(lines) -> tuple:
    """(additional cash that is known, complete?, labels of unknown items). Already-paid money is NOT included."""
    cash = sum(l.cost.cash for l in lines if not l.optional and l.cost.known)
    missing = [f"{l.label}: {l.cost.note}" for l in lines if not l.optional and not l.cost.known]
    return cash, not missing, missing


def totals_detail(lines) -> dict:
    """Plain breakdown used by the results page and the explanations."""
    real = [l for l in lines if not l.optional]
    return {"cash": sum(l.cost.cash for l in real if l.cost.known),
            "already_paid": sum(l.cost.amount for l in real if l.cost.known and l.cost.already_paid),
            "estimated": sum(l.cost.cash for l in real if l.cost.known and l.cost.status == ESTIMATE),
            "confirmed": sum(l.cost.cash for l in real if l.cost.known and l.cost.status != ESTIMATE),
            "unknown": [l.label for l in real if not l.cost.known]}
