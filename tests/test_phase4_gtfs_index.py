"""Phase 4.1: the one-time SQLite index gives exactly the same connections as the plain scan. FICTIONAL feed only."""
import os
import time
from datetime import date, timedelta

from tests.gtfs_fixture import FILES, make_zip
from transport.gtfs import GtfsFeed

MON = date(2026, 12, 7)


def test_index_gives_identical_results_to_plain_scan(tmp_path):
    p = str(tmp_path / "f.zip")
    make_zip(p)
    fast, slow = GtfsFeed(p), GtfsFeed(p, use_index=False)
    for d in [MON + timedelta(days=i) for i in range(-1, 20)] + [date(2026, 12, 25), date(2027, 6, 1)]:
        for a, b in ((["S_A"], ["S_AIR"]), (["S_AIR"], ["S_A"]), (["S_A", "S_AIR"], ["S_AIR"]), (["S_A"], ["S_FAR"]), (["S_A"], [])):
            assert fast.connections(a, b, d) == slow.connections(a, b, d), (d, a, b)
    assert os.path.exists(fast.index_path) and not os.path.exists(fast.index_path + ".part")


def test_index_is_built_once_and_rebuilt_when_the_file_changes(tmp_path):
    p = str(tmp_path / "f.zip")
    make_zip(p)
    f = GtfsFeed(p)
    assert len(f.connections(["S_A"], ["S_AIR"], MON)) == 4
    built = os.stat(f.index_path).st_mtime_ns
    f.connections(["S_AIR"], ["S_A"], MON)
    assert os.stat(f.index_path).st_mtime_ns == built                        # reused, not rebuilt
    time.sleep(0.01)
    files = dict(FILES, **{"stop_times.txt": FILES["stop_times.txt"] + "T3,10:05:00,10:05:00,S_FAR,3\n"})
    make_zip(p, files)                                                        # a new download of the timetable
    f2 = GtfsFeed(p)
    assert f2.connections(["S_AIR"], ["S_FAR"], MON) == GtfsFeed(p, use_index=False).connections(["S_AIR"], ["S_FAR"], MON)
    assert len(f2.connections(["S_AIR"], ["S_FAR"], MON)) == 1                 # the new stop is found: index was rebuilt


def test_delete_feed_also_removes_the_index(tmp_path, monkeypatch):
    from data.storage import Storage
    from transport import datagouv
    from tests.gtfs_fixture import FakeHttp, FakeResp
    from config.settings import UserSettings
    monkeypatch.setenv("FF_GTFS_DIR", str(tmp_path / "gtfs"))
    monkeypatch.setattr(datagouv, "MIN_INTERVAL_S", 0)
    st = Storage(str(tmp_path / "t.sqlite"))
    ds = {"id": "d", "title": "Fictional", "publisher": "P", "resources": [{"id": "r1", "format": "gtfs", "url": "https://x/r1"}]}
    info, _ = datagouv.ensure_feed(st, UserSettings(), ds, ds["resources"][0], http=FakeHttp(lambda u, k: FakeResp(make_zip(), 200, {})))
    feed = datagouv.open_feed(info)
    feed.connections(["S_A"], ["S_AIR"], MON)
    assert os.path.exists(feed.index_path)
    datagouv.delete_feed(st, "r1")
    assert not os.path.exists(feed.index_path) and not os.path.exists(info.path)


def test_short_duration_for_metric_tiles():
    from ranking.explain import dur, short_dur
    assert short_dur(8 + 16 / 60) == "8h16" and short_dur(3) == "3h" and short_dur(0.75) == "45 min"
    assert dur(8 + 16 / 60) == "8 h 16 min"                                   # the long form is unchanged elsewhere
