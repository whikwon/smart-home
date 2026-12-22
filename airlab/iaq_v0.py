"""IAQ v0: five-zone well-mixed CO2, water vapour and PM2.5 balance for a Seoul apartment in winter.

No fitting to any measurement. Ranges, sources and evidence grades: docs/iaq-spec-v0.md. Zones, floor areas, the
building/household draw and the zone air temperatures come from the frozen heating model (airlab.apt_rc,
airlab.spec_v1); airing heat cost is computed by that model with the airing loss fed in as a negative gain.

    uv run python -m airlab.iaq_v0            # reference homes -> artifacts/iaq-v0.json, artifacts/iaq-v0.md
    uv run python -m airlab.iaq_v0 --draws 4  # quick smoke run, writes nothing

Zone 0 (living + kitchen) is the hub: every other zone exchanges air only with it (doors) and with outdoors, so
the implicit step is solved in closed form (star elimination) instead of a 5x5 solve.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np

from airlab import apt_rc as rc
from airlab import spec_v1 as s

ROOT = Path(__file__).resolve().parents[1]
ART = ROOT / "artifacts"
AQ = ROOT / "data" / "korea_apt" / "raw" / "openmeteo_magok_2024_25_aq.json"  # scripts/fetch_magok_aq.py
ZONES = ("living", "master", "bed2", "bed3", "bath_hall")
NZ = len(ZONES)
LIVING, MASTER, BATH = 0, 1, 4
SPECIES = ("co2", "h2o", "pm25")  # ppm, g/m3, ug/m3
DT_MIN = 1.0
START = dt.datetime(2024, 12, 7)  # one warm-up day before the heating season (spec_v1.SEASON)
RHO_CP = 1.2 * 1005.0

# ---------------------------------------------------------------- ranges (docs/iaq-spec-v0.md §2)
R = dict(
    co2_out=(430.0, 470.0),  # ppm, Seoul winter daytime 454-467 (2021), global 425.6 (2025)
    mech_supply_ach=(0.35, 0.7),  # ventilator at the rated step: 0.42 pre-filter, 0.35 HEPA (84 m2 test)
    mech_room_mult=(0.65, 1.6),  # per-room supply / design, conventional duct mock-up
    moist_recovery=(0.55, 0.66),  # enthalpy core, winter field bins
    co2_leak=(0.0, 0.1),  # D: exhaust carried back into supply (rotary 10-27%; plate unknown)
    door_open=(175.0, 550.0),  # m3/h each way, doorway buoyancy at 0.2-2 K
    door_closed=(0.0, 30.0),  # D
    window_area=(0.4, 0.9),  # m2 open area of one sliding sash
    window_mult=(0.5, 1.0),  # de Gids & Phaff overestimates in half the cases
    back_window_area=(0.4, 0.9),  # D: north (kitchen) sash opened together with the living-room window
    cross_dcp=(0.1, 0.9),  # windward-leeward Cp difference: sheltered 0.1 (BRE 210) to tall-building mid-height,
    #                        wind normal to the facade 0.6-0.9 (AIVC TN44); direction varies, so the whole span
    wind_height=(0.64, 0.93),  # wind at 30-50 m / 10 m met wind: ASHRAE city terrain 0.64-0.76, BS 5925 urban 0.82-0.93
    hood_flow=(120.0, 170.0),  # m3/h measured (rated 300-530)
    hood_capture=(0.3, 0.9),  # PM2.5; used for combustion products too (D)
    burner_kw=(2.9, 4.65),  # per burner, HHV input
    burners_dinner=(1, 2),  # D
    penetration=(0.8, 1.0),
    deposition=(0.1, 0.4),  # 1/h
    filter_eff=(0.6, 0.9),
    pm_boil=(0.1, 0.5),  # mg/min, D (Korean fried-rice peak was <1/10 of grilling)
    pm_fry=(0.5, 3.7),
    pm_grill=(3.7, 20.0),
    shower_g=(200.0, 800.0),  # per shower
    laundry_g_day=(1500.0, 2950.0),
    humidifier_gh=(182.0, 606.0),  # rated maximum; runs only below the target RH
    child_sleep_co2=(0.0017, 0.0034),  # L/s at 273 K, ages 3-16, D on the age mix
    day_home_frac=(0.2, 0.6),  # D: share of the household at home on weekday daytime
    tdr_ok=(0.25, 0.26),  # wall junction, 2014.5+ (0.25) / 2016.12+ (0.26) applications, >= 500 units
    tdr_old=(0.26, 0.40),  # D
)
CONDENSATION_DAY_G = 10.0  # D: a day with at least this much water condensed on cold spots counts as a wet day
MEAL_VAPOUR_G = 240.0  # food only, per meal (TenWolde & Pilon)
GAS_CO2_M3H_KW = 0.100  # Korean city gas, stoichiometric, m3/h per kW at 20 C
GAS_H2O_GH_KW = 141.0
T_FACTOR = 295.0 / 273.0  # Persily & de Jonge table at 273 K, 101 kPa
ADULT_SLEEP = {"m": 0.0037, "f": 0.0029}  # L/s, 1.0 MET (FAO), 30-50 y
AWAKE_FACTOR = 0.0046 / 0.0037  # 1.2 MET seated / 1.0 MET
H2O_SLEEP, H2O_AWAKE = 40.0, 70.0  # g/h adult (BS 5250)

DEFAULT = dict(  # docs/iaq-spec-v0.md §3
    airing_times_p=(0.497, 0.307, 0.098, 0.098),  # 1, 2, 3, 4+ a day (spring survey)
    airing_minutes=((10, 0.43), (30, 0.396), (50, 0.141)),
    gas_p=0.636,  # 2016 households cooking with city gas
    hood_p=(0.67, 0.29, 0.04),  # always / sometimes / never
    grill_week=(0, 3), fry_week=(1, 3),  # D
    laundry_indoor_p=1 - (0.35 + 0.489) / 2,  # households without a dryer
    humidifier_p=0.33,
    humidifier_target=50.0,  # D: room RH at which the unit stops (hygrostat)
)
# minute of day
SLEEP, WAKE = 23 * 60 + 30, 7 * 60  # 2024 time-use survey 23:28 / 06:59
BREAKFAST, BREAKFAST_LEN = 7 * 60 + 10, 10
DINNER, DINNER_LEN = 18 * 60 + 30, 20  # D: only the 17-20 h rank is known
SHOWER = (7 * 60, 7 * 60 + 40)
AWAY = (9 * 60, 18 * 60)
AIRING_AT = {1: (9 * 60,), 2: (9 * 60, 19 * 60 + 30), 3: (9 * 60, 13 * 60, 19 * 60 + 30),
             4: (9 * 60, 13 * 60, 16 * 60, 19 * 60 + 30)}  # morning 9-11 h, afternoon 17-19 h peaks
AIRING_ZONES = (LIVING, MASTER)


@dataclass(frozen=True)
class Habits:
    """IAQ questions (docs/iaq-spec-v0.md §3). None = not answered."""

    master_sleepers: int | None = None
    door: str | None = None  # bedroom doors while asleep: "closed" | "open"; None -> base closed, card shows both
    airing: tuple[int, int] | None = None  # (times a day, minutes); (0, 0) = never
    airing_cross: bool | None = None  # front and back windows opened together; None -> base single, card shows both
    stove: str | None = None  # "gas" | "induction"
    hood: str | None = None  # "always" | "sometimes" | "never"
    grill_per_week: int | None = None
    fry_per_week: int | None = None
    laundry_indoor: bool | None = None
    humidifier: bool | None = None


# ---------------------------------------------------------------- physics helpers
def p_sat(t):
    """Saturation vapour pressure, Pa (Magnus, as in airlab.iaq_v0_hand)."""
    return 610.94 * np.exp(17.625 * t / (t + 243.04))


def vapour_density(t, rh):
    """g/m3 of water vapour at temperature t (C) and relative humidity rh (%)."""
    return rh / 100 * p_sat(t) * 2.1674 / (t + 273.15)


def rel_humidity(t, v):
    return 100 * v * (t + 273.15) / 2.1674 / p_sat(t)


CROSS_CD = 0.61  # sharp-edged opening at high Reynolds number (BRE Digest 210)


def cross_flow(a_front, a_back, u10, wind_height, dcp, cd: float = CROSS_CD):
    """Wind-driven flow through two openings on opposite facades in series, m3/h (BS 5925 form)."""
    a_eff = a_front * a_back / np.sqrt(a_front ** 2 + a_back ** 2)
    return cd * a_eff * u10 * wind_height * np.sqrt(dcp) * 3600


def window_flow(area, u10, d_t, height: float = 1.5):
    """Single-sided opening, m3/h (de Gids & Phaff in the EN 15242 form)."""
    return 0.5 * area * np.sqrt(0.001 * u10 ** 2 + 0.0035 * height * np.abs(d_t) + 0.01) * 3600


def surface_rh(t_in, t_out, v_in, tdr):
    """Relative humidity at a cold spot whose temperature follows the TDR definition. The vapour pressure, not the
    vapour density, is the same at the spot as in the room."""
    ts = t_in - tdr * (t_in - t_out)
    e = v_in * (t_in + 273.15) / 2.1674  # Pa
    return 100 * e / p_sat(ts)


# ---------------------------------------------------------------- outdoor boundary
@dataclass
class Outdoor:
    hours: list[dt.datetime]  # hour stamps; a stamp covers the preceding hour
    t: np.ndarray
    rh: np.ndarray
    wind: np.ndarray  # m/s
    pm: np.ndarray


def outdoor() -> Outdoor:
    h = json.loads(s.WEATHER.read_text())["hourly"]
    wt = [dt.datetime.fromisoformat(t) for t in h["time"]]
    end = dt.datetime.combine(s.SEASON[1] + dt.timedelta(days=1), dt.time())
    hours = [START + dt.timedelta(hours=k + 1) for k in range(int((end - START).total_seconds() // 3600))]
    idx = {t: i for i, t in enumerate(wt)}
    pick = np.array([idx[t] for t in hours])
    f = lambda k: np.array([np.nan if v is None else v for v in h[k]], float)[pick]  # noqa: E731
    aq = json.loads(AQ.read_text())["hourly"]
    pm_by = {dt.datetime.fromisoformat(t): v for t, v in zip(aq["time"], aq["pm2_5"]) if v is not None}
    last = list(pm_by.values())[-1]
    pm = np.array([pm_by.get(t, pm_by.get(t - dt.timedelta(hours=1), last)) for t in hours], float)
    return Outdoor(hours, f("temperature_2m"), f("relative_humidity_2m"), f("wind_speed_10m") / 3.6, pm)


# ---------------------------------------------------------------- sampled inputs
@dataclass
class Sample:
    """Per-sample values, each an array over samples; daily templates are (sample, 1440[, zone])."""

    vol: np.ndarray  # (S, NZ) m3
    q_inf: np.ndarray  # (S, NZ) m3/h
    q_mech: np.ndarray  # (S, NZ) m3/h while the ventilator runs
    mech_on: np.ndarray  # (S, 1440) bool
    q_door: np.ndarray  # (S, 1440, NZ) m3/h exchange with zone 0 (index 0 unused)
    win_area: np.ndarray  # (S, NZ) m2 (0 where no airing window)
    back_area: np.ndarray  # (S,) north sash opened with the living-room window; 0 = single-sided airing
    cross_k: np.ndarray  # (S,) wind_height * sqrt(dcp)
    win_mult: np.ndarray  # (S,)
    win_open: np.ndarray  # (S, 1440, NZ) bool
    gen_co2: np.ndarray  # (S, 1440, NZ) m3/h, people
    gen_h2o: np.ndarray  # (S, 1440, NZ) g/h, people + showers + laundry
    humid_gh: np.ndarray  # (S,) humidifier output in the master bedroom while asleep, 0 = none
    humid_target: np.ndarray  # (S,) RH (%) at which it stops
    cook_class: np.ndarray  # (S, ndays) 0 boil / 1 fry / 2 grill for dinner
    hood_dinner: np.ndarray  # (S, ndays) bool
    hood_breakfast: np.ndarray  # (S, ndays) bool
    pm_rate: np.ndarray  # (S, 3) mg/min by class
    gas_kw_dinner: np.ndarray  # (S,) 0 for induction
    gas_kw_breakfast: np.ndarray  # (S,)
    hood_flow: np.ndarray  # (S,)
    hood_capture: np.ndarray  # (S,)
    after_cook_window: np.ndarray  # (S,) bool: 10 min living-room window right after dinner
    co2_out: np.ndarray  # (S,)
    co2_leak: np.ndarray  # (S,)
    moist_recovery: np.ndarray
    penetration: np.ndarray
    deposition: np.ndarray  # 1/h
    filter_eff: np.ndarray
    tdr: np.ndarray  # (S,) wall-junction TDR
    t_set: np.ndarray  # (S,) fallback zone temperature
    meta: list[dict] = field(default_factory=list)


def _u(rng, r):
    return float(rng.uniform(*r))


def _pick(rng, options, p):
    p = np.asarray(p, float)
    return options[int(rng.choice(len(options), p=p / p.sum()))]


def tdr_range(year: int) -> tuple[float, float]:
    if year >= 2017:
        return R["tdr_ok"]
    if year == 2015:  # 2013.9-2016.6: only applications from 2014.5.7 had to comply
        return (R["tdr_ok"][0], R["tdr_old"][1])
    return R["tdr_old"]


def _answered(answer, drawn):
    """The household's answer, or the default already drawn for it. Drawing first, answered or not, keeps every later
    draw in place: an answer changes only what it is about, not the rest of the random sample."""
    return drawn if answer is None else answer


# spec_v1.Household field -> its key in the drawn household
HOUSEHOLD_KEY = dict(comfort="t_set", closed_rooms="closed", mode="mode", vent_use="vent", people="people",
                     curtain="curtain")


def draw_home_household(rng, own_seed, hh: s.Household, habits: Habits, area: float) -> dict:
    """spec_v1's household draw with the answers laid over an unanswered draw. spec_v1.draw_household (frozen) skips the
    draws of answered items, which would shift everything after them; here an answer comes from own_seed instead.
    Someone who only says how many sleep in the master bedroom lives in a household of at least that many."""
    d = s.draw_household(rng, s.Household(), area)
    out = dict(d, people_drawn=d["people"])
    for name, key in HOUSEHOLD_KEY.items():
        answer = getattr(hh, name)
        if answer is not None:
            out[key] = s.draw_household(np.random.default_rng(own_seed), s.Household(**{name: answer}), area)[key]
    if hh.people is None:
        out["people"] = max(d["people"], habits.master_sleepers or 1)
    out["q_int"] = d["q_int"] + (out["people"] - d["people"]) * s.DEFAULT["person_w"] / area
    return out


def draw_iaq(rng, home: s.Home, bld: dict, hh: dict, habits: Habits) -> dict:
    """IAQ-only draws for one (building, household) row from spec_v1."""
    people = int(hh["people"])
    drawn = int(hh.get("people_drawn", people))  # the shared stream always gives the people of the unanswered draw
    sex = None if drawn >= 2 else str(rng.choice(["m", "f"]))
    kids = [_u(rng, R["child_sleep_co2"]) for _ in range(max(drawn - 2, 0))]
    airing = _answered(habits.airing, (
        _pick(rng, (1, 2, 3, 4), DEFAULT["airing_times_p"]),
        _pick(rng, [m for m, _ in DEFAULT["airing_minutes"]], [p for _, p in DEFAULT["airing_minutes"]])))
    stove = _answered(habits.stove, "gas" if rng.random() < DEFAULT["gas_p"] else "induction")
    hood = _answered(habits.hood, _pick(rng, ("always", "sometimes", "never"), DEFAULT["hood_p"]))
    grill = _answered(habits.grill_per_week, int(rng.integers(*DEFAULT["grill_week"], endpoint=True)))
    fry = _answered(habits.fry_per_week, int(rng.integers(*DEFAULT["fry_week"], endpoint=True)))
    laundry = _answered(habits.laundry_indoor, rng.random() < DEFAULT["laundry_indoor_p"])
    humid = _answered(habits.humidifier, rng.random() < DEFAULT["humidifier_p"])
    mech = home.has_ventilator
    d = dict(
        sleepers=min(habits.master_sleepers or 2, people), door=habits.door or "closed",
        airing=airing, gas=stove == "gas", hood=hood, grill=min(grill, 7), fry=min(fry, 7 - min(grill, 7)),
        laundry=bool(laundry), humid=bool(humid), humid_target=DEFAULT["humidifier_target"], mech=bool(mech),
        vent=float(hh["vent"]), t_set=float(hh["t_set"]), infiltration=float(bld["infiltration"]),
        **{k: _u(rng, R[k]) for k in (
            "co2_out", "mech_supply_ach", "moist_recovery", "co2_leak", "door_open", "door_closed", "window_mult",
            "hood_flow", "hood_capture", "burner_kw", "penetration", "deposition", "filter_eff", "pm_boil",
            "pm_fry", "pm_grill", "shower_g", "laundry_g_day", "humidifier_gh", "day_home_frac")},
        room_mult=[_u(rng, R["mech_room_mult"]) for _ in range(NZ)],
        win_area=[_u(rng, R["window_area"]) for _ in AIRING_ZONES],
        burners=int(rng.integers(R["burners_dinner"][0], R["burners_dinner"][1], endpoint=True)),
        hood_coin=rng.random(400) < 0.5,  # "sometimes": per-event coin, fixed per sample
        week_seed=int(rng.integers(1 << 30)), tdr=_u(rng, tdr_range(home.year)),
    )
    # cross-ventilation values come from their own stream so the v0.2 draws above stay unchanged
    xr = np.random.default_rng(d["week_seed"] + 1)
    d.update(cross=bool(habits.airing_cross), back_window_area=_u(xr, R["back_window_area"]),
             cross_dcp=_u(xr, R["cross_dcp"]), wind_height=_u(xr, R["wind_height"]))
    # so do people an answer adds to the unanswered draw
    if sex is None:
        sex = str(xr.choice(["m", "f"]))
    kids += [_u(xr, R["child_sleep_co2"]) for _ in range(people - 2 - len(kids))]
    d.update(sexes=["m", "f"] if people >= 2 else [sex], kids=kids[:max(people - 2, 0)])
    return d


def _in(m, a, b):
    """Minute-of-day mask for [a, b) with wrap-around."""
    return (m >= a) & (m < b) if a <= b else (m >= a) | (m < b)


def build_sample(home: s.Home, rows: list[dict], ndays: int) -> Sample:
    """rows: draw_iaq() dicts, possibly modified by a variant."""
    S = len(rows)
    m = np.arange(1440)
    vol = np.tile(home.area * rc.ZONE_FRAC * rc.CEILING_H, (S, 1))
    asleep = _in(m, SLEEP, WAKE)
    q_inf = np.array([r["infiltration"] for r in rows])[:, None] * vol
    q_mech = np.array([[r["mech_supply_ach"] * r["room_mult"][z] if r["mech"] else 0.0 for z in range(NZ)]
                       for r in rows]) * vol
    mech_on = np.zeros((S, 1440), bool)
    q_door = np.zeros((S, 1440, NZ))
    win_open = np.zeros((S, 1440, NZ), bool)
    win_area = np.zeros((S, NZ))
    gen_co2 = np.zeros((S, 1440, NZ))
    gen_h2o = np.zeros((S, 1440, NZ))
    cook_class = np.zeros((S, ndays), int)
    hood_d = np.zeros((S, ndays), bool)
    hood_b = np.zeros((S, ndays), bool)
    for i, r in enumerate(rows):
        # ventilator: hours a day from the heating draw, run from 23:00 onward (D)
        on_min = int(round(r.get("vent_override", r["vent"]) * 1440))
        mech_on[i] = _in(m, 23 * 60, (23 * 60 + on_min) % 1440) if 0 < on_min < 1440 else on_min >= 1440
        # doors: open by day, per habit while asleep; bath/hall always open to the hub
        night = r["door_closed"] if r["door"] == "closed" else r["door_open"]
        for z in (1, 2, 3):
            q_door[i, :, z] = np.where(asleep, night, r["door_open"])
        q_door[i, :, BATH] = r["door_open"]
        # airing
        times, minutes = r["airing"]
        for start in AIRING_AT.get(min(times, 4), ()):
            for z in AIRING_ZONES:
                win_open[i, _in(m, start, start + minutes), z] = True
        if r.get("after_cook_window"):
            end = DINNER + DINNER_LEN
            for z in r.get("after_cook_zones", (LIVING,)):
                win_open[i, _in(m, end, end + r.get("after_cook_minutes", 10)), z] = True
        for k, z in enumerate(AIRING_ZONES):
            win_area[i, z] = r["win_area"][k]
        # people: sleepers by room, awake in the hub; weekday daytime partly away (applied per day in simulate)
        rates = [ADULT_SLEEP[x] for x in r["sexes"]] + list(r["kids"])  # L/s asleep, 273 K
        co2_sleep = np.array(rates) * T_FACTOR * 3.6  # m3/h
        h2o_sleep = np.array([H2O_SLEEP * x / 0.0033 for x in rates])  # adult mean 0.0033 L/s -> 40 g/h
        rooms = [MASTER] * r["sleepers"]
        rest = len(rates) - r["sleepers"]
        rooms += [2, 3][:rest] + [2] * max(0, rest - 2)
        order = np.argsort(rates)[::-1]  # adults (largest) take the master bedroom first
        for p_i, room in zip(order, rooms):
            gen_co2[i, asleep, room] += co2_sleep[p_i]
            gen_h2o[i, asleep, room] += h2o_sleep[p_i]
        gen_co2[i, ~asleep, LIVING] += co2_sleep.sum() * AWAKE_FACTOR
        gen_h2o[i, ~asleep, LIVING] += h2o_sleep.sum() * H2O_AWAKE / H2O_SLEEP
        shower = _in(m, *SHOWER)
        gen_h2o[i, shower, BATH] += len(rates) * r["shower_g"] / ((SHOWER[1] - SHOWER[0]) / 60)
        if r["laundry"]:
            gen_h2o[i, :, LIVING] += r["laundry_g_day"] / 24
        # cooking calendar: grill / fry days spread over each week, the rest boil
        rr = np.random.default_rng(r["week_seed"])
        week = np.array([2] * r["grill"] + [1] * r["fry"] + [0] * (7 - r["grill"] - r["fry"]))
        cal = np.concatenate([rr.permutation(week) for _ in range(ndays // 7 + 1)])[:ndays]
        cook_class[i] = cal
        hood = r.get("hood_override", r["hood"])
        if hood == "always":
            hood_d[i], hood_b[i] = True, True
        elif hood == "sometimes":
            hood_d[i], hood_b[i] = r["hood_coin"][:ndays], r["hood_coin"][200:200 + ndays]
    a = lambda k: np.array([r[k] for r in rows], float)  # noqa: E731
    gas = np.array([r["gas"] for r in rows])
    return Sample(
        vol=vol, q_inf=q_inf, q_mech=q_mech, mech_on=mech_on, q_door=q_door, win_area=win_area,
        back_area=np.array([r["back_window_area"] if r.get("cross") else 0.0 for r in rows]),
        cross_k=np.array([r["wind_height"] * np.sqrt(r["cross_dcp"]) for r in rows]),
        win_mult=a("window_mult"), win_open=win_open, gen_co2=gen_co2, gen_h2o=gen_h2o, cook_class=cook_class,
        hood_dinner=hood_d, hood_breakfast=hood_b,
        humid_gh=np.array([r["humidifier_gh"] if r["humid"] else 0.0 for r in rows]), humid_target=a("humid_target"),
        pm_rate=np.stack([a("pm_boil"), a("pm_fry"), a("pm_grill")], 1),
        gas_kw_dinner=np.where(gas, a("burner_kw") * a("burners"), 0.0), gas_kw_breakfast=np.where(gas, a("burner_kw"), 0.0),
        hood_flow=a("hood_flow"), hood_capture=a("hood_capture"),
        after_cook_window=np.array([bool(r.get("after_cook_window")) for r in rows]),
        co2_out=a("co2_out"), co2_leak=a("co2_leak"), moist_recovery=a("moist_recovery"),
        penetration=a("penetration"), deposition=a("deposition"), filter_eff=a("filter_eff"), tdr=a("tdr"),
        t_set=a("t_set"), meta=[dict(day_home=r["day_home_frac"]) for r in rows],
    )


# ---------------------------------------------------------------- simulation
@dataclass
class IAQResult:
    hours: list[dt.datetime]
    mean: np.ndarray  # (S, H, NZ, 3) hourly mean concentrations, float32
    peak: np.ndarray  # (S, H, NZ, 3) hourly maxima
    wake_co2: np.ndarray  # (S, ndays) master bedroom CO2 at WAKE
    over: dict  # name -> (S, ndays) minutes above a threshold
    days: list[dt.date]
    zone_t: np.ndarray  # (S, H, NZ) temperatures used for RH
    condensed: np.ndarray  # (S, ndays) g of water condensed on cold spots
    trace: np.ndarray | None = None  # (minute, 3, S, NZ) every step, only with simulate(trace=True)


def star_solve(diag, door, rhs):
    """Solve (diag_z) C_z - door_z C_0 = rhs_z for z>0 and diag_0 C_0 - sum door_z C_z = rhs_0.

    diag already includes the door terms. Arrays (..., NZ); door[..., 0] is unused."""
    d = door[..., 1:]
    a = diag[..., 1:]
    c0 = (rhs[..., 0] + (d * rhs[..., 1:] / a).sum(-1)) / (diag[..., 0] - (d * d / a).sum(-1))
    cz = (rhs[..., 1:] + d * c0[..., None]) / a
    return np.concatenate([c0[..., None], cz], -1)


def simulate(smp: Sample, out: Outdoor, zone_t: np.ndarray | None = None, trace: bool = False) -> IAQResult:
    """zone_t: (S, H, NZ) hourly zone air temperature aligned with out.hours; None = each sample's t_set.
    trace keeps every minute (short runs only)."""
    S = len(smp.t_set)
    H = len(out.hours)
    ndays = H // 24
    days = [(out.hours[0] - dt.timedelta(minutes=1)).date() + dt.timedelta(days=k) for k in range(ndays)]
    weekday = np.array([d.weekday() < 5 for d in days])
    if zone_t is None:
        zone_t = np.broadcast_to(smp.t_set[:, None, None], (S, H, NZ))
    v_out = vapour_density(out.t, out.rh)  # (H,)
    vol = smp.vol
    dt_h = DT_MIN / 60
    # initial state: outdoor CO2/PM, 35% RH at t_set
    C = np.stack([np.broadcast_to(smp.co2_out[:, None], (S, NZ)),
                  vapour_density(smp.t_set[:, None], 35.0) * np.ones((S, NZ)),
                  np.full((S, NZ), out.pm[0] * 0.5)], 0).astype(float)  # (3, S, NZ)
    mean = np.zeros((S, H, NZ, 3), np.float32)
    peak = np.zeros((S, H, NZ, 3), np.float32)
    wake = np.zeros((S, ndays))
    condensed = np.zeros((S, ndays))
    steps: list = []
    asleep_min = _in(np.arange(1440), SLEEP, WAKE)
    has_wall = np.arange(NZ) != BATH  # zones with an exterior wall / window cold spot
    over = {k: np.zeros((S, ndays)) for k in ("pm_living_35", "co2_living_1000", "co2_master_1000")}
    acc = np.zeros((3, S, NZ))
    mx = np.full((3, S, NZ), -np.inf)
    dep = smp.deposition[:, None] * vol
    pen = smp.penetration[:, None]
    for h in range(H):
        day = h // 24
        to, wind, pm_o, vo = out.t[h], out.wind[h], out.pm[h], v_out[h]
        tz = zone_t[:, h]  # (S, NZ)
        q_win_rate = smp.win_mult[:, None] * window_flow(smp.win_area, wind, tz - to)  # (S, NZ)
        q_cross = cross_flow(smp.win_area[:, LIVING], np.maximum(smp.back_area, 1e-9), wind, smp.cross_k, 1.0)
        q_win_rate[:, LIVING] = np.where(smp.back_area > 0, np.maximum(q_win_rate[:, LIVING], q_cross),
                                         q_win_rate[:, LIVING])
        # vapour cap: the cold spot (TDR) of each room saturates first; water above it condenses there
        t_cold = np.where(has_wall, tz - smp.tdr[:, None] * (tz - to), tz)
        v_cap = p_sat(t_cold) * 2.1674 / (tz + 273.15)
        t_master = tz[:, MASTER]
        home_frac = np.array([m["day_home"] for m in smp.meta]) if weekday[min(day, ndays - 1)] else np.ones(S)
        cls = smp.cook_class[:, min(day, ndays - 1)]
        pm_dinner = smp.pm_rate[np.arange(S), cls]  # mg/min
        hood_d = smp.hood_dinner[:, min(day, ndays - 1)]
        hood_b = smp.hood_breakfast[:, min(day, ndays - 1)]
        acc[:] = 0
        mx[:] = -np.inf
        hour_start = (out.hours[h] - dt.timedelta(hours=1))
        m0 = hour_start.hour * 60 + hour_start.minute
        for k in range(60):
            mm = m0 + k
            q_win = np.where(smp.win_open[:, mm], q_win_rate, 0.0)
            q_mech = np.where(smp.mech_on[:, mm, None], smp.q_mech, 0.0)
            door = smp.q_door[:, mm]
            gco2 = smp.gen_co2[:, mm].copy()
            gh2o = smp.gen_h2o[:, mm].copy()
            away = _in(mm, *AWAY)
            if away:
                gco2[:, LIVING] *= home_frac
                gh2o[:, LIVING] *= home_frac
            if asleep_min[mm]:  # humidifier with a hygrostat
                dry = rel_humidity(t_master, C[1][:, MASTER]) < smp.humid_target
                gh2o[:, MASTER] += np.where(dry, smp.humid_gh, 0.0)
            gpm = np.zeros((S, NZ))
            q_hood = np.zeros(S)
            for start, length, kw, hood, pm in ((BREAKFAST, BREAKFAST_LEN, smp.gas_kw_breakfast, hood_b,
                                                  smp.pm_rate[:, 0]),
                                                 (DINNER, DINNER_LEN, smp.gas_kw_dinner, hood_d, pm_dinner)):
                if start <= mm < start + length:
                    keep = np.where(hood, 1 - smp.hood_capture, 1.0)
                    gco2[:, LIVING] += kw * GAS_CO2_M3H_KW * keep
                    gh2o[:, LIVING] += (kw * GAS_H2O_GH_KW + MEAL_VAPOUR_G * 60 / length) * keep
                    gpm[:, LIVING] += pm * 60e3 * keep  # ug/h
                    q_hood = np.where(hood, smp.hood_flow, 0.0)
            q_ex = smp.q_inf + q_win
            q_ex[:, LIVING] += q_hood  # make-up air through the envelope
            # outflow coefficient on C (m3/h) and inflow of outdoor material per species
            out_co2 = q_ex + q_mech * (1 - smp.co2_leak[:, None])
            out_h2o = q_ex + q_mech * (1 - smp.moist_recovery[:, None])
            out_pm = q_ex + q_mech + dep
            in_pm = (pen * (smp.q_inf + np.where(np.arange(NZ) == LIVING, q_hood[:, None], 0.0)) + q_win
                     + q_mech * (1 - smp.filter_eff[:, None])) * pm_o
            door_sum = door.copy()
            door_sum[:, 0] = door[:, 1:].sum(1)
            base = vol / dt_h + door_sum
            diag = np.stack([base + out_co2, base + out_h2o, base + out_pm], 0)
            rhs = np.stack([vol / dt_h * C[0] + out_co2 * smp.co2_out[:, None] + gco2 * 1e6,
                            vol / dt_h * C[1] + out_h2o * vo + gh2o,
                            vol / dt_h * C[2] + in_pm + gpm], 0)
            C = star_solve(diag, door[None], rhs)
            excess = np.maximum(C[1] - v_cap, 0.0)
            C[1] -= excess
            acc += C
            if trace:
                steps.append(C.copy())
            np.maximum(mx, C, out=mx)
            d_i = min(day, ndays - 1)
            condensed[:, d_i] += (excess * vol).sum(1)
            if mm == WAKE - 1:  # the last minute asleep, before the door opens (day 0 is warm-up)
                wake[:, d_i] = C[0][:, MASTER]
            over["pm_living_35"][:, d_i] += C[2][:, LIVING] > 35
            over["co2_living_1000"][:, d_i] += C[0][:, LIVING] > 1000
            over["co2_master_1000"][:, d_i] += C[0][:, MASTER] > 1000
        mean[:, h] = (acc / 60).transpose(1, 2, 0)
        peak[:, h] = mx.transpose(1, 2, 0)
    return IAQResult(out.hours, mean, peak, wake, over, days, np.asarray(zone_t), condensed,
                     np.array(steps) if trace else None)


# ---------------------------------------------------------------- variants (what-if levers)
VARIANTS = {
    "base": lambda r: r,
    "door_closed": lambda r: {**r, "door": "closed"},
    "door_open": lambda r: {**r, "door": "open"},
    "vent_off": lambda r: {**r, "vent_override": 0.0},
    "vent_night": lambda r: {**r, "vent_override": 8 / 24},
    "airing_none": lambda r: {**r, "airing": (0, 0)},
    "airing_1x10": lambda r: {**r, "airing": (1, 10)},
    "airing_2x10": lambda r: {**r, "airing": (2, 10)},
    "airing_3x10": lambda r: {**r, "airing": (3, 10)},
    "airing_1x10_cross": lambda r: {**r, "airing": (1, 10), "cross": True},
    "airing_3x10_cross": lambda r: {**r, "airing": (3, 10), "cross": True},
    "hood_never": lambda r: {**r, "hood_override": "never"},
    "hood_always": lambda r: {**r, "hood_override": "always"},
    "hood_window": lambda r: {**r, "hood_override": "always", "after_cook_window": True},
    "humid_off": lambda r: {**r, "humid": False},
    "humid_40": lambda r: {**r, "humid": True, "humid_target": 40.0},
    "humid_50": lambda r: {**r, "humid": True, "humid_target": 50.0},
    "humid_60": lambda r: {**r, "humid": True, "humid_target": 60.0},
    "gas": lambda r: {**r, "gas": True},
    "induction": lambda r: {**r, "gas": False},
}
AIRING_VARIANTS = ("airing_none", "airing_1x10", "airing_2x10", "airing_3x10", "airing_1x10_cross",
                   "airing_3x10_cross")


def airing_loss_w_m2(rows: list[dict], out: Outdoor, t_set: np.ndarray, area: float) -> np.ndarray:
    """(S, H) negative internal gain for the heating model: the room air replaced during each opening (well-mixed
    zone: V (1 - exp(-q t / V))) times the indoor-outdoor difference at the set temperature, spread over the open
    minutes. The heating model then draws the heat back from the floor and walls."""
    S, H = len(rows), len(out.hours)
    loss = np.zeros((S, H))
    for i, r in enumerate(rows):
        times, minutes = r["airing"]
        opens = [(a, minutes, AIRING_ZONES) for a in AIRING_AT.get(min(times, 4), ())]
        if r.get("after_cook_window"):
            opens.append((DINNER + DINNER_LEN, r.get("after_cook_minutes", 10), r.get("after_cook_zones", (LIVING,))))
        for h, t in enumerate(out.hours):
            m0 = ((t - dt.timedelta(hours=1)).hour) * 60
            d_t = t_set[i] - out.t[h]
            for a, length, zones in opens:
                mins = max(0, min(m0 + 60, a + length) - max(m0, a))
                if not mins:
                    continue
                for z in zones:
                    k = AIRING_ZONES.index(z)
                    vz = area * rc.ZONE_FRAC[z] * rc.CEILING_H
                    q = r["window_mult"] * window_flow(r["win_area"][k], out.wind[h], d_t)
                    if z == LIVING and r.get("cross"):
                        q = max(q, float(cross_flow(r["win_area"][k], r["back_window_area"], out.wind[h],
                                                    r["wind_height"] * np.sqrt(r["cross_dcp"]), 1.0)))
                    replaced = vz * (1 - np.exp(-q * length / 60 / vz))  # m3 over the whole opening
                    loss[i, h] += RHO_CP * replaced * (mins / length) * max(d_t, 0) / 3600 / area
    return -loss


def _season_idx(hours) -> np.ndarray:
    return np.array([s.SEASON[0] <= (t - dt.timedelta(minutes=1)).date() <= s.SEASON[1] for t in hours])


def run_home(home: s.Home, n: int = 40, hh: s.Household = s.Household(), habits: Habits = Habits(),
             seed: int = s.SEED, variants: tuple[str, ...] | None = None, heat: bool = True) -> dict:
    old = s.apply_constants()
    try:
        return _run_home(home, n, hh, habits, seed, variants, heat)
    finally:
        for k, v in old.items():
            setattr(rc, k, v)


def _run_home(home, n, hh, habits, seed, variants, heat) -> dict:
    w = s.weather()
    out = outdoor()
    rng = np.random.default_rng(seed)  # same draw order as spec_v1._run_home for the building and household
    bld = [s.draw_building(rng, home) for _ in range(n)]
    user = [draw_home_household(rng, (seed, i), hh, habits, home.area) for i in range(n)]
    irng = np.random.default_rng(seed + 1)
    iaq = [draw_iaq(irng, home, b, h, habits) for b, h in zip(bld, user)]
    names = list(variants or VARIANTS)
    mech = home.has_ventilator
    if not mech:
        names = [v for v in names if not v.startswith("vent_")]
    # zone temperatures and airing heat cost from the heating model
    hours_idx = np.array([w.time.index(t) for t in out.hours])
    t_zone = None
    heat_out = {}
    if heat:
        env = rc.envelope_for(home.area)
        hv = ["base"] + [v for v in names if v in AIRING_VARIANTS or v in ("vent_off", "vent_night", "hood_window")]
        rows, tsets, qint = [], [], []
        for v in hv:
            for b, h, r in zip(bld, user, iaq):
                r2 = VARIANTS[v](r)
                h2 = {**h, "vent": r2.get("vent_override", h["vent"])}
                rows.append((b, h2))
                tsets.append(s.setpoint_series(w.time, h2["t_set"], h2["mode"]))
                loss = np.zeros(len(w.time))
                loss[hours_idx] = airing_loss_w_m2([r2], out, np.array([h["t_set"]]), home.area)[0]
                qint.append(loss)
        p = s.params_for(home, rows)
        nbh = [s.draw_household(rng, s.Household(), home.area) for _ in range(n)]
        pn = s.params_for(replace(home, position="mid", end_unit=False), list(zip(bld, nbh)))
        nb_air, nb_heat = rc.neighbour_series(env, pn, w, t_set_h=np.array(
            [s.setpoint_series(w.time, h["t_set"], h["mode"]) for h in nbh]))
        k = len(hv)
        res = rc.simulate(env, home.position, p, w, t_set_h=np.array(tsets), q_int_h=np.array(qint),
                          nb_air=np.tile(nb_air, (k, 1, 1)), nb_heated=np.tile(nb_heat, (k, 1, 1)),
                          record_zones=True)
        tot = s.season_kwh_m2(res).reshape(k, n)
        heat_out = {v: tot[i] for i, v in enumerate(hv)}
        t_zone = res.zone_air_h[:n][:, hours_idx]  # base household
    rows = [VARIANTS[v](r) for v in names for r in iaq]
    ndays = len(out.hours) // 24
    smp = build_sample(home, rows, ndays)
    zt = None if t_zone is None else np.tile(t_zone, (len(names), 1, 1))
    res = simulate(smp, out, zt)
    return dict(home=home, names=names, n=n, iaq=iaq, user=user, result=res, sample=smp, heat=heat_out, out=out)


# ---------------------------------------------------------------- card metrics
def _q(x) -> dict:
    x = np.asarray(x, float)
    x = x[np.isfinite(x)]
    if not len(x):
        return {}
    p5, p50, p95 = np.percentile(x, [5, 50, 95])
    return dict(p5=round(float(p5), 3), median=round(float(p50), 3), p95=round(float(p95), 3))


def metrics(run: dict) -> dict:
    res: IAQResult = run["result"]
    smp: Sample = run["sample"]
    out: Outdoor = run["out"]
    n, names = run["n"], run["names"]
    hrs = _season_idx(res.hours)
    dmask = np.array([s.SEASON[0] <= d <= s.SEASON[1] for d in res.days])

    def blk(v):
        i = names.index(v)
        return slice(i * n, (i + 1) * n)

    def wake(v):  # per-sample median wake CO2 and share of nights above 1,000
        w = res.wake_co2[blk(v)][:, dmask]
        return np.median(w, 1), (w > 1000).mean(1)

    two = np.array([r["sleepers"] >= 2 for r in run["iaq"]])  # master bedroom shared by two or more
    m: dict = {"two_sleeper_share": round(float(two.mean()), 3)}
    for v in ("door_closed", "door_open", "vent_off", "vent_night", "base"):
        if v in names:
            med, frac = wake(v)
            m[f"wake_co2_{v}"] = _q(med)
            m[f"wake_co2_{v}_2p"] = _q(med[two])
            m[f"wake_co2_{v}_1p"] = _q(med[~two])
            m[f"nights_over_1000_{v}_2p"] = _q(frac[two])
    # living-room CO2 and the share of the day above 1,000 ppm by airing habit
    for v in AIRING_VARIANTS:
        if v in names:
            m[f"living_co2_mean_{v}"] = _q(res.mean[blk(v)][:, hrs, LIVING, 0].mean(1))
            m[f"living_min_over_1000_{v}"] = _q(res.over["co2_living_1000"][blk(v)][:, dmask].mean(1))
            m[f"living_rh_mean_{v}"] = _q(rel_humidity(res.zone_t[blk(v)][:, hrs, LIVING],
                                                       res.mean[blk(v)][:, hrs, LIVING, 1]).mean(1))
    # cooking: living PM2.5 peak on grill / fry / boil days and minutes above 35
    day_peak = res.peak[:, :, LIVING, 2].reshape(len(smp.t_set), -1, 24).max(2)  # (S, ndays)
    for v in ("hood_never", "hood_always", "hood_window", "base"):
        if v not in names:
            continue
        b = blk(v)
        cls = smp.cook_class[b]
        for c, label in enumerate(("boil", "fry", "grill")):
            sel = (cls == c) & dmask[None, :]
            pk = np.where(sel, day_peak[b], np.nan)
            mins = np.where(sel, res.over["pm_living_35"][b], np.nan)
            ok = sel.any(1)
            m[f"pm_peak_{label}_{v}"] = _q(np.nanmedian(pk[ok], 1)) if ok.any() else {}
            m[f"pm_min_over35_{label}_{v}"] = _q(np.nanmedian(mins[ok], 1)) if ok.any() else {}
    # gas vs induction: living CO2 peak around dinner
    for v in ("gas", "induction"):
        if v in names:
            dinner_h = np.array([(t - dt.timedelta(hours=1)).hour in (18, 19) for t in res.hours]) & hrs
            m[f"dinner_co2_peak_{v}"] = _q(res.peak[blk(v)][:, dinner_h, LIVING, 0].max(1))
            m[f"dinner_rh_peak_{v}"] = _q((rel_humidity(res.zone_t[blk(v)][:, dinner_h, LIVING],
                                                        res.peak[blk(v)][:, dinner_h, LIVING, 1])).mean(1))
    # outdoor-origin PM2.5 on bad days (closed windows, no indoor source): use the master bedroom at 03-05 h
    if "airing_none" in names:
        b = blk("airing_none")
        night = np.array([(t - dt.timedelta(hours=1)).hour in (3, 4) for t in res.hours]) & hrs
        bad = out.pm[night] >= 36
        ratio = res.mean[b][:, night, MASTER, 2] / np.maximum(out.pm[night], 1)
        m["pm_io_night"] = _q(np.median(ratio, 1))
        m["pm_bad_night_indoor"] = _q(np.median(res.mean[b][:, night, MASTER, 2][:, bad], 1)) if bad.any() else {}
        m["bad_night_share"] = round(float(bad.mean()), 3)
    # humidity and mould: master bedroom at night, wall junction TDR, January mean surface RH (ISO 13788)
    jan = np.array([(t - dt.timedelta(minutes=1)).month == 1 for t in res.hours]) & hrs
    old = smp.tdr[blk(names[0])] > R["tdr_ok"][1]  # same per row in every variant
    for v in ("humid_off", "humid_40", "humid_50", "humid_60"):
        if v not in names:
            continue
        b = blk(v)
        tz, vz = res.zone_t[b][:, :, MASTER], res.mean[b][:, :, MASTER, 1]
        rh = rel_humidity(tz, vz)
        srh = surface_rh(tz, out.t[None, :], vz, smp.tdr[b][:, None])
        jan_srh = srh[:, jan].mean(1)
        m[f"master_rh_{v}"] = _q(rh[:, hrs].mean(1))
        m[f"surface_rh_jan_{v}"] = _q(jan_srh)
        m[f"mould_risk_share_{v}"] = round(float((jan_srh >= 80).mean()), 3)
        if old.any() and (~old).any():
            m[f"mould_risk_share_{v}_tdr_ok"] = round(float((jan_srh[~old] >= 80).mean()), 3)
            m[f"mould_risk_share_{v}_tdr_old"] = round(float((jan_srh[old] >= 80).mean()), 3)
        cond = res.condensed[b][:, dmask]
        m[f"condensed_g_day_{v}"] = _q(cond.mean(1))
        m[f"condensation_day_share_{v}"] = _q((cond >= CONDENSATION_DAY_G).mean(1))
        if old.any() and (~old).any():
            m[f"condensation_day_share_{v}_tdr_ok"] = _q((cond[~old] >= CONDENSATION_DAY_G).mean(1))
            m[f"condensation_day_share_{v}_tdr_old"] = _q((cond[old] >= CONDENSATION_DAY_G).mean(1))
    # heat cost (% of the season heat) of airing and of the ventilator
    heat = run["heat"]
    if heat:
        def pct(a, b):  # skip units heated by their neighbours (spec_v1.MIN_BASE)
            ok = b >= s.MIN_BASE
            return _q(a[ok] / b[ok] - 1)

        ref = heat.get("airing_none")
        for v, tot in heat.items():
            if ref is not None and v in AIRING_VARIANTS:
                m[f"heat_vs_no_airing_{v}"] = pct(tot, ref)
        if "hood_window" in heat:  # same household plus 10 min of the living-room window after dinner
            m["heat_after_cook_window"] = pct(heat["hood_window"], heat["base"])
        if "vent_off" in heat and "vent_night" in heat:
            m["heat_vent_night_vs_off"] = pct(heat["vent_night"], heat["vent_off"])
        m["heat_base_kwh_m2"] = _q(heat["base"])
    return m


def check_window_after_grill(home: s.Home, n: int = 40, seed: int = s.SEED) -> dict:
    """§5 check: share of the living-room PM2.5 removed 15 min after grilling ends with the windows open (no hood).
    Reported against the national test: "more than 90% within 15 min of airing" (docs/iaq-spec-v0.md [Q15])."""
    old = s.apply_constants()
    try:
        rng = np.random.default_rng(seed)
        bld = [s.draw_building(rng, home) for _ in range(n)]
        user = [s.draw_household(rng, s.Household(), home.area) for _ in range(n)]
        irng = np.random.default_rng(seed + 1)
        iaq = [draw_iaq(irng, home, b, h, Habits()) for b, h in zip(bld, user)]
    finally:
        for k, v in old.items():
            setattr(rc, k, v)
    full = outdoor()
    out = Outdoor(full.hours[:72], full.t[:72], full.rh[:72], full.wind[:72], full.pm[:72])
    cases = {"living": ((LIVING,), False), "living+master": ((LIVING, MASTER), False),
             "cross": ((LIVING,), True), "cross+master": ((LIVING, MASTER), True)}
    rows = [{**r, "grill": 7, "fry": 0, "hood_override": "never", "airing": (0, 0), "after_cook_window": True,
             "after_cook_minutes": 15, "after_cook_zones": zones, "cross": cross}
            for zones, cross in cases.values() for r in iaq]
    smp = build_sample(home, rows, 3)
    res = simulate(smp, out, trace=True)
    end = 1440 + DINNER + DINNER_LEN  # second evening; step index = minute since START
    pm = res.trace[:, 2, :, LIVING]  # (minute, S)
    before = pm[end - DINNER_LEN - 1]
    drop = 1 - pm[end + 15 - 1] / pm[end - 1]
    drop_excess = 1 - (pm[end + 15 - 1] - before) / (pm[end - 1] - before)
    out_d = {}
    for i, name in enumerate(cases):
        b = slice(i * n, (i + 1) * n)
        out_d[name] = dict(drop=_q(drop[b]), drop_excess=_q(drop_excess[b]), share_ge_90=round(float((drop[b] >= 0.9).mean()), 3))
    return out_d


REF = [s.Home(84.0, 1990, "mid", extended=False), s.Home(84.0, 2012, "mid"), s.Home(59.0, 2020, "mid")]


def main(n: int = 40, write: bool = True) -> None:
    out_all = []
    for home in (REF if write else REF[1:2]):
        run = run_home(home, n)
        met = metrics(run)
        met["window_after_grill_15min"] = check_window_after_grill(home, n)
        out_all.append(dict(home=home.__dict__, n=n, metrics=met))
        print(f"{home.area:.0f} {home.year} {home.position}", flush=True)
        for k, v in met.items():
            print(f"  {k}: {v}", flush=True)
    if write:
        ART.mkdir(exist_ok=True)
        doc = {"spec": "docs/iaq-spec-v0.md", "season": [str(d) for d in s.SEASON], "ranges": R,
               "defaults": DEFAULT, "runs": out_all}
        (ART / "iaq-v0.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False, default=float))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--draws", type=int, default=40)
    a = ap.parse_args()
    main(a.draws, write=a.draws >= 40)
