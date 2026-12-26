"""Saved itineraries: re-open, update segment status (purchased / cancelled ...), refresh flight prices, compare 2-5 side by side."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from flight_engine.fx import get_fx
from ranking.explain import EFFECTIVE_HELP, dur, short_dur, eur, risks
from ranking.saved import STATUS_LABEL, STATUSES, comparison_table, price_age, refresh_flights, rescore
from ui_common import freshness, lines_df, money, show_links, slice_line
from api_helpers import parse_number


def _open(S, storage, sid, name, fx):
    p = storage.get_itinerary(sid)
    sc = rescore(p, S, fx)
    st.caption(f"Saved {p['saved_at']} UTC · {p['dep_label'][:40]} → {p['home_label'][:40]}")
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("You pay", money(sc.actual_total) + ("+" if not sc.complete else ""))
    m2.metric("Already paid", money(sc.already_paid))
    m3.metric("Door to door", short_dur(sc.hours), help=dur(sc.hours))
    m4.metric("Effective cost", money(sc.effective), help=EFFECTIVE_HELP)
    rs = risks(sc)
    if rs:
        st.warning("This journey " + "; ".join(rs) + ".")
    for sl in sc.itinerary.slices:
        st.markdown(slice_line(sl))
    st.subheader("Are these prices still current?")
    for o, age, old in price_age(p):
        st.write(("⚠️ " if old else "") + freshness(o) + ("  — **may be outdated**" if old else ""))
    b1, b2 = st.columns(2)
    if b1.button("🔄 Refresh flight prices (uses requests)", key=f"rf_{sid}", help="Only live flight prices change. Your manual prices, statuses and notes are kept."):
        p, msgs = refresh_flights(p, S, storage)
        storage.save_itinerary(name, p, sid)
        for m in msgs:
            st.info(m)
        st.rerun()
    if b2.button("🗑 Delete this saved journey", key=f"del_{sid}"):
        storage.delete_itinerary(sid)
        st.rerun()
    for m in p.get("messages", []):
        st.caption("Last refresh: " + m)
    fetched = p.get("fetched_links") or {}
    if fetched or p.get("booking_links"):
        st.subheader("Booking links")
        for url in (p.get("booking_links") or {}).values():
            st.link_button("Open booking link", url if url.startswith("http") else "https://" + url)
        for entry in fetched.values():
            show_links(entry)
    st.subheader("Segments: what is already booked?")
    st.caption("Mark each part of the journey. Already-purchased non-refundable tickets are not counted again as extra cash; refundable ones stay visible as a cost.")
    segs = p.get("segments") or {}
    with st.form(f"seg_{sid}"):
        new = {}
        for l in sc.lines:
            if not l.key:
                continue
            cur = segs.get(l.key, {})
            st.markdown(f"**{l.label}** — {money(l.cost.amount) if l.cost.known else 'price unknown'}")
            c1, c2, c3, c4 = st.columns(4)
            status = c1.selectbox("Status", STATUSES, index=STATUSES.index(cur.get("status", "not_booked")), format_func=STATUS_LABEL.get, key=f"st_{sid}_{l.key}")
            paid = c2.text_input("Amount paid (€)", "" if cur.get("amount_paid") is None else f"{cur['amount_paid']:g}", key=f"pd_{sid}_{l.key}")
            ref = c3.selectbox("Refundable?", ["unknown", "yes", "no"], index=["unknown", "yes", "no"].index(cur.get("refundable", "unknown")), key=f"rfd_{sid}_{l.key}")
            use = c4.checkbox("I intend to use it", cur.get("intend", True), key=f"use_{sid}_{l.key}")
            new[l.key] = (status, paid, ref, use)
        if st.form_submit_button("Save statuses and recalculate"):
            try:
                out = {}
                for k, (status, paid, ref, use) in new.items():
                    if status != "not_booked":
                        out[k] = {"status": status, "amount_paid": parse_number(paid), "refundable": ref, "intend": use}
                p["segments"] = out
                storage.save_itinerary(name, p, sid)
                st.rerun()
            except ValueError as e:
                st.error(str(e))
    with st.expander("Cost lines"):
        st.dataframe(lines_df(sc), hide_index=True, width="stretch")


def render(S, storage):
    st.title("💾 Saved journeys")
    items = storage.list_itineraries()
    if not items:
        st.info("Nothing saved yet. Use the 💾 Save button on a result.")
        return
    fx = get_fx(storage, S.fx_manual)
    names = {f"{n} (saved {c[:10]})": (i, n) for i, n, c, u in items}
    t1, t2 = st.tabs(["Open one", "Compare side by side (2–5)"])
    with t1:
        pick = st.selectbox("Saved journey", list(names), key="sv_pick")
        sid, name = names[pick]
        _open(S, storage, sid, name, fx)
    with t2:
        chosen = st.multiselect("Choose 2 to 5 journeys", list(names), max_selections=5, key="sv_cmp")
        if len(chosen) < 2:
            st.info("Pick at least two saved journeys.")
        else:
            rows = []
            for c in chosen:
                sid, name = names[c]
                p = storage.get_itinerary(sid)
                rows.append((name[:28] + f" #{sid}", rescore(p, S, fx), p))
            df, differs = comparison_table(rows)
            st.dataframe(df, width="stretch")
            st.caption("✅ marks the best value in a row where the journeys differ. Rows that differ: " + ", ".join(differs) + ". "
                       "No single score hides the disadvantages: check connections, unknown expenses and baggage too.")
            st.caption("Prices shown are those saved with each journey (see their ages on the 'Open one' tab).")
