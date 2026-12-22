"""Today's outdoor conditions (Open-Meteo forecast and CAMS air quality, no key) → three lines of advice.

This layer is kept apart from the simulation on purpose: the cards are computed on a fixed past winter so that
results are comparable and cacheable; today's weather only says which of those answers matters today.
Fetched on the server, cached for 30 minutes per location, never blocks a page (the fragment loads by JS).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import math
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass

log = logging.getLogger(__name__)
KST = dt.timezone(dt.timedelta(hours=9))
DEFAULT = (37.57469, 126.84, "서울 강서(기본 위치)")  # the location of the simulation weather
FORECAST = "https://api.open-meteo.com/v1/forecast"
AIR = "https://air-quality-api.open-meteo.com/v1/air-quality"
TTL_S = 30 * 60
STALE_S = 90 * 60
T_IN = 22.0  # indoor air for the cold-spot limit (the "보통" comfort band)
# PM2.5 grades on the today screen: the official four (15 / 35 / 75) with 나쁨 split at 50 and 최악 above 75,
# as consumer air apps do, so the map's dust colours have five steps (webapp/mapflow.py)
PM_BANDS = ((15, "좋음", "under"), (35, "보통", "under"), (50, "나쁨", "over"), (75, "매우나쁨", "over"),
            (math.inf, "최악", "over"))
AIRING_HOURS = range(9, 22)


def _get(url: str, params: dict) -> dict:
    req = urllib.request.Request(url + "?" + urllib.parse.urlencode(params), headers={"User-Agent": "winter-home-guide"})
    with urllib.request.urlopen(req, timeout=6) as resp:
        return json.loads(resp.read())


def fetch(lat: float, lon: float) -> dict:
    common = {"latitude": round(lat, 3), "longitude": round(lon, 3), "timezone": "Asia/Seoul"}
    wx = _get(FORECAST, common | {"current": "temperature_2m,weather_code,is_day", "hourly": "temperature_2m,wind_speed_10m,wind_direction_10m",
                                  "wind_speed_unit": "ms", "forecast_days": 2})
    aq = _get(AIR, common | {"current": "pm2_5,pm10", "hourly": "pm2_5", "forecast_days": 2})
    return dict(wx=wx, aq=aq, fetched=time.time())


@dataclass
class _Entry:
    value: dict | None = None
    error: str = ""
    tried: float = 0.0


_cache: dict[tuple[float, float], _Entry] = {}
_lock = threading.Lock()


def peek(lat: float, lon: float) -> tuple[bool, dict | None]:
    """(known, value) without fetching. Pages render the strip in place when known, so nothing moves after load;
    otherwise they reserve its space and let the JS fragment fetch it."""
    key = (round(lat, 2), round(lon, 2))
    with _lock:
        e = _cache.get(key)
        if e is None:
            return False, None
        fresh = e.value and time.time() - e.value["fetched"] < TTL_S
        recently_failed = e.error and time.time() - e.tried < 60
        return bool(fresh or recently_failed), e.value


def get(lat: float, lon: float, fetcher=fetch) -> dict | None:
    """Cached fetch; on failure keep serving the last good value (shown as stale)."""
    key = (round(lat, 2), round(lon, 2))
    with _lock:
        e = _cache.setdefault(key, _Entry())
        fresh = e.value and time.time() - e.value["fetched"] < TTL_S
        recently_failed = e.error and time.time() - e.tried < 60
    if fresh or recently_failed:
        return e.value
    try:
        value = fetcher(lat, lon)
        if advice(value, (0.25, 0.26)) is None:  # nothing to show: a failed fetch, the last good value stays
            raise ValueError("no temperature in the forecast")
        with _lock:
            e.value, e.error, e.tried = value, "", time.time()
    except Exception as err:  # noqa: BLE001 - network or format problems must not break a page
        log.warning("today fetch failed: %s", err)
        with _lock:
            e.error, e.tried = f"{type(err).__name__}", time.time()
    return e.value


# ---------------------------------------------------------------- regions (the map sheet)
# Places on the map sheet: name, lat, lon, where the label sits beside the dot (map units, text anchor)
REGIONS = (
    ("서울", 37.5665, 126.9780, (0, -7, "middle")),
    ("인천", 37.4563, 126.7052, (-6, 2, "end")),
    ("수원", 37.2636, 127.0286, (-6, 6, "end")),
    ("춘천", 37.8813, 127.7298, (0, -7, "middle")),
    ("강릉", 37.7519, 128.8761, (0, -7, "middle")),
    ("청주", 36.6424, 127.4890, (6, 2, "start")),
    ("대전", 36.3504, 127.3845, (-6, 4, "end")),
    ("전주", 35.8242, 127.1480, (-6, 2, "end")),
    ("광주", 35.1595, 126.8526, (-6, 4, "end")),
    ("대구", 35.8714, 128.6014, (0, -7, "middle")),
    ("울산", 35.5384, 129.3114, (-6, 2, "end")),
    ("부산", 35.1796, 129.0756, (0, 10, "middle")),
    ("제주", 33.4996, 126.5312, (0, -7, "middle")),
)


def fetch_regions() -> dict:
    """Now, at every place on the map sheet: one forecast and one air-quality request for all of them."""
    common = {"latitude": ",".join(f"{r[1]:.3f}" for r in REGIONS),
              "longitude": ",".join(f"{r[2]:.3f}" for r in REGIONS), "timezone": "Asia/Seoul"}
    wx = _get(FORECAST, common | {"current": "temperature_2m,weather_code,is_day"})
    aq = _get(AIR, common | {"current": "pm2_5"})
    return dict(wx=wx if isinstance(wx, list) else [wx], aq=aq if isinstance(aq, list) else [aq], fetched=time.time())


_regions = _Entry()


def regions(fetcher=fetch_regions, *, fetch: bool = True) -> tuple[bool, list[dict] | None]:
    """(known, rows) for the map sheet, cached like get(); fetch=False never waits on the network."""
    with _lock:
        e = _regions
        fresh = e.value and time.time() - e.value["fetched"] < TTL_S
        recently_failed = e.error and time.time() - e.tried < 60
    if not (fresh or recently_failed):
        if not fetch:
            return False, None
        try:
            value = fetcher()
            with _lock:
                e.value, e.error, e.tried = value, "", time.time()
        except Exception as err:  # noqa: BLE001 - network or format problems must not break a page
            log.warning("regions fetch failed: %s", err)
            with _lock:
                e.error, e.tried = f"{type(err).__name__}", time.time()
    return True, (region_rows(e.value) if e.value else None)


def region_rows(raw: dict) -> list[dict]:
    rows = []
    for (name, lat, lon, label), wx, aq in zip(REGIONS, raw["wx"], raw["aq"], strict=False):
        cur, air = wx.get("current") or {}, aq.get("current") or {}
        pm = air.get("pm2_5")
        rows.append(dict(name=name, lat=lat, lon=lon, label=label,
                         temp=None if cur.get("temperature_2m") is None else round(cur["temperature_2m"]),
                         sky=sky_now(cur.get("weather_code"), cur.get("is_day")),
                         pm=None if pm is None else round(pm), band=pm_band(pm)[0] if pm is not None else "–",
                         grade=pm_grade(pm) if pm is not None else "ok"))
    return rows


# ---------------------------------------------------------------- advice (pure)
def p_sat(t: float) -> float:
    """Saturation vapour pressure, Pa (Magnus, same constants as airlab.iaq_v0.p_sat)."""
    return 610.94 * math.exp(17.625 * t / (t + 243.04))


def cold_spot_limit(t_out: float, tdr: float, surface_rh: float, t_in: float = T_IN) -> float:
    """Room RH (%) at which a cold spot with this TDR reaches surface_rh: T_s = T_in − TDR·(T_in − T_out)."""
    ts = t_in - tdr * (t_in - t_out)
    return surface_rh * p_sat(ts) / p_sat(t_in)


PM_KEYS = ("good", "ok", "bad", "vbad", "worst")  # the same five grades, as class names (--dust-* colours)


def pm_grade(v: float) -> str:
    return next(k for (limit, _, _), k in zip(PM_BANDS, PM_KEYS) if v <= limit)


def pm_band(v: float) -> tuple[str, str]:
    for limit, name, verdict in PM_BANDS:
        if v <= limit:
            return name, verdict
    return PM_BANDS[-1][1:]


def sky_phase(now: dt.datetime | None = None) -> str:
    """Which sky the pages are painted with: dawn 6–9, day 9–16, dusk 16–19, night otherwise (KST)."""
    h = (now or dt.datetime.now(KST)).hour
    return "dawn" if 6 <= h < 9 else "day" if 9 <= h < 16 else "dusk" if 16 <= h < 19 else "night"


# WMO weather codes (Open-Meteo `weather_code`) -> (pixel scene on the map, words beside it)
def sky_now(code: int | None, is_day: int | None) -> dict | None:
    """The sky right now for the map's weather icon; None when the forecast has no code (older cache)."""
    if code is None:
        return None
    day = is_day != 0
    if code == 0:
        kind, text = ("sun" if day else "moon"), "맑음"
    elif code in (1, 2):
        kind, text = ("partly" if day else "moon"), "구름 조금"
    elif code == 3:
        kind, text = "cloud", "흐림"
    elif code in (45, 48):
        kind, text = "fog", "안개"
    elif code in (71, 73, 75, 77, 85, 86):
        kind, text = "snow", "눈"
    elif code >= 95:
        kind, text = "storm", "뇌우"
    elif 51 <= code <= 57:
        kind, text = "rain", "이슬비"
    else:
        kind, text = "rain", "비"
    return dict(kind=kind, text=text)


def _hourly(block: dict, key: str) -> dict:
    """Hour → value of one hourly series; empty when the response came without it."""
    hourly = block.get("hourly") or {}
    return dict(zip(hourly.get("time") or [], hourly.get(key) or [], strict=False))


def advice(raw: dict, tdr: tuple[float, float], now: dt.datetime | None = None) -> dict | None:
    """Raw API responses → view model. tdr: (low, high) for the home's era; high TDR = colder corners.
    Any part of a response can be missing or null. A missing current value is read from this hour's forecast; None when
    that has no temperature either."""
    now = now or dt.datetime.now(KST)
    wx, aq = raw["wx"], raw["aq"]
    cur, air = wx.get("current") or {}, aq.get("current") or {}
    temps, pms = _hourly(wx, "temperature_2m"), _hourly(aq, "pm2_5")
    # wind at the airing hour, for the window advice (webapp/plan.py)
    winds, wdirs = _hourly(wx, "wind_speed_10m"), _hourly(wx, "wind_direction_10m")
    start = now.replace(minute=0, second=0, microsecond=0, tzinfo=None)
    this_hour = start.strftime("%Y-%m-%dT%H:%M")
    cur_t = temps.get(this_hour) if cur.get("temperature_2m") is None else cur["temperature_2m"]
    cur_pm = pms.get(this_hour) if air.get("pm2_5") is None else air["pm2_5"]
    if cur_t is None:
        return None
    next24 = [start + dt.timedelta(hours=h) for h in range(24)]
    lows = [temps[k] for t in next24 if (k := t.strftime("%Y-%m-%dT%H:%M")) in temps and temps[k] is not None]
    t_low = min(lows) if lows else cur_t

    # humidity: the colder corner (high TDR) sets the limit; the range shows how much the corner matters
    mould = (cold_spot_limit(t_low, tdr[1], 80), cold_spot_limit(t_low, tdr[0], 80))
    cond = (cold_spot_limit(t_low, tdr[1], 100), cold_spot_limit(t_low, tdr[0], 100))

    # airing: among the coming daytime hours, the warmest one with PM2.5 at or under 35
    hours = []
    for t in next24:
        k = t.strftime("%Y-%m-%dT%H:%M")
        if t.hour in AIRING_HOURS and temps.get(k) is not None and pms.get(k) is not None:
            hours.append(dict(time=t, temp=temps[k], pm=pms[k], ok=pms[k] <= 35, wind=winds.get(k), wind_dir=wdirs.get(k)))
    good = [h for h in hours if h["ok"]]
    best = max(good, key=lambda h: (h["temp"], -h["pm"])) if good else (min(hours, key=lambda h: h["pm"]) if hours else None)

    # the next 24 hours for the sheet behind the window card (hours without both values are skipped)
    hourly = []
    for t in next24:
        k = t.strftime("%Y-%m-%dT%H:%M")
        if temps.get(k) is not None and pms.get(k) is not None:
            hourly.append(dict(hour=t.hour, temp=round(temps[k]), temp1=round(temps[k], 1), pm=round(pms[k]),
                               grade=pm_grade(pms[k]), best=best is not None and t == best["time"]))
    if hourly and hourly[0]["hour"] == start.hour:  # "지금" in the 24-hour sheet is the reading the card shows
        hourly[0]["temp1"] = round(cur_t, 1)
    highs = [temps[k] for t in next24 if (k := t.strftime("%Y-%m-%dT%H:%M")) in temps and temps[k] is not None]

    band, verdict = pm_band(cur_pm) if cur_pm is not None else ("정보 없음", "mixed")
    fetched = dt.datetime.fromtimestamp(raw["fetched"], KST)
    return dict(
        temp=round(cur_t), temp1=round(cur_t, 1), t_low=round(t_low), t_high=round(max(highs)) if highs else round(cur_t),
        pm=None if cur_pm is None else round(cur_pm), hourly=hourly,
        sky=sky_now(cur.get("weather_code"), cur.get("is_day")),
        pm_band=band, pm_verdict=verdict,
        mould=tuple(round(x) for x in mould), cond=tuple(round(x) for x in cond),
        best=None if best is None else dict(hour=best["time"].hour, day="오늘" if best["time"].date() == now.date()
                                            else "내일", temp=round(best["temp"]), temp1=round(best["temp"], 1), pm=round(best["pm"]),
                                            ok=best["ok"], wind=best["wind"], wind_dir=best["wind_dir"]),
        fetched=f"{fetched:%H:%M}", stale=time.time() - raw["fetched"] > STALE_S)
