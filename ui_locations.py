"""Origin / destination configuration: country + city are enough, a street address is optional (more precise ground transport).
Frequently used places can be saved, edited and deleted (stored in the app's own database, never shown elsewhere)."""
from __future__ import annotations

import streamlit as st

FIELDS = ("country", "city", "address")


def _attr(role: str, f: str) -> str:
    return f"{'dep' if role == 'dep' else 'home'}_{f}"


def _init(S, role: str):
    legacy = S.dep_location if role == "dep" else S.home_location
    if not any(getattr(S, _attr(role, f)) for f in FIELDS) and legacy:  # migrate the old single text field
        parts = [p.strip() for p in legacy.split(",")]
        setattr(S, _attr(role, "city"), parts[0])
        setattr(S, _attr(role, "country"), ", ".join(parts[1:]))
    for f in FIELDS:
        k = f"loc_{role}_{f}"
        if k not in st.session_state:
            st.session_state[k] = getattr(S, _attr(role, f))


def location_block(S, storage, role: str, title: str, hint: str):
    _init(S, role)
    st.subheader(title)
    saved = storage.list_locations()
    names = ["— choose a saved place —"] + [n for _, n, _ in saved]

    def load():
        sel = st.session_state[f"loc_{role}_pick"]
        for _, n, d in saved:
            if n == sel:
                for f in FIELDS:
                    st.session_state[f"loc_{role}_{f}"] = d.get(f, "")
    st.selectbox("Saved places", names, key=f"loc_{role}_pick", on_change=load, label_visibility="collapsed")
    for f, label, ph in (("country", "Country", "e.g. France, Morocco, Japan…"), ("city", "City or region", "e.g. Lyon"),
                         ("address", "Street address (optional)", "e.g. 10 Example Street")):
        setattr(S, _attr(role, f), st.text_input(label, key=f"loc_{role}_{f}", placeholder=ph).strip())
    c, city, addr = (getattr(S, _attr(role, f)) for f in FIELDS)
    if role == "dep":
        S.dep_location = ", ".join(x for x in (addr, city, c) if x)
    else:
        S.home_location = ", ".join(x for x in (addr, city, c) if x)
    st.caption("✅ With a street address, ground transport to and from airports is calculated from the exact place." if addr
               else "ℹ️ Without a street address, the middle of the city is used: ground transport times and costs will be APPROXIMATE.")
    st.caption(hint)
    n1, n2, n3, n4 = st.columns([3, 1, 1, 1])
    name = n1.text_input("Name this place", key=f"loc_{role}_name", placeholder="e.g. Family home", label_visibility="collapsed")
    existing = {n: i for i, n, _ in saved}
    if n2.button("Save", key=f"loc_{role}_save", help="Saves (or updates) a place with this name", disabled=not (name.strip() and (c or city or addr))):
        storage.save_location(name.strip(), {"country": c, "city": city, "address": addr}, existing.get(name.strip()))
        st.toast("Place saved")
        st.rerun()
    sel = st.session_state.get(f"loc_{role}_pick")
    if n3.button("Delete", key=f"loc_{role}_del", disabled=sel not in existing, help="Deletes the place selected above"):
        storage.delete_location(existing[sel])
        st.session_state[f"loc_{role}_pick"] = names[0]
        st.rerun()
