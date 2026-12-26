"""transport.data.gouv.fr integration (the ONLY transport data source used for French public transport).
The platform is a CATALOGUE of open datasets (GTFS timetables, GTFS-RT / SIRI real-time feeds, NeTEx...). It is NOT a journey planner and
its data contains NO ticket prices. Coverage and update frequency vary by network; not every operator is present.
Nothing is downloaded unless you ask (button) and everything is cached on disk with its date, so old data is never shown as current."""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Optional

import requests

from airports.discovery import haversine_km
from data import budget
from models import GeoPoint, utcnow
from transport.gtfs import GtfsFeed

CATALOGUE_URL = "https://transport.data.gouv.fr/api/datasets"
MIN_INTERVAL_S = 1.0
_last_call = [0.0]
_feeds: dict = {}


class DataGouvError(Exception):
    pass


@dataclass
class FeedInfo:
    resource_id: str
    dataset_id: str
    dataset_title: str
    path: str
    url: str
    downloaded_at: str
    source_updated: str = ""
    sha256: str = ""
    size: int = 0
    etag: str = ""
    last_modified: str = ""
    valid_from: str = ""
    valid_to: str = ""
    bbox: list = field(default_factory=list)
    n_stops: int = 0
    rt_urls: list = field(default_factory=list)
    publisher: str = ""

    def covers(self, lat: float, lon: float, margin_km: float = 10) -> bool:
        if not self.bbox:
            return False
        s, w, n, e = self.bbox
        dlat = margin_km / 111.0
        return (s - dlat) <= lat <= (n + dlat) and (w - dlat * 1.5) <= lon <= (e + dlat * 1.5)


def _pause():
    wait = MIN_INTERVAL_S - (time.time() - _last_call[0])
    if wait > 0:
        time.sleep(wait)
    _last_call[0] = time.time()


def feed_dir(storage) -> str:
    d = os.environ.get("FF_GTFS_DIR") or os.path.join(os.path.dirname(storage.path), "gtfs")
    os.makedirs(d, exist_ok=True)
    return d


# ------------------------------------------------------------------ catalogue
def _fmt(r: dict) -> str:
    return (r.get("format") or "").strip().lower()


def slim_record(d: dict) -> Optional[dict]:
    """Keep only what we need, and only datasets offering timetable/real-time resources."""
    res = [r for r in d.get("resources", []) if _fmt(r) == "gtfs" or _fmt(r).startswith("gtfs-rt") or _fmt(r).startswith("siri")]
    if not any(_fmt(r) == "gtfs" for r in res):
        return None
    return {"id": d.get("id") or d.get("datagouv_id"), "title": d.get("title", ""), "page_url": d.get("page_url", ""),
            "publisher": (d.get("publisher") or {}).get("name", ""), "type": d.get("type", ""), "updated": d.get("updated", ""),
            "areas": [a.get("nom", "") for a in d.get("covered_area", []) or []],
            "resources": [{"id": r.get("id"), "format": r.get("format"), "url": r.get("url"), "original_url": r.get("original_url"),
                           "updated": r.get("updated"), "available": r.get("is_available", True), "title": r.get("title", "")} for r in res]}


def load_catalogue(storage, s, force: bool = False, http=requests) -> tuple:
    """Returns (records, info). Cached 24 h. One catalogue download = one counted request."""
    key = "datagouv|catalogue"
    if not force:
        hit = storage.cache_get(key)
        if hit:
            return json.loads(hit[0]), {"retrieved_at": hit[1].isoformat(timespec="minutes"), "from_cache": True}
    _pause()
    try:
        storage.usage_incr("datagouv-catalogue")
        r = http.get(CATALOGUE_URL, timeout=180, headers={"User-Agent": "flight-finder-personal/0.1"})
        r.raise_for_status()
        raw = r.json()
    except Exception as e:
        raise DataGouvError(f"Could not read the transport.data.gouv.fr catalogue ({type(e).__name__}). Check your internet connection and retry later.")
    recs = [x for x in (slim_record(d) for d in raw) if x]
    storage.cache_set(key, "datagouv", json.dumps(recs), 24 * 3600)
    return recs, {"retrieved_at": utcnow().isoformat(timespec="minutes"), "from_cache": False}


def search_datasets(records: list, query: str = "", limit: int = 40) -> list:
    toks = [t for t in (query or "").lower().split() if t]
    out = []
    for r in records:
        hay = " ".join([r["title"], r["publisher"], " ".join(r["areas"])]).lower()
        if all(t in hay for t in toks):
            out.append(r)
    return out[:limit]


# ------------------------------------------------------------------ local feeds
def _meta_path(storage, resource_id) -> str:
    return os.path.join(feed_dir(storage), f"{resource_id}.json")


def list_feeds(storage) -> list:
    out = []
    for f in sorted(os.listdir(feed_dir(storage))):
        if f.endswith(".json"):
            try:
                out.append(FeedInfo(**json.load(open(os.path.join(feed_dir(storage), f)))))
            except Exception:
                continue
    return out


def freshness(info: FeedInfo, s, on: Optional[date] = None) -> tuple:
    """(level, message). level: fresh | old | outside. Outdated data is never presented as current."""
    age = (utcnow() - datetime.fromisoformat(info.downloaded_at)).days
    vf = date.fromisoformat(info.valid_from) if info.valid_from else None
    vt = date.fromisoformat(info.valid_to) if info.valid_to else None
    if on and ((vf and on < vf) or (vt and on > vt)):
        return "outside", f"Timetable valid {info.valid_from or '?'} → {info.valid_to or '?'}: it does NOT cover {on}."
    if age > s.gtfs_max_age_days:
        return "old", f"Downloaded {age} days ago (limit {s.gtfs_max_age_days}): may be outdated, update it."
    return "fresh", f"Downloaded {age} day(s) ago" + (f", valid until {info.valid_to}" if info.valid_to else "") + "."


def ensure_feed(storage, s, dataset: dict, resource: dict, force: bool = False, http=requests) -> tuple:
    """Download (or reuse) one GTFS file. Returns (FeedInfo | None, message). Never raises for network problems."""
    rid = str(resource["id"])
    if not re.fullmatch(r"[A-Za-z0-9_-]+", rid):  # the id becomes a file name: never let it point to another folder
        return None, "This timetable has an unexpected id: not downloaded."
    mp = _meta_path(storage, rid)
    meta = None
    if os.path.exists(mp):
        meta = FeedInfo(**json.load(open(mp)))
        age = (utcnow() - datetime.fromisoformat(meta.downloaded_at)).days
        if not force and age <= s.gtfs_max_age_days and os.path.exists(meta.path):
            return meta, f"Reused the file downloaded {age} day(s) ago (no request made)."
    ok, why = budget.check("datagouv-download", s, storage)
    if not ok:
        return meta, why + " The existing local file (if any) is kept."
    url = resource.get("url") or resource.get("original_url")
    headers = {"User-Agent": "flight-finder-personal/0.1"}
    if meta and os.path.exists(meta.path):  # conditional request: do not re-download an unchanged file
        if meta.etag:
            headers["If-None-Match"] = meta.etag
        if meta.last_modified:
            headers["If-Modified-Since"] = meta.last_modified
    _pause()
    try:
        storage.usage_incr("datagouv-download")
        r = http.get(url, headers=headers, stream=True, timeout=120)
        if r.status_code == 304 and meta:
            meta.downloaded_at = utcnow().isoformat(timespec="seconds")
            json.dump(asdict(meta), open(mp, "w"))
            return meta, "The file has not changed on the server: kept the local copy and refreshed its date."
        r.raise_for_status()
        limit = s.gtfs_max_mb * 1024 * 1024
        if int(r.headers.get("Content-Length") or 0) > limit:
            return meta, f"File is larger than your limit of {s.gtfs_max_mb} MB: not downloaded (raise the limit in Settings)."
        tmp = os.path.join(feed_dir(storage), rid + ".part")
        h, size = hashlib.sha256(), 0
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                size += len(chunk)
                if size > limit:
                    f.close()
                    os.remove(tmp)
                    return meta, f"File exceeded {s.gtfs_max_mb} MB while downloading: stopped."
                h.update(chunk)
                f.write(chunk)
    except Exception as e:
        return meta, f"Download failed ({type(e).__name__}). Existing local data (if any) is kept."
    feed = GtfsFeed(tmp)
    valid, problem = feed.is_valid()
    if not valid:
        os.remove(tmp)
        return meta, f"The downloaded file is not a usable GTFS timetable ({problem})."
    dest = os.path.join(feed_dir(storage), rid + ".zip")
    os.replace(tmp, dest)
    feed = GtfsFeed(dest)
    vf, vt = feed.validity()
    info = FeedInfo(rid, dataset["id"], dataset["title"], dest, url, utcnow().isoformat(timespec="seconds"), resource.get("updated") or "",
                    h.hexdigest(), size, r.headers.get("ETag", ""), r.headers.get("Last-Modified", ""), vf.isoformat() if vf else "",
                    vt.isoformat() if vt else "", list(feed.bbox() or []), len(feed.stops()),
                    [x["url"] for x in dataset["resources"] if _fmt(x).startswith("gtfs-rt") and x.get("url")], dataset.get("publisher", ""))
    json.dump(asdict(info), open(mp, "w"))
    _feeds.pop(info.path, None)
    return info, f"Downloaded {size / 1e6:.1f} MB; {info.n_stops} stops; timetable valid {info.valid_from or '?'} → {info.valid_to or '?'}."


def delete_feed(storage, resource_id: str) -> None:
    mp = _meta_path(storage, resource_id)
    if os.path.exists(mp):
        info = FeedInfo(**json.load(open(mp)))
        for p in (info.path, mp, info.path + ".idx.sqlite"):
            if os.path.exists(p):
                os.remove(p)
        _feeds.pop(info.path, None)


def open_feed(info: FeedInfo) -> GtfsFeed:
    f = _feeds.get(info.path)
    if f is None:
        f = _feeds[info.path] = GtfsFeed(info.path)
    return f


# ------------------------------------------------------------------ journeys & real time
def journeys_between(storage, s, a: GeoPoint, b: GeoPoint, on: date) -> tuple:
    """Direct scheduled services between two places on a date, from the timetables you downloaded.
    Returns (journeys, notes). Never invents a connection: no timetable / no service => empty list + a clear note."""
    notes, out = [], []
    infos = [i for i in list_feeds(storage) if i.covers(a.lat, a.lon) and i.covers(b.lat, b.lon)]
    if not infos:
        return [], ["No downloaded public timetable covers both places (Transport page → download one from transport.data.gouv.fr)."]
    for info in infos:
        level, msg = freshness(info, s, on)
        if level == "outside":
            notes.append(f"{info.dataset_title}: {msg}")
            continue
        key = f"gtfs|{info.sha256[:16]}|{a.lat:.3f},{a.lon:.3f}|{b.lat:.3f},{b.lon:.3f}|{on}"
        hit = storage.cache_get(key)
        if hit:
            js = json.loads(hit[0])
            for j in js:
                j["dep"], j["arr"] = datetime.fromisoformat(j["dep"]), datetime.fromisoformat(j["arr"])
        else:
            feed = open_feed(info)
            fs, ts = feed.near(a.lat, a.lon, s.gtfs_stop_radius_m), feed.near(b.lat, b.lon, s.gtfs_stop_radius_m)
            js = feed.connections([x["id"] for x in fs], [x["id"] for x in ts], on)
            storage.cache_set(key, "gtfs", json.dumps(js, default=lambda o: o.isoformat()), 12 * 3600)
        for j in js:
            j.update(feed_id=info.resource_id, feed_title=info.dataset_title, freshness=msg, freshness_level=level,
                     key=f"{info.resource_id}|{j['trip_id']}|{on}|{j['from_stop']}|{j['to_stop']}", rt_urls=info.rt_urls)
            out.append(j)
        if level == "old":
            notes.append(f"{info.dataset_title}: {msg}")
    if not out and not notes:
        notes.append(f"No direct train/bus service between these places on {on} in the downloaded timetables (transfers are not planned).")
    return out, notes


def fetch_realtime(storage, s, url: str, http=requests) -> tuple:
    """GTFS-RT trip updates, only if the optional package is installed and the feed is fresh. Returns (data | None, message)."""
    try:
        from google.transit import gtfs_realtime_pb2
    except ImportError:
        return None, "Real-time reading needs the optional package gtfs-realtime-bindings (pip install gtfs-realtime-bindings)."
    key = "rt|" + url
    hit = storage.cache_get(key)
    if hit:
        return json.loads(hit[0]), ""
    try:
        _pause()
        r = http.get(url, timeout=20, headers={"User-Agent": "flight-finder-personal/0.1"})
        r.raise_for_status()
        msg = gtfs_realtime_pb2.FeedMessage()
        msg.ParseFromString(r.content)
    except Exception as e:
        return None, f"Real-time feed unavailable ({type(e).__name__})."
    age = time.time() - msg.header.timestamp if msg.header.timestamp else 1e9
    if age > s.rt_max_age_s:
        return None, f"Real-time feed is {age / 60:.0f} min old (limit {s.rt_max_age_s // 60} min): ignored."
    ups = {}
    for e in msg.entity:
        if e.HasField("trip_update"):
            tu = e.trip_update
            delay = None
            for stu in tu.stop_time_update:
                if stu.HasField("arrival") and stu.arrival.HasField("delay"):
                    delay = stu.arrival.delay
                elif stu.HasField("departure") and stu.departure.HasField("delay"):
                    delay = stu.departure.delay
                if delay is not None:
                    break
            ups[tu.trip.trip_id] = {"delay_min": None if delay is None else delay / 60, "cancelled": tu.trip.schedule_relationship == 3}
    data = {"as_of": msg.header.timestamp, "updates": ups}
    storage.cache_set(key, "rt", json.dumps(data), 60)
    return data, ""


def apply_realtime(storage, s, journeys: list) -> list:
    """Adds j['realtime'] = {...} ONLY when a fresh real-time feed really contains the trip; otherwise j['realtime'] = None."""
    if not s.use_realtime:
        return journeys
    feeds = {}
    for j in journeys:
        j["realtime"] = None
        for url in j.get("rt_urls", []):
            if url not in feeds:
                feeds[url] = fetch_realtime(storage, s, url)[0]
            d = feeds[url]
            if d and j["trip_id"] in d["updates"]:
                u = d["updates"][j["trip_id"]]
                j["realtime"] = {**u, "as_of": datetime.fromtimestamp(d["as_of"], timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")}
                break
    return journeys
