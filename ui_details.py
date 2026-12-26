"""Journey details page: flights, what you pay, ticket-cost check (baggage, fees, conditions), ground transport options, time and risks."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from api_helpers import parse_number
from flight_engine.base_provider import ProviderError
from flight_engine.ignav import IgnavProvider
from models import STATUS_LABEL, TransportEntry
from ranking.explain import EFFECTIVE_HELP, dur, short_dur, eur, recommend, risks, simple_breakdown
from ranking.saved import known_links, remember_links, snapshot
from transport.manual_prices import MODES, new_entry_id, validate_entry
from ui_common import badges, current_ranking, freshness, hm, lines_df, money, show_links, slice_line


def _yn(v) -> str:
    return "Unknown" if v is None else ("Yes" if v else "No")


def _count(v) -> str:
    return "Unknown (not stated by the source)" if v is None else (f"{v} included" if v else "Not included")


def ticket_check(S, storage, o, sc):
    st.markdown(f"**{o.provider} fare** — price seen {o.retrieved_at:%d %b %H:%M} UTC")
    rows = [("Advertised ticket price", f"{o.price:,.2f} {o.currency} for {o.passengers} passenger(s)"),
            ("Personal item", _count(o.personal_item_included)), ("Cabin bag", _count(o.cabin_bags_included) + (f" · fee {o.cabin_bag_fee} {o.currency}" if o.cabin_bag_fee is not None else "")),
            ("Checked bag", _count(o.checked_bags_included) + (f" · fee {o.checked_bag_fee} {o.currency}" if o.checked_bag_fee is not None else "")),
            ("Compulsory charges not in the fare", "None stated" if o.mandatory_charges is None else f"{o.mandatory_charges} {o.currency} {o.mandatory_note}"),
            ("Booking fee", "None stated" if o.booking_fee is None else f"{o.booking_fee} {o.currency}"),
            ("Refundable", _yn(o.refundable)), ("Changes", o.change_policy or "Unknown"),
            ("Cancellation fee", "Unknown" if o.cancellation_fee is None else f"{o.cancellation_fee} {o.currency}"),
            ("Optional extras (not added)", ", ".join(f"{x.get('label')} {x.get('amount')}" for x in o.optional_extras) or "None listed")]
    st.dataframe(pd.DataFrame(rows, columns=["Item", "What the source says"]), hide_index=True, width="stretch")
    lines = [l for l in sc.lines if l.section in ("baggage", "mandatory", "seat", "fees")]
    if lines:
        st.caption("Counted in your total because of your preferences: " + "; ".join(
            f"{l.label} ({'unknown' if not l.cost.known else eur(l.cost.cash)}, {STATUS_LABEL[l.cost.status]})" for l in lines))
    else:
        st.caption("No extra baggage/fee cost is counted (you did not require any, or they are included).")
    with st.expander("Add information the source did not give (stays saved, never overwritten by a new search)"):
        with st.form(f"extras_{o.offer_id}"):
            c1, c2, c3 = st.columns(3)
            f = {"checked_bags_included": c1.text_input("Checked bags included", key=f"x1_{o.offer_id}", placeholder="number"),
                 "cabin_bags_included": c2.text_input("Cabin bags included", key=f"x2_{o.offer_id}", placeholder="number"),
                 "personal_item_included": c3.text_input("Personal item included", key=f"x3_{o.offer_id}", placeholder="0 or 1"),
                 "checked_bag_fee": c1.text_input(f"Checked bag fee ({o.currency}, per bag per direction)", key=f"x4_{o.offer_id}"),
                 "cabin_bag_fee": c2.text_input("Cabin bag fee", key=f"x5_{o.offer_id}"),
                 "mandatory_charges": c3.text_input("Compulsory extra charges (total)", key=f"x6_{o.offer_id}"),
                 "other_costs": c1.text_input("Any other cost (total)", key=f"x7_{o.offer_id}"),
                 "cancellation_fee": c2.text_input("Cancellation fee", key=f"x8_{o.offer_id}")}
            ref = c3.selectbox("Refundable?", ["unknown", "yes", "no"], key=f"x9_{o.offer_id}")
            pol = st.text_input("Change conditions (free text)", key=f"x10_{o.offer_id}")
            go = st.form_submit_button("Save my additions")
        if go:
            try:
                data = storage.get_extras().get(o.signature(), {})
                for k, v in f.items():
                    n = parse_number(v, integer=k.endswith("included"))
                    if n is not None:
                        data[k] = n
                if ref != "unknown":
                    data["refundable"] = ref == "yes"
                if pol.strip():
                    data["change_policy"] = pol.strip()
                storage.set_extras(o.signature(), data)
                st.rerun()
            except ValueError as e:
                st.error(str(e))
        if o.signature() in storage.get_extras() and st.button("Remove my additions for this flight", key=f"xr_{o.offer_id}"):
            storage.delete_extras(o.signature())
            st.rerun()


def price_form(S, storage, leg, opt, idx):
    d = opt.detail
    with st.form(f"pf_{leg.role}_{leg.iata}_{idx}_{d.get('key', '')[-12:]}"):
        st.markdown("**Add my ticket price for this journey** (stations, date and time are filled in for you)")
        c1, c2, c3 = st.columns(3)
        price = c1.text_input("Ticket price", key=f"pfp_{leg.role}{leg.iata}{idx}")
        cur = c2.text_input("Currency", "EUR", key=f"pfc_{leg.role}{leg.iata}{idx}")
        per = c3.radio("Price is", ["per person", "for the whole group"], key=f"pfg_{leg.role}{leg.iata}{idx}", horizontal=True)
        c4, c5, c6 = st.columns(3)
        conf = c4.checkbox("Price is confirmed", key=f"pfk_{leg.role}{leg.iata}{idx}")
        buy = c5.checkbox("Already purchased", key=f"pfb_{leg.role}{leg.iata}{idx}")
        refd = c6.selectbox("Refundable?", ["unknown", "yes", "no"], key=f"pfr_{leg.role}{leg.iata}{idx}")
        go = st.form_submit_button("Save price")
    if go:
        try:
            p = parse_number(price)
            e = TransportEntry(new_entry_id(), "price", d.get("mode") if d.get("mode") in MODES else (opt.mode if opt.mode in MODES else "train"),
                               d.get("operator", ""), d.get("from", ""), d.get("to", ""), d.get("date", ""), d.get("dep", ""), d.get("arr", ""), p, cur.strip().upper(),
                               S.passengers, per == "per person", buy, refd, conf, True, "active", None, "", "", "", "to_airport", d.get("key", ""))
            errs = validate_entry(e)
            if p is None:
                errs.append("Enter a price (or leave the journey without a price: it stays 'unknown').")
            if errs:
                st.error(" ".join(errs))
            else:
                storage.save_entry(e)
                st.rerun()
        except ValueError as ex:
            st.error(str(ex))


def ground_section(S, storage, sc):
    st.subheader("Ground transport")
    st.caption("Train/bus timetables come from transport.data.gouv.fr (if you downloaded one) and contain NO prices: enter yours so they count in the ranking.")
    for i, (a, b) in enumerate(sc.legs):
        for leg in (a, b):
            if leg.reference:
                st.markdown(f"**{leg.iata}** — free by your 'reference airport' setting.")
                continue
            chosen = leg.option
            st.markdown(f"**{leg.iata}** ({'start' if leg.role == 'dep' else 'destination'} side) — used: "
                        + (f"{chosen.mode}, {hm(chosen.minutes)}, " + (f"{money(chosen.cost.cash)}" if chosen.cost.known else "price unknown") if chosen else "no data"))
            if leg.note:
                st.caption("ℹ️ " + leg.note)
            if leg.alternatives:
                st.dataframe(pd.DataFrame([{"Option": o.mode + (" ✔ used" if o is chosen else ""), "Time": hm(o.minutes),
                                            "Price": money(o.cost.cash) if o.cost.known else "Unknown", "Price type": STATUS_LABEL[o.cost.status] + (" · already paid" if o.cost.already_paid else ""),
                                            "Source": o.source, "Details": o.note} for o in leg.alternatives]), hide_index=True, width="stretch")
                for j, o in enumerate(leg.alternatives):
                    if o.detail.get("key") and not o.cost.known:
                        price_form(S, storage, leg, o, f"{i}{j}")


def render(S, storage, w, goto, pages):
    st.title("🧾 Journey details")
    res, rk = current_ranking(S, storage)
    if not res:
        st.info("Run a search first.")
        return
    pool = {sc.itinerary.id: sc for lst in (rk.best, rk.cheapest, rk.fastest) for sc in lst}
    if not pool:
        st.info("No journeys to show.")
        return
    ids = list(pool)
    sel = st.session_state.get("selected") if st.session_state.get("selected") in pool else ids[0]
    sid = st.selectbox("Journey", ids, index=ids.index(sel), format_func=lambda i: f"{' / '.join(f'{s.origin}→{s.destination}' for s in pool[i].itinerary.slices)} · you pay {money(pool[i].actual_total)} · effective {money(pool[i].effective)}")
    sc = pool[sid]
    st.markdown(badges(sc))
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("You pay", money(sc.actual_total) + ("+" if not sc.complete else ""))
    m2.metric("Already paid", money(sc.already_paid))
    m3.metric("Door to door", short_dur(sc.hours), help=dur(sc.hours))
    m4.metric("Effective cost", money(sc.effective), help=EFFECTIVE_HELP)
    rs = risks(sc)
    if rs:
        st.warning("This journey " + "; ".join(rs) + ".")
    st.subheader("Flights")
    for o in sc.itinerary.offers:
        for sl in o.slices:
            st.markdown(slice_line(sl))
            if sl.segments:
                st.dataframe(pd.DataFrame([{"Flight": f"{g.carrier_code}{g.flight_number}", "From": g.dep_airport, "Departs": g.dep_local, "To": g.arr_airport,
                                            "Arrives": g.arr_local, "Duration": hm(g.duration_min)} for g in sg] if (sg := sl.segments) else []), hide_index=True, width="stretch")
    st.subheader("What you pay")
    st.dataframe(pd.DataFrame(simple_breakdown(sc, S.value_of_time), columns=["Item", "Amount", "What it means"]), hide_index=True, width="stretch")
    if st.checkbox("Show every cost line", key="det_all"):
        st.dataframe(lines_df(sc), hide_index=True, width="stretch")
    st.subheader("Ticket cost check")
    for o in sc.itinerary.offers:
        ticket_check(S, storage, o, sc)
    ground_section(S, storage, sc)
    st.subheader("Time and inconvenience")
    for sl, t in zip(sc.itinerary.slices, sc.slice_times):
        st.write(f"**{sl.origin}→{sl.destination}**: {dur(t['total_min'] / 60)} door to door — " + ", ".join(f"{k} {hm(v)}" for k, v in t["parts"].items() if v))
    if sc.penalties:
        st.dataframe(pd.DataFrame([{"Inconvenience": p.label, "Allowance": money(p.amount), "Why": p.why} for p in sc.penalties]), hide_index=True, width="stretch")
    else:
        st.caption("No inconvenience allowance applies.")
    st.subheader("Source and freshness")
    for o in sc.itinerary.offers:
        st.write(freshness(o))
        st.caption(f"Price status: {o.price_status} · expiry: {o.expires_at or 'not provided by the source (confirm on the booking page)'} · {o.fare_conditions or 'fare conditions not provided'}")
        for n in o.notes:
            st.caption("• " + n)
        if o.booking_url:
            st.link_button("Open booking link", o.booking_url if o.booking_url.startswith("http") else "https://" + o.booking_url)
        elif o.provider == "ignav" and o.provider_ref:
            got = known_links(storage, [o]).get(o.offer_id)
            if got is None and st.button("🔗 Get booking links (uses 1 request)", key=f"bk{o.offer_id}"):
                try:
                    got = remember_links(storage, o, IgnavProvider(S, storage).booking_links(o.provider_ref))
                except ProviderError as e:
                    st.error(str(e))
            if got is not None:
                show_links(got)
        elif o.kind == "demo":
            st.info("🧪 Demo offer: made-up data for trying the app, so there is nothing to book. Turn on the live flight API or import your own offers for real prices.")
    st.subheader("Save this journey")
    name = st.text_input("Name", " / ".join(f"{s.origin}→{s.destination} {s.dep_local:%d %b}" for s in sc.itinerary.slices), key="save_name_det")
    if st.button("💾 Save journey", key="save_det"):
        storage.save_itinerary(name, snapshot(sc, res, S, name, fetched_links=known_links(storage, sc.itinerary.offers)))
        st.success("Saved. Open 'Saved' in the menu to compare or update it.")
