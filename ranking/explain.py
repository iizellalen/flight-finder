"""Plain-English explanations built ONLY from the real differences between the journeys being compared.
No generic sentences, no invented savings. Estimates and unknowns are always mentioned."""
from __future__ import annotations

from typing import Optional

RANKING_HELP = {
    "cheapest": "Shows how much extra money you actually need to pay.",
    "best": "Balances the money you spend against travel time and inconvenience.",
    "fastest": "Shows which option gets you to your final destination the earliest.",
}
EFFECTIVE_HELP = ("Effective cost = what you pay + the estimated value of your travel time + inconvenience. "
                  "It is a comparison tool, not a price: you will not be charged it.")


def eur(x: float) -> str:
    return f"€{x:,.0f}"


def dur(hours: float) -> str:
    m = int(round(abs(hours) * 60))
    h, mm = divmod(m, 60)
    if h and mm:
        return f"{h} h {mm:02d} min"
    return f"{h} h" if h else f"{mm} min"


def short_dur(hours: float) -> str:
    """Compact duration for big number tiles, which cut long text off ("8 h 16 min" became "8 h 16…"): "8h16", "45 min", "3h"."""
    m = int(round(abs(hours) * 60))
    h, mm = divmod(m, 60)
    if h and mm:
        return f"{h}h{mm:02d}"
    return f"{h}h" if h else f"{mm} min"


def route_name(sc) -> str:
    sl = sc.itinerary.slices
    return f"{sl[0].origin} → {sl[0].destination}" + (f" and back via {sl[1].origin} → {sl[1].destination}" if len(sl) > 1 else "")


def _uncertain(sc) -> bool:
    return (not sc.complete) or sc.details.get("estimated", 0) > 0


def risks(sc) -> list:
    """Real disadvantages of one journey (only things that are actually true for it)."""
    out = []
    if any(o.requires_self_transfer and sl.n_stops for o, sl in sc.itinerary.slice_refs):
        out.append("includes a separate-ticket connection, so you could miss your next flight if the first is delayed")
    if any(sl.overnight for sl in sc.itinerary.slices):
        out.append("includes an overnight layover")
    if any(sl.airport_change for sl in sc.itinerary.slices):
        out.append("requires changing airports during a connection")
    if any(sl.dep_local.hour < 6 for sl in sc.itinerary.slices):
        out.append("has a very early departure")
    if any(0 <= sl.arr_local.hour < 5 for sl in sc.itinerary.slices):
        out.append("lands in the middle of the night")
    if not sc.complete:
        out.append("has costs that are still unknown, so the real price is higher than shown")
    elif sc.details.get("estimated", 0) > 0:
        out.append(f"includes about {eur(sc.details['estimated'])} of estimated (not confirmed) costs")
    return out


def compare(sc, other, other_label: str) -> list:
    """Short phrases: how `sc` differs from `other` (money, time, connections, risks)."""
    ph = []
    dm = sc.actual_total - other.actual_total
    if abs(dm) < 1:
        ph.append("costs about the same")
    else:
        ph.append(f"costs {eur(abs(dm))} {'more' if dm > 0 else 'less'}")
    dh = sc.hours - other.hours
    if abs(dh) < 0.25:
        ph.append("takes about the same time")
    elif dh < 0:
        ph.append(f"gets you there {dur(dh)} earlier")
    else:
        ph.append(f"takes {dur(dh)} longer")
    dt = sc.n_transfers - other.n_transfers
    if dt:
        ph.append(f"has {abs(dt)} {'more' if dt > 0 else 'fewer'} connection{'s' if abs(dt) > 1 else ''}")
    skip = ("includes about", "has costs that are still unknown")  # covered by the 'estimated / unknown' caveat, not a real difference
    mine = {r for r in risks(sc) if not r.startswith(skip)}
    theirs = {r for r in risks(other) if not r.startswith(skip)}
    for r in sorted(mine - theirs):
        ph.append(r)
    for r in sorted(theirs - mine):
        ph.append(f"avoids a drawback of {other_label} (it {r})")
    return ph


def _join(ph: list) -> str:
    if len(ph) <= 1:
        return "".join(ph)
    return ", ".join(ph[:-1]) + " and " + ph[-1]


def _close(a, b, tol=10.0) -> bool:
    return abs(a.effective - b.effective) <= max(tol, 0.03 * max(a.effective, b.effective))


def worth_it(best, cheap, vot: float) -> Optional[str]:
    extra = best.actual_total - cheap.actual_total
    saved = (cheap.time_cost - best.time_cost) + (cheap.penalty_total - best.penalty_total)
    if extra > 1 and vot > 0 and saved >= extra:
        return f"At your time value, the time and hassle saved are worth about {eur(saved)}, more than the extra {eur(extra)}."
    return None


def recommend(rk, vot: float) -> dict:
    """{'best','cheapest','fastest','verdict'} sentences for the top journey of each ranking."""
    out = {}
    if not rk.best:
        return out
    best, cheap, fast = rk.best[0], rk.cheapest[0], rk.fastest[0]
    caveat = " (This comparison includes estimated or unknown amounts.)" if (_uncertain(best) or _uncertain(cheap)) else ""
    same = lambda a, b: a.itinerary.id == b.itinerary.id
    # ---- best overall
    if same(best, cheap) and same(best, fast):
        out["best"] = f"Recommended. This one journey is the cheapest ({eur(best.actual_total)}) and the fastest ({dur(best.hours)}), so there is no trade-off to make." + caveat
    elif same(best, cheap):
        out["best"] = f"Recommended. It is the cheapest option ({eur(best.actual_total)}) and also the best balance of money and time." + caveat
    else:
        ph = compare(best, cheap, "the cheapest option")
        s = f"Recommended. Compared with the cheapest option, this journey " + _join(ph) + "."
        w = worth_it(best, cheap, vot)
        out["best"] = s + (" " + w if w else "") + caveat
    # ---- cheapest
    if same(cheap, best):
        out["cheapest"] = f"This is the least expensive journey ({eur(cheap.actual_total)}), and it is also the recommended one."
    else:
        ph = compare(cheap, best, "the recommended journey")
        out["cheapest"] = f"This is the least expensive journey ({eur(cheap.actual_total)}). Compared with the recommended one it " + _join(ph[1:] or ph) + "." + \
            " Best for travellers on a tight budget who can spare the extra time."
    # ---- fastest
    if same(fast, best):
        out["fastest"] = "This is the fastest journey, and it is also the recommended one."
    else:
        dh, dm = best.hours - fast.hours, fast.actual_total - best.actual_total
        if dm > 1:
            out["fastest"] = f"This gets you there {dur(dh)} earlier than the recommended journey but costs {eur(dm)} more, so you are mainly paying for time and convenience."
        elif dm < -1:
            out["fastest"] = f"This gets you there {dur(dh)} earlier than the recommended journey and costs {eur(-dm)} less."
        else:
            out["fastest"] = f"This gets you there {dur(dh)} earlier than the recommended journey for about the same money."
        out["fastest"] += " Best for travellers who value arriving early."
    # ---- verdict (honesty about close calls)
    if len(rk.best) > 1 and _close(best, rk.best[1]):
        out["verdict"] = (f"There is no clear winner: the top two journeys differ by only {eur(abs(rk.best[1].effective - best.effective))} in effective cost. "
                          "Choose the one whose schedule suits you better.")
    return out


def why_this_rank(sc, kind: str, pos: int, top) -> str:
    """One or two sentences for any card in a ranking, based on the real differences to the #1 of that ranking."""
    if pos == 1:
        return {"cheapest": "The lowest extra cash of all valid journeys.", "best": "The best balance of money, time and inconvenience.",
                "fastest": "The shortest door-to-door travel time."}[kind]
    ph = compare(sc, top, "the top journey")
    return "Compared with #1, it " + _join(ph) + "."


def simple_breakdown(sc, vot: float) -> list:
    """Rows (label, amount text, explanation) for 'How was this calculated?'"""
    sec = {}
    for l in sc.lines:
        if l.optional or not l.cost.known or l.cost.already_paid:
            continue
        group = {"flight": "Flights", "access": "Ground transport (train, bus, taxi…)", "baggage": "Baggage", "seat": "Seats", "fees": "Fees",
                 "mandatory": "Compulsory charges", "accommodation": "Accommodation", "other": "Other"}.get(l.section, "Other")
        sec[group] = sec.get(group, 0.0) + l.cost.cash
    rows = [(k, eur(v), "") for k, v in sec.items() if v > 0.5]
    rows.append(("You pay (extra cash)", eur(sc.actual_total) + ("+" if not sc.complete else ""),
                 "Money you still need to spend." + ("" if sc.complete else " Some costs are unknown, so this is a minimum.")))
    if sc.already_paid:
        rows.append(("Already paid", eur(sc.already_paid), "Tickets you bought earlier and will use: not counted again."))
    if sc.details.get("estimated", 0) > 0.5:
        rows.append(("…of which estimated", eur(sc.details["estimated"]), "Approximate amounts, not confirmed prices."))
    rows.append(("Value of travel time", eur(sc.time_cost), f"{dur(sc.hours)} door to door at your time value (€{vot:g} per hour). Not money you pay."))
    rows.append(("Inconvenience", eur(sc.penalty_total), "Allowance for connections, overnight stays, early starts, risks… Not money you pay."))
    rows.append(("Effective cost", eur(sc.effective), EFFECTIVE_HELP))
    return rows
