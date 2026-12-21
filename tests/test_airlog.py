import time
from contextlib import closing

import pytest

from airlog import server


def test_measurements():
    assert server.parse(dict(serialno="a", rco2=582, pm02=0, atmp=-2, rhum=115, tvocIndex=-1), "a") == {
        "co2": 582,
        "pm": 0,
        "temp": -2,
    }
    with pytest.raises(ValueError):
        server.parse(dict(serialno="b", rco2=500), "a")
    with pytest.raises(ValueError):
        server.parse(dict(serialno="a", rco2=-1), "a")


def test_action_history(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "DB", tmp_path / "db")
    monkeypatch.setattr(server, "DEVICES", {"1234": "one", "5678": "two"})
    server.init()
    now = int(time.time())
    t = now - 86400
    eid = server.record(server.Event(action="창문 열기", place="거실", t=t))
    with closing(server.connect()) as db:
        for ts in [t - 1801, t - 1800, t + 3600, t + 3601, now]:
            db.execute("insert into readings(device,t,co2) values(?,?,?)", ("1234", ts, 700))
    server.rename("1234", server.Name(name="거실"))
    result = server.state(eid)
    assert result["selected"]["t"] == t
    a = result["devices"]["1234"]
    assert a["name"] == "거실"
    assert [r["t"] for r in a["rows"]] == [t - 1800, t + 3600]
    assert a["last"]["t"] == now
    assert result["devices"]["5678"]["last"] is None
    server.remove(eid)
    assert not server.state()["events"]


def test_phone_retry_deleted_and_timezone(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "DB", tmp_path / "db")
    monkeypatch.setattr(server, "INBOX", tmp_path / "AirLab-events.txt")
    monkeypatch.setattr(server, "status", {})
    server.init()
    server.INBOX.write_text("2025-01-01T09:00:00+09:00 | 창문 열기 | 방\n\ninvalid\n")
    server.import_phone()
    server.import_phone()
    (event,) = server.state()["events"]
    assert event["t"] == 1735689600
    assert event["note"] == "방"
    server.remove(event["id"])
    server.import_phone()
    assert not server.state()["events"]


def test_cloud_sync_pagination_and_overlap(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "DB", tmp_path / "db")
    monkeypatch.setattr(server, "DEVICES", {"1234": "one", "5678": "two"})
    monkeypatch.setattr(server, "errors", {})
    monkeypatch.setattr(server.cloud.time, "sleep", lambda _: None)
    server.init()
    now = int(time.time())
    cloud = server.cloud

    def fake(token, path, **params):
        assert token == "test"
        if path == "measures/current":
            return [dict(serialno="one", locationId=1), dict(serialno="two", locationId=2)]
        lo, hi = cloud.seconds(params["from"]), cloud.seconds(params["to"])
        assert 0 < hi - lo <= 172800
        return [
            dict(timestamp=cloud.stamp(t), rco2=600, serialno="one" if path.startswith("1/") else "two")
            for t in range(now - 10, now - 60 * 410, -60)
            if lo <= t <= hi
        ][:200]

    monkeypatch.setattr(cloud, "request", fake)
    with closing(server.connect()) as db:
        db.execute("insert into readings(device,t,co2) values(?,?,?)", ("1234", now - 12, 601))
    server.sync("test")
    server.sync("test")
    with closing(server.connect()) as db:
        assert db.execute("select count(*) from history").fetchone()[0] == 820
    for d in server.state()["devices"].values():
        assert d["last"]["co2"] == 600
        assert len(d["rows"]) == 90
        assert d["error"] is None


def test_outdoor_station_and_time(tmp_path, monkeypatch):
    from airlog import outdoor

    monkeypatch.setattr(server, "DB", tmp_path / "db")
    server.init()
    t = outdoor.air_time("2026-12-21 10:18")
    assert t == 1797815880
    assert outdoor.air_time("2026-12-20 24:00") == outdoor.air_time("2026-12-21 00:00")

    def get(url, **params):
        station = params["stnId"]
        return dict(
            windUnit="m/s",
            items=[
                dict(
                    awsStnId=station,
                    tm="202612211018",
                    awsTmp="-0.2" if station == 459 else "-3.3",
                    awsReh="-" if station == 459 else "76",
                    awsWs1="0",
                    awsWd1="남동",
                    awsWs10="0.5",
                    awsWd10="남남동",
                    awsPcpHr1="0",
                    awsPs="-99.9",
                )
            ],
        )

    monkeypatch.setattr(outdoor, "get", get)
    with closing(server.connect()) as db:
        for station in [459, 546, 459]:
            outdoor.aws(db, station, t, 60)
        assert db.execute("select count(*) from aws").fetchone()[0] == 2
        snap = outdoor.snapshot(db, t + 39)
        assert snap["opo"]["wind"] == 0 and snap["opo"]["pressure"] is None
        assert snap["opo"]["rh"] is None and snap["absolute"] == 2.93
        assert outdoor.snapshot(db, t - 1)["opo"] is None
        assert outdoor.snapshot(db, t + 3601)["opo"] is None
        db.execute("insert into events(t) values(?)", (t,))
        minutes = [end for end, step in outdoor.batches(db, t + 7200) if step == 60]
        assert len(minutes) == 3 and min(minutes) - 3540 <= t - 1800 and max(minutes) >= t + 3600
