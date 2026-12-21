"""Taejeon-dong outdoor observations. UTC epoch seconds, KST station reports."""

import json
import math
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from urllib.request import urlopen

KST = timezone(timedelta(hours=9))
KMA = "https://www.weather.go.kr/w/observation/land/aws-obs-data.do"
AIR = "https://apis.data.go.kr/B552584/ArpltnInforInqireSvc/getMsrstnAcctoRltmMesureDnsty"
SOLAR = "https://api.open-meteo.com/v1/forecast"
STATIONS = (459, 546)
SCHEMA = """
create table if not exists aws(
    station integer, t integer, temp real, rh real, wind real, direction text,
    wind10 real, direction10 text, rain1h real, pressure real, primary key(station,t));
create table if not exists airkorea(
    t integer primary key, station text, pm25 real, pm10 real, no2 real, o3 real, co real, so2 real);
create table if not exists solar(
    t integer primary key, ghi real, dni real, dhi real, cloud real);
create table if not exists weather_batches(
    station integer, end_t integer, step integer, primary key(station,end_t,step));
"""


def get(url, **params):
    with urlopen(url + "?" + urlencode(params), timeout=18) as response:
        return json.load(response)


def number(value, low=0, high=10000):
    try:
        n = float(str(value).replace(",", ""))
        if low <= n <= high:
            return n
    except ValueError:
        return None


def local_time(t):
    return datetime.fromtimestamp(t, KST)


def air_time(value):
    # AirKorea labels the last hour of the day as 24:00.
    dt = datetime.strptime(value[:10], "%Y-%m-%d").replace(tzinfo=KST)
    h, m = map(int, value[11:].split(":"))
    return int((dt + timedelta(hours=h, minutes=m)).timestamp())


def air(db, key, now):
    last = db.execute("select max(t) from airkorea").fetchone()[0]
    month = not last or now - last > 72000
    rows = get(
        AIR,
        serviceKey=key,
        stationName="오포1동",
        dataTerm="MONTH" if month else "DAILY",
        numOfRows=800 if month else 30,
        pageNo=1,
        ver="1.3",
        returnType="json",
    )["response"]["body"]["items"]
    values = []
    for row in rows:
        t = air_time(row["dataTime"])
        if t <= now:
            values.append(
                (
                    t,
                    "오포1동",
                    *(
                        number(row.get(k + "Value")) if not row.get(k + "Flag") else None
                        for k in ("pm25", "pm10", "no2", "o3", "co", "so2")
                    ),
                )
            )
    if not values:
        raise ValueError("AirKorea unavailable")
    db.executemany("insert or replace into airkorea values(?,?,?,?,?,?,?,?)", values)


def solar(db, now):
    last = db.execute("select max(t) from solar").fetchone()[0]
    days = 30 if not last else min(30, max(2, (now - last) // 86400 + 1))
    fields = ["shortwave_radiation", "direct_normal_irradiance", "diffuse_radiation", "cloud_cover"]
    h = get(
        SOLAR,
        latitude=37.3892,
        longitude=127.22677,
        hourly=",".join(fields),
        past_days=days,
        forecast_days=1,
        timeformat="unixtime",
    )["hourly"]
    rows = [(t, *(number(h[k][i]) for k in fields)) for i, t in enumerate(h["time"]) if t <= now]
    if not rows:
        raise ValueError("Open-Meteo unavailable")
    db.executemany("insert or replace into solar values(?,?,?,?,?)", rows)


def aws(db, station, end, step):
    data = get(
        KMA, stnId=station, db="MINDB_01M" if step == 60 else "MINDB_60M", tm=local_time(end).strftime("%Y.%m.%d %H:%M")
    )
    if data.get("windUnit") != "m/s":
        raise ValueError("wind units")
    rows = []
    for r in data["items"]:
        t = int(datetime.strptime(r["tm"], "%Y%m%d%H%M").replace(tzinfo=KST).timestamp())
        if int(r["awsStnId"]) != station or not end - step * 60 < t <= end:
            continue
        rows.append(
            (
                station,
                t,
                number(r["awsTmp"], -70, 60),
                number(r["awsReh"], 0, 100),
                number(r["awsWs1"]),
                r["awsWd1"],
                number(r["awsWs10"]),
                r["awsWd10"],
                number(r["awsPcpHr1"]),
                number(r["awsPs"], 800, 1100),
            )
        )
    if not rows:
        raise ValueError("No AWS observations")
    db.executemany("insert or replace into aws values(?,?,?,?,?,?,?,?,?,?)", rows)


def batches(db, now):
    # Hourly snapshots for the last month, detailed minutes around each event.
    # Align historical requests to shared boundaries to avoid fetching the same period twice.
    ends = set()
    for (t,) in db.execute("select t from events where t between ? and ?", (now - 30 * 86400, now)):
        start = (t - 1800) // 3600 * 3600
        for hour in range(start, t + 3600, 3600):
            if hour + 3540 <= now:
                ends.add(hour + 3540)
    for end in sorted(ends, reverse=True):
        yield end, 60
    hour = now // 3600 * 3600
    # A rolling head plus fixed historical blocks, shared across restarts.
    yield hour, 3600
    end = hour // (60 * 3600) * (60 * 3600)
    for i in range(12):
        yield end - i * 60 * 3600, 3600


def update(db, key_path, now, hourly=True):
    failures = set()
    latest = (now // 60 - 3) * 60
    for station in STATIONS:
        try:
            aws(db, station, latest, 60)
        except Exception:
            failures.add(str(station))
    if hourly:
        try:
            air(db, key_path.read_text().strip(), now)
        except Exception:
            failures.add("에어코리아")
        try:
            solar(db, now)
        except Exception:
            failures.add("Open-Meteo")
    pending = 0
    for end, step in batches(db, latest):
        for station in STATIONS:
            if (
                str(station) in failures
                or db.execute(
                    "select 1 from weather_batches where station=? and end_t=? and step=?", (station, end, step)
                ).fetchone()
            ):
                continue
            if pending >= 32:
                return failures
            time.sleep(0.65)
            try:
                aws(db, station, end, step)
                db.execute("insert or ignore into weather_batches values(?,?,?)", (station, end, step))
            except Exception:
                failures.add(str(station))
            pending += 1
    return failures


def snapshot(db, anchor):
    def lookup(table, age, station=None):
        where = "and station=?" if station else ""
        args = (anchor - age, anchor, station) if station else (anchor - age, anchor)
        row = db.execute(
            f"select * from {table} where t between ? and ? {where} order by t desc limit 1", args
        ).fetchone()
        return dict(row) if row else None

    primary = lookup("aws", 3600, 459)
    nearby = lookup("aws", 3600, 546)
    humidity = primary if primary and primary["rh"] is not None else nearby
    absolute = None
    if humidity and humidity["rh"] is not None and humidity["temp"] is not None:
        temp = humidity["temp"]
        absolute = round(
            216.7 * 6.112 * math.exp(17.67 * temp / (243.5 + temp)) * humidity["rh"] / 100 / (273.15 + temp), 2
        )
    return dict(
        opo=primary, gwangju=nearby, absolute=absolute, air=lookup("airkorea", 7200), solar=lookup("solar", 7200)
    )
