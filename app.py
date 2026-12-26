"""Flight Finder — personal flight search ranked by real door-to-door cost.  Run:  streamlit run app.py"""
from __future__ import annotations

import io
from datetime import date, timedelta

import pandas as pd
import streamlit as st

import engine
from airports.airport_data import refresh_dataset
from airports.discovery import CATEGORY_LABEL
from config.settings import UserSettings, key_status
from data.storage import Storage
from flight_engine.base_provider import ProviderError
from flight_engine.ignav import IgnavProvider
from flight_engine.normalizer import csv_template, parse_csv
from models import STATUS_LABEL, utcnow
from ranking.fatigue_model import COMFORT_MULT
from ranking.ranking import run_ranking
from transport.costs import AccessResolver
from ui_airports import exclusion_controls
import ui_details, ui_results, ui_saved, ui_transport
from ui_common import current_ranking
from ui_locations import location_block

st.set_page_config(page_title="Flight Finder", page_icon="✈️", layout="wide")


@st.cache_resource
def get_storage() -> Storage:
    return Storage()


storage = get_storage()
ss = st.session_state
if "S" not in ss:
    ss.S = storage.load_settings()
    ss.dep_date, ss.ret_date = date.today() + timedelta(days=30), date.today() + timedelta(days=44)
S: UserSettings = ss.S
PAGES = ["🔎 Search", "📊 Results", "🧾 Details", "💾 Saved", "🚆 Train & bus", "📥 Manual offers", "⚙️ Settings"]
P = {"search": PAGES[0], "results": PAGES[1], "details": PAGES[2], "saved": PAGES[3], "transport": PAGES[4], "manual": PAGES[5], "settings": PAGES[6]}
if "_goto" in ss:
    ss["nav"] = ss.pop("_goto")
page = st.sidebar.radio("Navigate", PAGES, key="nav")
st.sidebar.caption("Effective cost is an *estimate* for decision-making, not an airline charge.")
st.sidebar.caption("Address search © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright) · Driving routes © [openrouteservice.org](https://openrouteservice.org) by HeiGIT")


def goto(p: str):
    ss["_goto"] = p
    st.rerun()


# ------------------------------------------------------------------ small helpers
def w(kind, label, field, options=None, help=None, **kw):
    """Bind a widget to a UserSettings field (value persists in S; saved to SQLite on demand)."""
    cur, key = getattr(S, field), f"{page}_{field}"
    if kind == "text":
        v = st.text_input(label, cur, key=key, help=help)
    elif kind == "check":
        v = st.checkbox(label, cur, key=key, help=help)
    elif kind == "select":
        v = st.selectbox(label, options, index=options.index(cur) if cur in options else 0, key=key, help=help)
    else:
        if isinstance(cur, int) and not isinstance(cur, bool):
            v = st.number_input(label, value=int(cur), min_value=int(kw.get("min", 0)), max_value=kw.get("max"), step=int(kw.get("step", 1)), key=key, help=help)
        else:
            v = st.number_input(label, value=float(cur), min_value=float(kw.get("min", 0.0)), max_value=kw.get("max"), step=float(kw.get("step", 1.0)), key=key, help=help)
    setattr(S, field, v)
    return v


# ================================================================== SEARCH
if page == P['search']:
    st.title("✈️ Flight Finder")
    st.caption("Finds the best way to travel — ranked by real door-to-door cost, not just the cheapest ticket.")
    keys = key_status()
    if not keys["IGNAV_API_KEY"]:
        st.info("No flight API key configured: the app still works with **manual CSV offers** and **demo data** (enable in 'Data sources'). See README to get a free Ignav key.")
    a, b = st.columns(2)
    with a:
        location_block(S, storage, "dep", "Where I start", "Country and city are enough for a first search. Any country in the world works.")
        w("text", "Preferred departure airport(s) — optional (IATA codes, comma-separated)", "ref_dep_airport", help="Optional. Searched first and used as the comparison baseline. Ground transport to it is still counted (see 'Airport exclusions' below). Leave empty to let the app discover airports.")
    with b:
        location_block(S, storage, "home", "My destination", "Optional: add the street address of your destination for more precise ground transport.")
        w("text", "Preferred arrival airport(s) — optional (IATA codes, comma-separated)", "ref_home_airport")
    c1, c2, c3, c4 = st.columns(4)
    with c1:
        w("select", "Trip type", "trip_type", ["one-way", "round-trip"])
    with c2:
        ss.dep_date = st.date_input("Departure date", ss.dep_date, min_value=date.today())
    with c3:
        if S.trip_type == "round-trip":
            ss.ret_date = st.date_input("Return date", max(ss.ret_date, ss.dep_date), min_value=ss.dep_date)
        else:
            st.caption("No return date (one-way)")
    with c4:
        _b = st.number_input("Flexible: days before", 0, 14, S.flex_before if S.flex_before >= 0 else S.flex_days, key="flex_b", help="Also search this many days before your dates (outbound and return). More dates = more requests.")
        _a = st.number_input("Flexible: days after", 0, 14, S.flex_after if S.flex_after >= 0 else S.flex_days, key="flex_a")
        S.flex_before, S.flex_after, S.flex_days = int(_b), int(_a), max(int(_b), int(_a))
    p1, p2 = st.columns(2)
    with p1:
        w("num", "Passengers", "passengers", min=1, max=9)
    with p2:
        w("select", "Cabin class", "cabin", ["economy", "premium_economy", "business", "first"])
    if S.trip_type == "round-trip":
        _m1, _m2 = st.columns(2)
        with _m1:
            w("num", "Minimum trip length (days)", "min_trip_days", min=0, max=365)
        with _m2:
            w("num", "Maximum trip length (days)", "max_trip_days", min=1, max=730)
    with st.expander("Travel preferences", expanded=False):
        x1, x2, x3 = st.columns(3)
        with x1:
            w("num", "Max stops (per direction)", "max_stops", min=0, max=2)
            w("check", "Allow self-transfers (separate tickets)", "allow_self_transfer")
            w("check", "Allow overnight layovers", "allow_overnight_layover")
            w("check", "Allow different outbound/return airports", "allow_open_jaw")
        with x2:
            w("num", "Max layover (hours)", "max_layover_hours", min=0.5, step=0.5)
            w("num", "Max ground time to an airport (min)", "max_ground_minutes", min=10, step=10)
            w("num", "Max total door-to-door time per direction (h)", "max_trip_hours", min=1.0, step=1.0)
        with x3:
            w("num", "Airport search radius (km)", "search_radius_km", min=10, max=800, step=10)
            w("num", "Alternative airports per side", "max_alt_airports", min=0, max=8)
            w("check", "Include small airports", "include_small_airports")
    exclusion_controls(S, storage, w)
    with st.expander("Money & time", expanded=False):
        y1, y2, y3 = st.columns(3)
        with y1:
            w("select", "Display currency", "currency", ["EUR", "USD", "GBP", "CHF", "MAD"])
            w("num", "Max budget, actual cash (0 = none)", "max_budget", min=0.0, step=50.0)
            w("num", "My time is worth (€/hour)", "value_of_time", min=0.0, step=1.0)
        with y2:
            w("check", "Checked baggage required", "need_checked_bag")
            w("check", "Cabin baggage required", "need_cabin_bag")
            w("check", "Include seat selection", "include_seat")
        with y3:
            w("select", "Preference", "comfort", list(COMFORT_MULT), help="Scales inconvenience penalties: cheapest x0.5, balanced x1, comfort x1.5")
    with st.expander("Data sources & API limits", expanded=False):
        z1, z2 = st.columns(2)
        with z1:
            w("check", f"Live flight API (Ignav){'' if keys['IGNAV_API_KEY'] else ' — no key configured'}", "use_live_api")
            w("check", "Manual offers (CSV)", "use_manual_offers")
            w("check", "DEMO data (fictional, for testing only)", "use_demo_data")
        with z2:
            w("num", "Max flight searches this run", "max_searches_per_run", min=1, max=100)
            pairs = (1 + S.max_alt_airports) ** 2 * (1 + 2 * S.flex_days) * (2 if S.trip_type == "round-trip" and S.allow_open_jaw else 1)
            st.caption(f"Up to ~{pairs} possible searches; only the {S.max_searches_per_run} best-priority ones run. Cached results cost nothing.")
    if st.button("📏 Estimate how many requests this search needs", key="preview_btn"):
        try:
            pv = engine.preview_requests(S, storage, ss.dep_date, ss.ret_date)
            msg = (f"This search plans {pv['planned']} flight request(s); {pv['cached']} already in the cache. It would send about {pv['new_requests']} new request(s) "
                   f"(your per-search limit is {pv['run_limit']}; requests left under your caps: {pv['quota_left'] if pv['quota_left'] is not None else 'no cap'}). "
                   f"Airports: start {', '.join(pv['airports']['dep'])} · destination {', '.join(pv['airports']['home'])}.")
            (st.warning if pv["warn"] else st.info)(msg + (" That is a lot: consider fewer dates or airports." if pv["warn"] else ""))
        except Exception as e:
            st.error(f"Could not estimate: {e}")
    left, right = st.columns([1, 1])
    with left:
        go = st.button("🔎 SEARCH", type="primary", width="stretch")
    with right:
        nm = st.text_input("Save this search as…", "", key="save_name", label_visibility="collapsed", placeholder="Save these settings as… (press Enter)")
        if nm:
            storage.save_search(nm, S)
            st.toast("Saved")
    saved = storage.list_searches()
    if saved:
        with st.expander("Saved searches"):
            for sid, name, created, sset in saved:
                cA, cB, cC = st.columns([4, 1, 1])
                cA.write(f"**{name}** — {sset.dep_location} → {sset.home_location} ({created[:10]})")
                if cB.button("Load", key=f"ld{sid}"):
                    ss.S = sset
                    st.rerun()
                if cC.button("🗑", key=f"dl{sid}"):
                    storage.delete_search(sid)
                    st.rerun()
    if go:
        storage.save_settings(S)
        bar = st.progress(0.0, "Starting…")
        try:
            ss.res = engine.run_search(S, storage, ss.dep_date, ss.ret_date if S.trip_type == "round-trip" else None, lambda f, m: bar.progress(min(f, 1.0), m))
            ss.pop("selected", None)
            goto(P['results'])
        except Exception as e:
            bar.empty()
            st.error(f"Search failed: {e}")

# ================================================================== RESULTS
elif page == P["results"]:
    ui_results.render(S, storage, w, goto, P)

# ================================================================== DETAILS
elif page == P["details"]:
    ui_details.render(S, storage, w, goto, P)

# ================================================================== SAVED
elif page == P["saved"]:
    ui_saved.render(S, storage)

# ================================================================== TRAIN & BUS
elif page == P["transport"]:
    ui_transport.render(S, storage)

# ================================================================== MANUAL OFFERS
elif page == P['manual']:
    st.title("📥 Manual flight offers")
    st.write("Add fares you found yourself (airline site, app, any source). They go through exactly the same ranking as API offers. One CSV row = one fare (outbound + optional return).")
    st.download_button("⬇️ Download CSV template", csv_template(), "manual_offers_template.csv", "text/csv")
    up = st.file_uploader("Import CSV", type="csv")
    if up is not None and st.button("Import"):
        offers, errs = parse_csv(up.getvalue().decode("utf-8-sig"))
        storage.add_manual_offers(offers)
        st.success(f"Imported {len(offers)} offer(s).")
        for e in errs:
            st.error(e)
    rows = storage.list_manual_offers()
    st.subheader(f"Stored manual offers ({len(rows)})")
    for oid, o in rows:
        c1, c2 = st.columns([8, 1])
        c1.write(f"**{o.fare_conditions or o.offer_id}** — {o.price:g} {o.currency} · " + " | ".join(f"{s.origin}→{s.destination} {s.dep_local:%d %b %H:%M}" for s in o.slices))
        if c2.button("🗑", key=f"mo{oid}"):
            storage.delete_manual_offer(oid)
            st.rerun()
    if rows and st.button("Delete ALL manual offers"):
        storage.clear_manual_offers()
        st.rerun()

# ================================================================== SETTINGS
elif page == P['settings']:
    st.title("⚙️ Settings")
    t1, t2, t3, t4, t5, t6 = st.tabs(["Penalties & time", "Fees & baggage", "Ground transport", "API & usage", "Maintenance", "Limits, time value & public transport data"])
    with t1:
        st.caption("Penalties are EXTRA inconvenience/risk on top of the hourly time value (no double counting of hours). Amounts in EUR.")
        a, b = st.columns(2)
        with a:
            w("num", "Airport buffer before departure (min)", "airport_buffer_min", min=0, step=10)
            w("num", "Arrival buffer (bags, exit) (min)", "arrival_buffer_min", min=0, step=5)
            w("num", "Per connection", "pen_per_stop", step=1.0)
            w("num", "Overnight layover", "pen_overnight", step=5.0)
            w("num", "Very early departure", "pen_early_departure", step=5.0)
            w("num", "…earlier than (hour)", "early_departure_hour", min=0, max=12)
        with b:
            w("num", "Very late arrival (00:00-05:00)", "pen_late_arrival", step=5.0)
            w("num", "Airport change while connecting", "pen_airport_change", step=5.0)
            w("num", "Self-transfer", "pen_self_transfer", step=5.0)
            w("num", "Separate tickets risk", "pen_separate_tickets_risk", step=5.0)
            w("num", "Long wait: per hour above threshold", "pen_long_wait_per_hour", step=1.0)
            w("num", "…threshold (hours)", "long_wait_hours", step=0.5)
            w("num", "Awkward airport access (≥2 transfers or >120 min)", "pen_hard_access", step=5.0)
    with t2:
        a, b = st.columns(2)
        with a:
            w("num", "Checked bag fee estimate (per bag, per direction)", "checked_bag_fee_estimate", step=5.0)
            w("num", "Cabin bag fee estimate", "cabin_bag_fee_estimate", step=5.0)
            w("num", "Seat selection estimate (per pax, per direction)", "seat_fee_estimate", step=1.0)
            w("check", "If a source doesn't state baggage allowance, assume I pay the fee (otherwise cost is UNKNOWN)", "assume_bag_fee_if_unknown")
        with b:
            w("num", "Payment fee (% of fare)", "payment_fee_pct", step=0.1)
            w("num", "Hotel estimate per overnight layover (€)", "overnight_hotel_cost", step=5.0)
            fxt = st.text_input("Manual exchange rates (units per 1 EUR), e.g. MAD=10.8, USD=1.08", ", ".join(f"{k}={v}" for k, v in S.fx_manual.items()), help="ECB rates (used automatically) do not include MAD.")
            try:
                S.fx_manual = {p.split("=")[0].strip().upper(): float(p.split("=")[1]) for p in fxt.split(",") if "=" in p}
            except ValueError:
                st.error("Format: MAD=10.8, USD=1.08")
    with t3:
        a, b = st.columns(2)
        with a:
            w("select", "Preferred access mode", "ground_mode", ["auto", "car", "taxi", "transit"])
            w("num", "Fuel use (L/100 km)", "fuel_l_per_100km", step=0.1)
            w("num", "Fuel price (€/L)", "fuel_price_per_l", step=0.05)
            w("check", "I have entered tolls/parking below (otherwise car cost is UNKNOWN)", "car_extras_known")
            w("num", "Tolls (€ per 100 km)", "toll_per_100km", step=0.5)
            w("num", "Parking total for the trip (€, charged once)", "car_parking_total", step=5.0)
        with b:
            w("num", "Taxi base fare (€) — estimate", "taxi_base", step=0.5)
            w("num", "Taxi per km (€) — estimate", "taxi_per_km", step=0.1)
            w("num", "Estimated average driving speed (km/h, no API)", "driving_kmh", step=5.0)
            w("num", "Detour factor (straight line → road, no API)", "detour_factor", step=0.05)
            st.caption("Public-transport fares are never guessed: enter them in Results → 'Airports considered' (override columns).")
    with t4:
        st.subheader("API keys (read from your local .env — values are never shown)")
        st.write({k: ("✅ configured" if v else "❌ not set") for k, v in key_status().items()})
        a, b = st.columns(2)
        with a:
            w("num", "Ignav monthly cap (calls) — hard stop", "ignav_monthly_cap", min=0, max=100000, step=10)
            w("text", "Ignav pricing market (2-letter country, e.g. FR)", "market")
            w("check", "Check with Ignav that candidate airports are served (OFF by default; 1 request per new airport, cached 180 days, counted in your caps)", "check_airport_support")
            w("num", "OpenRouteService monthly cap", "ors_monthly_cap", min=0, max=100000, step=50)
        with b:
            w("check", "Use Google Routes for public-transit times/fares (needs Google billing account)", "use_google_transit")
            w("num", "Google Routes monthly cap", "google_monthly_cap", min=0, max=5000, step=50)
            w("num", "Flight cache duration (minutes)", "flight_cache_minutes", min=0, max=1440, step=5)
        used = {p: storage.usage_get(p) for p in ("ignav", "ors", "google")}
        st.subheader(f"Usage this month ({storage.month()}) — counted by this app only")
        st.table(pd.DataFrame([
            {"Provider": "Ignav (flights)", "Calls": used["ignav"], "Cap": S.ignav_monthly_cap, "Documented price": "first 1,000 requests free, then $2 / 1,000", "Estimated cost": f"${max(0, used['ignav'] - 1000) * 0.002:.2f}"},
            {"Provider": "OpenRouteService (driving)", "Calls": used["ors"], "Cap": S.ors_monthly_cap, "Documented price": "free plan with daily quota (see your dashboard)", "Estimated cost": "$0.00"},
            {"Provider": "Google Routes (transit)", "Calls": used["google"], "Cap": S.google_monthly_cap, "Documented price": "free monthly cap per SKU, then paid", "Estimated cost": "$0.00 within caps"}]))
        st.caption("Estimates assume the documented prices; check each provider's dashboard for the authoritative number. The app never upgrades a plan.")
        if st.button("Test Ignav connection (uses 1 request)"):
            try:
                st.success(IgnavProvider(S, storage).test_connection())
            except Exception as e:
                st.error(str(e))
    with t5:
        if st.button("Clear flight cache"):
            storage.cache_clear("flights")
            st.success("Flight cache cleared")
        if st.button("Clear route/geocode/FX cache"):
            for k in ("route", "geocode", "fx"):
                storage.cache_clear(k)
            st.success("Cleared")
        if st.button("Update airport dataset from OurAirports (needs internet)"):
            try:
                st.success(f"{refresh_dataset()} airports loaded")
            except Exception as e:
                st.error(f"Update failed: {e}")
        if st.button("Reset all settings to defaults"):
            ss.S = UserSettings()
            storage.save_settings(ss.S)
            st.rerun()
    with t6:
        st.subheader("How much is each kind of time worth? (multiplies your €/hour)")
        a, b, c = st.columns(3)
        with a:
            w("num", "Time in the air", "tv_flight", min=0.0, step=0.1)
        with b:
            w("num", "Ground transport (train, bus, taxi)", "tv_ground", min=0.0, step=0.1)
        with c:
            w("num", "Waiting (airport time, layovers)", "tv_wait", min=0.0, step=0.1)
        st.caption("1.0 = the same value everywhere. Each minute is counted once.")
        w("check", "I must have a personal item (unknown allowance makes the cost 'unknown')", "need_personal_item")
        st.subheader("Request limits (the app stops at these numbers)")
        a, b, c, d = st.columns(4)
        with a:
            w("num", "Ignav calls per day", "ignav_daily_cap", min=0, max=10000, step=5)
        with b:
            w("num", "OpenRouteService calls per day", "ors_daily_cap", min=0, max=10000, step=10)
        with c:
            w("num", "Timetable downloads per day", "datagouv_daily_downloads", min=0, max=100)
        with d:
            w("num", "Warn me above this many new requests", "warn_requests_threshold", min=1, max=500)
        st.subheader("Public transport data (transport.data.gouv.fr)")
        a, b = st.columns(2)
        with a:
            w("check", "Use downloaded timetables when ranking", "use_datagouv")
            w("check", "Prefer public transport to taxi/car estimates when it exists", "prefer_public_transport")
            w("num", "Re-download after (days)", "gtfs_max_age_days", min=1, max=60)
            w("num", "Largest file to download (MB)", "gtfs_max_mb", min=10, max=2000, step=10)
        with b:
            w("num", "Stop search radius (metres)", "gtfs_stop_radius_m", min=200, max=10000, step=100)
            w("num", "Walking/transfer allowance per end (min)", "gtfs_access_buffer_min", min=0, max=90, step=5)
            w("check", "Read real-time data when a feed exists (needs: pip install gtfs-realtime-bindings)", "use_realtime")
            w("num", "Ignore real-time data older than (seconds)", "rt_max_age_s", min=30, max=3600, step=30)
        from data import budget
        st.subheader("What each source allows, and what you used")
        st.dataframe(pd.DataFrame(budget.table(S, storage)), hide_index=True, width="stretch")
        st.caption("Limits are the providers' published ones (check each dashboard). Where no number is published, the table says so: nothing is invented.")
    if st.button("💾 Save settings", type="primary"):
        storage.save_settings(S)
        st.success("Saved")
