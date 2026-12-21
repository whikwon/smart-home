"""Model spec v1: literature parameter ranges, user inputs with defaults, and reference-home predictions.

No fitting to any measurement. Parameter ranges and their sources: docs/model-spec-v1.md.

uv run python -m airlab.spec_v1            # -> artifacts/spec-v1.json, artifacts/spec-v1.png
uv run python -m airlab.spec_v1 --draws 4  # quick smoke run, writes nothing
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, fields, replace
from pathlib import Path

import numpy as np

from airlab import apt_rc as rc
from airlab import infil

ROOT = Path(__file__).resolve().parents[1]
ART = ROOT / "artifacts"
WEATHER = ROOT / "data" / "korea_apt" / "raw" / "openmeteo_magok_2025_hourly.json"  # Seoul (Gangseo), Open-Meteo
LAT, LON = 37.5675, 126.8274
SEASON = (dt.date(2024, 12, 8), dt.date(2025, 2, 28))  # Dec 1-7 is warm-up
SEED = 0
N_DRAWS = 40
NZ = len(rc.ZONE_FRAC)

# ---------------------------------------------------------------- 1. building physics by approval era (Seoul)
# Legal maxima (central region / 중부2 for Seoul), docs/model-spec-v1.md §2.1. Each range below is
# (low, high); "x" entries multiply the legal value.
ERAS = {  # key = approval era (application date of 사업계획승인); legal maxima for Seoul (중부, 2018.9+ 중부2) [V]
    #           wall  wall_ind roof  low   side  win   win_ind
    1990: dict(legal=(0.58, 0.58, 0.41, 0.58, 0.47, 3.37, 5.47), mech=False, new_floor=False,
               span="1987.7-2000.12"),  # 별표4 1987; indirect not distinguished; 3.37 waived for double sashes
    2003: dict(legal=(0.47, 0.64, 0.29, 0.35, 0.35, 3.84, 5.47), mech=False, new_floor=False, span="2001.1-2008.7"),
    2009: dict(legal=(0.47, 0.64, 0.29, 0.35, 0.35, 3.00, 4.30), mech=True, new_floor=True, span="2008.8-2011.1"),
    2012: dict(legal=(0.36, 0.49, 0.20, 0.30, 0.27, 2.10, 2.80), mech=True, new_floor=True, span="2011.2-2013.8"),
    2015: dict(legal=(0.27, 0.37, 0.18, 0.23, 0.27, 1.50, 2.20), mech=True, new_floor=True, span="2013.9-2016.6"),
    2017: dict(legal=(0.21, 0.30, 0.15, 0.18, 0.21, 1.20, 1.60), mech=True, new_floor=True, span="2016.7-2018.8"),
    2020: dict(legal=(0.17, 0.24, 0.15, 0.17, 0.17, 1.00, 1.50), mech=True, new_floor=True, span="2018.9-"),
}
ERA_RANGES = {  # filled per era by era_ranges(); see the spec for the logic
    "wall_asbuilt": (0.77, 1.0),  # as-built / legal maximum
    "wall_field": (1.0, 1.15),  # field degradation of insulation
    "roof_asbuilt": (0.69, 1.0),
    "low_asbuilt": (0.86, 1.0),
    "tb_ua": (0.14, 0.24),  # W/K per m2 floor
    "t_ground": (2.0, 10.0),  # unheated space under a ground-floor unit (parking / storage)
    "indirect": (0.3, 0.7),
    "door_flow": (10.0, 500.0),  # log-uniform: closed-door crack 10-30, open door 300-500 m3/h (calc)
    "party_mult": (0.88, 1.08),  # party wall U 2.3-2.8 around apt_rc.U_PARTY 2.6 (200 mm RC, no insulation)
    "closed_leak": (0.10, 0.20),  # a closed room still gets 10-20% of its coil output from pass-through pipes
    "u_door": (1.5, 2.7),
    "incidence": (0.80, 0.90),
    "frame": (0.66, 0.75),
    "screen": (0.70, 0.93),
    "mech_eff_ach": (0.15, 0.35),  # effective ach while the heat-recovery ventilator runs
}


def era_ranges(year: int) -> dict:
    """Plausible ranges for one approval era."""
    e = ERAS[year]
    w, wi, roof, low, side, win, win_ind = e["legal"]
    r = dict(ERA_RANGES)
    r["legal"] = e["legal"]
    r["mech_installed"] = e["mech"]
    # windows and airtightness by era; docs/model-spec-v1.md §2.1
    if year <= 2003:
        # original metal double sashes (4.0 by the 2018 default table; KIER 2002 assumed 4.65); inner sash of an
        # unextended balcony up to the legal indirect 5.47; PVC 16-22 mm replacements 1.25 (measured) - 2.7
        r["u_win_dir"] = (3.4, 4.7) if year == 1990 else (2.7, 3.84)
        r["u_win_ind"] = (4.0, 5.5) if year == 1990 else (3.0, 5.47)
        r["u_win_replaced"] = (1.3, 2.7)
        r["glass"] = (0.60, 0.80)  # clear double glazing
        # ACH50: pre-2000 mean 13.3 (9-20), 2000-2010 mean 3.5; / N 20-39
        r["infiltration"] = (0.25, 0.65) if year == 1990 else (0.1, 0.4)
    elif year <= 2012:
        # as-built windows ~1.5x better than the legal maximum before the 2013 revision (100 evaluation reports);
        # 2010 Gyeonggi: extended part 2.1, unit window 3.3
        r["u_win_dir"] = (1.6, 2.2) if year == 2009 else (1.4, 2.1)
        r["u_win_ind"] = (2.1, 3.3) if year == 2009 else (1.9, 2.8)
        r["u_win_replaced"] = r["u_win_dir"]
        r["glass"] = (0.35, 0.52)
        r["infiltration"] = (0.1, 0.4)
    else:  # the gap to the legal value narrowed after 2013
        r["u_win_dir"] = (0.8 * win, 1.0 * win)
        r["u_win_ind"] = (0.8 * win_ind, 1.0 * win_ind)
        r["u_win_replaced"] = r["u_win_dir"]
        r["glass"] = (0.35, 0.52)
        r["infiltration"] = (0.1, 0.3)  # ACH50 2.5-3.7 in 2010s certifications
    # heated layer -> slab resistance multiplier: share of floor heat going down 20-30% before 2005 (Lee 2016:
    # 30% without insulation, 27% with 35 mm), 11-21% for the 2005+ resilient-layer floor (calc 10-15%, Lee 27%)
    r["r_hs_mult"] = (0.5, 1.3) if e["new_floor"] else (0.2, 0.55)
    # interior partitions: RC / masonry 2.3-2.8 in older wall-type units; drywall/ALC (0.7-1.2) spreads later
    r["u_part"] = (2.3, 2.8) if year <= 2009 else (0.7, 2.8)
    r["u_low_ground"] = (1.2 * low, 1.5 * low)  # indirect floor over parking: legal indirect value ~1.4x direct
    return r


# Constants with no measurable effect on any output (docs/magok-sens-results.md): fixed at the middle of their
# audited ranges instead of sampled.
CONSTANTS = dict(SOLAR_TO_AIR=0.1, FURNITURE_C=20e3, G_FLOOR_UP=7.75, CEILING_H=2.3)


def apply_constants() -> dict:
    """Set CONSTANTS on apt_rc; returns the previous values for restoring."""
    old = {k: getattr(rc, k) for k in CONSTANTS}
    for k, v in CONSTANTS.items():
        setattr(rc, k, v)
    return old


# ---------------------------------------------------------------- 2. user inputs and their defaults
@dataclass(frozen=True)
class Household:
    """What the user can tell us. None = not answered: draw from the population default."""

    comfort: str | None = None  # "cool" | "normal" | "warm"
    closed_rooms: int | None = None  # bedrooms with the heating valve closed (0-2)
    mode: str | None = None  # "continuous" | "weekday_day_off" | "weekday_day_setback"
    vent_use: float | None = None  # share of the day the heat-recovery ventilator runs (0-1)
    people: int | None = None
    curtain: bool | None = None  # curtains/blinds drawn on south windows by day


COMFORT = {"cool": (20.0, 22.0), "normal": (22.0, 23.5), "warm": (23.5, 25.0)}
MODES = ("continuous", "weekday_day_off", "weekday_day_setback")
DEFAULT = dict(  # population defaults, docs/model-spec-v1.md §3
    t_set_normal=(22.5, 1.8, 18.0, 27.0),  # mean, sd, truncation: measured means 20.0-23.9, self-report 24.95
    closed_rooms_p=(0.7, 0.2, 0.1),  # P(0, 1, 2 closed bedrooms): 2007 survey 1.6% close vs 2011 Likert 3.68/5
    mode_p=(0.6, 0.25, 0.15),  # MODES; Magok: daytime absence did not change afternoon heating
    vent_p=(0.5, 0.3, 0.2),  # never / 1-3 h / 8 h+ a day; 47.5% use the installed unit (2011 survey)
    vent_hours=((0.0, 0.0), (1 / 24, 3 / 24), (8 / 24, 1.0)),
    people_p=(0.22, 0.29, 0.23, 0.20, 0.06),  # 1..5+ persons, apartments (2022 census mean 2.57, 1-person 22.4%)
    appliance_w_m2=(2.5, 4.3),  # rating-program table: 4.27 (60 m2), 3.76 (80 m2), 2.98 (110 m2+)
    person_w=38.0,  # 135-146 W for 3.5-3.8 persons averaged over the day
    curtain=(0.75, 1.0),  # no Korean data on winter use
    neighbour_vacant_p=0.055,  # Seoul vacancy 3.2-3.9% + ~2% occupied but unheated
    vacant_t=(13.0, 17.0),  # Lee 2016 simulated vacant-unit temperature
)


def q_int_for(rng, people: int, area: float) -> float:
    return _u(rng, DEFAULT["appliance_w_m2"]) + people * DEFAULT["person_w"] / area


# ---------------------------------------------------------------- 3. home description (auto-filled)
@dataclass(frozen=True)
class Home:
    area: float  # m2 private area
    year: int  # approval-era key of ERAS
    position: str  # mid | top | low_ground | low_pilotis
    extended: bool = True  # balcony extended (south direct facade)
    end_unit: bool = False
    window_replaced: bool = False
    # --- model spec v1.1 (docs/model-spec-v1.1.md); the defaults are the v1.0 home ---
    front_az: float = 180.0  # front (living-room) facade azimuth, degrees from north (§3)
    bays: int = 4  # rooms on the living-room side + 1 (§2)
    master_m2: float | None = None  # master bedroom area (§2)
    infil: str = "v1"  # "v1" per-era constant in the matrix | "const" the same through AirIn | "v11" stack + wind (§4)
    # windows (§10): "v1" = v1.0 (window_replaced swaps the outer window only) | "original" | "full" | "balcony" |
    # "unknown" | "replaced" (the v1.0 answer "바꿨음": full or balcony-only in the survey's proportion)
    window_state: str = "v1"
    floors: int | None = None  # above-ground floors; None = REF_FLOORS
    floor: int | None = None  # this unit's floor; None = from position
    story_h: float = 2.8  # m
    kind: str = "아파트"  # K-apt 단지분류: "아파트" | "주상복합" (§4.2 phi)
    shape: str = "slab"  # "slab" | "tower" (§4.2 Cp rows)
    end_side_az: float | None = None  # end unit's side facade azimuth; None = front + 90
    ventilator: bool | None = None  # explicit equipment or approval-date estimate, None keeps frozen v1

    @property
    def has_ventilator(self) -> bool:
        return ERAS[self.year]["mech"] if self.ventilator is None else self.ventilator


V11_FIELDS = ("front_az", "bays", "master_m2", "infil", "floors", "floor", "story_h", "kind", "shape", "end_side_az",
              "window_state", "ventilator")
REF_FLOORS = 20  # reference runs without a building: a 20-floor slab (assumption, model spec v1.1 §7.1 runs)


def home_dict(home: Home) -> dict:
    """home.__dict__ without the v1.1 fields left at their defaults, so v1.0 outputs keep their shape."""
    d = dict(home.__dict__)
    for f in fields(Home):
        if f.name in V11_FIELDS and d[f.name] == f.default:
            del d[f.name]
    return d


def envelope(home: Home) -> rc.Envelope:
    return rc.with_layout(rc.envelope_for(home.area), home.bays, home.master_m2)


def unit_floor(home: Home) -> tuple[int, int]:
    """(floors, floor) of the building and unit; reference positions map to floor 1, 2 (pilotis), middle, top."""
    floors = home.floors or REF_FLOORS
    if home.floor is not None:
        return floors, home.floor
    return floors, {"low_ground": 1, "low_pilotis": 2, "mid": max(2, floors // 2), "top": floors}[home.position]


# ---------------------------------------------------------------- weather
def weather(front_az: float = 180.0) -> rc.Weather:
    """Winter weather with facade irradiance for a front facade facing front_az (back = front + 180)."""
    h = json.loads(WEATHER.read_text())["hourly"]
    times = [dt.datetime.fromisoformat(t) for t in h["time"]]
    keep = [i for i, t in enumerate(times) if (t - dt.timedelta(minutes=1)).date() <= SEASON[1] and i > 0]
    arr = {k: np.array([np.nan if v is None else v for v in h[k]], float)[keep] for k in h if k != "time"}
    return hourly_weather([times[i] for i in keep], arr, LAT, LON, front_az)


def hourly_weather(times, arr, lat, lon, front_az=180.0) -> rc.Weather:
    """Open-Meteo arrays aligned to local timestamps at the end of each hour."""
    ghi, dni, dhi = arr["shortwave_radiation"], arr["direct_normal_irradiance"], arr["diffuse_radiation"]
    sun = rc.sub_suns(times, lat, lon)
    back_az = (front_az + 180.0) % 360.0
    front = rc.facade_irradiance(times, ghi, dni, dhi, lat, lon, front_az, sun=sun)
    back = rc.facade_irradiance(times, ghi, dni, dhi, lat, lon, back_az, sun=sun)
    rec = rc.recessed_irradiance(times, ghi, dni, dhi, lat, lon, front_az, sun=sun)
    dts = rc.sky_temperature_drop(arr["temperature_2m"], arr["relative_humidity_2m"], arr["cloud_cover"])
    return rc.Weather(times, arr["temperature_2m"], front, back, rec, dts, wind=arr["wind_speed_10m"] / 3.6,
                      front_az=front_az, wind_dir=arr["wind_direction_10m"])


# ---------------------------------------------------------------- sampling
def _u(rng, r):
    return float(rng.uniform(*r))


def draw_building(rng, home: Home) -> dict:
    r = era_ranges(home.year)
    w, wi, roof, low, side, win, win_ind = r["legal"]
    ab, fld = _u(rng, r["wall_asbuilt"]), _u(rng, r["wall_field"])
    v1_replaced = home.window_replaced and home.window_state == "v1"
    d = dict(u_wall_dir=w * ab * fld, u_wall_ind=wi * ab * fld, u_side=side * ab * fld,
             u_roof=roof * _u(rng, r["roof_asbuilt"]), u_low=low * _u(rng, r["low_asbuilt"]),
             u_win_dir=_u(rng, r["u_win_replaced"] if v1_replaced else r["u_win_dir"]),
             u_win_ind=_u(rng, r["u_win_ind"]), tb_ua=_u(rng, r["tb_ua"]), t_ground=_u(rng, r["t_ground"]),
             infiltration=_u(rng, r["infiltration"]), r_hs_mult=_u(rng, r["r_hs_mult"]),
             u_low_ground=_u(rng, r["u_low_ground"]), indirect=_u(rng, r["indirect"]),
             door_flow=float(np.exp(rng.uniform(*np.log(r["door_flow"])))), u_part=_u(rng, r["u_part"]),
             party_mult=_u(rng, r["party_mult"]), closed_leak=_u(rng, r["closed_leak"]),
             u_door=_u(rng, r["u_door"]), mech_eff=_u(rng, r["mech_eff_ach"]) if home.has_ventilator else 0.0,
             shgc_glass=_u(rng, r["glass"]) * _u(rng, r["incidence"]) * _u(rng, r["frame"]) * _u(rng, r["screen"]))
    if home.window_state != "v1":
        d = _windows_v11(rng, home, r, d)
    return d


# v1.1 §10.2: "모름" for the 1990 key = the KICT 2002 survey (<표 2-2>, 분양 평형대, shares of all households)
# as (original, full, balcony-only); 59 m2 plan <- 21-28평 (49/53/268 of 370), 84 m2 plan <- 29-31평 (30/129/201 of 360)
WINDOW_UNKNOWN = {1990: {59: (49 / 370, 53 / 370, 268 / 370), 84: (30 / 360, 129 / 360, 201 / 360)}}
WINDOW_STATES = ("original", "full", "balcony")


def _windows_v11(rng, home: Home, r: dict, d: dict) -> dict:
    """v1.1 §10.2 window states on top of an original-window draw. Two extra draws always (replacement U and a
    uniform for the "unknown" mix), after every v1.0 draw, so v1.0 values are untouched and states are paired."""
    if home.window_state not in WINDOW_STATES + ("unknown", "replaced"):
        raise ValueError(f"window_state {home.window_state!r}")
    u = _u(rng, r["u_win_replaced"])
    x = float(rng.random())
    state = home.window_state
    if r["u_win_replaced"] == r["u_win_dir"]:
        # §10.2: keep both original U-values and the same random stream, including in summer.
        state = "original"
    if state == "replaced":  # the survey's replaced households: full / (full + balcony-only), by plan, any era key
        _, full, part = WINDOW_UNKNOWN[1990][59 if home.area < 72 else 84]
        state = "full" if x < full / (full + part) else "balcony"
    if state == "unknown":
        p = WINDOW_UNKNOWN.get(home.year)
        state = "original" if p is None else WINDOW_STATES[min(2, int(np.searchsorted(
            np.cumsum(p[59 if home.area < 72 else 84]), x, side="right")))]  # plan as rc.envelope_for
    if state == "balcony" and home.extended:
        state = "full"  # no balcony left: the front window is the outer window
    d = dict(d, u_win_new=u, win_state=state, u_win_dir0=d["u_win_dir"], u_win_ind0=d["u_win_ind"])
    if state in ("full", "balcony") and not home.extended:
        d["u_win_ind"] = min(d["u_win_ind"], u)  # balcony-side unit window (the card's approximation, §10.2)
    if state == "full":
        d["u_win_dir"] = u
    return d


def _setpoint(rng, hh: Household) -> float:
    if hh.comfort:
        return _u(rng, COMFORT[hh.comfort])
    m, sd, lo, hi = DEFAULT["t_set_normal"]
    while True:
        t = rng.normal(m, sd)
        if lo <= t <= hi:
            return float(t)


def draw_household(rng, hh: Household, area: float = 84.0) -> dict:
    t = _setpoint(rng, hh)
    closed = hh.closed_rooms if hh.closed_rooms is not None else int(rng.choice(3, p=DEFAULT["closed_rooms_p"]))
    mode = hh.mode or str(rng.choice(MODES, p=DEFAULT["mode_p"]))
    if hh.vent_use is not None:
        vent = hh.vent_use
    else:
        vent = _u(rng, DEFAULT["vent_hours"][int(rng.choice(3, p=DEFAULT["vent_p"]))])
    people = hh.people or int(rng.choice(5, p=DEFAULT["people_p"])) + 1
    curtain = (0.75, 0.85) if hh.curtain else (0.95, 1.0) if hh.curtain is False else DEFAULT["curtain"]
    return dict(t_set=t, closed=closed, mode=mode, vent=vent, q_int=q_int_for(rng, people, area),
                curtain=_u(rng, curtain), people=people)


ZONE_CLOSE_ORDER = (3, 2)  # smallest bedrooms first


def zone_on(closed: int, leak: float = 0.0) -> np.ndarray:
    on = np.ones(NZ)
    for z in ZONE_CLOSE_ORDER[:closed]:
        on[z] = leak
    return on


def setpoint_series(times, t_set: float, mode: str) -> np.ndarray:
    if mode == "continuous":
        return np.full(len(times), t_set)
    away = np.array([t.weekday() < 5 and 10 <= t.hour <= 18 for t in times])  # hours ending 10-18: 09-18 away
    low = 10.0 if mode == "weekday_day_off" else t_set - 2.5  # off, or the 2-3 K setback of the Seoul guidance
    return np.where(away, low, t_set)


def params_for(home: Home, rows: list[tuple[dict, dict]]) -> rc.Params:
    """One sample per (building, household) row."""
    def col(f):
        return np.array([f(b, h) for b, h in rows], float)

    p = rc.Params(
        u_wall_dir=col(lambda b, h: b["u_wall_dir"]), u_wall_ind=col(lambda b, h: b["u_wall_ind"]),
        u_win_dir=col(lambda b, h: b["u_win_dir"]), u_win_ind=col(lambda b, h: b["u_win_ind"]),
        shgc=col(lambda b, h: b["shgc_glass"] * h["curtain"]), u_roof=col(lambda b, h: b["u_roof"]),
        u_low=col(lambda b, h: b["u_low_ground"] if home.position == "low_ground" else b["u_low"]),
        t_ground=col(lambda b, h: b["t_ground"]),
        ach=col(lambda b, h: b["infiltration"] + b["mech_eff"] * h["vent"]),
        t_set=col(lambda b, h: h["t_set"]), q_int=col(lambda b, h: h["q_int"]),
        r_hs_mult=col(lambda b, h: b["r_hs_mult"]),
        side_frac=col(lambda b, h: 1.0 if home.end_unit else 0.0),
        ext=col(lambda b, h: 1.0 if home.extended else 0.0), sky=col(lambda b, h: 1.0),
        u_door=col(lambda b, h: b["u_door"]), u_side=col(lambda b, h: b["u_side"]),
        tb_ua=col(lambda b, h: b["tb_ua"]), u_part=col(lambda b, h: b["u_part"]),
        party=col(lambda b, h: 0.0 if home.end_unit else b["party_mult"]), indirect=col(lambda b, h: b["indirect"]),
        door_flow=col(lambda b, h: b["door_flow"]))
    p.zone_on = np.array([zone_on(h["closed"], b["closed_leak"]) for b, h in rows])
    return p


# ---------------------------------------------------------------- scenarios (what-if levers)
LEVERS = {
    "setpoint_minus1": lambda h: {**h, "t_set": h["t_set"] - 1.0},
    "close_one_more_room": lambda h: {**h, "closed": min(h["closed"] + 1, 2)},
    "weekday_day_off": lambda h: {**h, "mode": "weekday_day_off"},
    "vent_off": lambda h: {**h, "vent": 0.0},
}


def season_kwh_m2(res: rc.Result) -> np.ndarray:
    a0, a1 = res.days.index(SEASON[0]), res.days.index(SEASON[1])
    return res.heat_kwh_m2[:, a0:a1 + 1].sum(1)


def run_home(home: Home, n: int, hh: Household = Household(), seed: int = SEED, w: rc.Weather | None = None) -> dict:
    """Monte Carlo over building ranges and (unanswered) household inputs; neighbours held at the population
    default household of the same building."""
    old = apply_constants()
    try:
        return _run_home(home, n, hh, seed, w)
    finally:
        for k, v in old.items():
            setattr(rc, k, v)


def _run_home(home: Home, n: int, hh: Household, seed: int, w: rc.Weather | None) -> dict:
    w = w or weather(home.front_az)
    if w.front_az != home.front_az:
        raise ValueError(f"weather built for front_az {w.front_az}, home faces {home.front_az}")
    rng = np.random.default_rng(seed)
    env = envelope(home)
    bld = [draw_building(rng, home) for _ in range(n)]
    user = [draw_household(rng, hh, home.area) for _ in range(n)]
    nbh = [draw_household(rng, Household(), home.area) for _ in range(n)]
    vacant = rng.random(n) < DEFAULT["neighbour_vacant_p"]
    vacant_t = rng.uniform(*DEFAULT["vacant_t"], n)
    # neighbours: a mid-floor unit of the same building with a default household (v1 constant infiltration)
    mid = replace(home, position="mid", end_unit=False)
    pn = params_for(mid, list(zip(bld, nbh)))
    tset_n = np.array([setpoint_series(w.time, h["t_set"], h["mode"]) for h in nbh])
    nb_air, nb_heat = rc.neighbour_series(env, pn, w, t_set_h=tset_n)
    nb_air[vacant], nb_heat[vacant] = vacant_t[vacant, None, None], vacant_t[vacant, None, None]
    air_in, diag = air_in_for(home, env, bld, nb_air, w, seed)
    own = bld if air_in is None else [{**b, "infiltration": 0.0} for b in bld]  # p.ach: ventilator only
    # user base + levers stacked as samples
    names = ["base"] + list(LEVERS)
    rows, tsets = [], []
    for name in names:
        for b, h in zip(own, user):
            h2 = h if name == "base" else LEVERS[name](h)
            rows.append((b, h2))
            tsets.append(setpoint_series(w.time, h2["t_set"], h2["mode"]))
    p = params_for(home, rows)
    k = len(names)
    ai = tile_air_in(air_in, k)
    res = rc.simulate(env, home.position, p, w, t_set_h=np.array(tsets),
                      nb_air=np.tile(nb_air, (k, 1, 1)), nb_heated=np.tile(nb_heat, (k, 1, 1)), air_in=ai)
    tot = season_kwh_m2(res).reshape(k, n)
    # the same change made by every household in the building (neighbours mirror this unit)
    every = season_kwh_m2(rc.simulate(env, home.position, p, w, t_set_h=np.array(tsets), air_in=ai)).reshape(k, n)
    out = {"home": home_dict(home), "household": hh.__dict__, "n": n,
           "base_kwh_m2": tot[0].tolist(), "base_mirror_kwh_m2": every[0].tolist(),
           "neighbour_mean_air": float(nb_air.mean()), **diag}
    for i, name in enumerate(names[1:], 1):
        out[name] = (tot[i] / tot[0] - 1).tolist()  # this unit alone; neighbours unchanged
        out["all_" + name] = (every[i] / every[0] - 1).tolist()  # whole building does it
    return out


def season_hours(w: rc.Weather) -> np.ndarray:
    return np.array([SEASON[0] <= (t - dt.timedelta(minutes=1)).date() <= SEASON[1] for t in w.time])


def air_in_for(home: Home, env: rc.Envelope, bld: list[dict], nb_air: np.ndarray, w: rc.Weather, seed: int,
               hours: np.ndarray | None = None):
    """(AirIn or None, diagnostics) for home.infil. "v1": None (v1.0 path). "const": the v1 per-era constants
    through AirIn (§4.3 check). "v11": stack + wind leakage (model spec v1.1 §4) with the building air temperature
    taken from the fixed neighbours; its draws use their own random stream so the v1 draws stay paired."""
    if home.infil == "v1":
        return None, {}
    if home.infil == "const":
        return infil.constant(env, np.array([b["infiltration"] for b in bld]), len(w.time)), {}
    if home.infil != "v11":
        raise ValueError(home.infil)
    floors, floor = unit_floor(home)
    rng = np.random.default_rng([seed, 11])
    prm = infil.stack([infil.draw(rng, home.year, floors, home.kind) for _ in bld])
    faces = infil.faces_for(env, home.front_az, home.shape, home.end_unit, home.end_side_az)
    fl = infil.leakage(env, faces, prm, (floor - 1) * home.story_h + 1.5, floors * home.story_h, home.front_az,
                       home.shape, w.t_out, nb_air @ env.zone_frac, w.wind, w.wind_dir)
    hrs = season_hours(w) if hours is None else hours
    vol = env.area * rc.CEILING_H
    diag = {"infil": {k: v.tolist() for k, v in prm.items()}, "floors": floors, "floor": floor,
            "ach_outdoor": (fl.outdoor_in()[:, hrs].mean(1) / vol).tolist(),
            "ach_core": (fl.core_in()[:, hrs].mean(1) / vol).tolist(),
            "max_residual_m3h": float(np.abs(fl.residual).max())}
    return infil.air_in(env, fl), diag


def tile_air_in(a: rc.AirIn | None, k: int) -> rc.AirIn | None:
    """The same inflows for k stacked copies of the samples (levers do not change the building's leakage)."""
    if a is None:
        return None
    return rc.AirIn(q_out=np.tile(a.q_out, (k, 1, 1)),
                    q_core=None if a.q_core is None else np.tile(a.q_core, (k, 1, 1)),
                    t_core=None if a.t_core is None else np.tile(a.t_core, (k, 1)))


def summary(vals) -> dict:
    p5, p50, p95 = np.percentile(vals, [5, 50, 95])
    return dict(p5=float(p5), median=float(p50), p95=float(p95))


REF_HOMES = [Home(a, y, pos, extended=y >= 2009) for a in (59.0, 84.0) for y in ERAS
             for pos in ("mid", "top", "low_ground")]  # balconies unextended before the 2005.12 legalisation
FULL = Household(comfort="normal", closed_rooms=0, mode="continuous")  # "heats everything" reference household

_W: dict = {}


def _init():
    _W["w"] = weather()


def _job(args):
    home, n, hh = args
    return run_home(home, n, hh, w=_W["w"])


def main(n: int = N_DRAWS, workers: int = 5, write: bool = True) -> None:
    homes = REF_HOMES if write else REF_HOMES[:2]
    jobs = [(h, n, hh) for h in homes for hh in (Household(), FULL)]
    with ProcessPoolExecutor(workers, initializer=_init) as ex:
        runs = list(ex.map(_job, jobs))
    for r in runs:
        h = r["home"]
        tag = "default" if r["household"]["comfort"] is None else "full"
        s = summary(r["base_kwh_m2"])
        lv = {k: round(summary(r[k])["median"] * 100, 1) for k in LEVERS}
        print(f"{h['area']:.0f} {h['year']} {h['position']:10s} {tag:7s} base {s['p5']:.1f}-{s['median']:.1f}-"
              f"{s['p95']:.1f}  levers% {lv}", flush=True)
    if not write:
        return
    out = {"spec": "docs/model-spec-v1.md", "season": [str(d) for d in SEASON], "n_draws": n,
           "eras": {str(k): v for k, v in ERAS.items()}, "ranges": {str(y): era_ranges(y) for y in ERAS},
           "default_household": DEFAULT, "runs": runs}
    ART.mkdir(exist_ok=True)
    (ART / "spec-v1.json").write_text(json.dumps(out, indent=1, ensure_ascii=False, default=float))
    (ART / "spec-v1-table.md").write_text(markdown(runs) + "\n")
    plot(runs)


MIN_BASE = 2.0  # kWh/m2 per season: below this a unit is heated by its neighbours and a % change is meaningless


def markdown(runs, area: float | None = None, household: str | None = None) -> str:
    """Reference-home tables for docs/model-spec-v1.md §4. % changes use draws with base >= MIN_BASE."""
    def pct(v):
        v = np.asarray(v)[keep]
        x = summary(v)
        return f"{x['median'] * 100:+.0f}% ({x['p5'] * 100:+.0f} – {x['p95'] * 100:+.0f})"

    lines = ["| 면적 | 승인 연식 | 위치 | 가구 | 계절 kWh/㎡ 중앙 (5–95%) | 설정 −1K 나만 / 건물 전체 | 방 하나 더 닫기 | "
             "평일 낮 끄기 | 환기 끄기 |", "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for r in runs:
        h = r["home"]
        tag = "기본 분포" if r["household"]["comfort"] is None else "전부 난방"
        if (area and h["area"] != area) or (household and tag != household):
            continue
        keep = np.asarray(r["base_kwh_m2"]) >= MIN_BASE
        b = summary(r["base_kwh_m2"])
        low = "" if keep.all() else f" [{(~keep).sum()}/{len(keep)} 표본 {MIN_BASE:.0f} 미만]"
        lines.append(f"| {h['area']:.0f} | {h['year']} | {h['position']} | {tag} | {b['median']:.0f} ({b['p5']:.0f} – "
                     f"{b['p95']:.0f}){low} | {pct(r['setpoint_minus1'])} / {pct(r['all_setpoint_minus1'])} | "
                     f"{pct(r['close_one_more_room'])} | {pct(r['weekday_day_off'])} | {pct(r['vent_off'])} |")
    return "\n".join(lines)


def plot(runs) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(1, 2, figsize=(15, 5))
    for ax, area in zip(axes, (59.0, 84.0)):
        xs = []
        for i, r in enumerate([r for r in runs if r["home"]["area"] == area]):
            tag = "default" if r["household"]["comfort"] is None else "full"
            s = summary(r["base_kwh_m2"])
            x = len(xs)
            xs.append(f"{r['home']['year']} {r['home']['position']} {tag}")
            ax.errorbar(x, s["median"], yerr=[[s["median"] - s["p5"]], [s["p95"] - s["median"]]], fmt="o",
                        color="C0" if tag == "default" else "C3")
        ax.set_xticks(range(len(xs)), xs, rotation=90, fontsize=7)
        ax.set_ylabel("Dec 8 - Feb 28 heat, kWh/m2")
        ax.set_title(f"{area:.0f} m2, Seoul 2024-25 winter (5-95%)")
    fig.tight_layout()
    fig.savefig(ART / "spec-v1.png", dpi=110)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--draws", type=int, default=N_DRAWS)
    a = ap.parse_args()
    main(a.draws, write=a.draws == N_DRAWS)
