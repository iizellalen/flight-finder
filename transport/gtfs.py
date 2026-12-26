"""Minimal GTFS reader (no extra dependencies). Scope, stated honestly:
  * DIRECT services only (one trip that serves both the origin stop and the destination stop). No transfers are planned.
  * Trips defined only by frequencies.txt are not expanded; trips that started the previous service day are ignored.
  * GTFS contains timetables, NOT ticket prices."""
from __future__ import annotations

import csv
import io
import os
import sqlite3
import zipfile
from contextlib import closing
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from typing import Optional

from airports.discovery import haversine_km

REQUIRED = ("stops.txt", "stop_times.txt", "trips.txt")
MAX_UNZIPPED_BYTES = 4 * 1024 ** 3  # refuse files that would expand to a huge size ("zip bombs")


def _rows(zf: zipfile.ZipFile, name: str):
    try:
        info = zf.getinfo(name)
    except KeyError:
        return
    with zf.open(info) as raw:
        for row in csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline="")):
            yield row


def _secs(t: Optional[str]) -> Optional[int]:
    try:
        h, m, s = (t or "").strip().split(":")
        return int(h) * 3600 + int(m) * 60 + int(s)
    except Exception:
        return None


def _day(s: Optional[str]) -> Optional[date]:
    try:
        return datetime.strptime((s or "").strip(), "%Y%m%d").date()
    except Exception:
        return None


def mode_of(route_type) -> str:
    try:
        r = int(route_type)
    except (TypeError, ValueError):
        return "transit"
    if r == 2 or r == 12 or 100 <= r < 200:
        return "train"
    if r in (3, 11) or 200 <= r < 300 or 700 <= r < 800:
        return "bus"
    return "transit"  # tram, metro, ferry, cable car...


INDEX_VERSION = "1"


class GtfsFeed:
    def __init__(self, path: str, use_index: bool = True):
        self.path = path
        self.use_index = use_index
        self._stops = self._routes = self._agencies = self._cal = None

    # ---------------------------------------------------------- local index (built once per downloaded file)
    @property
    def index_path(self) -> str:
        return self.path + ".idx.sqlite"

    def _signature(self) -> str:
        st = os.stat(self.path)
        return f"{INDEX_VERSION}|{st.st_size}|{st.st_mtime_ns}"

    def ensure_index(self) -> str:
        """Copy stop_times/trips into a small SQLite file next to the timetable, ONCE. Rebuilt only when the timetable file changes,
        so a search no longer re-reads the whole (often huge) stop_times.txt. Returns the index path."""
        sig = self._signature()
        if os.path.exists(self.index_path):
            try:
                with closing(sqlite3.connect(self.index_path)) as c:
                    row = c.execute("SELECT value FROM meta WHERE key='signature'").fetchone()
                if row and row[0] == sig:
                    return self.index_path
            except sqlite3.DatabaseError:
                pass
        tmp = self.index_path + ".part"
        if os.path.exists(tmp):
            os.remove(tmp)
        with closing(sqlite3.connect(tmp)) as c, self._zf() as zf:
            c.executescript("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);"
                            "CREATE TABLE st(trip_id TEXT, stop_id TEXT, seq INTEGER, arr INTEGER, dep INTEGER);"
                            "CREATE TABLE trips(trip_id TEXT PRIMARY KEY, service_id TEXT, route_id TEXT, headsign TEXT);")
            rows = []
            for r in _rows(zf, "stop_times.txt"):
                try:
                    seq = int(r.get("stop_sequence") or 0)
                except ValueError:
                    continue
                rows.append((r["trip_id"], r["stop_id"], seq, _secs(r.get("arrival_time")), _secs(r.get("departure_time"))))
                if len(rows) >= 50000:
                    c.executemany("INSERT INTO st VALUES(?,?,?,?,?)", rows)
                    rows = []
            c.executemany("INSERT INTO st VALUES(?,?,?,?,?)", rows)
            c.executemany("INSERT OR REPLACE INTO trips VALUES(?,?,?,?)",
                          ((r["trip_id"], r.get("service_id"), r.get("route_id", ""), r.get("trip_headsign", "")) for r in _rows(zf, "trips.txt")))
            c.execute("CREATE INDEX st_stop ON st(stop_id)")
            c.execute("INSERT INTO meta VALUES('signature', ?)", (sig,))
            c.commit()
        os.replace(tmp, self.index_path)
        return self.index_path

    def _zf(self) -> zipfile.ZipFile:
        return zipfile.ZipFile(self.path)

    def is_valid(self) -> tuple:
        try:
            with self._zf() as zf:
                names = set(zf.namelist())
                unzipped = sum(i.file_size for i in zf.infolist())
            if unzipped > MAX_UNZIPPED_BYTES:
                return False, f"too large once unzipped: {unzipped / 1e9:.1f} GB"
            missing = [n for n in REQUIRED if n not in names]
            return (not missing, f"missing files: {', '.join(missing)}" if missing else "")
        except zipfile.BadZipFile:
            return False, "not a ZIP file"

    def stops(self) -> list:
        if self._stops is None:
            out = []
            with self._zf() as zf:
                for r in _rows(zf, "stops.txt"):
                    try:
                        out.append({"id": r["stop_id"], "name": r.get("stop_name", ""), "lat": float(r["stop_lat"]), "lon": float(r["stop_lon"]),
                                    "type": (r.get("location_type") or "0").strip() or "0", "parent": r.get("parent_station", "")})
                    except (KeyError, ValueError):
                        continue
            self._stops = out
        return self._stops

    def agencies(self) -> dict:
        if self._agencies is None:
            with self._zf() as zf:
                self._agencies = {r.get("agency_id", ""): r.get("agency_name", "") for r in _rows(zf, "agency.txt")}
        return self._agencies

    def routes(self) -> dict:
        if self._routes is None:
            with self._zf() as zf:
                self._routes = {r["route_id"]: {"name": r.get("route_short_name") or r.get("route_long_name") or r["route_id"],
                                                "type": r.get("route_type", ""), "agency": r.get("agency_id", "")} for r in _rows(zf, "routes.txt")}
        return self._routes

    def _calendar(self):
        if self._cal is None:
            cal, exc = {}, {}
            days = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
            with self._zf() as zf:
                for r in _rows(zf, "calendar.txt"):
                    cal[r["service_id"]] = (_day(r.get("start_date")), _day(r.get("end_date")), [(r.get(d) or "0").strip() == "1" for d in days])
                for r in _rows(zf, "calendar_dates.txt"):
                    d = _day(r.get("date"))
                    if d:
                        exc[(r["service_id"], d)] = (r.get("exception_type") or "").strip()
            self._cal = (cal, exc)
        return self._cal

    def validity(self) -> tuple:
        """(first_day, last_day) the timetable covers (feed_info if present, else calendar files)."""
        with self._zf() as zf:
            for r in _rows(zf, "feed_info.txt"):
                a, b = _day(r.get("feed_start_date")), _day(r.get("feed_end_date"))
                if a or b:
                    return a, b
        cal, exc = self._calendar()
        starts = [v[0] for v in cal.values() if v[0]] + [d for (_, d), t in exc.items() if t == "1"]
        ends = [v[1] for v in cal.values() if v[1]] + [d for (_, d), t in exc.items() if t == "1"]
        return (min(starts) if starts else None, max(ends) if ends else None)

    def bbox(self) -> Optional[tuple]:
        st = self.stops()
        if not st:
            return None
        lats, lons = [s["lat"] for s in st], [s["lon"] for s in st]
        return min(lats), min(lons), max(lats), max(lons)

    def service_ids_on(self, d: date) -> set:
        cal, exc = self._calendar()
        active = {sid for sid, (a, b, wd) in cal.items() if a and b and a <= d <= b and wd[d.weekday()]}
        for (sid, day), typ in exc.items():
            if day == d:
                (active.add if typ == "1" else active.discard)(sid)
        return active

    def near(self, lat: float, lon: float, radius_m: float, limit: int = 40) -> list:
        res = []
        for s in self.stops():
            if s["type"] in ("2", "3", "4"):  # entrances, generic nodes, boarding areas
                continue
            d = haversine_km(lat, lon, s["lat"], s["lon"]) * 1000
            if d <= radius_m:
                res.append({**s, "distance_m": round(d)})
        return sorted(res, key=lambda s: s["distance_m"])[:limit]

    def by_name(self, query: str, limit: int = 30) -> list:
        q = (query or "").strip().lower()
        return [s for s in self.stops() if q and q in s["name"].lower() and s["type"] in ("0", "1")][:limit]

    def connections(self, from_ids, to_ids, d: date, limit: int = 60) -> list:
        """Direct trips on day `d` that call at one of `from_ids` and later at one of `to_ids`."""
        F, T = set(from_ids), set(to_ids)
        if not F or not T:
            return []
        active = self.service_ids_on(d)
        if not active:
            return []
        cand = defaultdict(lambda: {"f": [], "t": []})
        if self.use_index:
            with closing(sqlite3.connect(self.ensure_index())) as c:
                ids = sorted(F | T)
                q = ",".join("?" * len(ids))
                for tid, sid, seq, arr, dep in c.execute(f"SELECT trip_id, stop_id, seq, arr, dep FROM st WHERE stop_id IN ({q})", ids):
                    rec = (seq, sid, arr, dep)
                    if sid in F:
                        cand[tid]["f"].append(rec)
                    if sid in T:
                        cand[tid]["t"].append(rec)
                cand = {k: v for k, v in cand.items() if v["f"] and v["t"]}
                found, keys = [], list(cand)
                for i in range(0, len(keys), 500):
                    part = keys[i:i + 500]
                    found += c.execute(f"SELECT rowid, trip_id, service_id, route_id, headsign FROM trips WHERE trip_id IN ({','.join('?' * len(part))})", part).fetchall()
                trips = {tid: {"trip_id": tid, "service_id": svc, "route_id": rid, "trip_headsign": head}
                         for _, tid, svc, rid, head in sorted(found) if svc in active}  # file order, exactly like the plain scan
        else:
            with self._zf() as zf:
                for r in _rows(zf, "stop_times.txt"):
                    sid = r["stop_id"]
                    if sid in F or sid in T:
                        try:
                            seq = int(r.get("stop_sequence") or 0)
                        except ValueError:
                            continue
                        rec = (seq, sid, _secs(r.get("arrival_time")), _secs(r.get("departure_time")))
                        if sid in F:
                            cand[r["trip_id"]]["f"].append(rec)
                        if sid in T:
                            cand[r["trip_id"]]["t"].append(rec)
                cand = {k: v for k, v in cand.items() if v["f"] and v["t"]}
                trips = {r["trip_id"]: r for r in _rows(zf, "trips.txt") if r["trip_id"] in cand and r.get("service_id") in active}
        stops = {s["id"]: s for s in self.stops()}
        routes, agencies = self.routes(), self.agencies()
        base = datetime.combine(d, time(0, 0))
        out = []
        for tid, tr in trips.items():
            best = None
            for f in sorted(cand[tid]["f"]):
                later = [t for t in sorted(cand[tid]["t"]) if t[0] > f[0]]
                if later:
                    best = (f, later[0])
                    break
            if not best:
                continue
            f, t = best
            dep, arr = (f[3] if f[3] is not None else f[2]), (t[2] if t[2] is not None else t[3])
            if dep is None or arr is None or arr < dep:
                continue
            rt = routes.get(tr.get("route_id", ""), {})
            out.append({"trip_id": tid, "route": rt.get("name", ""), "mode": mode_of(rt.get("type")), "agency": agencies.get(rt.get("agency", ""), next(iter(agencies.values()), "")),
                        "headsign": tr.get("trip_headsign", ""), "from_stop": f[1], "to_stop": t[1], "from_name": stops.get(f[1], {}).get("name", f[1]),
                        "to_name": stops.get(t[1], {}).get("name", t[1]), "dep": base + timedelta(seconds=dep), "arr": base + timedelta(seconds=arr),
                        "minutes": (arr - dep) / 60})
        return sorted(out, key=lambda j: j["dep"])[:limit]
