"""Results page: a plain-English summary first, details on demand."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from airports.discovery import CATEGORY_LABEL
from engine import airport_report
from ranking.dategrid import build_grid, date_axes
from ranking.explain import EFFECTIVE_HELP, RANKING_HELP, dur, short_dur, eur, recommend, risks, simple_breakdown, why_this_rank
from ranking.fatigue_model import COMFORT_MULT
from ranking.saved import known_links, snapshot
from models import STATUS_LABEL
from ui_common import badges, current_ranking, freshness, lines_df, money, slice_line


def _route(sc) -> str:
    return " / ".join(f"{s.origin}→{s.destination} {s.dep_local:%d %b}" for s in sc.itinerary.slices)


def card(S, storage, res, sc, kind: str, pos: int, top: list, goto, pages):
    with st.container(border=True):
        st.markdown(f"**#{pos}**  {badges(sc)}")
        for sl in sc.itinerary.slices:
            st.markdown(slice_line(sl))
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("You pay", money(sc.actual_total) + ("+" if not sc.complete else ""), help="Extra cash you still need to spend (a + means some costs are still unknown).")
        if sc.already_paid:
            c1.caption(f"Already paid: {money(sc.already_paid)}")
        c2.metric("Door to door", short_dur(sc.hours), help=f"{dur(sc.hours)} from leaving your place to arriving at your destination.")
        c3.metric("Connections", sc.n_transfers)
        c4.metric("Effective cost", money(sc.effective), help=EFFECTIVE_HELP)
        st.write(why_this_rank(sc, kind, pos, top[0]))
        rs = risks(sc)
        if rs:
            st.caption("⚠️ This journey " + "; ".join(rs) + ".")
        st.caption(freshness(sc.itinerary.offers[0]))
        b1, b2, _ = st.columns([1, 1, 4])
        if b1.button("Details", key=f"d_{kind}_{sc.itinerary.id}"):
            st.session_state.selected = sc.itinerary.id
            goto(pages["details"])
        if b2.button("💾 Save", key=f"s_{kind}_{sc.itinerary.id}", help="Save this journey to compare it later"):
            storage.save_itinerary(f"{_route(sc)} ({sc.itinerary.id[:4]})", snapshot(sc, res, S, _route(sc), fetched_links=known_links(storage, sc.itinerary.offers)))
            st.toast("Saved. Open 'Saved' in the menu to compare.")
        with st.expander("How was this calculated?"):
            st.dataframe(pd.DataFrame(simple_breakdown(sc, S.value_of_time), columns=["Item", "Amount", "What it means"]), hide_index=True, width="stretch")
            st.caption(f"Your actual additional spending is {money(sc.actual_total)}. The remaining {money(max(0.0, sc.effective - sc.actual_total))} "
                       "represents the estimated value of your travel time and inconvenience. It is not money you will actually pay.")
            if st.checkbox("Show every cost line (fees, baggage, each ground leg…)", key=f"all_{kind}_{sc.itinerary.id}"):
                st.dataframe(lines_df(sc), width="stretch", hide_index=True)


def take(S, rk):
    rec = recommend(rk, S.value_of_time)
    if not rec:
        return
    st.subheader("Our take")
    cols = st.columns(3)
    for col, (kind, title, sc) in zip(cols, (("best", "⭐ Best overall — Recommended", rk.best[0]), ("cheapest", "🏆 Cheapest", rk.cheapest[0]), ("fastest", "⚡ Fastest", rk.fastest[0]))):
        with col.container(border=True):
            st.markdown(f"**{title}**")
            st.caption(_route(sc))
            m1, m2 = st.columns(2)
            m1.metric("You pay", money(sc.actual_total) + ("+" if not sc.complete else ""))
            m2.metric("Door to door", short_dur(sc.hours), help=dur(sc.hours))
            st.write(rec.get(kind, ""))
    if rec.get("verdict"):
        st.info(rec["verdict"])


def render_grid(S, storage, res, rk, goto, pages):
    d0, r0 = res.dates
    outs, rets = date_axes(S, d0, r0)
    if len(outs) <= 1 and len(rets) <= 1:
        st.info("Flexible dates are off. In the Search page, choose how many days before/after your dates to look, then search again.")
        return
    metric = st.radio("Show", ["You pay", "Effective cost"], horizontal=True, key="grid_metric")
    df, sm = build_grid(rk.scored, outs, rets, res.searched_out, res.searched_ret, "actual" if metric == "You pay" else "effective", res.searched_pairs)
    if not sm:
        st.warning("No valid journey was found on the dates that were searched.")
    else:
        a, b, c = st.columns(3)
        a.metric("Cheapest departure date", f"{sm['cheapest_departure_date']:%a %d %b}")
        if "cheapest_return_date" in sm:
            b.metric("Cheapest return date", f"{sm['cheapest_return_date']:%a %d %b}")
        c.metric("Best overall combination", f"{sm['best_out']:%d %b}" + (f" → {sm['best_ret']:%d %b}" if sm["best_ret"] is not None and not pd.isna(sm["best_ret"]) else ""),
                 help=f"You pay {eur(sm['best_actual'])}, effective cost {eur(sm['best_effective'])}")
        st.caption(f"Between the cheapest and the most expensive searched combination there is a difference of {eur(sm['spread'])}. "
                   f"{sm['n_results']} of {sm['n_pairs']} date combinations have a result.")
    d = df.copy()
    d["Departure"] = d["out"].map(lambda x: f"{x:%a %d %b}")
    d["Return"] = d["ret"].map(lambda x: "—" if x is None or pd.isna(x) else f"{x:%a %d %b}")
    d["shown"] = d["value"].map(lambda v: "" if pd.isna(v) else f"{v:,.0f}")
    try:
        import altair as alt
        order_o, order_r = list(dict.fromkeys(d["Departure"])), list(dict.fromkeys(d["Return"]))
        base = alt.Chart(d).encode(x=alt.X("Return:O", sort=order_r), y=alt.Y("Departure:O", sort=order_o))
        got = base.transform_filter(alt.datum.status == "result").mark_rect().encode(
            color=alt.Color("value:Q", scale=alt.Scale(scheme="greens", reverse=True), title=metric + " (€)"),
            tooltip=["Departure", "Return", alt.Tooltip("actual:Q", format=",.0f", title="You pay"), alt.Tooltip("effective:Q", format=",.0f", title="Effective"),
                     alt.Tooltip("hours:Q", format=".1f", title="Hours"), "status"])
        blank = base.transform_filter(alt.datum.status != "result").mark_rect(color="#e5e7eb")
        vals = d.loc[d["status"] == "result", "value"].dropna()
        mid = float(vals.min() + (vals.max() - vals.min()) / 2) if len(vals) else 0.0
        # dark green (cheap) cells get white numbers, light cells dark numbers: readable on every cell
        txt = base.mark_text(fontSize=12).encode(text=alt.Text("shown:N"), color=alt.condition(
            (alt.datum.status == "result") & (alt.datum.value <= mid), alt.value("#ffffff"), alt.value("#111827")))
        st.altair_chart(alt.layer(blank, got, txt), width="stretch")
    except Exception:
        st.dataframe(d.pivot(index="Departure", columns="Return", values="value"), width="stretch")
    st.caption("Grey = not searched or no result: no price is ever invented for a date that was not searched. "
               "Prices marked 📦 in the list below came from the cache.")
    n_ns = int((d["status"] == "not searched").sum())
    if n_ns:
        st.warning(f"{n_ns} date combination(s) were NOT searched (request limits or excluded dates). Raise 'Max flight searches' or narrow the dates.")
    got_rows = df[df["status"] == "result"]
    if not got_rows.empty:
        label = lambda r: f"{r['out']:%a %d %b}" + ("" if r["ret"] is None or pd.isna(r["ret"]) else f" → {r['ret']:%a %d %b}") + f" · you pay {eur(r['actual'])}"
        opts = {label(r): r["itinerary_id"] for _, r in got_rows.sort_values("actual").iterrows()}
        pick = st.selectbox("Inspect a date combination", list(opts), key="grid_pick")
        if st.button("Open its details", key="grid_open"):
            st.session_state.selected = opts[pick]
            goto(pages["details"])


def airports_panel(S, storage, res):
    from transport.costs import AccessResolver
    with st.expander("✈️ Airports considered & ground-access costs (edit to override)"):
        report = airport_report(res)
        if report:
            st.markdown("**Why each airport was kept or dropped**")
            st.dataframe(pd.DataFrame(report), hide_index=True, width="stretch")
        st.caption("Ground costs without a routing/timetable source are rough estimates. Enter real fares and durations in the override columns, then Apply.")
        resolver = AccessResolver(S, res.points, storage, res.fx)
        rows = []
        for role in ("dep", "home"):
            base = [resolver.leg(role, c.iata) for c in res.candidates[role] if c.is_reference]
            bm = [l.minutes for l in base if l.minutes is not None]
            bc = [l.cost.cash for l in base if l.cost.known]
            for c in res.candidates[role]:
                lg = resolver.leg(role, c.iata)
                ov = S.manual_ground.get(f"{role}|{c.iata}", {})
                dm = None if (lg.minutes is None or not bm or c.is_reference) else round(lg.minutes - min(bm))
                dc = None if (not lg.cost.known or not bc or c.is_reference) else round(lg.cost.cash - min(bc))
                rows.append({"side": "start" if role == "dep" else "destination", "airport": c.iata, "name": c.name, "km": round(c.distance_km),
                             "type": CATEGORY_LABEL.get(c.category, c.category), "mode": "reference" if lg.reference else (lg.option.mode if lg.option else "?"),
                             "min": None if lg.minutes is None else round(lg.minutes), "cost €": None if lg.cost.cash is None else round(lg.cost.cash, 2),
                             "extra min vs reference": dm, "extra € vs reference": dc, "status": STATUS_LABEL[lg.cost.status],
                             "override cost €": ov.get("cost"), "override min": ov.get("minutes"), "_role": role})
        df = pd.DataFrame(rows)
        ed = st.data_editor(df.drop(columns="_role"), hide_index=True, width="stretch", key="gr_editor",
                            disabled=[c for c in df.columns if c not in ("override cost €", "override min", "_role")])
        if st.button("Apply overrides"):
            for i, r in ed.iterrows():
                k = f"{df.loc[i, '_role']}|{r['airport']}"
                c, m = r["override cost €"], r["override min"]
                if pd.isna(c) and pd.isna(m):
                    S.manual_ground.pop(k, None)
                else:
                    S.manual_ground[k] = {"cost": None if pd.isna(c) else float(c), "minutes": None if pd.isna(m) else float(m)}
            storage.save_settings(S)
            st.rerun()


def render(S, storage, w, goto, pages):
    st.title("📊 Results")
    res, rk = current_ranking(S, storage)
    if not res:
        st.info("Run a search first.")
        return
    for m in res.warnings:
        st.warning(m)
    with st.expander("ℹ️ About this search (requests, cache, exchange rates, notes)"):
        st.caption(f"Search run {res.ran_at:%d %b %H:%M} UTC · {res.api_calls} live API call(s) · {res.cache_hits} from cache · "
                   f"Exchange rates: {res.fx.describe()} · {rk.considered} journeys considered, {len(rk.excluded)} excluded by your filters.")
        for n in res.notes:
            st.caption("ℹ️ " + n)
    q1, q2, q3, q4 = st.columns(4)
    with q1:
        w("num", "My time is worth (€/h)", "value_of_time", min=0.0, step=1.0)
    with q2:
        w("select", "Preference", "comfort", list(COMFORT_MULT))
    with q3:
        w("check", "Show journeys with unknown costs", "include_incomplete")
    with q4:
        if st.button("🔄 Refresh prices (new search)"):
            storage.cache_clear("flights")
            goto(pages["search"])
    res, rk = current_ranking(S, storage)
    if rk.best:
        take(S, rk)
    t1, t2, t3, t4, t5, t6 = st.tabs(["⭐ Best overall", "🏆 Cheapest", "⚡ Fastest", "📅 Date grid", "📋 Table", "🔍 What was searched"])
    for tab, kind, lst in ((t1, "best", rk.best), (t2, "cheapest", rk.cheapest), (t3, "fastest", rk.fastest)):
        with tab:
            st.caption(RANKING_HELP[kind])
            if not lst:
                st.info("No valid journey found. Relax filters (stops, layovers, radius) or add offers.")
            for i, sc in enumerate(lst, 1):
                card(S, storage, res, sc, kind, i, lst, goto, pages)
    with t4:
        render_grid(S, storage, res, rk, goto, pages)
    with t5:
        rows = []
        for sc in rk.best:
            rows.append({"Route": " / ".join(f"{s.origin}→{s.destination}" for s in sc.itinerary.slices), "Departure": sc.itinerary.slices[0].dep_local,
                         "Airlines": ", ".join(sorted({s.carrier for s in sc.itinerary.slices if s.carrier})), "Connections": sc.n_transfers,
                         "You pay €": round(sc.actual_total), "Already paid €": round(sc.already_paid), "Hours": round(sc.hours, 1),
                         "Effective €": round(sc.effective), "All costs known": sc.complete, "Source": sc.itinerary.offers[0].kind})
        if rows:
            df = pd.DataFrame(rows)
            col = st.selectbox("Sort by", [c for c in df.columns if c not in ("Route", "Airlines")], index=list(df.columns).index("Effective €") - 2)
            st.dataframe(df.sort_values(col), width="stretch", hide_index=True)
    with t6:
        if res.request_log:
            st.dataframe(pd.DataFrame(res.request_log), width="stretch", hide_index=True)
        st.caption("Journeys excluded by your filters:")
        for it, why in rk.excluded[:60]:
            st.caption(f"{' / '.join(f'{s.origin}→{s.destination}' for s in it.slices)} — {why}")
    airports_panel(S, storage, res)
