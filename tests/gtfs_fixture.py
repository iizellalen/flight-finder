"""FICTIONAL GTFS feed + fake HTTP for tests (nothing here is real transport data)."""
import io
import zipfile

CAL = "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\nWEEK,1,1,1,1,1,0,0,20260101,20261231\n"
FILES = {
    "agency.txt": "agency_id,agency_name\nAG1,Rail Zeta\n",
    "stops.txt": ("stop_id,stop_name,stop_lat,stop_lon,location_type,parent_station\n"
                  "S_A,Gare Alpha,10.000,10.000,0,\nS_AIR,Aeroport Beta,10.050,10.050,0,\nS_FAR,Far Village,12.000,12.000,0,\nS_ENT,Entrance,10.0001,10.0001,2,\n"),
    "routes.txt": "route_id,agency_id,route_short_name,route_type\nR1,AG1,Z1,2\nR2,AG1,B9,3\n",
    "trips.txt": ("route_id,service_id,trip_id,trip_headsign\nR1,WEEK,T1,Beta\nR1,WEEK,T2,Beta\nR1,WEEK,T3,Alpha\nR2,WEEK,T4,Beta\nR1,OTHER,T5,Beta\n"),
    "stop_times.txt": ("trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                       "T1,07:00:00,07:00:00,S_A,1\nT1,07:40:00,07:40:00,S_AIR,2\n"
                       "T2,09:00:00,09:00:00,S_A,1\nT2,09:45:00,09:45:00,S_AIR,2\n"
                       "T3,10:00:00,10:00:00,S_AIR,1\nT3,10:40:00,10:40:00,S_A,2\n"
                       "T4,08:00:00,08:00:00,S_A,1\nT4,09:30:00,09:30:00,S_AIR,2\n"
                       "T5,11:00:00,11:00:00,S_A,1\nT5,11:40:00,11:40:00,S_AIR,2\n"),
    "calendar.txt": CAL,
    "calendar_dates.txt": "service_id,date,exception_type\nWEEK,20261225,2\nOTHER,20261207,1\n",
}


def make_zip(path=None, files=None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for n, c in (files or FILES).items():
            zf.writestr(n, c)
    data = buf.getvalue()
    if path:
        open(path, "wb").write(data)
    return data


class FakeResp:
    def __init__(self, content=b"", status=200, headers=None, payload=None):
        self.content, self.status_code, self.headers, self._p = content, status, headers or {}, payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_content(self, n):
        for i in range(0, len(self.content), n):
            yield self.content[i:i + n]

    def json(self):
        return self._p


class FakeHttp:
    def __init__(self, handler):
        self.handler, self.calls = handler, []

    def get(self, url, **kw):
        self.calls.append((url, kw.get("headers") or {}))
        return self.handler(url, kw)
