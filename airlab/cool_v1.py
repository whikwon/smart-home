"""Cooling model spec v1: summer air-conditioning what-if on the winter engine (docs/cooling-spec-v1.md).

No fitting to any measurement. Parameter ranges, grades and sources: docs/cooling-spec-v1.md §2; user inputs §3;
levers §4; reference-home runs §5. The building envelope draw, the internal gains and the fixed engine constants are
the winter ones (airlab.spec_v1); window flows and vapour sources are the IAQ v0 ones (airlab.iaq_v0).

uv run python -m airlab.cool_v1             # reference homes, summers 2025 and 2020 -> artifacts/cool-v1.json
uv run python -m airlab.cool_v1 --draws 4   # quick smoke run, writes nothing
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

from airlab import apt_rc as rc
from airlab import iaq_v0 as iaq
from airlab import infil
from airlab import spec_v1 as s

ROOT = Path(__file__).resolve().parents[1]
ART = ROOT / "artifacts"
RAW = ROOT / "data" / "korea_apt" / "raw"
WEATHER = {  # Seoul Gangseo (Magok) Open-Meteo hourly; precipitation fetched by scripts/fetch_cooling_weather.py
    2025: (s.WEATHER, RAW / "openmeteo_magok_2025_precip.json"),
    2020: (RAW / "openmeteo_magok_2020_summer_hourly.json", None),
}
LAT, LON = s.LAT, s.LON
SEASON = {y: (dt.date(y, 5, 15), dt.date(y, 9, 30)) for y in WEATHER}  # §0: 139 days
WARMUP = dt.timedelta(days=7)  # May 8-14
YEARS = (2025, 2020)  # reference summer, comparison summer (§2.10)
SEED = s.SEED
N_DRAWS = 40
NZ = s.NZ
LIVING, MASTER, BED2, BED3, BATH = range(NZ)
ROOMS = (LIVING, MASTER, BED2, BED3)

# ---------------------------------------------------------------- 1. ranges (docs/cooling-spec-v1.md §2)
R = dict(
    alpha_roof=(0.45, 0.90),  # §2.2 roof, ordinary waterproof paint (A/C)
    alpha_roof_cool=(0.30, 0.45),  # §2.2 white cool roof (A/C)
    alpha_wall=(0.3, 0.6),  # §2.2 exterior wall paint (D)
    screen_sol=(0.70, 0.93),  # §2.3 insect screen, solar (winter range)
    shade=(0.76, 0.90),  # §2.3 blinds / curtains drawn by day
    bal_alpha=(0.5, 0.8),  # §2.4 balcony floor absorptance (D)
    t_ground=(20.0, 28.0),  # §2.4 space under a ground-floor unit (D)
    infil_mult=(0.3, 0.6),  # §2.5 summer / winter natural infiltration
    screen_air=(0.5, 0.7),  # §2.5 insect screen, open-area multiplier for airflow
    cap_spread=(0.8, 1.2),  # §2.6 rated capacity +-20 % (D)
    min_frac=(0.25, 0.35),  # §2.6 minimum continuous capacity
    plf_peak=(1.0, 1.3),  # §2.6 part-load COP multiplier at 50 % load (D)
    louver_open=(1.00, 1.04),  # §2.6 outdoor-unit room, louvres open
    louver_closed=(1.05, 1.15),  # §2.6 closed, tilted 30 degrees or top closed
    t_on=(27.0, 30.0),  # §2.7 switch-on room temperature, "hot only"
    t_off=(25.5, 27.5),  # §2.7 switch-off room temperature
    sleep_timer_h=(1, 3),  # §1.3 off-timer hours (D), whole hours
    buffer=(5.0, 15.0),  # §2.9 effective moisture capacity / air volume
    shower_g=(125.0, 800.0),  # §2.9 per shower
    shr=(0.65, 0.80),  # §2.9 rated coil SHR (D)
    flow_per_kw=(145.0, 217.0),  # §2.9 rated coil air flow, m3/h per kW
)
CAP_W = {"wall": 3200.0, "stand": 6600.0}  # §2.6 rated capacity; system-AC indoor units take the wall value
FAN_W = 45.0  # §2.8 per fan
LAUNDRY_G_DAY = 1500.0  # §2.9 indoor drying
H2O_SLEEP, H2O_AWAKE = iaq.H2O_SLEEP, iaq.H2O_AWAKE  # g/h per person (BS 5250)
SMALL_W = 4000.0  # CSPF class boundary
CSPF = {  # §2.6: by purchase year, (< 4 kW, 4-10 kW): 5th-grade lower bound - (1st-grade lower bound + 0.5)
    "2022+": ((4.50, 7.40), (4.40, 7.50)),  # 2021.10 rules (고시 2020-225)
    "2019-2021": ((3.50, 6.86), (3.15, 8.70)),  # 2018.10 rules (고시 2017-206); 8.20 = 1st grade with smart functions
    "-2018": ((3.5, 5.0), (3.5, 5.0)),  # before the CSPF label (D)
}
CSPF_GRADE1 = {  # 1st-grade lower bound - +0.5, same periods
    "2022+": ((6.90, 7.40), (7.00, 7.50)),
    "2019-2021": ((6.36, 6.86), (8.20, 8.70)),
}
CSPF_NOW_GRADE1 = CSPF_GRADE1["2022+"]  # §4 replacement lever: current 1st grade
AC_ROOMS = {"none": (), "living": (LIVING,), "living_master": (LIVING, MASTER),
            "three": (LIVING, MASTER, BED2)}  # §3.2; "three or more" -> living + master + bedroom 2
UNIT_TYPE = {LIVING: "stand", MASTER: "wall", BED2: "wall"}  # §1.3: the stand serves living + kitchen
T_SET = {"<24": (22.0, 24.0), "24-26": (24.0, 26.0), ">=26": (26.0, 28.0)}  # §3.2
ABSENCE = {1: (14, 15), 3: (13, 16), 9: (9, 18)}  # away-lever outings on weekdays, [start, end) hour (D)
AWAKE = (7, 23)  # §1.3 sleeping hours 23-07
DAY_AWAY = (9, 18)  # §3.2 weekday daytime


def iam_two_pane(year: int) -> str:
    """§2.3: 1990 and 2003 eras use the double clear curve (5a), 2009 onward double low-e (25a)."""
    return "5a" if year <= 2003 else "25a"


# ---------------------------------------------------------------- 2. user inputs and their defaults (§3)
@dataclass(frozen=True)
class Home(s.Home):
    """Winter home questions (spec_v1.Home) plus the two summer ones (§3.1)."""

    cool_roof: bool | None = None  # top floor only; None = ordinary roof
    louver: str | None = None  # "open" | "closed" | "none" (no outdoor-unit room); None = default 50/50


@dataclass(frozen=True)
class Household:
    """Summer questions (§3.2). None = not answered: draw from the population default."""

    ac_rooms: str | None = None  # "none" | "living" | "living_master" | "three"
    bought: str | None = None  # "2022+" | "2019-2021" | "-2018"
    grade: int | None = None  # label grade; v1 code knows the 1st-grade band only (see cspf_range)
    t_set: str | None = None  # "<24" | "24-26" | ">=26"
    on_mode: str | None = None  # "hot_only" | "continuous"
    sleep: str | None = None  # "off" | "timer" | "overnight"
    day_home: bool | None = None  # someone at home on weekdays 9-18
    away_ac: str | None = None  # "off" | "on" while out
    window: str | None = None  # "day" | "night" | "both" | "closed" when the unit is off
    cross: bool | None = None  # front (living south) and back (kitchen north) windows together
    fan: bool | None = None
    blinds: bool | None = None
    people: int | None = None
    vent_use: float | None = None  # share of the day the heat-recovery ventilator runs (winter question)


DEFAULT = dict(  # §3.2 population defaults
    ac_rooms_p={"none": 0.02, "living": 0.58, "living_master": 0.35, "three": 0.05},
    bought_p={"2022+": 0.25, "2019-2021": 0.20, "-2018": 0.55},
    t_set_p={"<24": 0.23, "24-26": 0.48, ">=26": 0.29},
    on_mode_p={"hot_only": 0.7, "continuous": 0.3},
    sleep_p={"off": 0.5, "timer": 0.35, "overnight": 0.15},
    day_home_p=0.5,
    away_ac_p={"off": 0.8, "on": 0.2},
    window_night_p=0.42,  # night and day answered independently (D)
    window_day_p=0.60,
    cross_p=0.5,
    fan_p=0.94,
    blinds_p=0.35,
    louver_p={"open": 0.5, "closed": 0.5},
)
# "에어컨 많이 쓰는 집" (§5): units in three rooms, on all the time someone is in the room, on all night, someone at
# home by day. Everything else stays at the population default.
HEAVY = Household(ac_rooms="three", on_mode="continuous", sleep="overnight", day_home=True)


def _u(rng, r):
    return float(rng.uniform(*r))


def _pick(rng, probs: dict):
    keys = list(probs)
    p = np.array([probs[k] for k in keys], float)
    return keys[int(rng.choice(len(keys), p=p / p.sum()))]


def cspf_range(bought: str, small: bool, grade: int | None) -> tuple[float, float]:
    """§2.6 CSPF band for a unit. Only the 1st-grade band is in the spec; other grades fall back to the purchase
    period's full band (the 2nd-5th grade bounds of 운용규정 별표1 are not listed in the spec)."""
    if grade == 1 and bought in CSPF_GRADE1:
        return CSPF_GRADE1[bought][0 if small else 1]
    return CSPF[bought][0 if small else 1]


# ---------------------------------------------------------------- 3. weather (§2.10)
def weather(year: int = 2025, front_az: float = 180.0) -> rc.Weather:
    path, precip = WEATHER[year]
    h = json.loads(path.read_text())["hourly"]
    times = [dt.datetime.fromisoformat(t) for t in h["time"]]
    start = dt.datetime.combine(SEASON[year][0] - WARMUP, dt.time())
    end = dt.datetime.combine(SEASON[year][1] + dt.timedelta(days=1), dt.time())
    keep = [i for i, t in enumerate(times) if start < t <= end]
    arr = {k: np.array([np.nan if v is None else v for v in h[k]], float)[keep] for k in h if k != "time"}
    times = [times[i] for i in keep]
    if precip is not None:
        ph = json.loads(precip.read_text())["hourly"]
        by = dict(zip(ph["time"], ph["precipitation"]))
        arr["precipitation"] = np.array([by[t.isoformat(timespec="minutes")] for t in times], float)
    ghi, dni, dhi = arr["shortwave_radiation"], arr["direct_normal_irradiance"], arr["diffuse_radiation"]
    sun = rc.sub_suns(times, LAT, LON)
    fa, ba = front_az, (front_az + 180.0) % 360.0
    front = rc.facade_irradiance(times, ghi, dni, dhi, LAT, LON, fa, sun=sun)
    back = rc.facade_irradiance(times, ghi, dni, dhi, LAT, LON, ba, sun=sun)
    rec = rc.recessed_irradiance(times, ghi, dni, dhi, LAT, LON, fa, sun=sun)
    sol_win = np.array([[rc.facade_irradiance(times, ghi, dni, dhi, LAT, LON, fa, sun=sun, iam=c),
                         rc.facade_irradiance(times, ghi, dni, dhi, LAT, LON, ba, sun=sun, iam=c),
                         rc.recessed_irradiance(times, ghi, dni, dhi, LAT, LON, fa, sun=sun, iam=c)]
                        for c in rc.IAM_KEYS])
    dts = rc.sky_temperature_drop(arr["temperature_2m"], arr["relative_humidity_2m"], arr["cloud_cover"])
    return rc.Weather(times, arr["temperature_2m"], front, back, rec, dts, sol_h=ghi, sol_win=sol_win,
                      rh=arr["relative_humidity_2m"], wind=arr["wind_speed_10m"] / 3.6, rain=arr["precipitation"],
                      front_az=front_az, wind_dir=arr.get("wind_direction_10m"))


# ---------------------------------------------------------------- 4. sampling
def draw_building(rng, home: Home) -> dict:
    """Winter envelope draw (spec_v1.draw_building, §2.1) plus the summer-only building values."""
    b = s.draw_building(rng, home)
    r = s.era_ranges(home.year)
    b.update(
        shgc_glass=_u(rng, r["glass"]) * _u(rng, r["frame"]) * _u(rng, R["screen_sol"]),  # angle term in weather
        iam_mix=float(rng.random()),  # §2.3: share of the triple-pane curve
        infil_mult=_u(rng, R["infil_mult"]), alpha_roof=_u(rng, R["alpha_roof"]),
        alpha_roof_cool=_u(rng, R["alpha_roof_cool"]), alpha_wall=_u(rng, R["alpha_wall"]),
        bal_alpha=_u(rng, R["bal_alpha"]), bal_u=_u(rng, r["u_win_ind"]), t_ground_summer=_u(rng, R["t_ground"]),
        buffer=_u(rng, R["buffer"]), screen_air=_u(rng, R["screen_air"]),
        # IAQ v0 §2.2 window and ventilator values
        win_area=[_u(rng, iaq.R["window_area"]) for _ in iaq.AIRING_ZONES],
        window_mult=_u(rng, iaq.R["window_mult"]), back_window_area=_u(rng, iaq.R["back_window_area"]),
        cross_dcp=_u(rng, iaq.R["cross_dcp"]), wind_height=_u(rng, iaq.R["wind_height"]),
        mech_supply=_u(rng, iaq.R["mech_supply_ach"]) if home.has_ventilator else 0.0,
        moist_recovery=_u(rng, iaq.R["moist_recovery"]),
    )
    if b.get("win_state") in ("full", "balcony") and not home.extended:  # v1.1 §10.2: the balcony's outer glass
        b["bal_u"] = min(b["bal_u"], b["u_win_new"])
    return b


def draw_household(rng, hh: Household, home: Home) -> dict:
    """One household: answers or population defaults, its air conditioners, and the vapour-source values."""
    rooms = hh.ac_rooms or _pick(rng, DEFAULT["ac_rooms_p"])
    bought = hh.bought or _pick(rng, DEFAULT["bought_p"])
    t_band = T_SET[hh.t_set or _pick(rng, DEFAULT["t_set_p"])]
    people = hh.people or int(rng.choice(5, p=s.DEFAULT["people_p"])) + 1
    if hh.vent_use is not None:
        vent = hh.vent_use
    else:
        vent = _u(rng, s.DEFAULT["vent_hours"][int(rng.choice(3, p=s.DEFAULT["vent_p"]))])
    window = hh.window
    win_day = window in ("day", "both") if window else rng.random() < DEFAULT["window_day_p"]
    win_night = window in ("night", "both") if window else rng.random() < DEFAULT["window_night_p"]
    louver = home.louver or _pick(rng, DEFAULT["louver_p"])
    shr, flow_per_kw = draw_coil(rng)
    d = dict(
        rooms=rooms, bought=bought, t_set=_u(rng, t_band), people=people, vent=vent,
        on_mode=hh.on_mode or _pick(rng, DEFAULT["on_mode_p"]),
        sleep=hh.sleep or _pick(rng, DEFAULT["sleep_p"]),
        timer=int(rng.integers(R["sleep_timer_h"][0], R["sleep_timer_h"][1], endpoint=True)),
        day_home=hh.day_home if hh.day_home is not None else bool(rng.random() < DEFAULT["day_home_p"]),
        away_ac=hh.away_ac or _pick(rng, DEFAULT["away_ac_p"]),
        win_day=bool(win_day), win_night=bool(win_night),
        cross=hh.cross if hh.cross is not None else bool(rng.random() < DEFAULT["cross_p"]),
        fan=hh.fan if hh.fan is not None else bool(rng.random() < DEFAULT["fan_p"]),
        blinds=hh.blinds if hh.blinds is not None else bool(rng.random() < DEFAULT["blinds_p"]),
        shade=_u(rng, R["shade"]), t_on=_u(rng, R["t_on"]), t_off=_u(rng, R["t_off"]),
        louver=louver, louver_open=_u(rng, R["louver_open"]), louver_closed=_u(rng, R["louver_closed"]),
        min_frac=_u(rng, R["min_frac"]), peak=_u(rng, R["plf_peak"]), shr=shr, flow_per_kw=flow_per_kw,
        bf=float(rc.coil_bypass_factor(shr, flow_per_kw / 1000 / 3600)[0]), cspf_q=float(rng.random()),
        q_app=_u(rng, s.DEFAULT["appliance_w_m2"]),
        # IAQ v0 §2.3 vapour sources
        shower_g=_u(rng, R["shower_g"]), day_home_frac=_u(rng, iaq.R["day_home_frac"]),
        gas=bool(rng.random() < iaq.DEFAULT["gas_p"]), burner_kw=_u(rng, iaq.R["burner_kw"]),
        burners=int(rng.integers(iaq.R["burners_dinner"][0], iaq.R["burners_dinner"][1], endpoint=True)),
        hood=_pick(rng, dict(zip(("always", "sometimes", "never"), iaq.DEFAULT["hood_p"]))),
        hood_capture=_u(rng, iaq.R["hood_capture"]),
        laundry=bool(rng.random() < iaq.DEFAULT["laundry_indoor_p"]),
        grade=hh.grade, vacant=False, absence=None, cool_roof=None,
    )
    d["units"] = {z: (CAP_W[UNIT_TYPE[z]] * _u(rng, R["cap_spread"])) for z in AC_ROOMS[rooms]}
    return d


def draw_coil(rng) -> tuple[float, float]:
    """Rated coil SHR and air flow (m3/h per kW), uniform over §2.9 ranges but only where the rating is physically
    possible: a low flow with a high SHR puts the rated outlet above saturation, which the EnergyPlus ADP/BF method
    rejects: 18.1 % of the rectangle is redrawn. Decided 2026-12-01 (v1.1 candidate, docs/cooling-results-v1.md);
    the §2.9 ranges and the ADP/BF method are unchanged."""
    while True:
        shr, fpk = _u(rng, R["shr"]), _u(rng, R["flow_per_kw"])
        if rc.coil_rating_valid(shr, fpk / 1000 / 3600):
            return shr, fpk


def units(h: dict) -> dict:
    """Air conditioner of each zone: rated capacity, CSPF (one quantile per household: one purchase), COP, flow."""
    out = {}
    for z, cap in h["units"].items():
        small = cap < SMALL_W
        lo, hi = cspf_range(h["bought"], small, h["grade"])
        cspf = lo + h["cspf_q"] * (hi - lo)
        nlo, nhi = CSPF_NOW_GRADE1[0 if small else 1]
        out[z] = dict(cap=cap, cspf=cspf, cspf_now1=nlo + h["cspf_q"] * (nhi - nlo),
                      cop=float(rc.cop_from_cspf(cspf, h["min_frac"], h["peak"])),
                      flow=cap * h["flow_per_kw"] / 1000 / 3600)
    return out


def vacant(h: dict) -> dict:
    """§2.4 empty neighbour: the same unit with the units off, windows shut and nobody in it."""
    return {**h, "units": {}, "win_day": False, "win_night": False, "vacant": True, "fan": False}


# ---------------------------------------------------------------- 5. schedules (§1.3, §3.2)
def templates(h: dict) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(2, 24, zone) day-type templates (weekday, weekend): unit allowed to run, window may open, vapour g/h."""
    allow = np.zeros((2, 24, NZ), bool)
    win = np.zeros((2, 24, NZ), bool)
    gen = np.zeros((2, 24, NZ))
    if h["vacant"]:
        return allow, win, gen
    awake = np.zeros(24, bool)
    awake[AWAKE[0]:AWAKE[1]] = True
    asleep = ~awake
    away = np.zeros((2, 24), bool)
    if not h["day_home"]:
        away[0, DAY_AWAY[0]:DAY_AWAY[1]] = True
    if h["absence"]:
        a, b = ABSENCE[h["absence"]]
        away[0, a:b] = True
    present = awake[None] & ~away  # someone awake at home: living zone occupied
    if LIVING in h["units"]:
        allow[..., LIVING] = present | (away & (h["away_ac"] == "on"))
    night = np.zeros(24, bool)
    if h["sleep"] == "overnight":
        night = asleep.copy()
    elif h["sleep"] == "timer":
        night[[(AWAKE[1] + k) % 24 for k in range(h["timer"])]] = True
    for z in (MASTER, BED2):
        if z in h["units"]:
            allow[..., z] = night[None]
    opening = np.zeros((2, 24), bool)
    if h["win_day"]:
        opening |= present
    if h["win_night"]:
        opening |= asleep[None]
    for z in iaq.AIRING_ZONES:
        win[..., z] = opening
    # vapour (§2.9, IAQ v0 §2.3): sleepers by room, awake people in the living zone, meals, showers, laundry
    people = h["people"]
    in_master = min(2, people)
    rest = people - in_master
    gen[:, asleep, MASTER] += H2O_SLEEP * in_master
    for room in ([BED2, BED3] + [BED2] * max(0, rest - 2))[:rest]:
        gen[:, asleep, room] += H2O_SLEEP
    share = present.astype(float)
    if h["day_home"]:
        a, b = DAY_AWAY
        share[0, a:b] = np.where(present[0, a:b], h["day_home_frac"], 0.0)
    gen[..., LIVING] += H2O_AWAKE * people * share
    keep = {"always": 1 - h["hood_capture"], "sometimes": 1 - 0.5 * h["hood_capture"], "never": 1.0}[h["hood"]]
    kw = h["burner_kw"] if h["gas"] else 0.0
    gen[:, iaq.BREAKFAST // 60, LIVING] += (iaq.MEAL_VAPOUR_G + kw * iaq.GAS_H2O_GH_KW * iaq.BREAKFAST_LEN / 60) * keep
    gen[:, iaq.DINNER // 60, LIVING] += (iaq.MEAL_VAPOUR_G
                                         + kw * h["burners"] * iaq.GAS_H2O_GH_KW * iaq.DINNER_LEN / 60) * keep
    gen[:, iaq.SHOWER[0] // 60, BATH] += people * h["shower_g"]
    if h["laundry"]:
        gen[..., LIVING] += LAUNDRY_G_DAY / 24
    return allow, win, gen


# ---------------------------------------------------------------- 6. engine inputs
def configs(home: Home, rows: list[tuple[dict, dict]]) -> tuple[rc.Params, dict]:
    """Params and the summer options of simulate(), one sample per (building, household) row."""
    S = len(rows)

    def col(f):
        return np.array([f(b, h) for b, h in rows], float)

    iam_w = np.zeros((S, len(rc.IAM_KEYS)))
    for i, (b, h) in enumerate(rows):
        iam_w[i, rc.IAM_KEYS.index(iam_two_pane(home.year))] += 1 - b["iam_mix"]
        iam_w[i, rc.IAM_KEYS.index("29b")] += b["iam_mix"]
    infil = col(lambda b, h: b["infiltration"] * b["infil_mult"])
    p = rc.Params(
        u_wall_dir=col(lambda b, h: b["u_wall_dir"]), u_wall_ind=col(lambda b, h: b["u_wall_ind"]),
        u_win_dir=col(lambda b, h: b["u_win_dir"]), u_win_ind=col(lambda b, h: b["u_win_ind"]),
        shgc=col(lambda b, h: b["shgc_glass"] * (h["shade"] if h["blinds"] else 1.0)),
        u_roof=col(lambda b, h: b["u_roof"]),
        u_low=col(lambda b, h: b["u_low_ground"] if home.position == "low_ground" else b["u_low"]),
        t_ground=col(lambda b, h: b["t_ground_summer"]),
        ach=infil + col(lambda b, h: b["mech_eff"] * h["vent"]),
        t_set=col(lambda b, h: h["t_set"]),
        q_int=col(lambda b, h: h["q_app"] + (0 if h["vacant"] else h["people"] * s.DEFAULT["person_w"] / home.area)),
        r_hs_mult=col(lambda b, h: b["r_hs_mult"]),
        side_frac=col(lambda b, h: 1.0 if home.end_unit else 0.0),
        ext=col(lambda b, h: 1.0 if home.extended else 0.0), sky=col(lambda b, h: 1.0),
        u_door=col(lambda b, h: b["u_door"]), u_side=col(lambda b, h: b["u_side"]),
        tb_ua=col(lambda b, h: b["tb_ua"]), u_part=col(lambda b, h: b["u_part"]),
        party=col(lambda b, h: 0.0 if home.end_unit else b["party_mult"]), indirect=col(lambda b, h: b["indirect"]),
        door_flow=col(lambda b, h: b["door_flow"]),
        alpha_roof=col(lambda b, h: b["alpha_roof_cool"] if (h["cool_roof"] or (h["cool_roof"] is None and
                                                                                home.cool_roof)) else b["alpha_roof"]),
        alpha_wall=col(lambda b, h: b["alpha_wall"]), iam_w=iam_w,
        bal_u=None if home.extended else col(lambda b, h: b["bal_u"]),
        bal_alpha=col(lambda b, h: b["bal_alpha"]), bal_ach=infil,
    )
    cap, cop, flow = np.zeros((S, NZ)), np.ones((S, NZ)), np.zeros((S, NZ))
    bf = np.full((S, NZ), 0.2)
    allow, win, gen = (np.zeros((S, 2, 24, NZ), t) for t in (bool, bool, float))
    for i, (b, h) in enumerate(rows):
        for z, u in units(h).items():
            cap[i, z], cop[i, z], flow[i, z] = u["cap"], u["cop"], u["flow"]
        bf[i] = h["bf"]
        allow[i], win[i], gen[i] = templates(h)
    power = {"open": "louver_open", "closed": "louver_closed"}
    cool = rc.Cooling(
        cap=cap, cop=cop, flow=flow, bf=bf, min_frac=col(lambda b, h: h["min_frac"]), peak=col(lambda b, h: h["peak"]),
        allow=allow, hot_only=np.array([h["on_mode"] == "hot_only" for b, h in rows]),
        t_on=col(lambda b, h: h["t_on"]), t_off=col(lambda b, h: h["t_off"]),
        power_mult=col(lambda b, h: h[power[h["louver"]]] if h["louver"] in power else 1.0),
        fan_w=col(lambda b, h: FAN_W if h["fan"] else 0.0))
    moist = rc.Moisture(gen=gen, buffer=col(lambda b, h: b["buffer"]),
                        ach=infil + col(lambda b, h: b["mech_supply"] * h["vent"] * (1 - b["moist_recovery"])))
    area = np.zeros((S, NZ))
    for k, z in enumerate(iaq.AIRING_ZONES):
        area[:, z] = col(lambda b, h, k=k: b["win_area"][k] * b["screen_air"])
    windows = rc.Windows(area=area, mult=col(lambda b, h: b["window_mult"]),
                         back_area=col(lambda b, h: b["back_window_area"] * b["screen_air"] if h["cross"] else 0.0),
                         cross_k=col(lambda b, h: b["wind_height"] * np.sqrt(b["cross_dcp"])), allow=win,
                         bal_area=area[:, list(iaq.AIRING_ZONES)].sum(1), bal_allow=win[..., iaq.AIRING_ZONES[0]])
    return p, dict(cool=cool, moist=moist, windows=windows)


# ---------------------------------------------------------------- 7. what-if levers (§4)
LEVERS = {  # simulated variants
    "setpoint_plus1": lambda h: {**h, "t_set": h["t_set"] + 1.0},
    "fan_setpoint_plus2": lambda h: {**h, "t_set": h["t_set"] + 2.0, "fan": True},
    **{f"away{d}_{m}": (lambda h, d=d, m=m: {**h, "day_home": True, "absence": d, "away_ac": m})
       for d in ABSENCE for m in ("off", "on")},
    "sleep_timer2h": lambda h: {**h, "sleep": "timer", "timer": 2},
    "sleep_overnight": lambda h: {**h, "sleep": "overnight"},
    "blinds": lambda h: {**h, "blinds": True},
    "night_window": lambda h: {**h, "win_night": True},
    "cool_roof": lambda h: {**h, "cool_roof": True},  # top floor only
}
POST_LEVERS = ("louver_open", "grade1_now")  # electricity only: computed from the base run
CARD_LEVERS = ("setpoint_plus1", "fan_setpoint_plus2", "away1", "away3", "away9", "sleep_timer2h",
               "sleep_overnight", "blinds", "night_window", "louver_open", "grade1_now", "cool_roof")


def lever_names(home: Home) -> list[str]:
    return [k for k in LEVERS if k != "cool_roof" or home.position == "top"]


# ---------------------------------------------------------------- 8. reference-home run
def season_idx(days: list[dt.date], year: int) -> slice:
    return slice(days.index(SEASON[year][0]), days.index(SEASON[year][1]) + 1)


def hour_mask(w: rc.Weather, year: int) -> np.ndarray:
    a, b = SEASON[year]
    return np.array([a <= (t - dt.timedelta(minutes=1)).date() <= b for t in w.time])


def run_home(home: Home, n: int, hh: Household = Household(), seed: int = SEED, year: int = 2025,
             w: rc.Weather | None = None, fix: dict | None = None) -> dict:
    """Monte Carlo over building ranges and unanswered household inputs; neighbours held at the population default
    household of the same building (5.5 % of them empty). fix: household draw values to hold (sensitivity runs)."""
    old = s.apply_constants()
    try:
        return _run_home(home, n, hh, seed, year, w or weather(year, home.front_az), fix or {})
    finally:
        for k, v in old.items():
            setattr(rc, k, v)


def _run_home(home: Home, n: int, hh: Household, seed: int, year: int, w: rc.Weather, fix: dict) -> dict:
    if w.front_az != home.front_az:
        raise ValueError(f"weather built for front_az {w.front_az}, home faces {home.front_az}")
    if home.infil == "v11":  # model spec v1.1 §8 step 3: vapour and window hookup comes first
        raise NotImplementedError("stack + wind infiltration is not connected to the cooling model yet")
    rng = np.random.default_rng(seed)
    env = s.envelope(home)
    bld = [draw_building(rng, home) for _ in range(n)]
    user = [{**draw_household(rng, hh, home), **fix} for _ in range(n)]
    nbh = [draw_household(rng, Household(), home) for _ in range(n)]
    empty = rng.random(n) < s.DEFAULT["neighbour_vacant_p"]
    # neighbours: a mid-floor unit of the same building, default household or empty
    mid = replace(home, position="mid", end_unit=False, cool_roof=None)
    pn, kn = configs(mid, list(zip(bld, nbh)) + [(b, vacant(h)) for b, h in zip(bld, nbh)])
    nb_air, nb_heat = rc.neighbour_series(env, pn, w, **kn)
    pick = np.where(empty, np.arange(n) + n, np.arange(n))
    nb_air, nb_heat = nb_air[pick], nb_heat[pick]
    names = ["base"] + lever_names(home)
    rows = [(b, h if name == "base" else LEVERS[name](h)) for name in names for b, h in zip(bld, user)]
    p, kw = configs(home, rows)
    if home.infil == "const":  # model spec v1.1 §4.3: the v1 constants through AirIn instead of the matrix
        inf = np.array([b["infiltration"] * b["infil_mult"] for b, h in rows])
        p.ach = p.ach - inf
        kw["air_in"] = infil.constant(env, inf, len(w.time))
    elif home.infil != "v1":
        raise ValueError(home.infil)
    k = len(names)
    res = rc.simulate(env, home.position, p, w, nb_air=np.tile(nb_air, (k, 1, 1)),
                      nb_heated=np.tile(nb_heat, (k, 1, 1)), record_zones=True, **kw)
    every = rc.simulate(env, home.position, p, w, **kw)  # the whole building makes the same change
    sl = season_idx(res.days, year)
    tot = res.cool.elec_kwh_m2[:, sl].sum(1).reshape(k, n)
    all_tot = every.cool.elec_kwh_m2[:, sl].sum(1).reshape(k, n)
    out = {"home": s.home_dict(home), "household": hh.__dict__, "year": year, "n": n, "fix": fix,
           "base_kwh_m2": tot[0].tolist(), "base_mirror_kwh_m2": all_tot[0].tolist(),
           "sens_kwh_m2": res.cool.sens_kwh_m2[:n, sl].sum(1).tolist(),
           "lat_kwh_m2": res.cool.lat_kwh_m2[:n, sl].sum(1).tolist(),
           "fan_kwh_m2": res.cool.fan_kwh_m2[:n, sl].sum(1).tolist(),
           "rooms": [h["rooms"] for h in user], "neighbour_empty": int(empty.sum()),
           "hh": {k: [h[k] for h in user] for k in ("on_mode", "t_set", "t_on", "t_off", "sleep", "day_home",
                                                     "away_ac", "win_day", "win_night", "bought", "fan", "blinds",
                                                     "louver", "people", "shr", "flow_per_kw", "peak", "min_frac")}}
    for i, name in enumerate(names[1:], 1):
        out[name] = (tot[i] / tot[0] - 1).tolist()  # this unit alone; neighbours unchanged
        out["all_" + name] = (all_tot[i] / all_tot[0] - 1).tolist()
    for d in ABSENCE:  # leaving it on minus switching it off, over this summer's base electricity
        i_on, i_off = names.index(f"away{d}_on"), names.index(f"away{d}_off")
        out[f"away{d}"] = ((tot[i_on] - tot[i_off]) / tot[0]).tolist()
        out[f"all_away{d}"] = ((all_tot[i_on] - all_tot[i_off]) / all_tot[0]).tolist()
    # electricity-only levers from the base run's per-zone compressor energy
    comp = res.cool.comp_kwh_m2[:n, sl].sum(1)  # (n, zone), x power_mult
    fan = np.array(out["fan_kwh_m2"])
    louver, grade = np.zeros(n), np.zeros(n)
    for i, h in enumerate(user):
        pm = {"open": h["louver_open"], "closed": h["louver_closed"]}.get(h["louver"], 1.0)
        louver[i] = comp[i].sum() * (h["louver_open"] / pm if h["louver"] == "closed" else 1.0) + fan[i]
        grade[i] = sum(comp[i, z] * u["cspf"] / u["cspf_now1"] for z, u in units(h).items()) + fan[i]
    for name, val in (("louver_open", louver), ("grade1_now", grade)):
        out[name] = (val / tot[0] - 1).tolist()
        out["all_" + name] = out[name]  # no thermal change, so the neighbours do not matter
    out.update(indicators(res, w, year, home, names, n, user, bld))
    return out


# ---------------------------------------------------------------- 9. temperature indicators and checks (§1.4, §5)
def adaptive_limit(w: rc.Weather) -> np.ndarray:
    """(hour,) ASHRAE 55 adaptive 80 % upper limit: 0.31 x (mean outdoor of the previous 7 days) + 17.8 + 3.5."""
    days = np.array([(t - dt.timedelta(minutes=1)).date() for t in w.time])
    uniq = sorted(set(days))
    mean = {d: float(np.mean(w.t_out[days == d])) for d in uniq}
    lim = {}
    for i, d in enumerate(uniq):
        prev = [mean[x] for x in uniq[max(0, i - 7):i]] or [mean[d]]
        lim[d] = 0.31 * np.clip(np.mean(prev), 10.0, 33.5) + 17.8 + 3.5
    return np.array([lim[d] for d in days])


def tropical_nights(w: rc.Weather) -> set[dt.date]:
    """Evenings d whose outdoor minimum from 18:00 on d to 09:00 on d+1 stays at or above 25 C (KMA 열대야)."""
    out = set()
    for d in sorted({(t - dt.timedelta(minutes=1)).date() for t in w.time}):
        a = dt.datetime.combine(d, dt.time(18))
        sel = [i for i, t in enumerate(w.time) if a < t <= a + dt.timedelta(hours=15)]
        if len(sel) == 15 and w.t_out[sel].min() >= 25.0:
            out.add(d)
    return out


def roof_surface(t_out, ghi, dt_sky, t_ceil, u_roof, alpha):
    """Outer roof surface temperature (C) from the sol-air temperature and the ceiling-slab node (spec §2.2)."""
    t_sa = t_out + rc.R_SE * (alpha * ghi - rc.H_R * dt_sky)
    g = 1.0 / np.maximum(1.0 / u_roof - rc.R_CEILING - 0.04, 0.2)  # ceiling node -> outside, as in apt_rc.build
    return (t_sa / rc.R_SE + g * t_ceil) / (1 / rc.R_SE + g)


def indicators(res: rc.Result, w: rc.Weather, year: int, home: Home, names: list[str], n: int, user, bld) -> dict:
    zf = s.envelope(home).zone_frac
    zone_w = zf / zf.sum()
    hm = hour_mask(w, year)
    hod = np.array([(t - dt.timedelta(minutes=1)).hour for t in w.time])
    night = hm & ((hod >= AWAKE[1]) | (hod < AWAKE[0]))  # hours ending 00:00-07:00, covering 23-07
    eve = np.array([(t - dt.timedelta(hours=8)).date() for t in w.time])  # the evening a night hour belongs to
    lim = adaptive_limit(w)
    out = {}
    za = res.zone_air_h
    v = res.cool.zone_v_h
    for name in ("base", "sleep_timer2h", "sleep_overnight", "cool_roof"):
        if name not in names:
            continue
        sl = slice(names.index(name) * n, names.index(name) * n + n)
        tm = za[sl][:, night, MASTER]
        out[f"{name}_sleep_mean"] = tm.mean(1).tolist()
        nights = sorted(set(eve[night]))
        nmax = np.array([za[sl][:, night & (eve == d), MASTER].max(1) for d in nights]).T
        out[f"{name}_sleep_max"] = nmax.mean(1).tolist()  # season mean of the nightly maximum
        out[f"{name}_sleep_over28_h"] = (tm > 28.0).sum(1).tolist()
        zone_a = zone_w
        out[f"{name}_t_mean"] = (za[sl][:, hm] @ zone_a).mean(1).tolist()
        pm = hm & (hod >= 13) & (hod < 18)
        out[f"{name}_t_pm"] = (za[sl][:, pm] @ zone_a).mean(1).tolist()
    base = slice(0, n)
    hot = []
    for i, h in enumerate(user):
        free = [z for z in ROOMS if z not in h["units"]]
        hot.append(float(np.mean([(za[i, hm, z] > lim[hm]).sum() for z in free])))
    out["free_room_hot_h"] = hot
    # §5 checks (model side), from the base run
    on = res.cool.zone_on_h[base]
    unit = np.array([[z in h["units"] for z in range(NZ)] for h in user])
    nu = unit.sum(1)
    out["unit_on_h"] = np.where(nu > 0, (on[:, hm].sum(1) * unit).sum(1) / np.maximum(nu, 1), np.nan).tolist()
    july = hm & np.array([(t - dt.timedelta(minutes=1)).month == 7 for t in w.time])
    out["july_unit_on_h_day"] = np.where(nu > 0, (on[:, july].sum(1) * unit).sum(1) / np.maximum(nu, 1) / 31,
                                         np.nan).tolist()
    rh = iaq.rel_humidity(za[base], v[base])
    day_on = (on > 0.5) & (hm & (hod >= 9) & (hod < 18))[None, :, None] & unit[:, None, :]
    out["on_day_t"] = [float(za[i][day_on[i]].mean()) if day_on[i].any() else np.nan for i in range(n)]
    out["on_day_rh"] = [float(rh[i][day_on[i]].mean()) if day_on[i].any() else np.nan for i in range(n)]
    tn = tropical_nights(w)
    trop = night & np.array([e in tn for e in eve])
    out["tropical_nights"] = len(tn & {d for d in eve[hm]})
    out["trop_master_t"] = za[base][:, trop, MASTER].mean(1).tolist()
    out["trop_master_rh"] = rh[:, trop, MASTER].mean(1).tolist()
    vol = home.area * rc.CEILING_H
    closed = np.array([b["infiltration"] * b["infil_mult"] + b["mech_supply"] * h["vent"] for b, h in zip(bld, user)])
    out["ach_mean"] = (closed + res.cool.win_q_h[base][:, hm].mean(1) / vol).tolist()
    out["july_kwh_m2"] = res.cool.hourly_elec_kwh_m2[base][:, july].sum(1).tolist()
    if res.cool.bal_h is not None:  # unextended balcony air (no measurement to compare, spec §2.4)
        bt = res.cool.bal_h[base][:, hm] - w.t_out[hm]
        out["bal_dt_mean"] = bt.mean(1).tolist()
        out["bal_max"] = res.cool.bal_h[base][:, hm].max(1).tolist()
        out["bal_open_share"] = res.cool.bal_open_h[base][:, hm].mean(1).tolist()
    out["removed_jun_sep_kwh_m2"] = (res.cool.sens_kwh_m2[base] + res.cool.lat_kwh_m2[base])[
        :, [i for i, d in enumerate(res.days) if 6 <= d.month <= 9]].sum(1).tolist()
    if home.position == "top":
        days = np.array([(t - dt.timedelta(minutes=1)).date() for t in w.time])
        dmax = {d: w.t_out[days == d].max() for d in set(days[hm])}
        pick = sorted(d for d, x in dmax.items() if 36.0 <= x <= 37.0)
        sel = np.isin(days, pick)
        if sel.any():
            alpha = np.array([b["alpha_roof"] for b in bld])
            u_roof = np.array([b["u_roof"] for b in bld])
            tc = res.cool.zone_ceil_h[base][:, sel] @ zone_w
            ts = roof_surface(w.t_out[sel], w.sol_h[sel], w.dt_sky[sel], tc, u_roof[:, None], alpha[:, None])
            out["roof_surface_max"] = np.mean([ts[:, days[sel] == d].max(1) for d in pick], 0).tolist()
            out["roof_days"] = [str(d) for d in pick]
    return out


# ---------------------------------------------------------------- 10. reference homes (§5)
REF_HOMES = [Home(a, y, pos, extended=y >= 2009) for a in (59.0, 84.0) for y in s.ERAS
             for pos in ("mid", "top", "low_ground")]  # as in winter §4: balconies unextended before 2009
EXTRA = [  # §5 checks: balcony extension (same draws, unextended) and part-load (D) sensitivity of the levers
    (Home(84.0, 2009, "mid", extended=False), Household(), {}),
    (Home(84.0, 2009, "mid"), Household(), {"peak": 1.0}),
    (Home(84.0, 2009, "mid"), Household(), {"peak": 1.3}),
    (Home(84.0, 2009, "mid"), Household(), {"min_frac": 0.25}),
    (Home(84.0, 2009, "mid"), Household(), {"min_frac": 0.35}),
]
SUMMARY_KEYS = ("base_kwh_m2",) + tuple(k for k in CARD_LEVERS)
MIN_BASE = 0.5  # kWh/m2 per summer: below this a household barely runs its units and a % change is meaningless

_W: dict = {}


def _init():
    for y in YEARS:
        _W[y] = weather(y)


def _job(args):
    home, n, hh, year, fix = args
    return run_home(home, n, hh, year=year, w=_W[year], fix=fix)


def summary(vals) -> dict:
    v = np.asarray(vals, float)
    v = v[np.isfinite(v)]
    if not len(v):
        return dict(p5=np.nan, median=np.nan, p95=np.nan)
    p5, p50, p95 = np.percentile(v, [5, 50, 95])
    return dict(p5=float(p5), median=float(p50), p95=float(p95))


def main(n: int = N_DRAWS, workers: int = 8, write: bool = True) -> None:
    homes = REF_HOMES if write else [Home(84.0, 2009, "mid"), Home(84.0, 1990, "top", extended=False)]
    jobs = [(h, n, hh, y, {}) for y in YEARS for h in homes for hh in (Household(), HEAVY)]
    if write:
        jobs += [(h, n, hh, 2025, fix) for h, hh, fix in EXTRA]
    with ProcessPoolExecutor(workers, initializer=_init) as ex:
        runs = list(ex.map(_job, jobs))
    for r in runs:
        h = r["home"]
        tag = "default" if r["household"]["ac_rooms"] is None else "heavy"
        b = summary(r["base_kwh_m2"])
        keep = np.asarray(r["base_kwh_m2"]) >= MIN_BASE
        lv = {k: round(summary(np.asarray(r[k])[keep])["median"] * 100, 1) for k in CARD_LEVERS if k in r}
        print(f"{r['year']} {h['area']:.0f} {h['year']} {h['position']:10s} {tag:7s} {r['fix'] or ''} base "
              f"{b['p5']:.1f}-{b['median']:.1f}-{b['p95']:.1f} levers% {lv}", flush=True)
    if not write:
        return
    out = {"spec": "docs/cooling-spec-v1.md", "seasons": {y: [str(d) for d in SEASON[y]] for y in YEARS},
           "n_draws": n, "ranges": R, "default_household": DEFAULT, "heavy_household": HEAVY.__dict__,
           "runs": runs}
    ART.mkdir(exist_ok=True)
    (ART / "cool-v1.json").write_text(json.dumps(out, indent=1, ensure_ascii=False, default=float))
    (ART / "cool-v1-table.md").write_text("\n\n".join(markdown(runs, year=y) for y in YEARS) + "\n")
    (ART / "cool-v1-checks.md").write_text(report(runs) + "\n")


# ---------------------------------------------------------------- 11. §5 summaries (model side of the checks)
def _runs(runs, year=2025, tag="기본 분포", position=None, ref=True):
    out = []
    for r in runs:
        h = r["home"]
        t = "기본 분포" if r["household"]["ac_rooms"] is None else "많이 쓰는 집"
        if r["year"] != year or t != tag or (position and h["position"] != position):
            continue
        if ref and (r["fix"] or (not h["extended"] and h["year"] >= 2009)):
            continue
        out.append(r)
    return out


def _pool(rs, key):
    return np.concatenate([np.asarray(r[key], float) for r in rs if key in r])


def _fmt(x, d=1, pct=False):
    v = summary(x)
    f = (lambda a: f"{a * 100:+.{d}f}%") if pct else (lambda a: f"{a:.{d}f}")
    return f"{f(v['median'])} ({f(v['p5'])} – {f(v['p95'])})"


def report(runs) -> str:
    """Model side of the §5 literature checks, lever sensitivity to the D-grade part-load values, and the 2025 vs
    2020 lever medians. Pooled over the reference homes of the default household unless noted."""
    d25 = _runs(runs)
    lines = ["| 점검 | 모델 값 중앙 (5–95%) | 정의 |", "| --- | --- | --- |"]
    lines.append(f"| 대당 운전 시간(5/15–9/30) | {_fmt(_pool(d25, 'unit_on_h'), 0)} h | 켜져 있던 시간, 기기가 있는 가구 |")
    lines.append(f"| 7월 대당 하루 운전 시간 | {_fmt(_pool(d25, 'july_unit_on_h_day'), 1)} h | 같은 정의 |")
    lines.append(f"| 에어컨 켠 방, 낮 9–18시 | {_fmt(_pool(d25, 'on_day_t'))}℃, {_fmt(_pool(d25, 'on_day_rh'), 0)}% | "
                 "켜져 있던 시간의 방 공기 |")
    nights = d25[0]["tropical_nights"]
    lines.append(f"| 열대야 밤 안방 23–07시 | {_fmt(_pool(d25, 'trop_master_t'))}℃, {_fmt(_pool(d25, 'trop_master_rh'), 0)}% | "
                 f"모든 기본 가구, 모델 기상의 열대야 {nights}일 |")
    lines.append(f"| 여름 평균 환기(침기+환기장치+창) | {_fmt(_pool(d25, 'ach_mean'), 2)}회/h | 세대 전체 |")
    top = _runs(runs, position="top")
    days = sorted({x for r in top for x in r.get("roof_days", [])})
    lines.append(f"| 최상층 옥상 표면 최고 | {_fmt(_pool(top, 'roof_surface_max'))}℃ | 일 최고기온 36–37℃인 날 "
                 f"{len(days)}일의 평균 |")
    lines.append(f"| 쿨루프, 최상층 건물 전체 | {_fmt(_pool(top, 'all_cool_roof'), 0, True)} | 전력 |")
    dt_pm = np.concatenate([np.asarray(r["cool_roof_t_pm"]) - np.asarray(r["base_t_pm"]) for r in top])
    dt_all = np.concatenate([np.asarray(r["cool_roof_t_mean"]) - np.asarray(r["base_t_mean"]) for r in top])
    lines.append(f"| 쿨루프 실내 온도 변화(나만) | 13–18시 {_fmt(dt_pm, 2)} K, 하루 {_fmt(dt_all, 2)} K | 면적 가중 평균 |")
    ext = next(r for r in d25 if r["home"]["area"] == 84 and r["home"]["year"] == 2009 and r["home"]["position"] == "mid")
    unx = next(r for r in runs if r["year"] == 2025 and not r["fix"] and not r["home"]["extended"]
               and r["home"]["year"] == 2009)
    ratio = np.asarray(ext["removed_jun_sep_kwh_m2"]) / np.asarray(unx["removed_jun_sep_kwh_m2"]) - 1
    lines.append(f"| 발코니 확장 대 비확장(84㎡ 2009 중간층) | {_fmt(ratio, 0, True)} | 6–9월 뺀 열(현열+잠열), 같은 표본 |")
    rat = []
    for t in top:
        m = next(r for r in d25 if r["home"]["area"] == t["home"]["area"] and r["home"]["year"] == t["home"]["year"]
                 and r["home"]["position"] == "mid")
        a, b = np.asarray(t["july_kwh_m2"]), np.asarray(m["july_kwh_m2"])
        ok = b >= 0.1
        rat.append(a[ok] / b[ok] - 1)
    lines.append(f"| 최상층 ÷ 중간층 7월 전력 | {_fmt(np.concatenate(rat), 0, True)} | 같은 표본, 7월 0.1 kWh/㎡ 이상 |")
    out = ["**모델 점검 (2025년, 기본 분포 가구)**", "", *lines, ""]
    # sensitivity of the levers to the D-grade part-load values (84 m2 2009 mid, default household)
    sens = [r for r in runs if r["fix"]]
    base = ext
    keys = ("base_kwh_m2", "away1", "away3", "away9", "setpoint_plus1", "sleep_overnight")
    out += ["**부분 부하 값(D) 민감도 (84㎡ 2009 중간층, 기본 분포, 2025)**", "",
            "| 설정 | 여름 kWh/㎡ | 외출 1시간 켜 두기−끄기 | 3시간 | 9시간 | 설정 +1℃ | 밤새 켜기 |",
            "| --- | --- | --- | --- | --- | --- | --- |"]
    for r in [base] + sens:
        keep = np.asarray(r["base_kwh_m2"]) >= MIN_BASE
        cells = [f"{summary(r['base_kwh_m2'])['median']:.1f}"] + [
            f"{summary(np.asarray(r[k])[keep])['median'] * 100:+.1f}%" for k in keys[1:]]
        label = ", ".join(f"{k} {v}" for k, v in r["fix"].items()) or "표본 범위 그대로"
        out.append(f"| {label} | " + " | ".join(cells) + " |")
    # weather: 2025 vs 2020 lever medians, pooled over reference homes
    out += ["", "**날씨에 따른 흔들림 (기본 분포, 참조 세대 전체를 모은 중앙값)**", "",
            "| 여름 | kWh/㎡ | " + " | ".join(CARD_LEVERS) + " |",
            "| --- | --- | " + " | ".join("---" for _ in CARD_LEVERS) + " |"]
    for y in YEARS:
        rs = _runs(runs, year=y)
        keep = np.concatenate([np.asarray(r["base_kwh_m2"]) >= MIN_BASE for r in rs])
        cells = []
        for k in CARD_LEVERS:
            name = "all_cool_roof" if k == "cool_roof" else k
            sel = [r for r in rs if name in r]
            kp = np.concatenate([np.asarray(r["base_kwh_m2"]) >= MIN_BASE for r in sel])
            cells.append(f"{summary(_pool(sel, name)[kp])['median'] * 100:+.1f}%")
        out.append(f"| {y} | {summary(_pool(rs, 'base_kwh_m2')[keep])['median']:.1f} | " + " | ".join(cells) + " |")
    return "\n".join(out + ["", cards(runs)])


def _cond(rs, key, pick) -> np.ndarray:
    """Pooled values of key over draws with base >= MIN_BASE that satisfy pick(run, i)."""
    vals = []
    for r in rs:
        if key not in r:
            continue
        base = np.asarray(r["base_kwh_m2"])
        vals += [r[key][i] for i in range(len(base)) if base[i] >= MIN_BASE and pick(r, i)]
    return np.asarray(vals, float)


def _verdict(x, line: float) -> str:
    """§2.7 rule: judge only when the 5-95 % range lies on one side of the baseline."""
    v = summary(x)
    if v["p5"] > line:
        return "넘는다"
    if v["p95"] <= line:
        return "넘지 않는다"
    return "집마다 다르다"


def cards(runs) -> str:
    """Lever effects among the households a lever applies to, and the temperature indicators (§1.4, §2.7)."""
    hh = lambda r, i, k: r["hh"][k][i]  # noqa: E731
    master = lambda r, i: r["rooms"][i] in ("living_master", "three")  # noqa: E731
    rows = [
        ("설정 +1℃", "setpoint_plus1", "있는 동안 계속", lambda r, i: hh(r, i, "on_mode") == "continuous"),
        ("설정 +1℃", "setpoint_plus1", "더울 때만", lambda r, i: hh(r, i, "on_mode") == "hot_only"),
        ("선풍기 + 설정 +2℃", "fan_setpoint_plus2", "있는 동안 계속", lambda r, i: hh(r, i, "on_mode") == "continuous"),
        ("선풍기 + 설정 +2℃", "fan_setpoint_plus2", "더울 때만", lambda r, i: hh(r, i, "on_mode") == "hot_only"),
        ("외출 1시간 켜 두기−끄기", "away1", "모두", lambda r, i: True),
        ("외출 3시간 켜 두기−끄기", "away3", "모두", lambda r, i: True),
        ("외출 9시간 켜 두기−끄기", "away9", "모두", lambda r, i: True),
        ("잘 때 꺼짐 예약 2시간", "sleep_timer2h", "안방에 기기, 원래 안 켬", lambda r, i: master(r, i) and hh(r, i, "sleep") == "off"),
        ("잘 때 밤새 켜기", "sleep_overnight", "안방에 기기, 원래 안 켬", lambda r, i: master(r, i) and hh(r, i, "sleep") == "off"),
        ("잘 때 밤새 켜기", "sleep_overnight", "안방에 기기, 원래 꺼짐 예약", lambda r, i: master(r, i) and hh(r, i, "sleep") == "timer"),
        ("낮에 블라인드·커튼", "blinds", "원래 안 침", lambda r, i: not hh(r, i, "blinds")),
        ("서늘한 밤 창 열기", "night_window", "원래 밤에 안 엶", lambda r, i: not hh(r, i, "win_night")),
        ("실외기실 루버 열기", "louver_open", "원래 닫아 둠", lambda r, i: hh(r, i, "louver") == "closed"),
        ("현재 1등급으로 교체", "grade1_now", "2018년 이전 구입", lambda r, i: hh(r, i, "bought") == "-2018"),
        ("현재 1등급으로 교체", "grade1_now", "2019–2021년 구입", lambda r, i: hh(r, i, "bought") == "2019-2021"),
        ("현재 1등급으로 교체", "grade1_now", "2022년 이후 구입", lambda r, i: hh(r, i, "bought") == "2022+"),
    ]
    out = ["**레버가 해당하는 가구만 (기본 분포, 참조 세대 전체를 모음, 나만 바꿀 때)**", "",
           "| 레버 | 해당 가구 | 2025 중앙 (5–95%) | 표본 | 2020 중앙 (5–95%) |", "| --- | --- | --- | --- | --- |"]
    for label, key, who, pick in rows:
        a, b = _cond(_runs(runs, 2025), key, pick), _cond(_runs(runs, 2020), key, pick)
        out.append(f"| {label} | {who} | {_fmt(a, 0, True)} | {len(a)} | {_fmt(b, 0, True)} |")
    top = lambda y: _runs(runs, y, position="top")  # noqa: E731
    out.append(f"| 쿨루프(건물 전체) | 최상층 | {_fmt(_cond(top(2025), 'all_cool_roof', lambda r, i: True), 0, True)} | "
               f"{len(_cond(top(2025), 'all_cool_roof', lambda r, i: True))} | "
               f"{_fmt(_cond(top(2020), 'all_cool_roof', lambda r, i: True), 0, True)} |")
    # temperature indicators against their baselines (§2.7)
    out += ["", "**온도 지표 (기본 분포, 2025)**", "",
            "| 지표 | 가구 | 중앙 (5–95%) | 기준선 | 판정 |", "| --- | --- | --- | --- | --- |"]
    d25 = _runs(runs, 2025)
    for name, label in (("base", "지금 그대로"), ("sleep_timer2h", "꺼짐 예약 2시간"), ("sleep_overnight", "밤새 켜기")):
        x = np.asarray([r[f"{name}_sleep_mean"][i] for r in d25 for i in range(r["n"]) if master(r, i)], float)
        out.append(f"| 잘 때 안방 23–07시 평균 | 안방에 기기, {label} | {_fmt(x)}℃ | 28℃ | {_verdict(x, 28.0)} |")
    x = np.asarray([r["base_sleep_mean"][i] for r in d25 for i in range(r["n"]) if not master(r, i)], float)
    out.append(f"| 잘 때 안방 23–07시 평균 | 안방에 기기 없음 | {_fmt(x)}℃ | 28℃ | {_verdict(x, 28.0)} |")
    x = np.asarray([r["base_sleep_max"][i] for r in d25 for i in range(r["n"]) if not master(r, i)], float)
    out.append(f"| 잘 때 안방 밤 최고(여름 평균) | 안방에 기기 없음 | {_fmt(x)}℃ | 28℃ | {_verdict(x, 28.0)} |")
    x = _pool(d25, "free_room_hot_h")
    out.append(f"| 에어컨 없는 방의 더운 시간 | 모두 | {_fmt(x, 0)} h | 적응 모델 80% 상한 | {_verdict(x, 0.0)} |")
    heavy = _runs(runs, 2025, "많이 쓰는 집")
    x = _pool(heavy, "free_room_hot_h")
    out.append(f"| 에어컨 없는 방의 더운 시간 | 많이 쓰는 집 | {_fmt(x, 0)} h | 적응 모델 80% 상한 | {_verdict(x, 0.0)} |")
    unx = [r for r in d25 if "bal_dt_mean" in r]
    if unx:
        out += ["", f"**비확장 발코니 공기 (2025, 기본 분포, 비확장 참조 세대 {len(unx)}개)**: 바깥보다 여름 평균 "
                f"{_fmt(_pool(unx, 'bal_dt_mean'))} K 높고, 여름 최고 {_fmt(_pool(unx, 'bal_max'))}℃, 바깥 창이 "
                f"열린 시간 {_fmt(_pool(unx, 'bal_open_share') * 100, 0)}%."]
    return "\n".join(out)


def _pct(v, keep) -> str:
    x = summary(np.asarray(v, float)[keep])
    return f"{x['median'] * 100:+.0f}% ({x['p5'] * 100:+.0f} – {x['p95'] * 100:+.0f})"


def markdown(runs, year: int = 2025, area: float | None = None, household: str | None = None) -> str:
    """Reference-home table for docs/cooling-spec-v1.md §5. % changes use draws with base >= MIN_BASE."""
    lines = [f"| 면적 | 승인 연식 | 위치 | 가구 | {year} 여름 kWh/㎡ 중앙 (5–95%) | 설정 +1℃ 나만 / 건물 전체 | "
             "선풍기+설정 +2℃ | 외출 3시간 켜 두기−끄기 | 꺼짐 예약 2시간 | 밤새 켜기 | 블라인드 | 밤 창 열기 | "
             "루버 열기 | 현재 1등급 교체 | 쿨루프 |",
             "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for r in runs:
        h = r["home"]
        tag = "기본 분포" if r["household"]["ac_rooms"] is None else "많이 쓰는 집"
        if r["year"] != year or r["fix"] or (area and h["area"] != area) or (household and tag != household):
            continue
        if not h["extended"] and h["year"] >= 2009:
            continue  # §5 balcony check run
        keep = np.asarray(r["base_kwh_m2"]) >= MIN_BASE
        b = summary(r["base_kwh_m2"])
        low = "" if keep.all() else f" [{(~keep).sum()}/{len(keep)} 표본 {MIN_BASE} 미만]"
        roof = _pct(r["all_cool_roof"], keep) if "cool_roof" in r else "—"
        lines.append(
            f"| {h['area']:.0f} | {h['year']} | {h['position']} | {tag} | {b['median']:.1f} ({b['p5']:.1f} – "
            f"{b['p95']:.1f}){low} | {_pct(r['setpoint_plus1'], keep)} / {_pct(r['all_setpoint_plus1'], keep)} | "
            f"{_pct(r['fan_setpoint_plus2'], keep)} | {_pct(r['away3'], keep)} | {_pct(r['sleep_timer2h'], keep)} | "
            f"{_pct(r['sleep_overnight'], keep)} | {_pct(r['blinds'], keep)} | {_pct(r['night_window'], keep)} | "
            f"{_pct(r['louver_open'], keep)} | {_pct(r['grade1_now'], keep)} | {roof} |")
    return "\n".join(lines)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--draws", type=int, default=N_DRAWS)
    ap.add_argument("--workers", type=int, default=8)
    a = ap.parse_args()
    main(a.draws, a.workers, write=a.draws == N_DRAWS)
