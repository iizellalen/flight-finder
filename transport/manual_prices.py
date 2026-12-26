"""Manual train/bus prices and journeys: validation, safe matching to discovered journeys, and the accounting rules.
Accounting (never double counts, never turns unknown into zero):
  not purchased                      -> additional cash
  purchased, non-refundable/unknown  -> ALREADY PAID (not additional cash); its time and inconvenience still count
  purchased, refundable              -> counted as a cost (using it means not claiming the refund) + visible note
  cancelled / no longer used         -> ignored (the leg then needs another way, shown as unknown)
  price unknown                      -> MISSING (the journey total is incomplete)"""
from __future__ import annotations

import re
import unicodedata
import uuid
from datetime import date, datetime
from difflib import SequenceMatcher
from typing import Optional

from models import ESTIMATE, USER, Cost, GroundOption, TransportEntry

MODES = ("train", "bus")


def new_entry_id() -> str:
    return uuid.uuid4().hex[:12]


def norm(text: str) -> str:
    t = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    t = re.sub(r"\b(gare|station|stop|arret|terminal|de|du|la|le|les|des|d)\b", " ", t)
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def same_station(a: str, b: str) -> bool:
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return False
    if na == nb or sorted(na.split()) == sorted(nb.split()):
        return True
    return SequenceMatcher(None, na, nb).ratio() >= 0.88


def same_operator(a: str, b: str) -> Optional[bool]:
    """True/False, or None when one side did not give an operator."""
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return None
    return na == nb or na in nb or nb in na or SequenceMatcher(None, na, nb).ratio() >= 0.8


def _minutes(hhmm: str) -> Optional[int]:
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", (hhmm or "").strip())
    return int(m[1]) * 60 + int(m[2]) if m else None


def validate_entry(e: TransportEntry) -> list:
    errs = []
    if e.mode not in MODES:
        errs.append("Transport type must be Train or Bus.")
    if not e.from_station.strip() or not e.to_station.strip():
        errs.append("Departure and arrival stations are required.")
    try:
        date.fromisoformat(e.date)
    except ValueError:
        errs.append("Travel date must be a valid date.")
    for label, v in (("Departure time", e.dep_time), ("Arrival time", e.arr_time)):
        if v and _minutes(v) is None:
            errs.append(f"{label} must look like 08:30.")
    if e.price is not None and e.price < 0:
        errs.append("Price cannot be negative.")
    if e.amount_paid is not None and e.amount_paid < 0:
        errs.append("Amount paid cannot be negative.")
    if e.passengers < 1:
        errs.append("Number of passengers must be at least 1.")
    if not re.fullmatch(r"[A-Za-z]{3}", e.currency or ""):
        errs.append("Currency must be a 3-letter code such as EUR.")
    if e.kind == "journey" and (e.role not in ("dep", "home") or not re.fullmatch(r"[A-Za-z]{3}", e.airport or "")):
        errs.append("A manual journey must say which airport (IATA code) and which side of the trip it connects to.")
    if e.purchased and e.price is None and e.amount_paid is None:
        errs.append("A purchased ticket needs the price or the amount paid.")
    return errs


def is_usable(e: TransportEntry) -> bool:
    return e.status == "active" and not (e.purchased and not e.intend_to_use)


def entry_cost(e: TransportEntry, pax: int, fx) -> Cost:
    """Cost of using this ticket for `pax` passengers, following the accounting rules above."""
    label = f"{e.operator or e.mode} {e.from_station}→{e.to_station}"
    if e.purchased and e.amount_paid is not None:
        total, note_pax = e.amount_paid, ""
    elif e.price is not None:
        total = e.price * pax if e.per_person else e.price
        note_pax = "" if (e.per_person or e.passengers == pax) else f" (group price entered for {e.passengers} passenger(s), you travel {pax})"
    else:
        return Cost.missing(f"No price entered for {label}")
    eur = fx.to_eur(total, e.currency) if fx else (total if e.currency.upper() == "EUR" else None)
    if eur is None:
        return Cost.missing(f"No exchange rate for {e.currency} ({label})")
    sure = (e.confirmed or e.purchased) and not note_pax
    kind = "confirmed" if sure else "estimate"
    if e.purchased and e.refundable != "yes":
        extra = "" if e.refundable == "no" else " (refundability unknown: treated as non-refundable)"
        return Cost(eur, USER, f"Already paid ({label}){extra}: not counted as extra cash{note_pax}", already_paid=True, ref=e.entry_id)
    if e.purchased:
        return Cost(eur, USER, f"Already bought but refundable ({label}): counted as a cost because using it means not claiming the refund{note_pax}", ref=e.entry_id)
    return Cost(eur, USER if sure else ESTIMATE, f"Your {kind} price for {label}{note_pax}", ref=e.entry_id)


def match_price(entries: list, j: dict, on: date) -> tuple:
    """Find the price entry for a discovered journey `j` (needs a clear match). Returns (entry | None, explanation)."""
    for e in entries:
        if e.kind == "price" and is_usable(e) and e.linked_key and e.linked_key == j.get("key"):
            return e, "linked to this journey by you"
    best = []
    for e in entries:
        if e.kind != "price" or not is_usable(e) or e.date != on.isoformat():
            continue
        if j.get("mode") in MODES and e.mode != j["mode"]:
            continue
        if not (same_station(e.from_station, j["from_name"]) and same_station(e.to_station, j["to_name"])):
            continue
        op = same_operator(e.operator, j.get("agency", ""))
        if op is False:
            continue
        if e.dep_time:
            m = _minutes(e.dep_time)
            jd = j["dep"].hour * 60 + j["dep"].minute
            if m is None or abs(m - jd) > 5:
                continue
        best.append((e, "same stations, date" + (", operator" if op else "") + (", departure time" if e.dep_time else "") + ("" if op else "; operator not compared")))
    if not best:
        return None, "no price entered for these stations on this date"
    best.sort(key=lambda x: (not x[0].purchased, not x[0].confirmed, x[0].created_at), reverse=False)
    return best[0]


def journey_options(entries: list, role: str, iata: str, at: Optional[datetime], outbound: bool, pax: int, fx) -> list:
    """Manual journeys that connect this airport (usable by exactly the same ranking as discovered ones)."""
    out = []
    for e in entries:
        if e.kind != "journey" or not is_usable(e) or e.role != role or e.airport.upper() != iata.upper():
            continue
        if (e.direction == "to_airport") != outbound or (at is not None and e.date != at.date().isoformat()):
            continue
        a, b = _minutes(e.dep_time), _minutes(e.arr_time)
        minutes = None if a is None or b is None else (b - a) % 1440
        note = "Journey entered by you" + ("" if minutes is not None else " (times missing: duration unknown)")
        if at is not None and b is not None and a is not None:
            deadline = (at.hour * 60 + at.minute) if outbound else None
            if outbound and deadline is not None and b > deadline:
                note += "; ⚠️ arrives after your flight time"
        out.append(GroundOption(e.mode, minutes, None, entry_cost(e, pax, fx), 0, "manual journey", note, entry_id=e.entry_id,
                                detail={"from": e.from_station, "to": e.to_station, "dep": e.dep_time, "arr": e.arr_time, "operator": e.operator}))
    return out
