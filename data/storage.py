"""Tiny SQLite persistence: settings, saved searches, manual offers, caches, API usage counters."""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from typing import Optional

from config.settings import UserSettings
from models import FlightOffer, offer_from_json, offer_to_json, utcnow

DEFAULT_DB = os.getenv("FF_DB_PATH") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "local_data", "flightfinder.sqlite")

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS searches(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, payload TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS manual_offers(id INTEGER PRIMARY KEY AUTOINCREMENT, payload TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS cache(key TEXT PRIMARY KEY, kind TEXT, payload TEXT, created TEXT, ttl_s INTEGER);
CREATE TABLE IF NOT EXISTS api_usage(provider TEXT, month TEXT, count INTEGER, PRIMARY KEY(provider, month));
CREATE TABLE IF NOT EXISTS api_usage_daily(provider TEXT, day TEXT, count INTEGER, PRIMARY KEY(provider, day));
CREATE TABLE IF NOT EXISTS locations(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, payload TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS transport_entries(entry_id TEXT PRIMARY KEY, payload TEXT, created TEXT, updated TEXT);
CREATE TABLE IF NOT EXISTS offer_extras(sig TEXT PRIMARY KEY, payload TEXT, updated TEXT);
CREATE TABLE IF NOT EXISTS saved_itineraries(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, payload TEXT, created TEXT, updated TEXT);
CREATE TABLE IF NOT EXISTS route_seen(provider TEXT, origin TEXT, dest TEXT, day TEXT, n INTEGER, PRIMARY KEY(provider, origin, dest, day));
"""


class Storage:
    def __init__(self, path: Optional[str] = None):
        self.path = os.path.abspath(path or DEFAULT_DB)
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with closing(sqlite3.connect(self.path)) as c:
            c.executescript(SCHEMA)
            c.commit()

    def _run(self, sql: str, args=(), fetch: str = "none"):
        with closing(sqlite3.connect(self.path)) as c:
            cur = c.execute(sql, args)
            out = cur.fetchall() if fetch == "all" else cur.fetchone() if fetch == "one" else None
            c.commit()
            return out

    # settings -----------------------------------------------------------
    def load_settings(self) -> UserSettings:
        row = self._run("SELECT value FROM kv WHERE key='settings'", fetch="one")
        return UserSettings.from_dict(json.loads(row[0])) if row else UserSettings()

    def save_settings(self, s: UserSettings) -> None:
        self._run("INSERT OR REPLACE INTO kv(key,value) VALUES('settings',?)", (json.dumps(s.to_dict()),))

    # saved searches -----------------------------------------------------
    def save_search(self, name: str, s: UserSettings) -> None:
        self._run("INSERT INTO searches(name,payload,created) VALUES(?,?,?)", (name, json.dumps(s.to_dict()), utcnow().isoformat()))

    def list_searches(self) -> list:
        return [(r[0], r[1], r[2], UserSettings.from_dict(json.loads(r[3]))) for r in
                self._run("SELECT id,name,created,payload FROM searches ORDER BY id DESC", fetch="all")]

    def delete_search(self, sid: int) -> None:
        self._run("DELETE FROM searches WHERE id=?", (sid,))

    # manual offers ------------------------------------------------------
    def add_manual_offers(self, offers: list) -> None:
        for o in offers:
            self._run("INSERT INTO manual_offers(payload,created) VALUES(?,?)", (offer_to_json(o), utcnow().isoformat()))

    def list_manual_offers(self) -> list:
        return [(r[0], offer_from_json(r[1])) for r in self._run("SELECT id,payload FROM manual_offers ORDER BY id", fetch="all")]

    def delete_manual_offer(self, oid: int) -> None:
        self._run("DELETE FROM manual_offers WHERE id=?", (oid,))

    def clear_manual_offers(self) -> None:
        self._run("DELETE FROM manual_offers")

    # cache --------------------------------------------------------------
    def cache_get(self, key: str):
        """Returns (payload_str, created_datetime) or None when absent/expired."""
        row = self._run("SELECT payload,created,ttl_s FROM cache WHERE key=?", (key,), fetch="one")
        if not row:
            return None
        created = datetime.fromisoformat(row[1])
        if utcnow() > created + timedelta(seconds=row[2]):
            return None
        return row[0], created

    def cache_set(self, key: str, kind: str, payload: str, ttl_s: int) -> None:
        self._run("INSERT OR REPLACE INTO cache(key,kind,payload,created,ttl_s) VALUES(?,?,?,?,?)",
                  (key, kind, payload, utcnow().isoformat(), int(ttl_s)))

    def cache_clear(self, kind: Optional[str] = None) -> None:
        if kind:
            self._run("DELETE FROM cache WHERE kind=?", (kind,))
        else:
            self._run("DELETE FROM cache")

    # API usage ----------------------------------------------------------
    @staticmethod
    def month() -> str:
        return utcnow().strftime("%Y-%m")

    def usage_get(self, provider: str) -> int:
        row = self._run("SELECT count FROM api_usage WHERE provider=? AND month=?", (provider, self.month()), fetch="one")
        return row[0] if row else 0

    @staticmethod
    def day() -> str:
        return utcnow().strftime("%Y-%m-%d")

    def usage_day_get(self, provider: str) -> int:
        row = self._run("SELECT count FROM api_usage_daily WHERE provider=? AND day=?", (provider, self.day()), fetch="one")
        return row[0] if row else 0

    def usage_incr(self, provider: str, n: int = 1) -> None:
        self._run("INSERT INTO api_usage(provider,month,count) VALUES(?,?,?) "
                  "ON CONFLICT(provider,month) DO UPDATE SET count=count+?", (provider, self.month(), n, n))
        self._run("INSERT INTO api_usage_daily(provider,day,count) VALUES(?,?,?) "
                  "ON CONFLICT(provider,day) DO UPDATE SET count=count+?", (provider, self.day(), n, n))

    # saved locations ----------------------------------------------------
    def save_location(self, name: str, data: dict, loc_id: Optional[int] = None) -> None:
        if loc_id:
            self._run("UPDATE locations SET name=?, payload=? WHERE id=?", (name, json.dumps(data), loc_id))
        else:
            self._run("INSERT INTO locations(name,payload,created) VALUES(?,?,?)", (name, json.dumps(data), utcnow().isoformat()))

    def list_locations(self) -> list:
        return [(r[0], r[1], json.loads(r[2])) for r in self._run("SELECT id,name,payload FROM locations ORDER BY name", fetch="all")]

    def delete_location(self, loc_id: int) -> None:
        self._run("DELETE FROM locations WHERE id=?", (loc_id,))

    # manual transport entries (prices + journeys) ---------------------------
    def save_entry(self, e) -> None:
        from models import entry_to_json
        now = utcnow().isoformat(timespec="seconds")
        e.updated_at = now
        e.created_at = e.created_at or now
        self._run("INSERT INTO transport_entries(entry_id,payload,created,updated) VALUES(?,?,?,?) "
                  "ON CONFLICT(entry_id) DO UPDATE SET payload=excluded.payload, updated=excluded.updated",
                  (e.entry_id, entry_to_json(e), e.created_at, now))

    def list_entries(self) -> list:
        from models import entry_from_json
        return [entry_from_json(r[0]) for r in self._run("SELECT payload FROM transport_entries ORDER BY created", fetch="all")]

    def delete_entry(self, entry_id: str) -> None:
        self._run("DELETE FROM transport_entries WHERE entry_id=?", (entry_id,))

    # manual additions to flight offers (extra fees etc.), keyed by flight signature -----
    def get_extras(self) -> dict:
        return {r[0]: json.loads(r[1]) for r in self._run("SELECT sig,payload FROM offer_extras", fetch="all")}

    def set_extras(self, sig: str, data: dict) -> None:
        self._run("INSERT OR REPLACE INTO offer_extras(sig,payload,updated) VALUES(?,?,?)", (sig, json.dumps(data), utcnow().isoformat()))

    def delete_extras(self, sig: str) -> None:
        self._run("DELETE FROM offer_extras WHERE sig=?", (sig,))

    # saved itineraries -------------------------------------------------------
    def save_itinerary(self, name: str, payload: dict, sid: Optional[int] = None) -> int:
        now = utcnow().isoformat(timespec="seconds")
        if sid:
            self._run("UPDATE saved_itineraries SET name=?, payload=?, updated=? WHERE id=?", (name, json.dumps(payload), now, sid))
            return sid
        self._run("INSERT INTO saved_itineraries(name,payload,created,updated) VALUES(?,?,?,?)", (name, json.dumps(payload), now, now))
        return self._run("SELECT MAX(id) FROM saved_itineraries", fetch="one")[0]

    def list_itineraries(self) -> list:
        return [(r[0], r[1], r[2], r[3]) for r in self._run("SELECT id,name,created,updated FROM saved_itineraries ORDER BY id DESC", fetch="all")]

    def get_itinerary(self, sid: int) -> Optional[dict]:
        r = self._run("SELECT payload FROM saved_itineraries WHERE id=?", (sid,), fetch="one")
        return json.loads(r[0]) if r else None

    def delete_itinerary(self, sid: int) -> None:
        self._run("DELETE FROM saved_itineraries WHERE id=?", (sid,))

    # route support learned from real search results (never guessed) ------------
    def route_seen(self, provider: str, o: str, d: str, n: int) -> None:
        self._run("INSERT OR REPLACE INTO route_seen(provider,origin,dest,day,n) VALUES(?,?,?,?,?)", (provider, o, d, self.day(), n))

    def route_history(self, provider: str, o: str, d: str, days: int = 14) -> tuple:
        """(searches_with_results, searches_without_results) in the last `days` days."""
        rows = self._run("SELECT n FROM route_seen WHERE provider=? AND origin=? AND dest=? AND day>=?",
                         (provider, o, d, (utcnow() - timedelta(days=days)).strftime("%Y-%m-%d")), fetch="all")
        return sum(1 for r in rows if r[0] > 0), sum(1 for r in rows if r[0] == 0)
