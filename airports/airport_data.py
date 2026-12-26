"""Airport dataset: OurAirports (public domain), filtered to airports with an IATA code and scheduled service.
A filtered copy ships in data/airports_filtered.csv; `refresh_dataset()` re-downloads the latest version.

Quality rules applied on every load (clean_airports):
  * IATA code must be exactly 3 letters, coordinates must be valid, duplicates removed (largest airport type wins);
  * only large/medium/small airports with scheduled service are ever kept (closed, heliport, seaplane base,
    balloonport... are dropped at download time because OurAirports labels them with other `type` values).
An IATA code alone does NOT prove usable passenger flights; practical searchability is learned later from provider results."""
from __future__ import annotations

import csv
import functools
import io
import os
from typing import Optional

import pandas as pd

CSV_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "airports_filtered.csv")
OURAIRPORTS_URL = "https://raw.githubusercontent.com/davidmegginson/ourairports-data/main/airports.csv"
_TYPE_RANK = {"large_airport": 0, "medium_airport": 1, "small_airport": 2}


def clean_airports(df: pd.DataFrame) -> pd.DataFrame:
    d = df.copy()
    d["iata"] = d["iata"].astype(str).str.strip().str.upper()
    d = d[d["iata"].str.fullmatch(r"[A-Z]{3}")]
    d["lat"] = pd.to_numeric(d["lat"], errors="coerce")
    d["lon"] = pd.to_numeric(d["lon"], errors="coerce")
    d = d[d["lat"].between(-90, 90) & d["lon"].between(-180, 180)]
    d["_r"] = d["type"].map(_TYPE_RANK).fillna(9)
    d = d.sort_values(["iata", "_r"]).drop_duplicates("iata").drop(columns="_r")
    return d.reset_index(drop=True)


@functools.lru_cache(maxsize=1)
def load_airports() -> pd.DataFrame:
    # keep_default_na=False: otherwise the country code "NA" (Namibia) would be read as a missing value
    df = pd.read_csv(CSV_PATH, dtype=str, keep_default_na=False)
    for col in ("name", "city", "country", "type"):
        df[col] = df[col].fillna("")
    return clean_airports(df)


def get_airport(iata: str, df: Optional[pd.DataFrame] = None) -> Optional[dict]:
    df = load_airports() if df is None else df
    row = df[df["iata"] == (iata or "").strip().upper()]
    return None if row.empty else row.iloc[0].to_dict()


def airport_label(row) -> str:
    city = f" ({row['city']})" if row["city"] else ""
    return f"{row['country']} · {row['iata']} — {row['name']}{city}"


@functools.lru_cache(maxsize=1)
def label_map() -> dict:
    """IATA -> readable label, sorted by country then name. Used by the exclusion dropdowns (searchable by name/city/IATA/country)."""
    df = load_airports().sort_values(["country", "name"])
    return {r["iata"]: airport_label(r) for _, r in df.iterrows()}


def search_airports(query: str, limit: int = 30, df: Optional[pd.DataFrame] = None) -> list:
    """Case-insensitive search by IATA code, airport name, city or country code. Returns a list of dict rows."""
    df = load_airports() if df is None else df
    q = (query or "").strip().lower()
    if not q:
        return []
    mask = (df["iata"].str.lower() == q) | df["name"].str.lower().str.contains(q, regex=False) | \
           df["city"].str.lower().str.contains(q, regex=False) | (df["country"].str.lower() == q)
    return df[mask].head(limit).to_dict("records")


def refresh_dataset(url: str = OURAIRPORTS_URL) -> int:
    """Download the newest OurAirports file and rebuild the filtered CSV. Returns the number of airports kept."""
    import requests

    text = requests.get(url, timeout=60).text
    rows = []
    for r in csv.DictReader(io.StringIO(text)):
        if r["iata_code"] and r["scheduled_service"] == "yes" and r["type"] in _TYPE_RANK:
            rows.append((r["iata_code"], r["name"], r["municipality"], r["iso_country"], r["latitude_deg"], r["longitude_deg"], r["type"]))
    df = clean_airports(pd.DataFrame(rows, columns=["iata", "name", "city", "country", "lat", "lon", "type"]))
    if len(df) < 1000:  # sanity check: never overwrite the good local copy with a broken download
        raise ValueError(f"Downloaded dataset looks wrong ({len(df)} airports): local copy kept.")
    df.sort_values("iata").to_csv(CSV_PATH, index=False, quoting=csv.QUOTE_MINIMAL)
    load_airports.cache_clear()
    label_map.cache_clear()
    return len(df)
