"""Live check of the real services this app uses. Rerun it whenever you like:

    source .venv/bin/activate
    python check_live.py                 # FREE, keyless checks only: Nominatim, Frankfurter, transport.data.gouv.fr catalogue
    python check_live.py --gtfs          # + download ONE small Lyon-area timetable and test it (free; counts against your daily download cap)
    python check_live.py --gtfs --max-mb 80          # allow a bigger file
    python check_live.py --gtfs --resource 81943     # test that exact timetable (id from the list)
    python check_live.py --ignav         # + ONE Ignav one-way search (uses 1 of your free requests; asks you to type YES first)
    python check_live.py --ignav-airport # + ONE Ignav airport search, to confirm the optional airport check understands it (asks first)
    python check_live.py --ors           # + ONE OpenRouteService driving request (free-plan quota; asks you to type YES first)

Each check prints PASS / FAIL / SKIP and how long it took. API keys are read only through config.settings.secret() and are NEVER printed.
Raw responses are saved in local_data/live_check/ (git-ignored) so you can look at them. Requests go through the app's own
Storage, so they are counted in Settings -> usage and the app's request caps (data/budget.py) still apply."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import date, timedelta

import requests

UA = "flight-finder-personal/0.1 (personal use; live check)"
OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "local_data", "live_check")

# What slim_record() in transport/datagouv.py reads from each catalogue record / resource.
DATASET_FIELDS = ("id", "title", "page_url", "publisher", "updated", "covered_area", "resources")
RESOURCE_FIELDS = ("id", "format", "url", "updated", "is_available")


# ------------------------------------------------------------------ small pure helpers (unit-tested with fictional data)
def catalogue_shape(raw) -> dict:
    """Compare the REAL catalogue JSON with what slim_record() expects. Returns counts, never raises."""
    from transport.datagouv import slim_record
    rep = {"is_list": isinstance(raw, list), "records": 0, "missing_dataset": {}, "missing_resource": {}, "covered_area_types": {},
           "publisher_types": {}, "slim_errors": 0, "slim_error_example": "", "kept": 0}
    if not isinstance(raw, list):
        return rep
    rep["records"] = len(raw)
    for d in raw:
        for k in DATASET_FIELDS:
            if k not in d:
                rep["missing_dataset"][k] = rep["missing_dataset"].get(k, 0) + 1
        for r in d.get("resources") or []:
            for k in RESOURCE_FIELDS:
                if k not in r:
                    rep["missing_resource"][k] = rep["missing_resource"].get(k, 0) + 1
        for name, val in (("covered_area_types", d.get("covered_area")), ("publisher_types", d.get("publisher"))):
            t = type(val).__name__
            rep[name][t] = rep[name].get(t, 0) + 1
        try:
            if slim_record(d):
                rep["kept"] += 1
        except Exception as e:  # a crash here would break the whole Train & bus catalogue
            rep["slim_errors"] += 1
            rep["slim_error_example"] = rep["slim_error_example"] or f"{type(e).__name__}: {e}"
    return rep


def area_datasets(raw: list, words=("lyon", "sytral")) -> list:
    """Datasets mentioning one of `words`, with their GTFS resources and the size the catalogue reports (None = not reported)."""
    from transport.datagouv import slim_record
    out = []
    for d in raw:
        try:
            rec = slim_record(d)
        except Exception:
            continue
        if not rec:
            continue
        hay = " ".join([rec["title"], rec["publisher"], " ".join(rec["areas"])]).lower()
        if not any(w in hay for w in words):
            continue
        sizes = {str(r.get("id")): r.get("filesize") for r in d.get("resources") or []}
        gtfs = [{**r, "size": sizes.get(str(r["id"]))} for r in rec["resources"] if (r.get("format") or "").lower() == "gtfs"]
        out.append({"dataset": rec, "gtfs": gtfs})
    return out


def pick_smallest(found: list, max_mb: float):
    """The smallest GTFS file whose size is KNOWN and under max_mb (unknown sizes are never guessed)."""
    best = None
    for f in found:
        for r in f["gtfs"]:
            if isinstance(r.get("size"), (int, float)) and 0 < r["size"] <= max_mb * 1e6 and r.get("available", True):
                if best is None or r["size"] < best[1]["size"]:
                    best = (f["dataset"], r)
    return best


def ignav_shape(resp: dict) -> dict:
    """What a real Ignav one-way response contains, next to what ignav_to_offers() reads."""
    its = resp.get("itineraries") or []
    first = its[0] if its else {}
    seg = ((first.get("outbound") or {}).get("segments") or [{}])[0]
    return {"top_keys": sorted(resp.keys()), "observed_at": resp.get("observed_at"), "n_itineraries": len(its),
            "itinerary_keys": sorted(first.keys()), "price": first.get("price"), "bags": first.get("bags"),
            "segment_keys": sorted(seg.keys()),
            "expected_missing": [k for k in ("price", "outbound", "ignav_id", "bags") if first and k not in first]
            + [k for k in ("departure_airport", "arrival_airport", "departure_time_local", "arrival_time_local") if seg and k not in seg]}


def ors_shape(resp: dict) -> dict:
    try:
        sm = resp["routes"][0]["summary"]
        return {"ok": "duration" in sm and "distance" in sm, "summary": sm}
    except (KeyError, IndexError, TypeError):
        return {"ok": False, "summary": None, "top_keys": sorted(resp.keys()) if isinstance(resp, dict) else type(resp).__name__}


# ------------------------------------------------------------------ the live checks
class Report:
    def __init__(self):
        self.rows = []

    def add(self, name, status, secs, detail=""):
        self.rows.append((name, status, secs, detail))
        print(f"[{status:4}] {name} ({secs:.1f} s) {detail}", flush=True)

    def summary(self):
        print("\n=== Summary ===")
        for name, status, secs, detail in self.rows:
            print(f"{status:4}  {secs:6.1f} s  {name}")
        return 1 if any(r[1] == "FAIL" for r in self.rows) else 0


def _save(name, data):
    os.makedirs(OUT_DIR, exist_ok=True)
    p = os.path.join(OUT_DIR, name)
    with open(p, "w") as f:
        json.dump(data, f, indent=1, default=str)
    return p


def _confirm(what, ask=input) -> bool:
    print(f"\n{what}")
    return ask("Type YES to make this ONE request: ").strip() == "YES"


def check_nominatim(rep):
    from airports.geocoding import geocode_place
    t = time.time()
    p = geocode_place("France", "Lyon", "", storage=None)  # storage=None: no cache, so this really asks Nominatim
    ok = p.source == "nominatim" and 45.6 < p.lat < 45.9 and 4.7 < p.lon < 5.0
    rep.add("Nominatim: 'Lyon, France'", "PASS" if ok else "FAIL", time.time() - t,
            f"-> {p.lat:.4f},{p.lon:.4f} source={p.source}" + ("" if ok else " (expected source=nominatim near 45.76,4.83)"))
    time.sleep(1.1)  # Nominatim policy: max 1 request per second


def check_fx(rep):
    from flight_engine.fx import get_fx
    t = time.time()
    fx = get_fx(None)
    ok = fx.source == "Frankfurter/ECB" and bool(fx.rates.get("USD"))
    rep.add("Frankfurter: EUR rates", "PASS" if ok else "FAIL", time.time() - t,
            f"date={fx.date}, {len(fx.rates)} currencies, MAD present: {'MAD' in fx.rates}")


def check_catalogue(rep, http=requests):
    from transport.datagouv import CATALOGUE_URL
    from data.storage import Storage
    t = time.time()
    try:
        Storage().usage_incr("datagouv-catalogue")
        r = http.get(CATALOGUE_URL, timeout=300, headers={"User-Agent": UA})
        r.raise_for_status()
        raw = r.json()
    except Exception as e:
        rep.add("transport.data.gouv.fr: catalogue download", "FAIL", time.time() - t, f"{type(e).__name__}")
        return None
    rep.add("transport.data.gouv.fr: catalogue download", "PASS", time.time() - t, f"{len(r.content) / 1e6:.1f} MB")
    limits = {k: v for k, v in r.headers.items() if "ratelimit" in k.lower() or k.lower() == "retry-after"}
    print(f"       rate-limit headers in the response: {limits or 'none'}")
    t = time.time()
    shape = catalogue_shape(raw)
    _save("catalogue_shape.json", shape)
    ok = shape["is_list"] and shape["slim_errors"] == 0 and shape["kept"] > 0
    rep.add("transport.data.gouv.fr: JSON matches slim_record()", "PASS" if ok else "FAIL", time.time() - t,
            f"{shape['records']} datasets, {shape['kept']} with GTFS, crashes={shape['slim_errors']} {shape['slim_error_example']}")
    print(f"       missing dataset fields: {shape['missing_dataset'] or 'none'}; missing resource fields: {shape['missing_resource'] or 'none'}")
    print(f"       covered_area types: {shape['covered_area_types']}; publisher types: {shape['publisher_types']}")
    return raw


def head_size(url: str, http=requests):
    """File size from the server WITHOUT downloading the file (HTTP HEAD). None when the server does not say."""
    try:
        time.sleep(1.0)  # polite: max 1 request per second
        r = http.head(url, allow_redirects=True, timeout=30, headers={"User-Agent": UA})
        n = int(r.headers.get("Content-Length") or 0)
        return n or None
    except Exception:
        return None


def show_area(rep, raw, http=requests):
    t = time.time()
    found = area_datasets(raw)
    for f in found:  # the catalogue often has no size: ask the server (HEAD = no download)
        for r in f["gtfs"]:
            if not isinstance(r.get("size"), (int, float)) and r.get("url"):
                r["size"] = head_size(r["url"], http)
    rep.add("transport.data.gouv.fr: Lyon-area networks", "PASS" if found else "FAIL", time.time() - t, f"{len(found)} dataset(s)")
    for f in found:
        for r in f["gtfs"]:
            size = f"{r['size'] / 1e6:.1f} MB" if isinstance(r.get("size"), (int, float)) else "size unknown"
            print(f"       - {f['dataset']['title'][:50]:50} | {size:12} | resource {r['id']} | {(r.get('title') or '')[:40]}")
    return found


def check_gtfs(rep, found, max_mb, http=requests, today=None, resource_id=None):
    from data.storage import Storage
    from transport import datagouv
    from transport.gtfs import GtfsFeed, _rows
    if resource_id:  # you chose the file yourself (still limited by the app's own max download size)
        pick = next(((f["dataset"], r) for f in found for r in f["gtfs"] if str(r["id"]) == str(resource_id)), None)
    else:
        pick = pick_smallest(found, max_mb)
    if not pick:
        why = f"resource {resource_id} is not in the list above" if resource_id else \
            f"no file with a known size under {max_mb} MB (try --max-mb 80, or --resource <id> from the list above)"
        rep.add("GTFS: pick a Lyon timetable", "SKIP", 0, why)
        return
    ds, res = pick
    storage = Storage()
    s = storage.load_settings()
    t = time.time()
    info, msg = datagouv.ensure_feed(storage, s, ds, res, http=http)
    rep.add(f"GTFS: download '{ds['title'][:40]}'", "PASS" if info else "FAIL", time.time() - t, msg)
    if not info:
        return
    feed = GtfsFeed(info.path)
    t = time.time()
    n = len(feed.stops())
    rep.add("GTFS: read stops", "PASS" if n else "FAIL", time.time() - t, f"{n} stops")
    t = time.time()
    vf, vt = feed.validity()
    today = today or date.today()
    rep.add("GTFS: date validity", "PASS" if vf and vt and vt >= today else "FAIL", time.time() - t, f"valid {vf} -> {vt}")
    day = next((today + timedelta(days=i) for i in range(14) if feed.service_ids_on(today + timedelta(days=i))), None)
    if not day:
        rep.add("GTFS: direct-connection search", "FAIL", 0, "no service in the next 14 days")
        return
    active = feed.service_ids_on(day)
    with feed._zf() as zf:  # one real trip of that day: its first and last stop must be connected
        trip = next((r["trip_id"] for r in _rows(zf, "trips.txt") if r.get("service_id") in active), None)
        calls = sorted((int(r.get("stop_sequence") or 0), r["stop_id"]) for r in _rows(zf, "stop_times.txt") if r["trip_id"] == trip)
    if len(calls) < 2:
        rep.add("GTFS: direct-connection search", "FAIL", 0, "could not find a trip with 2 stops")
        return
    a, b = calls[0][1], calls[-1][1]
    t = time.time()
    feed.ensure_index()
    rep.add("GTFS: one-time local index", "PASS", time.time() - t, "built once per downloaded file (reused afterwards)")
    for label in ("first query", "same query again"):
        t = time.time()
        js = feed.connections([a], [b], day)
        rep.add(f"GTFS: direct connection ({label})", "PASS" if any(j["trip_id"] == trip for j in js) else "FAIL",
                time.time() - t, f"{len(js)} trip(s) {a} -> {b} on {day}")


def check_ignav(rep, route, ask=input):
    from config.settings import secret
    from data.storage import Storage
    from flight_engine.base_provider import SearchRequest
    from flight_engine.ignav import IgnavProvider
    from flight_engine.normalizer import ignav_to_offers
    if not secret("IGNAV_API_KEY"):
        rep.add("Ignav: one-way search", "SKIP", 0, "IGNAV_API_KEY is not set in .env")
        return
    o, d = route.upper().split("-")
    day = (date.today() + timedelta(days=30)).isoformat()
    if not _confirm(f"Ignav one-way {o}->{d} on {day}: 1 request from your free 1,000 (counted against your caps).", ask):
        rep.add("Ignav: one-way search", "SKIP", 0, "not confirmed")
        return
    storage = Storage()
    s = storage.load_settings()
    prov = IgnavProvider(s, storage)
    body = {"origin": o, "destination": d, "departure_date": day, "adults": 1, "cabin_class": s.cabin, "market": s.market,
            "allow_self_transfer": s.allow_self_transfer}
    t = time.time()
    try:
        resp = prov._post("/fares/one-way", body)  # same call the app makes; enforces your caps
    except Exception as e:
        rep.add("Ignav: one-way search", "FAIL", time.time() - t, str(e))
        return
    secs = time.time() - t
    p = _save("ignav_one_way.json", resp)
    shape = ignav_shape(resp)
    try:
        offers = ignav_to_offers(resp, SearchRequest(o, d, day, None, 1, s.cabin, s.max_stops, s.market, s.allow_self_transfer, "out"))
        err = ""
    except Exception as e:
        offers, err = [], f"normalizer crashed: {type(e).__name__}: {e}"
    ok = not err and not shape["expected_missing"] and (offers or shape["n_itineraries"] == 0)
    rep.add("Ignav: response matches ignav_to_offers()", "PASS" if ok else "FAIL", secs,
            f"{shape['n_itineraries']} itineraries -> {len(offers)} offers {err}")
    print(f"       top-level keys: {shape['top_keys']}\n       observed_at: {shape['observed_at']}")
    print(f"       itinerary keys: {shape['itinerary_keys']}\n       price: {shape['price']}\n       bags: {shape['bags']}")
    print(f"       segment keys: {shape['segment_keys']}\n       missing fields the app expects: {shape['expected_missing'] or 'none'}")
    print(f"       raw response saved to {p}")


def check_ignav_airport(rep, code="LYS", ask=input):
    from config.settings import secret
    from data.storage import Storage
    from flight_engine.ignav import IgnavProvider, airport_codes
    if not secret("IGNAV_API_KEY"):
        rep.add("Ignav: airport search", "SKIP", 0, "IGNAV_API_KEY is not set in .env")
        return
    if not _confirm(f"Ignav airport search for '{code}': 1 request from your free 1,000 (counted against your caps).", ask):
        rep.add("Ignav: airport search", "SKIP", 0, "not confirmed")
        return
    storage = Storage()
    t = time.time()
    try:
        data = IgnavProvider(storage.load_settings(), storage)._get("/airports", {"q": code, "limit": 10})
    except Exception as e:
        rep.add("Ignav: airport search", "FAIL", time.time() - t, str(e))
        return
    p = _save("ignav_airports.json", data)
    codes = airport_codes(data)
    ok = codes is not None and code in codes
    rep.add("Ignav: airport answer understood by the app", "PASS" if ok else "FAIL", time.time() - t,
            f"codes found: {sorted(codes)[:10] if codes is not None else 'format not recognised'}; raw answer saved to {p}")


def check_ors(rep, ask=input):
    from config.settings import secret
    from data import budget
    from data.storage import Storage
    from transport.routes import ORS_URL
    key = secret("ORS_API_KEY")
    if not key:
        rep.add("ORS: driving request", "SKIP", 0, "ORS_API_KEY is not set in .env")
        return
    if not _confirm("OpenRouteService: 1 driving request Lyon centre -> Lyon-Saint Exupery airport (free-plan quota).", ask):
        rep.add("ORS: driving request", "SKIP", 0, "not confirmed")
        return
    storage = Storage()
    ok, why = budget.check("ors", storage.load_settings(), storage)
    if not ok:
        rep.add("ORS: driving request", "SKIP", 0, why)
        return
    storage.usage_incr("ors")
    t = time.time()
    try:  # same URL and body as transport/routes.py ors_drive(); the key goes in a header and is never printed
        r = requests.post(ORS_URL, json={"coordinates": [[4.8357, 45.7640], [5.0811, 45.7256]]},
                          headers={"Authorization": key, "Content-Type": "application/json"}, timeout=30)
        r.raise_for_status()
        resp = r.json()
    except Exception as e:
        rep.add("ORS: driving request", "FAIL", time.time() - t, f"{type(e).__name__} (HTTP {getattr(getattr(e, 'response', None), 'status_code', '?')})")
        return
    shape = ors_shape(resp)
    _save("ors_drive.json", resp)
    rep.add("ORS: response matches ors_drive()", "PASS" if shape["ok"] else "FAIL", time.time() - t, f"summary={shape['summary']}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Check the live services used by Flight Finder (see the top of this file).")
    ap.add_argument("--gtfs", action="store_true", help="download ONE small Lyon-area GTFS timetable and test it")
    ap.add_argument("--max-mb", type=float, default=15, help="size limit for that timetable (default 15 MB)")
    ap.add_argument("--resource", help="test THIS timetable resource id (from the list) instead of the smallest one")
    ap.add_argument("--ignav", action="store_true", help="ONE Ignav one-way search (asks first)")
    ap.add_argument("--route", default="LYS-BCN", help="route for the Ignav check (default LYS-BCN)")
    ap.add_argument("--ignav-airport", action="store_true", help="ONE Ignav airport search (asks first)")
    ap.add_argument("--ors", action="store_true", help="ONE OpenRouteService driving request (asks first)")
    a = ap.parse_args(argv)
    rep = Report()
    check_nominatim(rep)
    check_fx(rep)
    raw = check_catalogue(rep)
    if raw:
        found = show_area(rep, raw)
        if a.gtfs:
            check_gtfs(rep, found, a.max_mb, resource_id=a.resource)
    if a.ignav:
        check_ignav(rep, a.route)
    if a.ignav_airport:
        check_ignav_airport(rep)
    if a.ors:
        check_ors(rep)
    return rep.summary()


if __name__ == "__main__":
    sys.exit(main())
