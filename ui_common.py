"""Shared Streamlit helpers (formatting, badges, ranking for the current search)."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from flight_engine.normalizer import apply_extras
from models import STATUS_LABEL, utcnow
from ranking.explain import dur
from ranking.ranking import run_ranking
from transport.costs import AccessResolver

BADGES = {"cheapest": "🏆 Cheapest", "best-overall": "⭐ Best overall", "fastest": "⚡ Fastest", "incomplete": "⚠️ Some costs unknown",
          "self-transfer": "🔀 Separate-ticket connection", "inconvenient": "😓 Inconvenient", "time-unknown": "⏱️ Ground time unknown",
          "demo": ":red[DEMO — FICTIONAL DATA]", "manual": "✍️ Manual offer", "live": "🟢 Live API", "has-paid": "💳 Includes tickets you already paid"}


def money(x, S=None) -> str:
    if x is None:
        return "Unknown"
    S = S or st.session_state.get("S")
    res = st.session_state.get("res")
    fx = res.fx if res else None
    if S is not None and S.currency != "EUR" and fx and fx.from_eur(1, S.currency):
        return f"{fx.from_eur(x, S.currency):,.0f} {S.currency}"
    return f"€{x:,.0f}"


def hm(minutes) -> str:
    return "?" if minutes is None else dur(minutes / 60)


def slice_line(sl) -> str:
    stops = "direct" if not sl.n_stops else f"{sl.n_stops} stop(s)" + (f" ({', '.join(hm(x) for x in sl.layovers)} layover)" if sl.layovers else " (layover unknown)")
    plus = (sl.arr_local.date() - sl.dep_local.date()).days
    return (f"**{sl.origin}** {sl.dep_local:%a %d %b %H:%M} → **{sl.destination}** {sl.arr_local:%H:%M}{f' (+{plus})' if plus > 0 else ''}"
            f" · {hm(sl.duration_min)} · {stops} · {sl.carrier} {sl.flight_numbers}")


def badges(sc) -> str:
    seen = []
    for f in sc.flags:
        if f in BADGES and BADGES[f] not in seen:
            seen.append(BADGES[f])
    return "  ".join(seen)


def freshness(o) -> str:
    age = (utcnow() - o.retrieved_at).total_seconds() / 60
    txt = f"{o.provider} · {o.kind.upper()} · price seen {o.retrieved_at:%d %b %H:%M} UTC ({age:.0f} min ago)"
    if o.from_cache:
        txt += " · 📦 from cache"
    if o.kind == "live" and age > 120:
        txt += " · ⚠️ possibly outdated: search again before relying on it"
    if o.price_status == "unverified":
        txt += " · price not verified"
    return txt


def lines_df(sc) -> pd.DataFrame:
    return pd.DataFrame([{"Item": l.label, "Amount": money(l.cost.amount) if l.cost.known else "Unknown",
                          "Type": "Optional (not added)" if l.optional else ("Already paid" if l.cost.already_paid else "You pay"),
                          "Status": STATUS_LABEL[l.cost.status], "Note": l.cost.note} for l in sc.lines])


def current_ranking(S, storage):
    """Ranks the current search with your current settings, manual prices and manual flight additions. No API call."""
    res = st.session_state.get("res")
    if not res:
        return None, None
    offers = apply_extras(res.offers, storage.get_extras())
    resolver = AccessResolver(S, res.points, storage, res.fx)
    return res, run_ranking(offers, resolver, S, res.fx)


def show_links(entry: dict) -> None:
    """Booking links fetched earlier (1 request each). Shown with their date: they may stop working after a while."""
    links = entry.get("links") or []
    if not links:
        st.info("No booking links were returned (the search id may have expired: search again).")
        return
    st.caption(f"Booking links fetched {entry.get('fetched_at', '?')} UTC — they may expire; prices are confirmed only on the booking site.")
    for l in links[:6]:
        url = str(l.get("url") or "")
        if url:
            st.link_button(f"{l.get('provider') or 'Booking site'} — {l.get('fare') or ''}", url if url.startswith("http") else "https://" + url)
