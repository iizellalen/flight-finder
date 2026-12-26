"""Normalisation: provider JSON / CSV rows -> FlightOffer, plus de-duplication."""
from __future__ import annotations

import csv
import hashlib
import io
from datetime import datetime
from typing import Optional

from models import FlightOffer, Segment, Slice, utcnow

# ---------------------------------------------------------------- Ignav
def ignav_leg_to_slice(leg: dict) -> Slice:
    segs = [Segment(g.get("marketing_carrier_code") or "", g.get("operating_carrier_name") or "", str(g.get("flight_number") or ""),
                    g["departure_airport"], g["arrival_airport"], datetime.fromisoformat(g["departure_time_local"]),
                    datetime.fromisoformat(g["arrival_time_local"]), g.get("duration_minutes")) for g in leg["segments"]]
    layovers, overnight, change = [], False, False
    for a, b in zip(segs, segs[1:]):
        lay = max(0, int((b.dep_local - a.arr_local).total_seconds() // 60))  # both are local to the SAME airport => valid
        layovers.append(lay)
        change |= a.arr_airport != b.dep_airport
        overnight |= a.arr_local.date() != b.dep_local.date() or lay >= 480
    dur = leg.get("duration_minutes") or (sum(s.duration_min or 0 for s in segs) + sum(layovers))
    return Slice(segs[0].dep_airport, segs[-1].arr_airport, segs[0].dep_local, segs[-1].arr_local, int(dur), len(segs) - 1, layovers,
                 overnight, change, leg.get("carrier") or segs[0].carrier_name, "/".join(f"{s.carrier_code}{s.flight_number}" for s in segs), segs)


def ignav_to_offers(resp: dict, req, retrieved_at: Optional[datetime] = None) -> list:
    """`req.passengers` > 1: we searched with adults=1 and multiply (assumes identical adult fares; flagged in notes)."""
    out = []
    obs = resp.get("observed_at")
    when = datetime.fromisoformat(obs.replace("Z", "")) if obs else (retrieved_at or utcnow())
    for it in resp.get("itineraries", []):
        pr = it.get("price") or {}
        if not pr.get("amount"):  # docs: amount 0 with empty segments is a placeholder, never a fare
            continue
        slices = [ignav_leg_to_slice(it["outbound"])] + ([ignav_leg_to_slice(it["inbound"])] if it.get("inbound") else [])
        bags = it.get("bags") or {}
        notes = [f"Price per adult x {req.passengers} (assumes identical fares for all passengers)."] if req.passengers > 1 else []
        if pr.get("status") != "verified":
            notes.append("Ignav marks this price UNVERIFIED: confirm on the booking page.")
        oid = hashlib.sha1((it.get("ignav_id", "") + str(pr["amount"]) + req.cache_key("ignav")).encode()).hexdigest()[:14]
        out.append(FlightOffer(oid, "ignav", "live", slices, float(pr["amount"]) * req.passengers, pr.get("currency", "USD"),
                               req.passengers, it.get("cabin_class", req.cabin), req.direction,
                               "verified" if pr.get("status") == "verified" else "unverified",
                               bags.get("checked"), bags.get("carry_on"), requires_self_transfer=bool(it.get("requires_self_transfer")),
                               provider_ref=it.get("ignav_id"), retrieved_at=when, notes=notes,
                               fare_conditions="Not provided by this API (check the airline's fare rules)."))
    return out


# ---------------------------------------------------------------- CSV (manual offers)
COLS = ["offer_label", "direction", "price_total_all_passengers", "currency", "passengers", "cabin"]
LEG = ["origin", "destination", "depart_local", "arrive_local", "duration_min", "stops", "layover_total_min",
       "longest_layover_min", "overnight_layover", "airport_change", "carrier", "flight_numbers"]
CSV_COLUMNS = COLS + ["out_" + c for c in LEG] + ["ret_" + c for c in LEG] + [
    "self_transfer", "checked_bags_included", "cabin_bags_included", "checked_bag_fee", "seat_fee", "booking_fee",
    "accommodation_cost", "other_costs", "booking_url", "fare_conditions", "notes",
    "personal_item_included", "cabin_bag_fee", "mandatory_charges", "refundable", "change_policy", "cancellation_fee"]


def csv_template() -> str:
    ex = {c: "" for c in CSV_COLUMNS}
    ex.update({"offer_label": "EXAMPLE-DELETE-ME", "direction": "out", "price_total_all_passengers": "100", "currency": "EUR",
               "passengers": "1", "cabin": "economy", "out_origin": "AAA", "out_destination": "BBB",
               "out_depart_local": "2026-12-01 08:30", "out_arrive_local": "2026-12-01 11:45", "out_duration_min": "195",
               "out_stops": "0", "out_carrier": "Example Air", "out_flight_numbers": "EX123", "checked_bags_included": "0",
               "cabin_bags_included": "1", "notes": "Rows labelled EXAMPLE* are ignored on import. direction=in => one-way B->A."})
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=CSV_COLUMNS)
    w.writeheader()
    w.writerow(ex)
    return buf.getvalue()


def _f(v) -> Optional[float]:
    v = (v or "").strip().replace(",", ".") if isinstance(v, str) else v
    return None if v in ("", None) else float(v)


def _i(v) -> Optional[int]:
    x = _f(v)
    return None if x is None else int(x)


def _b(v) -> bool:
    return str(v or "").strip().lower() in ("1", "true", "yes", "y", "oui")


def _dt(v: str) -> datetime:
    return datetime.fromisoformat(v.strip().replace("/", "-").replace("T", " "))


def _row_slice(r: dict, p: str) -> Optional[Slice]:
    if not (r.get(p + "origin") or "").strip():
        return None
    dep, arr = _dt(r[p + "depart_local"]), _dt(r[p + "arrive_local"])
    dur = _i(r.get(p + "duration_min")) or int((arr - dep).total_seconds() // 60)  # same-time-zone assumption if blank
    stops = _i(r.get(p + "stops")) or 0
    total, longest = _i(r.get(p + "layover_total_min")), _i(r.get(p + "longest_layover_min"))
    lay = []
    if stops and total is not None:
        lay = [total // stops] * stops
        if longest is not None:
            lay[0] = longest
            if stops > 1:
                lay[1:] = [max(0, (total - longest)) // (stops - 1)] * (stops - 1)
    overnight = _b(r.get(p + "overnight_layover")) or any(x >= 480 for x in lay)
    return Slice(r[p + "origin"].strip().upper(), r[p + "destination"].strip().upper(), dep, arr, dur, stops, lay, overnight,
                 _b(r.get(p + "airport_change")), (r.get(p + "carrier") or "").strip(), (r.get(p + "flight_numbers") or "").strip())


def parse_csv(text: str) -> tuple:
    """Returns (offers, errors). Every row becomes a FlightOffer(kind='manual'); bad rows are reported, never guessed."""
    offers, errors = [], []
    for n, r in enumerate(csv.DictReader(io.StringIO(text)), start=2):
        label = (r.get("offer_label") or "").strip()
        if label.upper().startswith("EXAMPLE"):
            continue
        try:
            out, ret = _row_slice(r, "out_"), _row_slice(r, "ret_")
            if out is None:
                raise ValueError("out_origin is required")
            price = _f(r.get("price_total_all_passengers"))
            if price is None:
                raise ValueError("price_total_all_passengers is required")
            direction = (r.get("direction") or "out").strip().lower()
            notes = ["Manual offer: price entered by you; verify before booking."]
            if not (r.get("out_duration_min") or "").strip():
                notes.append("Duration computed from local times (assumes same time zone).")
            if (_i(r.get("out_stops")) or 0) > 0 and not out.layovers:
                notes.append("Layover durations not provided.")
            oid = hashlib.sha1((label + text[:0] + str(n) + str(price) + out.dep_local.isoformat()).encode()).hexdigest()[:14]
            offers.append(FlightOffer(
                oid, "manual-csv", "manual", [out] + ([ret] if ret else []), price, (r.get("currency") or "EUR").strip().upper(),
                _i(r.get("passengers")) or 1, (r.get("cabin") or "economy").strip(), direction if not ret else "out", "user",
                _i(r.get("checked_bags_included")), _i(r.get("cabin_bags_included")), _f(r.get("checked_bag_fee")), _f(r.get("seat_fee")),
                _f(r.get("booking_fee")), _f(r.get("accommodation_cost")), _f(r.get("other_costs")), _b(r.get("self_transfer")),
                (r.get("booking_url") or "").strip() or None, label or None, (r.get("fare_conditions") or "").strip(), utcnow(),
                None, False, notes + ([r["notes"]] if (r.get("notes") or "").strip() else []),
                personal_item_included=_i(r.get("personal_item_included")), cabin_bag_fee=_f(r.get("cabin_bag_fee")),
                mandatory_charges=_f(r.get("mandatory_charges")),
                refundable=(None if (r.get("refundable") or "").strip() == "" else _b(r.get("refundable"))),
                change_policy=(r.get("change_policy") or "").strip(), cancellation_fee=_f(r.get("cancellation_fee"))))
        except Exception as e:  # report row, keep going
            errors.append(f"Line {n}: {e}")
    return offers, errors


# ---------------------------------------------------------------- de-duplication
_KIND_ORDER = {"live": 0, "manual": 1, "demo": 2}


def dedupe_offers(offers: list, fx) -> list:
    """Same flights + cabin + passengers => keep the cheapest (EUR); ties prefer live > manual > demo."""
    best = {}
    for o in offers:
        p = fx.to_eur(o.price, o.currency)
        key = o.signature()
        rank = (p is None, p if p is not None else 0, _KIND_ORDER.get(o.kind, 9))
        if key not in best or rank < best[key][0]:
            best[key] = (rank, o)
    return [v[1] for v in best.values()]


# ---------------------------------------------------------------- manual additions to any offer (stored by flight signature)
EXTRA_FIELDS = ("checked_bags_included", "cabin_bags_included", "personal_item_included", "checked_bag_fee", "cabin_bag_fee", "seat_fee",
                "booking_fee", "mandatory_charges", "other_costs", "cancellation_fee", "refundable", "change_policy")


def apply_extras(offers: list, extras: dict) -> list:
    """Returns copies of the offers with YOUR manual additions applied (only fields you filled; the source data is never erased)."""
    import dataclasses

    out = []
    for o in offers:
        e = extras.get(o.signature())
        if not e:
            out.append(o)
            continue
        changes = {k: e[k] for k in EXTRA_FIELDS if e.get(k) not in (None, "")}
        note = "Manual data added by you: " + ", ".join(changes) if changes else ""
        out.append(dataclasses.replace(o, **changes, notes=list(o.notes) + ([note] if note else [])))
    return out
