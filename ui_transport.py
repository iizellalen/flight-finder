"""Transport page: manual train/bus prices & journeys, and public timetables from transport.data.gouv.fr."""
from __future__ import annotations

from datetime import date, datetime

import pandas as pd
import streamlit as st

from airports.airport_data import get_airport
from airports.geocoding import resolve_location
from api_helpers import parse_number
from models import GeoPoint, TransportEntry
from transport import datagouv
from transport.manual_prices import MODES, new_entry_id, validate_entry
from ui_common import hm


def entry_form(S, storage, e=None):
    eid = e.entry_id if e else "new"
    k = lambda n: f"tf_{eid}_{n}"
    kinds = ["Ticket price for a train/bus journey", "A whole journey (used directly by the ranking)"]
    kind_label = st.radio("What are you entering?", kinds, index=0 if (not e or e.kind == "price") else 1, key=k("kind"), horizontal=True)
    kind = "price" if kind_label == kinds[0] else "journey"
    with st.form(f"form_{eid}"):
        c1, c2, c3 = st.columns(3)
        mode = c1.selectbox("Transport type", list(MODES), index=list(MODES).index(e.mode) if e and e.mode in MODES else 0, key=k("mode"))
        operator = c2.text_input("Operator", e.operator if e else "", key=k("op"))
        dt = c3.date_input("Travel date", date.fromisoformat(e.date) if e and e.date else date.today(), key=k("date"))
        c4, c5, c6, c7 = st.columns(4)
        fr = c4.text_input("Departure station", e.from_station if e else "", key=k("from"))
        to = c5.text_input("Arrival station", e.to_station if e else "", key=k("to"))
        dep = c6.text_input("Departure time (optional, 08:30)", e.dep_time if e else "", key=k("dep"))
        arr = c7.text_input("Arrival time (optional)", e.arr_time if e else "", key=k("arr"))
        role, ap, direction = (e.role if e else ""), (e.airport if e else ""), (e.direction if e else "to_airport")
        if kind == "journey":
            j1, j2, j3 = st.columns(3)
            ap = j1.text_input("Airport it connects to (IATA code)", ap, key=k("ap"))
            role = "dep" if j2.selectbox("Which end of your trip?", ["Where I start", "My destination"], index=0 if role != "home" else 1, key=k("role")) == "Where I start" else "home"
            direction = "to_airport" if j3.selectbox("Direction", ["To the airport", "From the airport"], index=0 if direction == "to_airport" else 1, key=k("dir")) == "To the airport" else "from_airport"
        p1, p2, p3, p4 = st.columns(4)
        price = p1.text_input("Ticket price (empty = unknown)", ("" if not e or e.price is None else f"{e.price:g}"), key=k("price"))
        cur = p2.text_input("Currency", e.currency if e else "EUR", key=k("cur"))
        pax = p3.number_input("Passengers", 1, 9, e.passengers if e else S.passengers, key=k("pax"))
        per = p4.radio("The price is", ["per person", "for the whole group"], index=0 if not e or e.per_person else 1, key=k("per"))
        q1, q2, q3, q4 = st.columns(4)
        buy = q1.checkbox("Already purchased", e.purchased if e else False, key=k("buy"))
        paid = q2.text_input("Amount actually paid (if purchased)", ("" if not e or e.amount_paid is None else f"{e.amount_paid:g}"), key=k("paid"))
        refd = q3.selectbox("Refundable?", ["unknown", "yes", "no"], index=["unknown", "yes", "no"].index(e.refundable) if e else 0, key=k("ref"))
        conf = q4.checkbox("Price is confirmed (not an estimate)", e.confirmed if e else False, key=k("conf"))
        r1, r2 = st.columns(2)
        use = r1.checkbox("I intend to use this ticket", e.intend_to_use if e else True, key=k("use"))
        status = r2.selectbox("Status", ["active", "cancelled", "unused"], index=["active", "cancelled", "unused"].index(e.status) if e else 0, key=k("status"),
                              help="Cancelled or unused entries are ignored by the ranking but kept in your list.")
        notes = st.text_area("Notes", e.notes if e else "", key=k("notes"))
        go = st.form_submit_button("Save")
    if go:
        try:
            ne = TransportEntry(eid if e else new_entry_id(), kind, mode, operator.strip(), fr.strip(), to.strip(), dt.isoformat(), dep.strip(), arr.strip(),
                                parse_number(price), cur.strip().upper() or "EUR", int(pax), per == "per person", buy, refd, conf, use, status,
                                parse_number(paid) if buy else None, notes.strip(), role if kind == "journey" else "", ap.strip().upper() if kind == "journey" else "",
                                direction, e.linked_key if e else "", e.created_at if e else "")
            errs = validate_entry(ne)
            if errs:
                st.error(" ".join(errs))
            else:
                storage.save_entry(ne)
                st.success("Saved.")
                st.rerun()
        except ValueError as ex:
            st.error(str(ex))


def manual_tab(S, storage):
    st.caption("Free public data has timetables but not ticket prices, so you enter them here. Entries feed the same ranking as everything else: "
               "not-yet-bought tickets count as extra cash, bought non-refundable tickets count as already paid, unknown prices make a journey 'incomplete'.")
    entries = storage.list_entries()
    labels = {"➕ New entry": None}
    for e in entries:
        labels[f"{e.date} · {e.mode} {e.from_station}→{e.to_station} · {'purchased' if e.purchased else 'not bought'} ({e.entry_id[:4]})"] = e
    pick = st.selectbox("Add a new entry, or pick one to edit", list(labels), key="te_pick")
    e = labels[pick]
    entry_form(S, storage, e)
    if e and st.button("🗑 Delete this entry", key="te_del"):
        storage.delete_entry(e.entry_id)
        st.rerun()
    if entries:
        st.subheader("All entered prices and journeys")
        st.dataframe(pd.DataFrame([{"Entered": x.created_at[:16].replace("T", " "), "Kind": "Journey" if x.kind == "journey" else "Price", "Type": x.mode, "Operator": x.operator,
                                    "From": x.from_station, "To": x.to_station, "Date": x.date, "Time": x.dep_time, "Price": "unknown" if x.price is None else f"{x.price:g} {x.currency}",
                                    "Per": "person" if x.per_person else "group", "Pax": x.passengers, "Bought": "✅ purchased" if x.purchased else "to buy",
                                    "Refundable": x.refundable, "Price type": "confirmed" if x.confirmed else "estimate", "Status": x.status} for x in entries]),
                     hide_index=True, width="stretch")


def data_tab(S, storage):
    st.warning("transport.data.gouv.fr is a catalogue of open datasets, not a journey planner. Coverage and update frequency differ by network, not every operator is present, "
               "timetables contain no prices, and only DIRECT train/bus services are searched (no transfers). Real-time information is shown only when a fresh real-time feed exists.")
    st.checkbox("Use downloaded public timetables when ranking journeys", S.use_datagouv, key="tdg_use", on_change=lambda: setattr(S, "use_datagouv", st.session_state["tdg_use"]))
    S.use_datagouv = st.session_state["tdg_use"]
    st.subheader("1. Find a network in the catalogue")
    c1, c2 = st.columns([3, 1])
    q = c1.text_input("Search by network, operator or area (e.g. Lyon, TER, Île-de-France)", key="tdg_q")
    refresh = c2.button("Load / refresh catalogue", help="Downloads one large file (cached 24 h). Counted in your request log.")
    try:
        if refresh or "tdg_recs" not in st.session_state:
            if refresh or storage.cache_get("datagouv|catalogue"):
                recs, info = datagouv.load_catalogue(storage, S, force=refresh)
                st.session_state.tdg_recs, st.session_state.tdg_info = recs, info
        recs = st.session_state.get("tdg_recs")
        if recs is None:
            st.info("Click 'Load / refresh catalogue' to read the list of public-transport datasets.")
        else:
            info = st.session_state.tdg_info
            st.caption(f"{len(recs)} datasets with timetables · catalogue read {info['retrieved_at']} UTC" + (" (from cache)" if info["from_cache"] else ""))
            for d in datagouv.search_datasets(recs, q, 12):
                with st.container(border=True):
                    st.markdown(f"**{d['title']}** — {d['publisher']}")
                    st.caption(f"Areas: {', '.join(d['areas'][:6]) or 'n/a'} · dataset updated {d['updated'][:10]} · [page]({d['page_url']})")
                    rt = [r for r in d["resources"] if (r["format"] or "").lower().startswith("gtfs-rt")]
                    st.caption(f"Real-time feed listed: {'yes (GTFS-RT)' if rt else 'no GTFS-RT in this dataset'}")
                    for r in [r for r in d["resources"] if (r["format"] or "").lower() == "gtfs"][:3]:
                        if st.button(f"Download / update timetable: {r['title'][:50] or r['id']}", key=f"dl_{r['id']}"):
                            info_, msg = datagouv.ensure_feed(storage, S, d, r)
                            (st.success if info_ else st.error)(msg)
    except datagouv.DataGouvError as e:
        st.error(str(e))
    st.subheader("2. Timetables on this computer")
    feeds = datagouv.list_feeds(storage)
    if not feeds:
        st.caption("Nothing downloaded yet.")
    for f in feeds:
        level, msg = datagouv.freshness(f, S)
        with st.container(border=True):
            st.markdown(f"**{f.dataset_title}** {'🟢' if level == 'fresh' else '🟠'}")
            st.caption(f"{msg} · {f.n_stops} stops · {f.size / 1e6:.1f} MB · valid {f.valid_from or '?'} → {f.valid_to or '?'} · real-time feeds listed: {len(f.rt_urls)}")
            if st.button("Delete", key=f"fd_{f.resource_id}"):
                datagouv.delete_feed(storage, f.resource_id)
                st.rerun()
    st.subheader("3. Try it: direct trains/buses between your place and an airport")
    c1, c2, c3, c4 = st.columns(4)
    role = c1.selectbox("Around", ["Where I start", "My destination"], key="tt_role")
    iata = c2.text_input("Airport (IATA)", "", key="tt_iata").upper().strip()
    day = c3.date_input("Date", date.today(), key="tt_date")
    outbound = c4.selectbox("Direction", ["To the airport", "From the airport"], key="tt_dir") == "To the airport"
    if st.button("Look up connections", key="tt_go") and iata:
        ap = get_airport(iata)
        if not ap:
            st.error("Unknown airport code.")
        else:
            try:
                place = resolve_location(S, "dep" if role == "Where I start" else "home", storage)
                b = GeoPoint(float(ap["lat"]), float(ap["lon"]), iata)
                js, notes = datagouv.journeys_between(storage, S, *( (place, b) if outbound else (b, place)), day)
                datagouv.apply_realtime(storage, S, js)
                for n in notes:
                    st.info(n)
                if js:
                    st.dataframe(pd.DataFrame([{"Departs": f"{j['dep']:%H:%M}", "Arrives": f"{j['arr']:%H:%M}", "Type": j["mode"], "Operator": j["agency"], "Line": j["route"],
                                                "From": j["from_name"], "To": j["to_name"], "Minutes": round(j["minutes"]),
                                                "Real-time": ("no data" if not j.get("realtime") else f"delay {j['realtime']['delay_min']} min" + (" CANCELLED" if j["realtime"]["cancelled"] else ""))} for j in js[:40]]),
                                 hide_index=True, width="stretch")
                    st.caption("Add the price of the one you will take on the Details page of a journey, or in 'Manual prices & journeys'.")
            except Exception as e:
                st.error(f"Lookup failed: {e}")


def render(S, storage):
    st.title("🚆 Train & bus")
    t1, t2 = st.tabs(["💶 Transport Prices — Manual Entry", "🌍 Public timetables (transport.data.gouv.fr)"])
    with t1:
        manual_tab(S, storage)
    with t2:
        data_tab(S, storage)
