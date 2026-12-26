"""Airport selection rules shared by discovery, the search engine and the ranking engine:
parsing user-typed airport codes, exclusions (per side of the journey) and offer filtering.

Sides: "dep"  = around where you START (outbound departure airport, and the return arrival airport)
       "home" = around where you are GOING (outbound arrival airport, and the return departure airport)"""
from __future__ import annotations

import re


def parse_codes(text_or_list) -> list:
    """'lys, GVA;cmn' -> ['LYS', 'GVA', 'CMN'] (3-letter codes only, de-duplicated, order kept)."""
    if not text_or_list:
        return []
    items = re.split(r"[,\s;/]+", text_or_list) if isinstance(text_or_list, str) else list(text_or_list)
    out = []
    for it in items:
        c = str(it).strip().upper()
        if re.fullmatch(r"[A-Z]{3}", c) and c not in out:
            out.append(c)
    return out


def reference_codes(s, role: str) -> list:
    return parse_codes(s.ref_dep_airport if role == "dep" else s.ref_home_airport)


def excluded_codes(s, role: str) -> set:
    return set(parse_codes(s.excluded_dep_airports if role == "dep" else s.excluded_home_airports))


def slice_roles(i: int) -> tuple:
    """(role of the origin airport, role of the destination airport) for slice number i of an itinerary."""
    return ("dep", "home") if i % 2 == 0 else ("home", "dep")


def first_excluded_airport(slices: list, s):
    """Returns the first excluded airport code used by these slices (or None)."""
    ex = {"dep": excluded_codes(s, "dep"), "home": excluded_codes(s, "home")}
    for i, sl in enumerate(slices):
        for role, code in zip(slice_roles(i), (sl.origin, sl.destination)):
            if code.upper() in ex[role]:
                return code.upper()
    return None


def drop_excluded_offers(offers: list, s) -> tuple:
    """(kept_offers, number_removed). Safety net for offers that did not come from our own searches (manual CSV, demo)."""
    kept = [o for o in offers if first_excluded_airport(o.slices, s) is None] if offers else []
    return kept, len(offers) - len(kept)
