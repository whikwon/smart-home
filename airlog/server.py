import asyncio
import hashlib
import ipaddress
import json
import math
import os
import socket
import subprocess
import sqlite3
import time
from contextlib import asynccontextmanager, closing
from http.client import HTTPConnection
from pathlib import Path

from fastapi import APIRouter, FastAPI, HTTPException, Body
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

if __package__:
    from . import cloud, outdoor
else:
    import cloud
    import outdoor

ROOT = Path(__file__).resolve().parent
DB = Path(os.getenv("AIRLOG_DB", Path.home() / "Library/Application Support/AirLab/air.sqlite"))
DEVICES = {s[-4:].upper(): s for s in os.getenv("AIRLOG_SERIALS", "").lower().split(",") if s}
FIELDS = {"co2": "rco2", "pm": "pm02", "temp": "atmp", "rh": "rhum", "voc": "tvocIndex", "nox": "noxIndex"}
router = APIRouter()
errors = {}
TOKEN = DB.with_name("cloud.token")
INBOX = Path.home() / "Library/Mobile Documents/iCloud~is~workflow~my~workflows/Documents/AirLab-events.txt"
status = {"cloud": "로컬 수집 · Mac에서 API 토큰 등록 대기", "phone": "단축어 기록 대기"}
FALLBACK = dict(zip(DEVICES, os.getenv("AIRLOG_IPS", "").split(",")))


def connect():
    db = sqlite3.connect(DB, isolation_level=None)
    db.row_factory = sqlite3.Row
    return db


def init():
    DB.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect()) as db:
        db.executescript(outdoor.SCHEMA)
        db.executescript("""
            pragma journal_mode=wal;
            create table if not exists imports(digest text primary key);
            create table if not exists checkpoint(device text primary key, t integer);
            create table if not exists history(
                device text, t integer, co2 real, pm real, temp real, rh real, voc real, nox real,
                primary key(device,t));
            create table if not exists readings(
                device text, t integer, co2 real, pm real, temp real, rh real, voc real, nox real,
                primary key(device,t));
            create table if not exists events(
                id integer primary key autoincrement, t integer, action text, place text, note text);
            create index if not exists by_time on events(t);
            create table if not exists names(device text primary key, name text);
        """)


def parse(data, serial):
    if data.get("serialno", "").lower() != serial:
        raise ValueError("serial")
    values = {}
    for key, field in FIELDS.items():
        v = data.get(field)
        if type(v) in (int, float) and math.isfinite(v) and v >= (-50 if key == "temp" else 0):
            if (key == "rh" and v > 100) or (key == "co2" and v == 0):
                continue
            values[key] = v
    if not values:
        raise ValueError("empty")
    return values


def sample(device, serial):
    # Some DNS servers also return public fallback addresses for .local.
    host = f"airgradient_{serial}.local"
    try:
        addresses = socket.getaddrinfo(host, 80, socket.AF_INET, socket.SOCK_STREAM)
    except socket.gaierror:
        addresses = []
    ip = next((a[4][0] for a in addresses if ipaddress.ip_address(a[4][0]).is_private), None)
    if not ip and FALLBACK.get(device) and ipaddress.ip_address(FALLBACK[device]).is_private:
        ip = FALLBACK[device]
    if not ip:
        raise OSError("No LAN address")
    with closing(HTTPConnection(ip, timeout=6)) as client:
        client.request("GET", "/measures/current")
        response = client.getresponse()
        if response.status != 200:
            raise OSError(response.status)
        values = parse(json.loads(response.read(32768)), serial)
    with closing(connect()) as db:
        db.execute(
            "insert or ignore into readings values(?,?,?,?,?,?,?,?)",
            (device, int(time.time()), *(values.get(k) for k in FIELDS)),
        )


def import_phone():
    if DB.with_name("inbox.bookmark").is_file():
        raw = subprocess.check_output([str(ROOT / "AirLabInbox")], timeout=12, stderr=subprocess.DEVNULL)
        content = raw.decode("utf-8-sig")
    else:
        try:
            content = INBOX.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            status["phone"] = "첫 단축어 기록 대기"
            return
    result = import_events(content)
    invalid = result["invalid"]
    status["phone"] = f"단축어 누적 {result['total']}건" + (f" · 형식 확인 {invalid}건" if invalid else "")


@router.post("/import")
def import_events(content: str = Body(max_length=4000000)):
    lines = content.splitlines()
    added = 0
    invalid = 0
    with closing(connect()) as db:
        db.execute("begin")
        for line in lines:
            if not line.strip():
                continue
            try:
                raw, action, note = map(str.strip, line.split("|", 2))
                t = cloud.seconds(raw)
                if not action or len(action) > 60 or t > time.time() + 60:
                    raise ValueError
            except ValueError:
                invalid += 1
                continue
            key = hashlib.sha256(line.strip().encode()).hexdigest()
            if db.execute("insert or ignore into imports values(?)", (key,)).rowcount:
                added += 1
                db.execute("insert into events(t,action,place,note) values(?,?,?,?)", (t, action, "", note[:200]))
        count = db.execute("select count(*) from imports").fetchone()[0]
        db.commit()
    return dict(added=added, total=count, invalid=invalid)


def sync(token):
    locations = cloud.locations(token)
    now = int(time.time())
    with closing(connect()) as db:
        for device, serial in DEVICES.items():
            if serial not in locations:
                errors[device] = "대시보드에서 기기를 찾을 수 없습니다."
                continue
            checkpoint = db.execute("select t from checkpoint where device=?", (device,)).fetchone()
            start = max(now - 864000, checkpoint[0] - 3600 if checkpoint else 0)
            try:
                for batch in cloud.pages(token, locations[serial], start, now):
                    rows = []
                    for t, raw in batch:
                        if raw.get("serialno") and raw["serialno"].lower() != serial:
                            continue
                        try:
                            values = parse(dict(raw, serialno=serial), serial)
                        except ValueError:
                            continue
                        rows.append((device, t, *(values.get(k) for k in FIELDS)))
                    db.execute("begin")
                    db.executemany("insert or replace into history values(?,?,?,?,?,?,?,?)", rows)
                    db.commit()
                last = db.execute("select max(t) from history where device=?", (device,)).fetchone()[0]
                if last is None or last < start:
                    raise cloud.SyncError("최근 클라우드 원본 없음")
                db.execute("insert or replace into checkpoint values(?,?)", (device, last))
                errors.pop(device, None)
            except cloud.SyncError as exc:
                errors[device] = str(exc)


async def collect():
    while True:
        if TOKEN.is_file():
            status["cloud"] = "클라우드 동기화 중"
            try:
                await asyncio.to_thread(sync, TOKEN.read_text().strip())
                status["cloud"] = "클라우드 · 5분마다 확인"
            except cloud.SyncError as exc:
                status["cloud"] = str(exc)
            except Exception:
                status["cloud"] = "클라우드 동기화 실패 · 5분 뒤 재시도"
            await asyncio.sleep(300)
        else:
            started = time.monotonic()
            for device, serial in DEVICES.items():
                try:
                    await asyncio.to_thread(sample, device, serial)
                    errors.pop(device, None)
                except Exception:
                    errors[device] = "로컬 연결 실패"
            await asyncio.sleep(max(1, 60 - (time.monotonic() - started)))


async def phone():
    while True:
        try:
            await asyncio.to_thread(import_phone)
        except Exception:
            status["phone"] = "Mac에서 Link.command로 파일 연결 필요"
        await asyncio.sleep(20)


def sync_outdoor(hourly):
    with closing(connect()) as db:
        return outdoor.update(db, DB.with_name("airkorea.key"), int(time.time()), hourly)


async def weather():
    last = 0
    while True:
        now = time.time()
        hourly = now - last >= 1800
        try:
            failures = await asyncio.to_thread(sync_outdoor, hourly)
            status["outdoor"] = "재시도 예정 · " + ", ".join(sorted(failures)) if failures else "정상"
            if hourly and not failures:
                last = now
        except Exception:
            status["outdoor"] = "외부 자료 갱신 지연"
        await asyncio.sleep(600)


@asynccontextmanager
async def lifespan(app):
    init()
    tasks = [asyncio.create_task(collect()), asyncio.create_task(phone()), asyncio.create_task(weather())]
    yield
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@router.get("/")
def home():
    return FileResponse(ROOT / "index.html", headers={"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})


@router.get("/iphone.shortcut")
def shortcut():
    return FileResponse(
        ROOT / "공기 기록.shortcut", filename="공기 기록.shortcut", media_type="application/octet-stream"
    )


class Event(BaseModel):
    action: str = Field(min_length=1, max_length=60)
    place: str = Field(max_length=40)
    note: str = Field(max_length=200, default="")
    t: int | None = None


@router.post("/event")
def record(event: Event):
    now = int(time.time())
    t = now if event.t is None else event.t
    if not event.action.strip() or not now - 366 * 86400 <= t <= now + 30:
        raise HTTPException(422)
    with closing(connect()) as db:
        return db.execute(
            "insert into events(t,action,place,note) values(?,?,?,?)",
            (t, event.action.strip(), event.place, event.note),
        ).lastrowid


@router.delete("/event/{eid}")
def remove(eid: int):
    with closing(connect()) as db:
        db.execute("delete from events where id=?", (eid,))


class Name(BaseModel):
    name: str = Field(max_length=24)


@router.put("/name/{device}")
def rename(device: str, body: Name):
    if device not in DEVICES:
        raise HTTPException(404)
    with closing(connect()) as db:
        db.execute("insert or replace into names values(?,?)", (device, body.name.strip() or device))


@router.get("/state")
def state(eid: int = 0):
    now = int(time.time())
    with closing(connect()) as db:
        events = db.execute("select * from events order by t desc,id desc").fetchall()
        selected = next((e for e in events if e["id"] == eid), None)
        anchor = selected["t"] if selected else now
        start, end = (anchor - 1800, anchor + 3600) if selected else (now - 5400, now)
        names = dict(db.execute("select device,name from names"))
        devices = {}
        for device in DEVICES:
            last = db.execute(
                """select * from (
                select * from history where device=? union all select * from readings where device=?
            ) order by t desc limit 1""",
                (device, device),
            ).fetchone()
            rows = db.execute(
                """select * from history where device=? and t between ? and ?
                union all select * from readings r where device=? and t between ? and ?
                and not exists (select 1 from history h where h.device=r.device and h.t between r.t-45 and r.t+45)
                order by t""",
                (device, start, end, device, start, end),
            ).fetchall()
            devices[device] = dict(
                name=names.get(device, device),
                last=dict(last) if last else None,
                error=errors.get(device),
                rows=list(map(dict, rows)),
            )
        return dict(
            now=now,
            status=status.copy(),
            outdoor=outdoor.snapshot(db, anchor),
            start=start,
            end=end,
            devices=devices,
            events=list(map(dict, events)),
            selected=dict(selected) if selected else None,
        )


if __name__ == "__main__":
    import uvicorn

    if len(DEVICES) != 2 or len(os.environ["AIRLOG_KEY"]) < 20:
        raise SystemExit("Configure AIRLOG_SERIALS and AIRLOG_KEY")
    app.include_router(router, prefix="/" + os.environ["AIRLOG_KEY"])
    uvicorn.run(app, host=os.environ["AIRLOG_HOST"], port=8787, access_log=False)
