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
PM_BANDS = ((15, "좋음", "under"), (35, "보통", "under"), (75, "나쁨", "over"), (math.inf, "매우 나쁨", "over"))
AIRING_HOURS = range(9, 22)


def _get(url: str, params: dict) -> dict:
    req = urllib.request.Request(url + "?" + urllib.parse.urlencode(params), headers={"User-Agent": "winter-home-guide"})
    with urllib.request.urlopen(req, timeout=6) as resp:
        return json.loads(resp.read())


def fetch(lat: float, lon: float) -> dict:
    common = {"latitude": round(lat, 3), "longitude": round(lon, 3), "timezone": "Asia/Seoul"}
    wx = _get(FORECAST, common | {"current": "temperature_2m,relative_humidity_2m", "hourly": "temperature_2m",
                                  "forecast_days": 2})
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
        with _lock:
            e.value, e.error, e.tried = value, "", time.time()
    except Exception as err:  # noqa: BLE001 - network or format problems must not break a page
        log.warning("today fetch failed: %s", err)
        with _lock:
            e.error, e.tried = f"{type(err).__name__}", time.time()
    return e.value


# ---------------------------------------------------------------- advice (pure)
def p_sat(t: float) -> float:
    """Saturation vapour pressure, Pa (Magnus, same constants as airlab.iaq_v0.p_sat)."""
    return 610.94 * math.exp(17.625 * t / (t + 243.04))


def cold_spot_limit(t_out: float, tdr: float, surface_rh: float, t_in: float = T_IN) -> float:
    """Room RH (%) at which a cold spot with this TDR reaches surface_rh: T_s = T_in − TDR·(T_in − T_out)."""
    ts = t_in - tdr * (t_in - t_out)
    return surface_rh * p_sat(ts) / p_sat(t_in)


def pm_band(v: float) -> tuple[str, str]:
    for limit, name, verdict in PM_BANDS:
        if v <= limit:
            return name, verdict
    return PM_BANDS[-1][1:]


def sky_phase(now: dt.datetime | None = None) -> str:
    """Which sky the pages are painted with: dawn 6–9, day 9–16, dusk 16–19, night otherwise (KST)."""
    h = (now or dt.datetime.now(KST)).hour
    return "dawn" if 6 <= h < 9 else "day" if 9 <= h < 16 else "dusk" if 16 <= h < 19 else "night"


def advice(raw: dict, tdr: tuple[float, float], now: dt.datetime | None = None) -> dict:
    """Raw API responses → view model. tdr: (low, high) for the home's era; high TDR = colder corners."""
    now = now or dt.datetime.now(KST)
    wx, aq = raw["wx"], raw["aq"]
    cur_t, cur_rh = wx["current"]["temperature_2m"], wx["current"]["relative_humidity_2m"]
    cur_pm = aq["current"].get("pm2_5")
    temps = dict(zip(wx["hourly"]["time"], wx["hourly"]["temperature_2m"], strict=False))
    pms = dict(zip(aq["hourly"]["time"], aq["hourly"]["pm2_5"], strict=False))
    start = now.replace(minute=0, second=0, microsecond=0, tzinfo=None)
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
            hours.append(dict(time=t, temp=temps[k], pm=pms[k], ok=pms[k] <= 35))
    good = [h for h in hours if h["ok"]]
    best = max(good, key=lambda h: (h["temp"], -h["pm"])) if good else (min(hours, key=lambda h: h["pm"]) if hours else None)

    # the next 24 hours for the hourly strip and chart (hours without both values are skipped)
    hourly = []
    for t in next24:
        k = t.strftime("%Y-%m-%dT%H:%M")
        if temps.get(k) is not None and pms.get(k) is not None:
            hourly.append(dict(hour=t.hour, temp=round(temps[k]), pm=round(pms[k]), level="good" if pms[k] <= 15 else "ok" if pms[k] <= 35 else "bad",
                               best=best is not None and t == best["time"]))
    highs = [temps[k] for t in next24 if (k := t.strftime("%Y-%m-%dT%H:%M")) in temps and temps[k] is not None]

    band, verdict = pm_band(cur_pm) if cur_pm is not None else ("없음", "mixed")
    fetched = dt.datetime.fromtimestamp(raw["fetched"], KST)
    return dict(
        temp=round(cur_t), rh=round(cur_rh), t_low=round(t_low), t_high=round(max(highs)) if highs else round(cur_t),
        pm=None if cur_pm is None else round(cur_pm), hourly=hourly,
        pm_band=band, pm_verdict=verdict,
        mould=tuple(round(x) for x in mould), cond=tuple(round(x) for x in cond),
        best=None if best is None else dict(hour=best["time"].hour, day="오늘" if best["time"].date() == now.date()
                                            else "내일", temp=round(best["temp"]), pm=round(best["pm"]),
                                            ok=best["ok"]),
        fetched=f"{fetched:%H:%M}", stale=time.time() - raw["fetched"] > STALE_S)
