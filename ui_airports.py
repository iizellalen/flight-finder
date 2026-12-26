"""Streamlit controls for airport exclusions and the reference-airport rules (Group 1).
Called from app.py on the Search page:  exclusion_controls(S, storage, w)"""
from __future__ import annotations

import streamlit as st

from airports.airport_data import label_map
from airports.selection import parse_codes


def _clear(key: str):
    st.session_state[key] = []  # runs as a button callback, i.e. before the multiselect is drawn again


def _one_side(S, storage, field: str, title: str, key: str, labels: dict):
    stored = [c for c in parse_codes(getattr(S, field)) if c in labels]
    if key not in st.session_state:
        st.session_state[key] = stored
    chosen = st.multiselect(title, options=list(labels), format_func=lambda c: labels.get(c, c), key=key,
                            placeholder="Type a name, city, IATA code or country code (e.g. GVA, Geneva, FR)…")
    if sorted(chosen) != sorted(stored):  # persist immediately so exclusions survive closing the app
        setattr(S, field, list(chosen))
        storage.save_settings(S)
    c1, c2 = st.columns([3, 1])
    c1.caption("Currently excluded: " + (", ".join(chosen) if chosen else "none") + "  (click the ✕ on a tag to remove one)")
    c2.button("Clear all", key=key + "_clear", on_click=_clear, args=(key,), disabled=not chosen)


def exclusion_controls(S, storage, w):
    labels = label_map()
    with st.expander("🚫 Airport exclusions, reference airports & how far to look", expanded=False):
        st.caption("Excluded airports are removed **before** any routing or flight request is made, so they cost no API calls "
                   "and can never appear in your results (outbound or return).")
        a, b = st.columns(2)
        with a:
            _one_side(S, storage, "excluded_dep_airports", "Exclude departure airports (around where you start)", "ms_excl_dep", labels)
        with b:
            _one_side(S, storage, "excluded_home_airports", "Exclude arrival airports (around your destination)", "ms_excl_home", labels)
        st.markdown("**Reference airports** are typed above (optional, several allowed, e.g. `LYS, GVA`).")
        w("check", "Treat my reference airports as free (0 € and 0 min of ground transport)", "reference_airports_free",
          help="Off (recommended): ground transport to/from your reference airport is counted like for any other airport. "
               "On: the old rule, reference airports cost nothing to reach.")
        st.markdown("**How far to look for alternative airports** (the same rules work for any country)")
        d1, d2, d3, d4 = st.columns(4)
        with d1:
            w("num", "Nearby: within (km)", "nearby_km", min=10, max=500, step=10)
        with d2:
            w("num", "Regional alternatives", "max_regional_alternatives", min=0, max=6)
        with d3:
            w("num", "Distant hubs", "max_distant_alternatives", min=0, max=4)
        with d4:
            w("num", "Distant: up to (km)", "distant_radius_km", min=100, max=2000, step=50)
        st.caption("Nearby = within the 'nearby' distance · Regional = up to your search radius · Distant = large hubs beyond it. "
                   "Far airports are only kept if you can reach them within your maximum ground time.")
